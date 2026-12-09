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

import apply_gate_policy as apply  # noqa: E402
import gate_policy as gp  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
RULE_IDS = {"security-sql-injection", "payment-idempotency", "tests-missing-critical-path", "other"}


def make_policy(default="shadow", **stages):
    return {
        "schema_version": "1.0",
        "default_stage": default,
        "rules": {rule: {"stage": stage} for rule, stage in stages.items()},
    }


def finding(rule_id="security-sql-injection", action="block"):
    return {"id": "F-1", "rule_id": rule_id, "title": "t", "file": "a.py", "line": 1, "action": action}


def verdict(*findings, action="block"):
    return {"action": action, "findings": list(findings)}


def write_json(directory, name, data):
    path = Path(directory) / name
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


class LoadPolicyTests(unittest.TestCase):
    def load(self, data):
        with tempfile.TemporaryDirectory() as tmp:
            return gp.load_policy(write_json(tmp, "p.json", data), RULE_IDS)

    def test_repository_policy_is_valid_and_starts_in_shadow(self):
        policy = gp.load_policy(ROOT / "gate-policy.json")
        self.assertEqual(policy["default_stage"], "shadow")
        for rule_id in RULE_IDS:
            self.assertEqual(gp.stage_for(policy, rule_id), "shadow")

    def test_valid_policy_loads(self):
        self.assertEqual(self.load(make_policy(**{"security-sql-injection": "block"}))["default_stage"], "shadow")

    def test_unknown_rule_is_rejected(self):
        with self.assertRaisesRegex(gp.PolicyError, "not in the rule catalogue"):
            self.load(make_policy(**{"made-up": "warn"}))

    def test_unknown_stage_is_rejected(self):
        with self.assertRaisesRegex(gp.PolicyError, "must be one of"):
            self.load(make_policy(**{"security-sql-injection": "strict"}))

    def test_bad_default_stage_is_rejected(self):
        with self.assertRaisesRegex(gp.PolicyError, "default_stage"):
            self.load(make_policy(default="off"))

    def test_other_cannot_be_promoted(self):
        with self.assertRaisesRegex(gp.PolicyError, "must stay `shadow`"):
            self.load(make_policy(other="block"))

    def test_wrong_schema_version_is_rejected(self):
        policy = make_policy()
        policy["schema_version"] = "2.0"
        with self.assertRaisesRegex(gp.PolicyError, "schema_version"):
            self.load(policy)

    def test_calibration_needs_model_and_prompt_sha(self):
        policy = make_policy(**{"security-sql-injection": "block"})
        policy["rules"]["security-sql-injection"]["calibrated_with"] = {"model": "m"}
        with self.assertRaisesRegex(gp.PolicyError, "prompt_sha"):
            self.load(policy)

    def test_complete_calibration_is_accepted(self):
        policy = make_policy(**{"security-sql-injection": "block"})
        policy["rules"]["security-sql-injection"]["calibrated_with"] = {"model": "m", "prompt_sha": "abc"}
        self.load(policy)

    def test_missing_and_invalid_files_are_policy_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(gp.PolicyError, "Could not read"):
                gp.load_policy(Path(tmp) / "none.json", RULE_IDS)
            bad = Path(tmp) / "bad.json"
            bad.write_text("{", encoding="utf-8")
            with self.assertRaisesRegex(gp.PolicyError, "not valid JSON"):
                gp.load_policy(bad, RULE_IDS)


class StageForTests(unittest.TestCase):
    def test_listed_rule_uses_its_stage(self):
        policy = make_policy(**{"payment-idempotency": "warn"})
        self.assertEqual(gp.stage_for(policy, "payment-idempotency"), "warn")

    def test_unlisted_rule_uses_the_default(self):
        self.assertEqual(gp.stage_for(make_policy(default="warn"), "payment-idempotency"), "warn")

    def test_other_is_always_shadow(self):
        self.assertEqual(gp.stage_for(make_policy(default="block"), "other"), "shadow")

    def test_missing_rule_id_uses_the_default(self):
        self.assertEqual(gp.stage_for(make_policy(default="warn"), None), "warn")


class ClassifyFindingsTests(unittest.TestCase):
    def enforced(self, v, policy, override=False):
        return [r["enforced"] for r in gp.classify_findings(v, policy, override)]

    def test_block_finding_in_block_rule_is_enforced(self):
        policy = make_policy(**{"security-sql-injection": "block"})
        self.assertEqual(self.enforced(verdict(finding()), policy), [True])

    def test_block_finding_in_shadow_or_warn_rule_is_recorded_only(self):
        for stage in ("shadow", "warn"):
            policy = make_policy(**{"security-sql-injection": stage})
            self.assertEqual(self.enforced(verdict(finding()), policy), [False], stage)

    def test_warn_finding_is_never_enforced_even_in_block_rule(self):
        policy = make_policy(**{"security-sql-injection": "block"})
        self.assertEqual(self.enforced(verdict(finding(action="warn")), policy), [False])

    def test_override_disables_enforcement(self):
        policy = make_policy(**{"security-sql-injection": "block"})
        self.assertEqual(self.enforced(verdict(finding()), policy, override=True), [False])

    def test_each_finding_is_decided_by_its_own_rule(self):
        policy = make_policy(**{"security-sql-injection": "block", "payment-idempotency": "warn"})
        v = verdict(finding(), finding("payment-idempotency"), finding("other"))
        self.assertEqual(self.enforced(v, policy), [True, False, False])

    def test_malformed_findings_are_ignored(self):
        policy = make_policy(**{"security-sql-injection": "block"})
        self.assertEqual(gp.classify_findings({"findings": "x"}, policy), [])
        self.assertEqual(len(gp.classify_findings({"findings": ["x", finding()]}, policy)), 1)


class ApplyCliTests(unittest.TestCase):
    def run_cli(self, v, policy, *extra):
        with tempfile.TemporaryDirectory() as tmp:
            vp = write_json(tmp, "v.json", v)
            pp = write_json(tmp, "p.json", policy)
            argv = ["apply_gate_policy.py", str(vp), "--policy", str(pp), *extra]
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = apply.main()
        return code, out.getvalue(), err.getvalue()

    def test_shadow_policy_never_fails_even_if_the_model_asks_to_block(self):
        code, out, _ = self.run_cli(verdict(finding()), make_policy())
        self.assertEqual(code, 0)
        self.assertIn("0 finding(s) enforced, 1 recorded only", out)
        self.assertIn("Shadow mode", out)

    def test_block_rule_fails_the_check(self):
        code, out, _ = self.run_cli(verdict(finding()), make_policy(**{"security-sql-injection": "block"}))
        self.assertEqual(code, 2)
        self.assertIn("[enforced] security-sql-injection", out)

    def test_override_turns_a_failure_into_a_record(self):
        policy = make_policy(**{"security-sql-injection": "block"})
        code, out, _ = self.run_cli(verdict(finding()), policy, "--override")
        self.assertEqual(code, 0)
        self.assertIn("Override active", out)

    def test_no_findings(self):
        code, out, _ = self.run_cli(verdict(action="pass"), make_policy())
        self.assertEqual(code, 0)
        self.assertIn("no findings", out)

    def test_invalid_policy_is_exit_1(self):
        code, _, err = self.run_cli(verdict(finding()), make_policy(**{"made-up": "block"}))
        self.assertEqual(code, 1)
        self.assertIn("Invalid gate policy input", err)


if __name__ == "__main__":
    unittest.main()
