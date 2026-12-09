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


class WilsonLowerBoundTests(unittest.TestCase):
    def test_known_values(self):
        self.assertAlmostEqual(metrics.wilson_lower_bound(5, 5), 0.566, places=2)
        self.assertAlmostEqual(metrics.wilson_lower_bound(10, 10), 0.722, places=2)
        self.assertAlmostEqual(metrics.wilson_lower_bound(9, 10), 0.596, places=2)
        self.assertAlmostEqual(metrics.wilson_lower_bound(20, 20), 0.839, places=2)

    def test_lower_bound_is_below_the_observed_rate(self):
        self.assertLess(metrics.wilson_lower_bound(9, 10), 0.9)
        self.assertLess(metrics.wilson_lower_bound(10, 10), 1.0)

    def test_more_cases_tighten_the_bound(self):
        self.assertLess(metrics.wilson_lower_bound(5, 5), metrics.wilson_lower_bound(10, 10))
        self.assertLess(metrics.wilson_lower_bound(10, 10), metrics.wilson_lower_bound(20, 20))

    def test_no_agreement_gives_a_zero_lower_bound(self):
        self.assertAlmostEqual(metrics.wilson_lower_bound(0, 10), 0.0, places=6)


class HardFalsePositiveTests(unittest.TestCase):
    def hard(self, ai_action, human_action):
        return metrics.is_hard_false_positive({"ai_action": ai_action, "human_action": human_action})

    def test_two_levels_above_the_human_is_hard(self):
        self.assertTrue(self.hard("block", "pass"))
        self.assertTrue(self.hard("block", "report"))

    def test_one_level_above_the_human_is_soft(self):
        self.assertFalse(self.hard("block", "warn"))
        self.assertFalse(self.hard("warn", "pass"))

    def test_agreement_and_false_negatives_are_not_hard_false_positives(self):
        self.assertFalse(self.hard("block", "block"))
        self.assertFalse(self.hard("pass", "block"))


def strict(total, agreement, false_positive=0, hard=0, false_negative=0):
    return metrics.strict_promotion_hint(total, agreement, false_positive, hard, false_negative)


class StrictPromotionHintTests(unittest.TestCase):
    def test_warn_needs_six_perfect_cases(self):
        self.assertEqual(strict(5, 5), "keep: shadow")
        self.assertEqual(strict(6, 6), "candidate: warn")

    def test_block_needs_sixteen_perfect_cases(self):
        self.assertEqual(strict(15, 15), "candidate: warn")
        self.assertEqual(strict(16, 16), "candidate: block")

    def test_a_hard_false_positive_prevents_blocking_but_not_warning(self):
        self.assertEqual(strict(30, 29, false_positive=1, hard=1), "candidate: warn")

    def test_a_soft_false_positive_does_not_prevent_blocking(self):
        self.assertEqual(strict(30, 29, false_positive=1, hard=0), "candidate: block")

    def test_false_negative_limit_for_blocking(self):
        self.assertEqual(strict(30, 29, false_negative=1), "candidate: block")
        self.assertEqual(strict(30, 28, false_negative=2), "candidate: warn")

    def test_a_high_false_positive_rate_keeps_the_rule_in_shadow(self):
        self.assertEqual(strict(10, 5, false_positive=5), "keep: shadow")

    def test_strict_is_harder_than_demo_with_the_same_evidence(self):
        self.assertEqual(metrics.promotion_hint(10, 10, 0, 0), "candidate: block")
        self.assertEqual(strict(10, 10), "candidate: warn")


class StrictCriteriaCliTests(unittest.TestCase):
    def run_main(self, runs, *extra):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "gate-runs.json"
            path.write_text(json.dumps({"schema_version": "1.0", "runs": runs}), encoding="utf-8")
            argv = ["measure_gate_metrics.py", str(path), *extra]
            output = io.StringIO()
            with mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(output):
                code = metrics.main()
        return code, output.getvalue()

    def agreeing_runs(self, count):
        return [make_run(id=f"r{i}", source="real", model="m1") for i in range(count)]

    def test_default_output_has_no_strict_lines(self):
        _, out = self.run_main(self.agreeing_runs(3))
        self.assertNotIn("Criteria:", out)
        self.assertNotIn("Hard false positives", out)
        self.assertNotIn("lower bound", out)

    def test_strict_output_shows_criteria_bound_and_hard_false_positives(self):
        runs = self.agreeing_runs(3) + [make_run(id="hard", source="real", model="m1", human_action="pass")]
        code, out = self.run_main(runs, "--criteria", "strict")
        self.assertEqual(code, 0)
        self.assertIn("Criteria: strict", out)
        self.assertIn("Hard false positives: 1", out)
        self.assertIn("95% lower bound", out)
        self.assertIn("FP 1 (hard 1)", out)

    def test_ten_perfect_cases_are_a_block_candidate_in_demo_but_not_in_strict(self):
        runs = self.agreeing_runs(10)
        _, demo = self.run_main(runs)
        _, strict_out = self.run_main(runs, "--criteria", "strict")
        self.assertIn("candidate: block", demo)
        self.assertIn("candidate: warn", strict_out)
        self.assertNotIn("candidate: block", strict_out)

    def test_sixteen_perfect_cases_are_a_block_candidate_in_strict(self):
        _, out = self.run_main(self.agreeing_runs(16), "--criteria", "strict")
        self.assertIn("candidate: block", out)

    def test_unknown_criteria_is_rejected(self):
        with mock.patch.object(sys, "argv", ["measure_gate_metrics.py", "x.json", "--criteria", "lax"]), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            metrics.parse_args()

    def test_sample_dataset_stays_in_shadow_under_strict_criteria(self):
        code, out = self.run_main(metrics.load_runs(SAMPLE_RUNS), "--criteria", "strict")
        self.assertEqual(code, 0)
        self.assertNotIn("candidate:", out)


if __name__ == "__main__":
    unittest.main()
