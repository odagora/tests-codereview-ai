import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

# Add 'scripts' directory to python path for importing the metrics script
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../scripts")))

import measure_gate_metrics as metrics  # noqa: E402

SAMPLE_RUNS = Path(__file__).resolve().parent.parent / "samples" / "ci" / "gate-runs.json"


def hint(total, agreement, false_positive=0, false_negative=0):
    return metrics.promotion_hint(total, agreement, false_positive, false_negative)


class PromotionHintTests(unittest.TestCase):
    def test_too_few_cases_stay_in_shadow_even_with_full_agreement(self):
        self.assertEqual(hint(3, 3), "keep: shadow")
        self.assertEqual(hint(4, 4), "keep: shadow")

    def test_warn_needs_five_cases_and_seventy_percent_agreement(self):
        self.assertEqual(hint(5, 4, false_positive=1), "candidate: warn")
        self.assertEqual(hint(5, 3, false_positive=1, false_negative=1), "keep: shadow")

    def test_warn_allows_at_most_twenty_five_percent_false_positives(self):
        self.assertEqual(hint(8, 6, false_positive=2), "candidate: warn")
        self.assertEqual(hint(8, 5, false_positive=3), "keep: shadow")

    def test_block_needs_ten_cases(self):
        self.assertEqual(hint(9, 9), "candidate: warn")
        self.assertEqual(hint(10, 10), "candidate: block")

    def test_block_requires_ninety_percent_agreement_and_five_percent_false_positives(self):
        self.assertEqual(hint(20, 19, false_positive=1), "candidate: block")
        self.assertEqual(hint(10, 9, false_positive=1), "candidate: warn")
        self.assertEqual(hint(10, 8, false_positive=1, false_negative=1), "candidate: warn")

    def test_block_allows_at_most_ten_percent_false_negatives(self):
        self.assertEqual(hint(10, 9, false_negative=1), "candidate: block")
        self.assertEqual(hint(10, 8, false_negative=2), "candidate: warn")


class ClassifyTests(unittest.TestCase):
    def test_agreement_false_positive_and_false_negative(self):
        self.assertEqual(metrics.classify({"ai_action": "warn", "human_action": "warn"}), "agreement")
        self.assertEqual(metrics.classify({"ai_action": "block", "human_action": "warn"}), "false_positive")
        self.assertEqual(metrics.classify({"ai_action": "pass", "human_action": "warn"}), "false_negative")

    def test_report_and_pass_are_equivalent(self):
        self.assertEqual(metrics.classify({"ai_action": "report", "human_action": "pass"}), "agreement")


class SampleDatasetTests(unittest.TestCase):
    def test_sample_dataset_is_valid(self):
        runs = metrics.load_runs(SAMPLE_RUNS)
        self.assertEqual(len(runs), 8)

    def test_sample_rules_stay_in_shadow_until_there_are_enough_cases(self):
        runs = metrics.load_runs(SAMPLE_RUNS)
        by_rule = {}
        for run in runs:
            by_rule.setdefault(run["rule"], []).append(run)
        for rule, rule_runs in by_rule.items():
            totals = {"agreement": 0, "false_positive": 0, "false_negative": 0}
            for run in rule_runs:
                totals[metrics.classify(run)] += 1
            result = metrics.promotion_hint(
                len(rule_runs), totals["agreement"], totals["false_positive"], totals["false_negative"]
            )
            self.assertEqual(result, "keep: shadow", rule)


def make_run(**overrides):
    run = {
        "id": "run-x",
        "pr": "PR-x",
        "rule": "security-sql-injection",
        "category": "security",
        "ai_action": "block",
        "human_action": "block",
        "lesson": "lesson",
    }
    run.update(overrides)
    return run


class ProvenanceValidationTests(unittest.TestCase):
    def test_run_without_source_is_treated_as_synthetic(self):
        run = make_run()
        metrics.validate_run(run, 0)
        self.assertEqual(metrics.run_source(run), "synthetic")

    def test_real_run_requires_a_model(self):
        with self.assertRaisesRegex(metrics.MetricsError, "model is required"):
            metrics.validate_run(make_run(source="real"), 0)
        metrics.validate_run(make_run(source="real", model="vendor/model"), 0)

    def test_unknown_source_is_rejected(self):
        with self.assertRaisesRegex(metrics.MetricsError, "source has unsupported value"):
            metrics.validate_run(make_run(source="manual"), 0)

    def test_non_string_source_is_rejected_without_crashing(self):
        with self.assertRaisesRegex(metrics.MetricsError, "source has unsupported value"):
            metrics.validate_run(make_run(source=["real"]), 0)

    def test_blank_or_non_string_model_is_rejected(self):
        for bad_model in ("   ", 5):
            with self.assertRaisesRegex(metrics.MetricsError, "model must be a non-empty string"):
                metrics.validate_run(make_run(model=bad_model), 0)

    def test_sample_dataset_labels_every_run_explicitly(self):
        runs = metrics.load_runs(SAMPLE_RUNS)
        self.assertTrue(all(run.get("source") == "synthetic" for run in runs))


