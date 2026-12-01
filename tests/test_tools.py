import os
import tempfile
import unittest

from agentic.errors import PermanentToolError, TransientToolError
from agentic.tools import calculator, extract_figure, find_figure, make_file_reader, python_exec


class CalculatorTests(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(calculator("2 + 3 * 4")["value"], 14.0)
        self.assertAlmostEqual(calculator("sqrt(16) / 3")["value"], 4 / 3)

    def test_rejects_names_calls_and_attributes(self):
        for bad in ("__import__('os').system('echo hi')", "open('x')", "(1).__class__", "x + 1"):
            with self.assertRaises(PermanentToolError, msg=bad):
                calculator(bad)

    def test_div_zero_and_huge_exponent(self):
        with self.assertRaises(PermanentToolError):
            calculator("1/0")
        with self.assertRaises(PermanentToolError):
            calculator("9 ** 9999")

    def test_empty(self):
        with self.assertRaises(PermanentToolError):
            calculator("  ")


class PythonExecTests(unittest.TestCase):
    def test_value_parsed(self):
        r = python_exec("print(6*7)")
        self.assertEqual(r["value"], 42.0)

    def test_timeout_is_transient(self):
        with self.assertRaises(TransientToolError):
            python_exec("while True: pass", timeout=0.5)

    def test_error_is_permanent(self):
        with self.assertRaises(PermanentToolError):
            python_exec("raise SystemExit(3)")

    def test_no_inherited_secrets(self):
        os.environ["SECRET_TEST_VAR"] = "x"
        r = python_exec("import os; print(os.environ.get('SECRET_TEST_VAR'))")
        self.assertEqual(r["stdout"], "None")


class FileReaderTests(unittest.TestCase):
    def test_read_and_escape(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "a.txt"), "w") as f:
                f.write("hello")
            rd = make_file_reader(d)
            self.assertEqual(rd("a.txt")["text"], "hello")
            with self.assertRaises(PermanentToolError):
                rd("../etc/passwd")
            with self.assertRaises(PermanentToolError):
                rd("missing.txt")


class ExtractFigureTests(unittest.TestCase):
    def test_scales_and_commas(self):
        self.assertEqual(find_figure("It has a population of about 1.43 billion.", "population")["value"], 1.43e9)
        self.assertEqual(find_figure("Population: 1,234,567 people.", "population")["value"], 1234567)

    def test_skips_years(self):
        f = find_figure("In 2020 the population was 5 million.", "population")
        self.assertEqual(f["value"], 5e6)

    def test_absent(self):
        self.assertIsNone(find_figure("A nice country.", "population"))
        with self.assertRaises(PermanentToolError):
            extract_figure("A nice country.", "population")


if __name__ == "__main__":
    unittest.main()


class ExtractorRobustnessTests(unittest.TestCase):
    TEXT = ("India has a long history. Its population was 361 million in 1951 according to the first census. "
            "India is the most populous country, with a population of about 1.43 billion.")

    def test_prefers_current_figure_over_historical_aside(self):
        r = extract_figure(self.TEXT, "population")
        self.assertEqual(r["value"], 1.43e9)
        self.assertEqual(len(r["alternatives"]), 1)

    def test_conflict_is_reported_as_warning(self):
        from agentic.report import build_report
        ctx = {"s3": extract_figure(self.TEXT, "population")}
        # minimal plan stub
        from agentic.plan import Plan, Step
        plan = Plan("g", [Step("s3", "extract_figure", {}, "r")]); plan.steps[0].status = "ok"
        rep = build_report("g", plan, ctx, {"tool_calls": 0, "retries": 0, "repairs": 0, "validation_failures": 0},
                           None, 0.0, False, [])
        self.assertTrue(any("conflicting figures" in w for w in rep["warnings"]))
