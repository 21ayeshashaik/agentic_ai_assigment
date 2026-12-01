"""Executor: runs a Plan step by step with retries, validation, repair/fallback and graceful degradation."""
from __future__ import annotations

import math
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from .errors import NeedsClarification, PermanentToolError, ToolError, TransientToolError
from .plan import Plan, Step, resolve
from .tools import Tool, find_figure
from .trace import Trace


def _short(x: Any, n: int = 110) -> str:
    s = str(x).replace("\n", " ")
    return s if len(s) <= n else s[: n - 1] + "…"


class Agent:
    def __init__(self, tools: Dict[str, Tool], planner, trace: Optional[Trace] = None,
                 max_retries: int = 3, max_repairs: int = 2, backoff: float = 0.5,
                 sleep: Callable[[float], None] = time.sleep):
        self.tools, self.planner = tools, planner
        self.trace = trace or Trace(echo=None)
        self.max_retries, self.max_repairs, self.backoff, self.sleep = max_retries, max_repairs, backoff, sleep
        self.stats = {"tool_calls": 0, "retries": 0, "repairs": 0, "validation_failures": 0}

    # ------------------------------------------------------------------ public
    def run(self, goal: str, notes_file: Optional[str] = None) -> Tuple[Optional[Plan], Dict[str, Dict[str, Any]], Optional[str]]:
        """Returns (plan, ctx, clarification_question)."""
        self.trace.emit("goal", msg=goal)
        try:
            plan = self.planner.plan(goal, notes_file)
            plan.validate(self.tools)
        except NeedsClarification as e:
            self.trace.emit("clarify", msg=e.question)
            return None, {}, e.question
        self._emit_plan(plan)
        ctx: Dict[str, Dict[str, Any]] = {}
        for step in plan.steps:
            self._run_step(step, ctx)
        return plan, ctx, None

    # ------------------------------------------------------------------ internals
    def _emit_plan(self, plan: Plan) -> None:
        self.trace.emit("plan", msg=f"{len(plan.steps)} steps (planner={plan.planner})")
        for a in plan.assumptions:
            self.trace.emit("assume", msg=a)
        for s in plan.steps:
            dep = f" (after {','.join(s.depends_on)})" if s.depends_on else ""
            self.trace.emit("plan", s.id, f"{s.tool}{dep} — {s.rationale}")

    def _run_step(self, step: Step, ctx: Dict[str, Dict[str, Any]]) -> None:
        bad = [d for d in step.depends_on if d not in ctx]
        if bad:
            step.status, step.error = "skipped", f"upstream step(s) {', '.join(bad)} did not succeed"
            self.trace.emit("skip", step.id, step.error)
            return
        problem = ""
        while True:
            try:
                args = resolve(step.args, ctx)
            except KeyError as e:
                step.status, step.error = "failed", f"unresolved reference {e}"
                self.trace.emit("fail", step.id, step.error)
                return
            result, problem = self._call_with_retries(step, args)
            if result is not None:
                problem = self._validate(step, result, ctx) or ""
                if not problem:
                    step.result, ctx[step.id] = result, result
                    step.status = "recovered" if step.repairs else "ok"
                    self.trace.emit("ok", step.id, f"{'recovered after ' + str(step.repairs) + ' repair(s): ' if step.repairs else ''}"
                                    f"{_short(self._summ(result))}")
                    return
                self.stats["validation_failures"] += 1
                self.trace.emit("invalid", step.id, problem)
            patch = self._repair(step, args, problem) if step.repairs < self.max_repairs else None
            if patch is None:
                step.status, step.error = "failed", problem
                self.trace.emit("fail", step.id, f"giving up: {problem}")
                return
            step.repairs += 1
            self.stats["repairs"] += 1
            desc, step.tool, step.args = patch
            self.trace.emit("repair", step.id, desc)

    def _call_with_retries(self, step: Step, args: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], str]:
        tool = self.tools[step.tool]
        problem = ""
        for attempt in range(1, self.max_retries + 1):
            step.attempts += 1
            self.stats["tool_calls"] += 1
            self.trace.emit("call", step.id, f"{step.tool}({_short(args, 90)}) attempt {attempt}/{self.max_retries}")
            try:
                result = tool.fn(**args)
                if not isinstance(result, dict) or any(k not in result for k in tool.required_keys):
                    raise TransientToolError(f"malformed result (missing keys {list(tool.required_keys)})")
                return result, ""
            except TransientToolError as e:
                problem = f"transient: {e}"
                self.trace.emit("error", step.id, problem)
                if attempt < self.max_retries:
                    delay = self.backoff * 2 ** (attempt - 1)
                    self.stats["retries"] += 1
                    self.trace.emit("retry", step.id, f"backing off {delay:.2f}s")
                    self.sleep(delay)
            except (PermanentToolError, TypeError) as e:       # TypeError = bad args from a bad plan
                problem = f"permanent: {e}"
                self.trace.emit("error", step.id, problem)
                return None, problem
        return None, f"{problem} (after {self.max_retries} attempts)"

    def _validate(self, step: Step, result: Dict[str, Any], ctx) -> Optional[str]:
        """Semantic check of a *successful* call. Returns a problem description or None."""
        exp = step.expect
        if "figure_for" in exp and not find_figure(result.get("text", ""), exp["figure_for"]):
            return f"result has no '{exp['figure_for']}' figure (title={result.get('title')!r}, {len(result.get('text',''))} chars)"
        if "value" in result and not math.isfinite(result["value"]):
            return "non-finite numeric result"
        if "approx" in exp:
            want = resolve(exp["approx"], ctx)
            got = result.get("value")
            if got is None or not math.isclose(float(got), float(want), rel_tol=1e-9):
                return f"cross-check mismatch: {got} vs {want}"
        return None

    def _repair(self, step: Step, args: Dict[str, Any], problem: str) -> Optional[Tuple[str, str, Dict[str, Any]]]:
        """Pick a different strategy. Returns (description, new_tool, new_args) or None (give up)."""
        if step.tool == "web_search":
            if args.get("depth") != "full":
                return ("summary lacked the figure -> fetching the full article",
                        "web_search", {**args, "depth": "full"})
            metric = step.expect.get("figure_for", "")
            alt = f"{args['query']} {metric} statistics"
            if metric and metric not in args["query"].lower():
                return (f"still nothing -> rewriting the query to '{alt}'", "web_search", {**args, "query": alt})
        if step.tool == "calculator" and "expression" in args:
            return ("calculator failed -> falling back to python_exec for the same expression",
                    "python_exec", {"code": f"print({args['expression']})"})
        return None

    @staticmethod
    def _summ(result: Dict[str, Any]) -> str:
        if "value" in result:
            return f"value={result['value']:.6g}"
        if "title" in result:
            return f"title={result['title']!r}, {len(result.get('text', ''))} chars"
        return ", ".join(f"{k}={_short(v, 40)}" for k, v in result.items())
