import os
import sys
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
