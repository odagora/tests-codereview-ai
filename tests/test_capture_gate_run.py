import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../scripts")))

import capture_gate_run as capture  # noqa: E402
import measure_gate_metrics as metrics  # noqa: E402

CATALOGUE = capture.load_catalogue()
SQLI = "security-sql-injection"


def verdict(*findings, model="m1"):
    return {
        "model": model,
        "findings": [{"rule_id": rule, "action": action} for rule, action in findings],
    }


class ParseLabelsTests(unittest.TestCase):
    ids = set(CATALOGUE)

    def test_valid_labels_become_decisions(self):
        self.assertEqual(capture.parse_labels([f"gate:{SQLI}:block"], self.ids), {SQLI: "block"})

    def test_other_labels_are_ignored(self):
        self.assertEqual(capture.parse_labels(["bug", "gatekeeper"], self.ids), {})

    def test_unknown_rule_is_an_error_not_a_silent_drop(self):
        with self.assertRaisesRegex(capture.CaptureError, "does not name a rule"):
            capture.parse_labels(["gate:made-up:block"], self.ids)

    def test_unknown_action_is_an_error(self):
        with self.assertRaisesRegex(capture.CaptureError, "unsupported action"):
            capture.parse_labels([f"gate:{SQLI}:maybe"], self.ids)

    def test_label_without_action_is_an_error(self):
        with self.assertRaises(capture.CaptureError):
            capture.parse_labels(["gate:block"], self.ids)

    def test_conflicting_labels_are_an_error(self):
        with self.assertRaisesRegex(capture.CaptureError, "conflicting"):
            capture.parse_labels([f"gate:{SQLI}:block", f"gate:{SQLI}:pass"], self.ids)


class AiActionsTests(unittest.TestCase):
    def test_strongest_action_per_rule(self):
        v = verdict((SQLI, "warn"), (SQLI, "block"), ("other", "report"))
        self.assertEqual(capture.ai_actions_by_rule(v), {SQLI: "block", "other": "report"})

    def test_malformed_findings_are_skipped(self):
        v = {"findings": ["x", {"rule_id": SQLI, "action": "nope"}, {"action": "block"}]}
        self.assertEqual(capture.ai_actions_by_rule(v), {})


class BuildRunsTests(unittest.TestCase):
    def build(self, v, labels, pr=7):
        return capture.build_runs(v, labels, pr, CATALOGUE)

    def test_agreement_row(self):
        (run,) = self.build(verdict((SQLI, "block")), [f"gate:{SQLI}:block"])
        self.assertEqual(run["id"], f"pr-7-{SQLI}")
        self.assertEqual((run["ai_action"], run["human_action"]), ("block", "block"))
        self.assertEqual((run["source"], run["model"], run["category"]), ("real", "m1", "security"))
        metrics.validate_run(run, 0)

    def test_hard_false_positive_row(self):
        (run,) = self.build(verdict((SQLI, "block")), [f"gate:{SQLI}:pass"])
        self.assertTrue(metrics.is_hard_false_positive(run))

    def test_label_without_finding_records_a_miss(self):
        (run,) = self.build(verdict(), [f"gate:{SQLI}:block"])
        self.assertEqual(run["ai_action"], "pass")
        self.assertEqual(metrics.classify(run), "false_negative")

    def test_finding_without_label_is_not_captured(self):
        self.assertEqual(self.build(verdict((SQLI, "block")), []), [])

    def test_one_row_per_labelled_rule(self):
        v = verdict((SQLI, "block"), ("payment-idempotency", "warn"))
        runs = self.build(v, [f"gate:{SQLI}:block", "gate:payment-idempotency:warn"])
        self.assertEqual([r["rule"] for r in runs], ["payment-idempotency", SQLI])

    def test_missing_model_is_an_error(self):
        with self.assertRaisesRegex(capture.CaptureError, "no model"):
            self.build(verdict((SQLI, "block"), model=""), [f"gate:{SQLI}:block"])

    def test_rule_without_category_uses_unknown(self):
        (run,) = self.build(verdict(), ["gate:other:warn"])
        self.assertEqual(run["category"], "unknown")


