from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from .plan import Plan, resolve
from .tools import SCALES


def _raw_value(raw: str) -> float:
    """'1.43 billion' -> 1.43e9 (inverse of how extract_figure parsed it)."""
    parts = str(raw).split()
    return float(parts[0].replace(",", "")) * SCALES.get(parts[1].lower() if len(parts) > 1 else "", 1)


def build_report(goal: str, plan: Optional[Plan], ctx: Dict[str, Dict[str, Any]], stats: Dict[str, int],
                 clarification: Optional[str], duration: float, simulated: bool, injected: List[str]) -> Dict[str, Any]:
    if plan is None:
        return {"goal": goal, "status": "needs_clarification", "question": clarification,
                "answer": [], "plan": [], "assumptions": [], "warnings": [], "stats": stats,
                "duration_s": round(duration, 3), "data_source": "n/a", "injected_faults": injected}
    answer: List[str] = []
    missing: List[str] = []
    for part in plan.answer_parts:
        try:
            if all(r in ctx for r in part.requires):
                answer.append(resolve(part.template, ctx))
            else:
                missing.append(part.label or part.template[:30])
        except KeyError:
            missing.append(part.label or part.template[:30])
    ok = [s for s in plan.steps if s.status in ("ok", "recovered")]
    if not plan.answer_parts:                         # e.g. LLM-written plan: expose last results
        answer = [f"{s.id} ({s.tool}): {str(s.result)[:200]}" for s in ok[-3:]]
    if len(ok) == len(plan.steps):
        status = "success"
    elif answer:
        status = "partial"
    else:
        status = "failed"
    warnings = []
    if simulated:
        warnings.append("Data came from the SIMULATED offline backend (approximate demo figures), not live sources.")
    if missing:
        warnings.append(f"Could not produce: {', '.join(missing)} (upstream failures).")
    for s in plan.steps:
        if s.status == "recovered":
            warnings.append(f"{s.id} recovered after {s.repairs} repair(s) / {s.attempts} attempt(s).")
    for sid, c in ctx.items():
        vals = ([c["value"]] + [_raw_value(a["raw"]) for a in c["alternatives"]]) if "alternatives" in c else []
        if len(vals) > 1 and min(vals) > 0 and max(vals) / min(vals) > 1.5:
            warnings.append(f"{sid}: conflicting figures in the source text — chose \"{c['raw']}\" from: "
                            f"\"{c['sentence'][:140]}\"; other candidates: "
                            + "; ".join(f"\"{a['raw']}\"" for a in c["alternatives"]) + ". Verify manually.")
    by_id = {s.id: s for s in plan.steps}
    if "s5" in by_id and "s7" in by_id and by_id["s5"].tool == by_id["s7"].tool == "python_exec" \
            and by_id["s7"].status in ("ok", "recovered"):
        warnings.append("s7 cross-check is NOT independent: s5 fell back to python_exec, so both used the same tool.")
    sources = sorted({str(c.get("url")) for c in ctx.values() if c.get("url")})
    return {
        "goal": goal, "status": status, "answer": answer, "assumptions": plan.assumptions,
        "warnings": warnings, "sources": sources,
        "plan": [{"id": s.id, "tool": s.tool, "rationale": s.rationale, "depends_on": s.depends_on,
                  "status": s.status, "attempts": s.attempts, "repairs": s.repairs,
                  "error": s.error} for s in plan.steps],
        "stats": stats, "duration_s": round(duration, 3), "planner": plan.planner,
        "data_source": "simulated" if simulated else "live", "injected_faults": injected,
    }


def to_markdown(r: Dict[str, Any]) -> str:
    L = [f"# Agent report", f"**Goal:** {r['goal']}", f"**Status:** `{r['status']}`  ·  "
         f"data source: {r['data_source']}  ·  {r['duration_s']}s"]
    if r["status"] == "needs_clarification":
        L += ["", "## Clarification needed", r["question"]]
        return "\n".join(L) + "\n"
    if r["injected_faults"]:
        L.append(f"**Injected faults (test mode):** {', '.join(r['injected_faults'])}")
    L += ["", "## Answer"] + [f"- {a}" for a in r["answer"]] if r["answer"] else ["", "## Answer", "_No answer could be produced._"]
    L += ["", "## What the agent did and why", "| step | tool | status | attempts | repairs | why |", "|---|---|---|---|---|---|"]
    for s in r["plan"]:
        L.append(f"| {s['id']} | {s['tool']} | {s['status']} | {s['attempts']} | {s['repairs']} | {s['rationale']}"
                 + (f" **(error: {s['error']})**" if s["error"] else "") + " |")
    if r["assumptions"]:
        L += ["", "## Assumptions"] + [f"- {a}" for a in r["assumptions"]]
    if r["warnings"]:
        L += ["", "## Warnings"] + [f"- {w}" for w in r["warnings"]]
    if r.get("sources"):
        L += ["", "## Sources"] + [f"- {s}" for s in r["sources"]]
    st = r["stats"]
    L += ["", f"_tool calls: {st['tool_calls']} · retries: {st['retries']} · repairs: {st['repairs']} · "
              f"validation failures: {st['validation_failures']}_"]
    return "\n".join(L) + "\n"


def to_json(r: Dict[str, Any]) -> str:
    return json.dumps(r, indent=2, ensure_ascii=False)
