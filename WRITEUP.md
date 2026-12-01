# Write-up: design, limitations, next steps

**Design decisions.** I optimised for *legible control flow and honest failure handling* over breadth.
(1) **Plan as data**: a `Plan` is a list of typed steps with `${step.key}` references, rationales and
a per-step `expect` contract. It is printed before execution and validated structurally, which also makes
LLM-written plans safe to accept or reject. (2) **Two failure classes, two responses**: transient errors
(timeouts, malformed payloads) are retried with exponential backoff; *successful-but-wrong* results (no
figure in the text, cross-check mismatch) are caught by a semantic validator and trigger a **repair**
(different depth, rewritten query, fallback tool) rather than a blind retry. (3) **Graceful degradation**:
a failed step skips only its dependents; the report is built solely from verified steps and says what is
missing (`partial`). (4) **Ambiguity → question, not guess**: the planner refuses goals it cannot ground, and
records any defaulted choice (e.g. metric) as an assumption. (5) **Fault injection as a first-class
feature** so every recovery path is reproducible and unit-tested (34 tests). (6) Stdlib only: nothing to install.

**What the evidence does and doesn't show.** The sample runs use a *simulated* backend (the build sandbox
blocked Wikipedia), so they demonstrate the agent's control flow, not real-world data quality. The live
Wikipedia path and the real LLM call are implemented but unverified end-to-end.

**Limitations.** The default planner is a regex-based heuristic for "compare A and B (on metric)" goals; it is
deterministic and testable but narrow, so the "decomposition" is template-driven unless the optional LLM
planner is used (whose plan has no answer template, so its report lists raw step outputs). Figure extraction is
a keyword-then-first-number regex over Wikipedia lead text: it can pick the wrong number, ignores years/units
(e.g. population "as of" date) and Wikipedia is not an authoritative statistics source. The `s7` cross-check is
only independent when `s5` ran on `calculator`; when it fell back to `python_exec` the report says so.
`python_exec` limits time, env and cwd but is **not** a hardened sandbox. Steps run sequentially (the two
searches could be parallel). Repairs are hard-coded per tool rather than chosen by reasoning about the error.

**With more time.** Run and fix the live path against real pages (and record real transcripts); use
structured sources (Wikidata/World Bank API) for figures with dates and units; let the LLM choose among repair
strategies and re-plan mid-run when a step fails; run independent steps concurrently; sandbox code execution
(container/seccomp); add an eval harness (a set of goals with synthetic fault schedules, scoring success rate,
recovery rate, and answer correctness) and property tests for the extractor.