class FilterRunsTests(unittest.TestCase):
    def setUp(self):
        self.runs = [
            make_run(id="a", source="real", model="m1"),
            make_run(id="b", source="real", model="m2"),
            make_run(id="c", source="synthetic"),
            make_run(id="d"),
        ]

    def ids(self, runs):
        return [run["id"] for run in runs]

    def test_all_keeps_every_run(self):
        self.assertEqual(self.ids(metrics.filter_runs(self.runs)), ["a", "b", "c", "d"])

    def test_source_filter(self):
        self.assertEqual(self.ids(metrics.filter_runs(self.runs, source="real")), ["a", "b"])
        self.assertEqual(self.ids(metrics.filter_runs(self.runs, source="synthetic")), ["c", "d"])

    def test_model_filter(self):
        self.assertEqual(self.ids(metrics.filter_runs(self.runs, model="m2")), ["b"])

    def test_filters_combine(self):
        self.assertEqual(self.ids(metrics.filter_runs(self.runs, source="synthetic", model="m1")), [])


class DescribeTests(unittest.TestCase):
    def test_sources_are_counted(self):
        runs = [make_run(source="real", model="m"), make_run(), make_run()]
        self.assertEqual(metrics.describe_sources(runs), "real 1, synthetic 2")

    def test_models_none_recorded(self):
        self.assertEqual(metrics.describe_models([make_run(), make_run()]), "none recorded")

    def test_models_are_counted_with_unrecorded_runs(self):
        runs = [make_run(model="m1"), make_run(model="m1"), make_run()]
        self.assertEqual(metrics.describe_models(runs), "m1 (2), not recorded (1)")

    def test_recorded_models_are_unique_and_sorted(self):
        runs = [make_run(model="b"), make_run(model="a"), make_run(model="b"), make_run()]
        self.assertEqual(metrics.recorded_models(runs), ["a", "b"])


class MainProvenanceTests(unittest.TestCase):
    def run_main(self, runs, *extra):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "gate-runs.json"
            path.write_text(json.dumps({"schema_version": "1.0", "runs": runs}), encoding="utf-8")
            argv = ["measure_gate_metrics.py", str(path), *extra]
            output = io.StringIO()
            with mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(output):
                code = metrics.main()
        return code, output.getvalue()

    def test_default_output_reports_sources_models_and_synthetic_note(self):
        code, out = self.run_main([make_run(), make_run(id="y")])
        self.assertEqual(code, 0)
        self.assertIn("Sources: real 0, synthetic 2", out)
        self.assertIn("Models: none recorded", out)
        self.assertIn("Note: synthetic runs are demo data", out)

    def test_source_real_counts_only_real_runs_and_drops_the_note(self):
        runs = [make_run(source="real", model="m1"), make_run(id="y")]
        code, out = self.run_main(runs, "--source", "real")
        self.assertEqual(code, 0)
        self.assertIn("Gate runs: 1", out)
        self.assertIn("Sources: real 1, synthetic 0", out)
        self.assertNotIn("Note: synthetic", out)

    def test_filters_with_no_match_exit_one(self):
        code, out = self.run_main([make_run()], "--source", "real")
        self.assertEqual(code, 1)
        self.assertIn("No gate runs match the filters", out)

    def test_model_filter_counts_only_that_model(self):
        runs = [
            make_run(id="a", source="real", model="m1"),
            make_run(id="b", source="real", model="m2"),
        ]
        code, out = self.run_main(runs, "--model", "m2")
        self.assertEqual(code, 0)
        self.assertIn("Gate runs: 1", out)
        self.assertIn("Models: m2 (1)", out)

    def test_mixed_models_in_a_rule_print_a_warning(self):
        runs = [
            make_run(id="a", source="real", model="m1"),
            make_run(id="b", source="real", model="m2"),
        ]
        code, out = self.run_main(runs)
        self.assertEqual(code, 0)
        self.assertIn("warning: runs from different models (m1, m2)", out)

    def test_single_model_prints_no_warning(self):
        runs = [make_run(id="a", source="real", model="m1"), make_run(id="b", source="real", model="m1")]
        _, out = self.run_main(runs)
        self.assertNotIn("warning:", out)

    def test_invalid_provenance_exits_one(self):
        code, out = self.run_main([make_run(source="real")])
        self.assertEqual(code, 1)
        self.assertIn("model is required", out)


if __name__ == "__main__":
    unittest.main()
