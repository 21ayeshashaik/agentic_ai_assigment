import unittest

from agentic.agent import Agent
from agentic.errors import PermanentToolError, TransientToolError
from agentic.faults import inject, parse_spec
from agentic.offline import SimulatedBackend
from agentic.plan import Plan, Step, resolve
from agentic.planner import HeuristicPlanner, LLMPlanner
from agentic.report import build_report
from agentic.tools import Tool, build_tools
from agentic.trace import Trace

GOAL = "Compare the population of Japan and Germany"


def run(goal=GOAL, faults=(), **kw):
    tools = inject(build_tools(SimulatedBackend()), list(faults))
    sleeps = []
    agent = Agent(tools, HeuristicPlanner(), Trace(echo=None), sleep=sleeps.append, **kw)
    plan, ctx, q = agent.run(goal)
    rep = build_report(goal, plan, ctx, agent.stats, q, 0.0, True, list(faults))
    return agent, plan, ctx, q, rep, sleeps


class PlanningTests(unittest.TestCase):
    def test_parses_entities_and_metric(self):
        for g, a, b, m in [
            ("Compare the population of Japan and Germany", "Japan", "Germany", "population"),
            ("compare India vs Canada on population", "India", "Canada", "population"),
            ("Compare GDP of France and Brazil", "France", "Brazil", "gdp"),
        ]:
            p = HeuristicPlanner().plan(g)
            self.assertEqual(p.steps[0].args["query"], a)
            self.assertEqual(p.steps[1].args["query"], b)
            self.assertEqual(p.steps[0].expect["figure_for"], m)

    def test_default_metric_is_recorded_as_assumption(self):
        p = HeuristicPlanner().plan("Compare Japan and Germany")
        self.assertTrue(any("assumed 'population'" in a for a in p.assumptions))

    def test_plan_uses_at_least_two_tools(self):
        p = HeuristicPlanner().plan(GOAL)
        self.assertGreaterEqual(len({s.tool for s in p.steps}), 3)
        p.validate(build_tools(SimulatedBackend()))

    def test_resolve_keeps_types_and_formats(self):
        ctx = {"s1": {"value": 3.0}}
        self.assertEqual(resolve("${s1.value}", ctx), 3.0)
        self.assertEqual(resolve("x=${s1.value}", ctx), "x=3.0")
        with self.assertRaises(KeyError):
            resolve("${s9.value}", {})

    def test_invalid_plans_rejected(self):
        tools = build_tools(SimulatedBackend())
        with self.assertRaises(ValueError):
            Plan("g", [Step("s1", "nope", {}, "")]).validate(tools)
        with self.assertRaises(ValueError):
            Plan("g", [Step("s1", "calculator", {}, "", ["s2"])]).validate(tools)


class HappyPathTests(unittest.TestCase):
    def test_success_with_natural_recovery(self):
        agent, plan, ctx, q, rep, _ = run()
        self.assertEqual(rep["status"], "success")
        self.assertAlmostEqual(ctx["s5"]["value"], 124 / 84)
        self.assertEqual(plan.steps[1].status, "recovered")   # Germany summary lacked figure -> full article
        self.assertEqual(agent.stats["repairs"], 1)


