import json
import time
from typing import Any, Callable, Dict, List, Optional


class Trace:
    """Append-only event log; optionally echoes live to a printer and/or a JSONL file."""
    def __init__(self, echo: Optional[Callable[[str], None]] = print, jsonl_path: Optional[str] = None):
        self.events: List[Dict[str, Any]] = []
        self.t0 = time.monotonic()
        self.echo = echo
        self.fh = open(jsonl_path, "w", encoding="utf-8") if jsonl_path else None

    def emit(self, kind: str, step: str = "", msg: str = "", **data: Any) -> None:
        ev = {"t": round(time.monotonic() - self.t0, 3), "kind": kind, "step": step, "msg": msg}
        if data:
            ev["data"] = data
        self.events.append(ev)
        if self.fh:
            self.fh.write(json.dumps(ev, default=str) + "\n")
            self.fh.flush()
        if self.echo:
            tag = f"[{step}] " if step else ""
            self.echo(f"[{ev['t']:6.2f}s] {kind.upper():<8} {tag}{msg}")

    def close(self) -> None:
        if self.fh:
            self.fh.close()
