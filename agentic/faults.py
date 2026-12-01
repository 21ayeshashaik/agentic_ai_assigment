"""Deliberate failure injection, so recovery behaviour can be demonstrated and tested.

Spec grammar:  TOOL:MODE:COUNT   (COUNT = how many calls are affected, default 1; 'all' = every call)
  timeout   -> raises TransientToolError (like a network timeout)         -> exercises retry/backoff
  empty     -> returns an empty text payload (valid shape, useless data)  -> exercises validation+repair
  malformed -> returns a dict missing required keys                       -> exercises schema check
  error     -> raises PermanentToolError                                  -> exercises fallback tool/failure
"""
from __future__ import annotations

from typing import Dict

from .errors import PermanentToolError, TransientToolError
from .tools import Tool

MODES = ("timeout", "empty", "malformed", "error")


def parse_spec(spec: str):
    parts = spec.split(":")
    if len(parts) not in (2, 3) or parts[1] not in MODES:
        raise ValueError(f"bad --inject spec '{spec}'. Use TOOL:MODE[:COUNT], MODE in {MODES}")
    count = 10**9 if len(parts) == 3 and parts[2] == "all" else int(parts[2]) if len(parts) == 3 else 1
    return parts[0], parts[1], count


def inject(tools: Dict[str, Tool], specs) -> Dict[str, Tool]:
    for spec in specs or []:
        name, mode, count = parse_spec(spec)
        if name not in tools:
            raise ValueError(f"cannot inject into unknown tool '{name}'")
        tools[name] = _wrap(tools[name], mode, count)
    return tools


def _wrap(tool: Tool, mode: str, count: int) -> Tool:
    state = {"n": 0}
    real = tool.fn

    def faulty(**kw):
        state["n"] += 1
        if state["n"] > count:
            return real(**kw)
        if mode == "timeout":
            raise TransientToolError(f"[injected] {tool.name} timed out")
        if mode == "error":
            raise PermanentToolError(f"[injected] {tool.name} unavailable")
        if mode == "malformed":
            return {"unexpected": "garbage"}
        return {"title": None, "url": None, "text": "", "stdout": "", "sentence": ""}  # empty
    return Tool(tool.name, tool.description, faulty, tool.required_keys)