class RecoveryTests(unittest.TestCase):
    def test_retry_exhaustion_then_repair_succeeds(self):
        agent, plan, _, _, rep, _ = run(faults=["web_search:timeout:3"])
        self.assertEqual(rep["status"], "success")
        self.assertEqual(plan.steps[0].status, "recovered")

    def test_transient_timeouts_retry_with_exponential_backoff(self):
        agent, plan, _, _, rep, sleeps = run(faults=["web_search:timeout:2"], backoff=1.0)
        self.assertEqual(rep["status"], "success")
        self.assertEqual(sleeps, [1.0, 2.0])
        self.assertEqual(agent.stats["retries"], 2)

    def test_persistent_timeout_degrades_gracefully_not_crash(self):
        # every web_search call fails forever -> nothing to report, but a structured 'failed' report
        _, plan, _, _, rep, _ = run(faults=["web_search:timeout:all"])
        self.assertEqual(rep["status"], "failed")
        self.assertEqual(plan.steps[0].status, "failed")
        self.assertTrue(all(s.status == "skipped" for s in plan.steps[2:]))
        self.assertTrue(rep["plan"][0]["error"])

    def test_partial_result_when_one_entity_fails(self):
        # s1 burns 3 attempts + 2 repairs x 3 attempts = 9 timeouts and is abandoned;
        # s2 then works -> partial answer about Germany only
        _, plan, _, _, rep, _ = run(faults=["web_search:timeout:9"])
        self.assertEqual(rep["status"], "partial")
        self.assertEqual(plan.steps[0].status, "failed")
        self.assertEqual(plan.steps[1].status, "recovered")
        self.assertTrue(any("Germany" in a for a in rep["answer"]))
        self.assertTrue(any("Could not produce" in w for w in rep["warnings"]))

    def test_empty_results_trigger_validation_and_repair(self):
        agent, plan, _, _, rep, _ = run(faults=["web_search:empty:1"])
        self.assertEqual(rep["status"], "success")
        self.assertEqual(plan.steps[0].status, "recovered")
        self.assertGreaterEqual(agent.stats["validation_failures"], 1)

    def test_malformed_result_is_caught_by_schema_check(self):
        agent, _, _, _, rep, _ = run(faults=["calculator:malformed:1"])
        self.assertEqual(rep["status"], "success")
        self.assertGreaterEqual(agent.stats["retries"], 1)

    def test_calculator_down_falls_back_to_python(self):
        _, plan, ctx, _, rep, _ = run(faults=["calculator:error:all"])
        self.assertEqual(rep["status"], "success")
        s5 = plan.steps[4]
        self.assertEqual((s5.tool, s5.status), ("python_exec", "recovered"))
        self.assertAlmostEqual(ctx["s5"]["value"], 124 / 84)

    def test_crosscheck_mismatch_is_detected(self):
        tools = build_tools(SimulatedBackend())
        real = tools["python_exec"].fn
        tools["python_exec"] = Tool("python_exec", "", lambda **kw: {"stdout": "9", "value": 9.0}, ("stdout",))
        agent = Agent(tools, HeuristicPlanner(), Trace(echo=None), sleep=lambda s: None)
        plan, ctx, _ = agent.run(GOAL)
        self.assertEqual(plan.steps[-1].status, "failed")
        self.assertIn("mismatch", plan.steps[-1].error)

    def test_unknown_entity_fails_loudly_not_silently(self):
        _, plan, _, _, rep, _ = run("Compare the population of Atlantis and Germany")
        self.assertEqual(plan.steps[0].status, "failed")
        self.assertIn(rep["status"], ("partial", "failed"))
        self.assertIn("figure", plan.steps[0].error)


class AmbiguityTests(unittest.TestCase):
    def test_vague_goal_asks_for_clarification(self):
        _, plan, _, q, rep, _ = run("Tell me something interesting")
        self.assertIsNone(plan)
        self.assertEqual(rep["status"], "needs_clarification")
        self.assertIn("Which two entities", q)

    def test_same_entity_twice(self):
        _, _, _, q, _, _ = run("Compare Japan and Japan")
        self.assertIn("twice", q)


class FaultSpecTests(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_spec("web_search:timeout:2"), ("web_search", "timeout", 2))
        self.assertEqual(parse_spec("calculator:error")[2], 1)
        with self.assertRaises(ValueError):
            parse_spec("web_search:explode")
        with self.assertRaises(ValueError):
            inject(build_tools(SimulatedBackend()), ["nope:error"])


class LLMPlannerTests(unittest.TestCase):
    desc = {t: "" for t in build_tools(SimulatedBackend())}

    def _planner(self, text):
        return LLMPlanner(self.desc, transport=lambda payload: {"content": [{"type": "text", "text": text}]})

    def test_valid_llm_plan_is_used(self):
        js = ('{"assumptions":["a"],"steps":[{"id":"s1","tool":"calculator","args":{"expression":"1+1"},"rationale":"r"},'
              '{"id":"s2","tool":"python_exec","args":{"code":"print(2)"},"rationale":"r","depends_on":["s1"]}]}')
        p = self._planner("Here you go:\n" + js).plan(GOAL)
        self.assertEqual(p.planner, "llm")
        self.assertEqual(len(p.steps), 2)

    def test_garbage_unknown_tool_and_transport_errors_fall_back(self):
        bad_tool = '{"steps":[{"id":"s1","tool":"hack","args":{}}]}'
        one_tool = '{"steps":[{"id":"s1","tool":"calculator","args":{"expression":"1"}}]}'
        for text in ("not json at all", bad_tool, one_tool):
            p = self._planner(text).plan(GOAL)
            self.assertEqual(p.planner, "heuristic")
            self.assertIn("LLM planner unavailable", p.assumptions[0])

        def boom(_):
            raise RuntimeError("ANTHROPIC_API_KEY not set")
        p = LLMPlanner(self.desc, transport=boom).plan(GOAL)
        self.assertEqual(p.planner, "heuristic")


class ReportHonestyTests(unittest.TestCase):
    def test_non_independent_crosscheck_is_flagged(self):
        *_, rep, _ = run(faults=["calculator:error:all"])
        self.assertTrue(any("NOT independent" in w for w in rep["warnings"]))

    def test_simulated_data_is_flagged(self):
        *_, rep, _ = run()
        self.assertTrue(any("SIMULATED" in w for w in rep["warnings"]))


if __name__ == "__main__":
    unittest.main()
