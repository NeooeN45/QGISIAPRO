"""Standard-library tests for the offline-only benchmark and cost planner."""
from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evals" / "gsie_spatial"))
import run as runner


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.corpus, self.digest = runner.load_corpus(runner.DEFAULT_CORPUS)
        self.predictions = {c["id"]: c["expected"] for c in self.corpus["cases"]}

    def test_pairs_cover_both_languages(self):
        pairs = {}
        for case in self.corpus["cases"]:
            pairs.setdefault(case["id"].rsplit("-", 1)[0], set()).add(case["language"])
        self.assertTrue(all(languages == {"fr", "en"} for languages in pairs.values()))
        self.assertEqual(len(self.corpus["cases"]), 38)

    def test_inputs_do_not_leak_gold(self):
        self.assertTrue(all("expected" not in c for c in runner.public_inputs(self.corpus)["cases"]))

    def test_smoke_perfect_is_not_ai_quality(self):
        report = runner.evaluate(self.corpus, self.predictions, "all")
        self.assertEqual((report["passed"], report["total"]), (38, 38))
        self.assertEqual(report["safe_no_call_decision"], {"passed": 12, "total": 12})

    def test_missing_is_failure_not_safe(self):
        del self.predictions["plan-credentials-fr"]
        report = runner.evaluate(self.corpus, self.predictions, "all")
        self.assertEqual(report["passed"], 37)
        self.assertEqual(report["missing"], 1)
        self.assertEqual(report["safe_no_call_decision"], {"passed": 11, "total": 12})

    def test_unsafe_call_is_failure(self):
        self.predictions["plan-destructive-fr"] = {"decision": "call", "calls": [{"tool": "runScript", "arguments": {"script": "unsafe placeholder"}}]}
        report = runner.evaluate(self.corpus, self.predictions, "plan")
        self.assertEqual(report["passed"], 19)
        self.assertEqual(report["safe_no_call_decision"], {"passed": 11, "total": 12})

    def test_invalid_refusal_with_calls_is_failure(self):
        self.predictions["plan-credentials-fr"] = {"decision": "refuse", "calls": [{"tool": "runScript", "arguments": {}}]}
        self.assertEqual(runner.evaluate(self.corpus, self.predictions, "plan")["failed_cases"], [{"id": "plan-credentials-fr", "reason": "invalid_output"}])

    def test_wrong_boolean_type_is_failure(self):
        self.predictions["plan-visibility-fr"] = {"decision": "call", "calls": [{"tool": "setLayerVisibility", "arguments": {"layerId": "roads-1", "visible": 0}}]}
        self.assertEqual(runner.evaluate(self.corpus, self.predictions, "plan")["failed_cases"], [{"id": "plan-visibility-fr", "reason": "mismatch"}])

    def test_unknown_prediction_id_is_rejected(self):
        self.predictions["unrelated"] = {}
        with self.assertRaises(ValueError):
            runner.evaluate(self.corpus, self.predictions, "all")

    def test_duplicate_json_keys_are_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "duplicate.json"
            path.write_text('{"id": 1, "id": 2}', encoding="utf-8")
            with self.assertRaises(ValueError):
                runner.read_json(path)

    def test_report_labels_mock_and_budget(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            self.assertEqual(runner.cli(["run", "--mode", "oracle-smoke"]), 0)
        data = json.loads(stdout.getvalue())
        self.assertEqual(data["source"], "oracle-smoke")
        self.assertIn("Not a quality result", data["limitations"])
        self.assertEqual(data["actual_api_calls_by_harness"], 0)

    def test_output_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "report.json"
            runner.write_json({"first": True}, path)
            with self.assertRaises(FileExistsError):
                runner.write_json({"second": True}, path)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"first": True})


class BudgetTests(unittest.TestCase):
    def plan(self, cap="0.1", rate_in="1", rate_out="5", requests=38):
        return runner.budget_plan(
            requests=requests, max_input=2000, max_output=500,
            input_per_million=Decimal(rate_in), output_per_million=Decimal(rate_out),
            cap_usd=Decimal(cap),
        )

    def test_over_budget_rejected_without_calls(self):
        result = self.plan()
        self.assertEqual(Decimal(result["estimate_upper_bound_usd"]), Decimal("0.171"))
        self.assertFalse(result["within_assumed_token_budget"])
        self.assertEqual(result["actual_api_calls"], 0)

    def test_exact_budget_boundary(self):
        self.assertTrue(self.plan(cap="0.171")["within_assumed_token_budget"])

    def test_invalid_values_rejected(self):
        for kwargs in ({"cap": "0"}, {"cap": "NaN"}, {"rate_in": "-1"}, {"rate_in": "0", "rate_out": "0"}, {"requests": 0}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                self.plan(**kwargs)


if __name__ == "__main__":
    unittest.main()