class MergeTests(unittest.TestCase):
    def row(self, id_, human="block"):
        return {"id": id_, "pr": "PR-1", "rule": SQLI, "category": "security", "source": "real",
                "model": "m1", "ai_action": "block", "human_action": human, "lesson": "x"}

    def test_creates_the_file_and_is_loadable_by_the_metrics_script(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "runs.json"
            capture.merge_runs(path, [self.row("a")])
            self.assertEqual(len(metrics.load_runs(path)), 1)

    def test_same_id_is_replaced_not_duplicated(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "runs.json"
            capture.merge_runs(path, [self.row("a", "block")])
            capture.merge_runs(path, [self.row("a", "warn"), self.row("b")])
            runs = json.loads(path.read_text())["runs"]
            self.assertEqual([r["id"] for r in runs], ["a", "b"])
            self.assertEqual(runs[0]["human_action"], "warn")

    def test_existing_rows_keep_their_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "runs.json"
            capture.merge_runs(path, [self.row("a"), self.row("b")])
            capture.merge_runs(path, [self.row("c"), self.row("a", "warn")])
            self.assertEqual([r["id"] for r in json.loads(path.read_text())["runs"]], ["a", "b", "c"])

    def test_collect_dir_reads_subfolders(self):
        with tempfile.TemporaryDirectory() as tmp:
            nested = Path(tmp) / "gate-run-pr-5"
            nested.mkdir()
            (nested / "pr-5.json").write_text(json.dumps({"runs": [self.row("a")]}), encoding="utf-8")
            self.assertEqual([r["id"] for r in capture.collect_dir(Path(tmp))], ["a"])

    def test_invalid_existing_file_is_an_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "runs.json"
            path.write_text("[]", encoding="utf-8")
            with self.assertRaisesRegex(capture.CaptureError, "`runs` array"):
                capture.merge_runs(path, [self.row("a")])


class CliTests(unittest.TestCase):
    def run_main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(sys, "argv", ["capture_gate_run.py", *map(str, argv)]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = capture.main()
        return code, out.getvalue(), err.getvalue()

    def test_capture_then_merge_then_measure(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            vp = tmp / "v.json"
            vp.write_text(json.dumps(verdict((SQLI, "block"))), encoding="utf-8")
            incoming = tmp / "incoming"
            incoming.mkdir()
            code, out, _ = self.run_main("--verdict", vp, "--labels-json", json.dumps([f"gate:{SQLI}:block"]),
                                         "--pr", 5, "--out", incoming / "pr-5.json")
            self.assertEqual(code, 0)
            self.assertIn("Captured pr-5", out)
            target = tmp / "gate-runs.json"
            code, out, _ = self.run_main("--merge-dir", incoming, "--append", target)
            self.assertEqual(code, 0)
            self.assertEqual(len(metrics.filter_runs(metrics.load_runs(target), source="real")), 1)

    def test_no_labels_captures_nothing_and_succeeds(self):
        with tempfile.TemporaryDirectory() as tmp:
            vp = Path(tmp) / "v.json"
            vp.write_text(json.dumps(verdict((SQLI, "block"))), encoding="utf-8")
            out_file = Path(tmp) / "o.json"
            code, out, _ = self.run_main("--verdict", vp, "--labels-json", "[]", "--pr", 5, "--out", out_file)
            self.assertEqual(code, 0)
            self.assertIn("nothing captured", out)
            self.assertFalse(out_file.exists())

    def test_bad_label_fails_with_exit_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            vp = Path(tmp) / "v.json"
            vp.write_text(json.dumps(verdict()), encoding="utf-8")
            code, _, err = self.run_main("--verdict", vp, "--labels-json", '["gate:nope:block"]', "--pr", 5)
            self.assertEqual(code, 1)
            self.assertIn("Capture failed", err)

    def test_missing_arguments_fail(self):
        code, _, err = self.run_main("--pr", 5)
        self.assertEqual(code, 1)
        self.assertIn("required", err)


if __name__ == "__main__":
    unittest.main()
