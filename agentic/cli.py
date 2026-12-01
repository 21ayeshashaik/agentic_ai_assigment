from __future__ import annotations

import argparse
import os
import sys
import time

from .agent import Agent
from .faults import inject
from .offline import SimulatedBackend
from .planner import HeuristicPlanner, LLMPlanner
from .report import build_report, to_json, to_markdown
from .tools import WikipediaBackend, build_tools
from .trace import Trace


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="agentic", description="Goal-driven agent: plan -> tools -> self-correct -> report")
    ap.add_argument("goal", help="e.g. 'Compare the population of Japan and Germany'")
    ap.add_argument("--offline", action="store_true", help="use the SIMULATED backend (no network)")
    ap.add_argument("--planner", choices=["heuristic", "llm"], default="heuristic")
    ap.add_argument("--inject", action="append", default=[], metavar="TOOL:MODE[:N]",
                    help="induce a failure, e.g. web_search:timeout:2 (modes: timeout|empty|malformed|error)")
    ap.add_argument("--notes", help="optional text file (inside --workspace) for the file_read tool")
    ap.add_argument("--workspace", default=".")
    ap.add_argument("--out", default="runs/latest", help="directory for report.json / report.md / trace.jsonl")
    ap.add_argument("--max-retries", type=int, default=3)
    ap.add_argument("--backoff", type=float, default=0.5)
    ap.add_argument("--quiet", action="store_true", help="do not echo the live trace")
    a = ap.parse_args(argv)

    os.makedirs(a.out, exist_ok=True)
    backend = SimulatedBackend() if a.offline else WikipediaBackend()
    tools = inject(build_tools(backend, a.workspace), a.inject)
    planner = (LLMPlanner({t.name: t.description for t in tools.values()})
               if a.planner == "llm" else HeuristicPlanner())
    trace = Trace(echo=None if a.quiet else print, jsonl_path=os.path.join(a.out, "trace.jsonl"))
    agent = Agent(tools, planner, trace, max_retries=a.max_retries, backoff=a.backoff)

    t0 = time.monotonic()
    plan, ctx, question = agent.run(a.goal, a.notes)
    report = build_report(a.goal, plan, ctx, agent.stats, question, time.monotonic() - t0,
                          backend.simulated, a.inject)
    trace.emit("final", msg=f"status={report['status']}")
    trace.close()
    with open(os.path.join(a.out, "report.json"), "w", encoding="utf-8") as f:
        f.write(to_json(report))
    md = to_markdown(report)
    with open(os.path.join(a.out, "report.md"), "w", encoding="utf-8") as f:
        f.write(md)
    print("\n" + "=" * 70 + "\n" + md)
    return 0 if report["status"] in ("success", "partial") else 2


if __name__ == "__main__":
    sys.exit(main())
