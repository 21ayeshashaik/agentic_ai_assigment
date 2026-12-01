"""Planners turn a goal into a Plan. Two implementations share one interface:
  * HeuristicPlanner  - deterministic, offline, handles 'compare X and Y [on metric]' goals
  * LLMPlanner        - asks Claude for a JSON plan, validates it, falls back to heuristic on any problem
"""
from __future__ import annotations

import json
import os
import re
import urllib.request
from typing import Callable, Dict, List, Optional

from .errors import NeedsClarification
from .plan import AnswerPart, Plan, Step

DEFAULT_METRIC = "population"
_METRICS = ("population", "gdp", "area", "population density", "height", "length", "revenue")

_COMPARE = re.compile(
    r"compare\s+(?:the\s+)?(?:(?P<m1>[a-z ]+?)\s+(?:of|between|for)\s+)?"
    r"(?P<a>[A-Za-z][\w .'-]*?)\s+(?:and|vs\.?|versus|with)\s+(?P<b>[A-Za-z][\w .'-]*?)"
    r"(?:\s+(?:on|by|in terms of)\s+(?:the\s+)?(?P<m2>[a-z ]+?))?\s*(?:[.?!,]|\band\b|$)", re.I)


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip(" .")


class HeuristicPlanner:
    name = "heuristic"

    def plan(self, goal: str, notes_file: Optional[str] = None) -> Plan:
        m = _COMPARE.search(goal or "")
        if not m:
            raise NeedsClarification(
                "I can compare two named things on a numeric metric, e.g. "
                "'Compare the population of Japan and Germany'. Which two entities (and which metric) do you mean?")
        a, b = _clean(m.group("a")), _clean(m.group("b"))
        metric = _clean(m.group("m1") or m.group("m2") or "").lower()
        assumptions: List[str] = []
        if metric not in _METRICS:
            if metric:
                assumptions.append(f"Metric '{metric}' is not directly supported; using '{DEFAULT_METRIC}'.")
            else:
                assumptions.append(f"No metric was given; assumed '{DEFAULT_METRIC}'.")
            metric = DEFAULT_METRIC
        if a.lower() == b.lower():
            raise NeedsClarification(f"You named '{a}' twice. Which second entity should it be compared with?")
        assumptions.append("Figures come from the lead text of each entity's Wikipedia article "
                           "(not an authoritative statistical source; years may differ).")

        steps: List[Step] = []
        if notes_file:
            steps.append(Step("s0", "file_read", {"path": notes_file},
                              "Read the user-supplied notes file for extra constraints/context."))
        ex = {"figure_for": metric}
        steps += [
            Step("s1", "web_search", {"query": a, "depth": "summary"},
                 f"Get a concise source text about {a} that states its {metric}.", expect=ex),
            Step("s2", "web_search", {"query": b, "depth": "summary"},
                 f"Get a concise source text about {b} that states its {metric}.", expect=ex),
            Step("s3", "extract_figure", {"text": "${s1.text}", "keyword": metric},
                 f"Turn the prose about {a} into a number.", ["s1"]),
            Step("s4", "extract_figure", {"text": "${s2.text}", "keyword": metric},
                 f"Turn the prose about {b} into a number.", ["s2"]),
            Step("s5", "calculator", {"expression": "${s3.value} / ${s4.value}"},
                 f"Compute the ratio {a}/{b}.", ["s3", "s4"]),
            Step("s6", "calculator", {"expression": "${s3.value} - ${s4.value}"},
                 f"Compute the absolute difference {a} - {b}.", ["s3", "s4"]),
            Step("s7", "python_exec", {"code": "print(${s3.value} / ${s4.value})"},
                 "Independently re-compute the ratio with a different tool to cross-check s5.",
                 ["s3", "s4", "s5"], expect={"approx": "${s5.value}"}),
        ]
        parts = [
            AnswerPart(["s3"], f"{a}: {metric} ≈ ${{s3.value|num}}  (\"${{s3.raw}}\")", f"{metric} of {a}"),
            AnswerPart(["s4"], f"{b}: {metric} ≈ ${{s4.value|num}}  (\"${{s4.raw}}\")", f"{metric} of {b}"),
            AnswerPart(["s5"], f"{a} has ≈ ${{s5.value|num}}× the {metric} of {b}.", "ratio"),
            AnswerPart(["s6"], f"Difference ({a} − {b}) ≈ ${{s6.value|num}}.", "difference"),
        ]
        return Plan(goal, steps, assumptions, parts, self.name)


_SYSTEM = (
    "You are a planning module. Return ONLY JSON: {\"assumptions\":[str],\"steps\":[{\"id\":\"s1\","
    "\"tool\":str,\"args\":{},\"rationale\":str,\"depends_on\":[ids]}]}. Tools: {tools}. "
    "Reference earlier outputs as ${stepid.key}. web_search returns {title,url,text}; extract_figure "
    "{value,raw,sentence}; calculator/python_exec return {value}. Use at least two distinct tools.")


class LLMPlanner:
    """Optional. Needs ANTHROPIC_API_KEY and network. Any failure => fallback planner."""
    name = "llm"

    def __init__(self, tool_descriptions: Dict[str, str], transport: Optional[Callable[[dict], dict]] = None,
                 fallback=None, model: Optional[str] = None):
        self.tools = tool_descriptions
        self.transport = transport or self._http
        self.fallback = fallback or HeuristicPlanner()
        self.model = model or os.environ.get("AGENT_MODEL", "claude-sonnet-5-5")
        self.last_error: Optional[str] = None

    def _http(self, payload: dict) -> dict:
        key = os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            raise RuntimeError("ANTHROPIC_API_KEY not set")
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages", data=json.dumps(payload).encode(),
            headers={"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read())

    def plan(self, goal: str, notes_file: Optional[str] = None) -> Plan:
        try:
            resp = self.transport({"model": self.model, "max_tokens": 1500,
                                   "system": _SYSTEM.replace("{tools}", json.dumps(self.tools)),
                                   "messages": [{"role": "user", "content": goal}]})
            text = "".join(b.get("text", "") for b in resp["content"])
            data = json.loads(text[text.index("{"): text.rindex("}") + 1])
            steps = [Step(s["id"], s["tool"], s.get("args", {}), s.get("rationale", ""),
                          s.get("depends_on", [])) for s in data["steps"]]
            plan = Plan(goal, steps, list(data.get("assumptions", [])), [], self.name)
            plan.validate(self.tools)
            if len({s.tool for s in steps}) < 2:
                raise ValueError("plan uses fewer than two distinct tools")
            return plan
        except Exception as e:                       # noqa: BLE001 - deliberate catch-all fallback
            self.last_error = f"{type(e).__name__}: {e}"
            plan = self.fallback.plan(goal, notes_file)
            plan.assumptions.insert(0, f"LLM planner unavailable ({self.last_error}); used heuristic planner.")
            return plan
