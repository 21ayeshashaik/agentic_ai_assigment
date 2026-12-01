from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

_REF = re.compile(r"\$\{(\w+)\.(\w+)(?:\|(\w+))?\}")


def humanize(x: float) -> str:
    for div, suf in ((1e12, " trillion"), (1e9, " billion"), (1e6, " million")):
        if abs(x) >= div:
            return f"{x / div:,.2f}{suf}"
    return f"{x:,.4g}" if abs(x) < 1000 else f"{x:,.0f}"


def resolve(value: Any, ctx: Dict[str, Dict[str, Any]]) -> Any:
    """Substitute ${step.key} (optionally ${step.key|num}) from completed step results.
    A string that is exactly one reference keeps the referenced object's type."""
    if isinstance(value, dict):
        return {k: resolve(v, ctx) for k, v in value.items()}
    if isinstance(value, list):
        return [resolve(v, ctx) for v in value]
    if not isinstance(value, str):
        return value

    def lookup(m):
        sid, key = m.group(1), m.group(2)
        if sid not in ctx or key not in ctx[sid]:
            raise KeyError(f"{sid}.{key}")
        return ctx[sid][key]

    whole = _REF.fullmatch(value)
    if whole and not whole.group(3):
        return lookup(whole)

    def sub(m):
        v = lookup(m)
        if m.group(3) == "num":
            return humanize(float(v))
        return repr(v) if isinstance(v, float) else str(v)
    return _REF.sub(sub, value)


@dataclass
class Step:
    id: str
    tool: str
    args: Dict[str, Any]
    rationale: str
    depends_on: List[str] = field(default_factory=list)
    expect: Dict[str, Any] = field(default_factory=dict)   # validation contract for the result
    # runtime state
    status: str = "pending"        # pending | ok | recovered | failed | skipped
    attempts: int = 0
    repairs: int = 0
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None


@dataclass
class AnswerPart:
    requires: List[str]
    template: str
    label: str = ""


@dataclass
class Plan:
    goal: str
    steps: List[Step]
    assumptions: List[str] = field(default_factory=list)
    answer_parts: List[AnswerPart] = field(default_factory=list)
    planner: str = "heuristic"

    def validate(self, known_tools) -> None:
        """Reject structurally invalid plans (matters most for LLM-written plans)."""
        seen = set()
        for s in self.steps:
            if s.tool not in known_tools:
                raise ValueError(f"step {s.id}: unknown tool '{s.tool}'")
            if s.id in seen:
                raise ValueError(f"duplicate step id {s.id}")
            for d in s.depends_on:
                if d not in seen:
                    raise ValueError(f"step {s.id} depends on unknown/later step {d}")
            seen.add(s.id)
        if not self.steps:
            raise ValueError("empty plan")
