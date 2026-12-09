import copy
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

# Add 'scripts' directory to python path for importing the reviewer scripts
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../scripts")))

import validate_ai_review as validator  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
CATALOGUE = json.loads((ROOT / "schemas" / "rules.json").read_text(encoding="utf-8"))
SCHEMA = json.loads((ROOT / "schemas" / "ai-review.schema.json").read_text(encoding="utf-8"))
PROMPT = (ROOT / "prompts" / "ci-review.md").read_text(encoding="utf-8")
RULE_IDS = [rule["id"] for rule in CATALOGUE["rules"]]
FINDING_SCHEMA = SCHEMA["properties"]["findings"]["items"]


def make_verdict(**finding_overrides):
    finding = {
        "id": "F-1",
        "rule_id": "security-sql-injection",
        "title": "SQL injection",
        "severity": "high",
        "category": "security",
        "file": "src/app.py",
        "line": 3,
        "evidence": "query = f'...'",
        "recommendation": "Use a parameterized query.",
        "action": "block",
    }
    finding.update(finding_overrides)
    return {
        "schema_version": "1.1",
        "review_mode": "pull_request",
        "model": "m",
        "diff_summary": "summary",
        "action": "block",
        "findings": [finding],
    }


class RuleCatalogueTests(unittest.TestCase):
    def test_every_rule_has_an_id_and_a_description(self):
        for rule in CATALOGUE["rules"]:
            self.assertTrue(rule["id"].strip())
            self.assertTrue(rule["description"].strip())

    def test_rule_ids_are_unique(self):
        self.assertEqual(len(RULE_IDS), len(set(RULE_IDS)))

    def test_catalogue_has_a_fallback_rule(self):
        self.assertIn("other", RULE_IDS)

    def test_schema_enum_matches_the_catalogue(self):
        self.assertEqual(FINDING_SCHEMA["properties"]["rule_id"]["enum"], RULE_IDS)

    def test_schema_requires_rule_id(self):
        self.assertIn("rule_id", FINDING_SCHEMA["required"])
        self.assertIn("rule_id", FINDING_SCHEMA["properties"])

    def test_every_required_finding_field_is_declared(self):
        self.assertEqual(set(FINDING_SCHEMA["required"]), set(FINDING_SCHEMA["properties"]))

    def test_schema_version_is_1_1(self):
        self.assertEqual(SCHEMA["properties"]["schema_version"]["enum"], ["1.1"])

    def test_prompt_lists_every_rule(self):
        for rule_id in RULE_IDS:
            self.assertIn(f"`{rule_id}`", PROMPT, rule_id)


class ValidatorRuleIdTests(unittest.TestCase):
    def test_valid_verdict_passes(self):
        validator.validate_verdict(make_verdict())

    def test_every_catalogue_rule_is_accepted(self):
        for rule_id in RULE_IDS:
            validator.validate_verdict(make_verdict(rule_id=rule_id))

    def test_missing_rule_id_is_rejected(self):
        verdict = make_verdict()
        del verdict["findings"][0]["rule_id"]
        with self.assertRaisesRegex(validator.ValidationError, "rule_id"):
            validator.validate_verdict(verdict)

    def test_unknown_rule_id_is_rejected(self):
        with self.assertRaisesRegex(validator.ValidationError, "rule_id has unsupported value"):
            validator.validate_verdict(make_verdict(rule_id="made-up-rule"))

    def test_old_schema_version_is_rejected(self):
        verdict = make_verdict()
        verdict["schema_version"] = "1.0"
        with self.assertRaisesRegex(validator.ValidationError, "schema_version must be `1.1`"):
            validator.validate_verdict(verdict)

    def test_explicit_rule_ids_override_the_catalogue(self):
        validator.validate_verdict(make_verdict(rule_id="custom"), rule_ids={"custom"})
        with self.assertRaises(validator.ValidationError):
            validator.validate_verdict(make_verdict(), rule_ids={"custom"})

    def test_rule_ids_do_not_change_the_other_checks(self):
        verdict = copy.deepcopy(make_verdict())
        verdict["action"] = "pass"
        with self.assertRaisesRegex(validator.ValidationError, "cannot be `pass`"):
            validator.validate_verdict(verdict)


class LoadRuleIdsTests(unittest.TestCase):
    def load(self, content):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "rules.json"
            if content is not None:
                path.write_text(content, encoding="utf-8")
            return validator.load_rule_ids(path)

    def test_default_catalogue_is_loaded(self):
        self.assertEqual(validator.load_rule_ids(), set(RULE_IDS))

    def test_missing_file_is_a_validation_error(self):
        with self.assertRaisesRegex(validator.ValidationError, "Could not read the rule catalogue"):
            self.load(None)

    def test_invalid_json_is_a_validation_error(self):
        with self.assertRaisesRegex(validator.ValidationError, "not valid JSON"):
            self.load("{")

    def test_empty_rules_are_a_validation_error(self):
        with self.assertRaisesRegex(validator.ValidationError, "non-empty `rules` array"):
            self.load(json.dumps({"rules": []}))

    def test_rule_without_an_id_is_a_validation_error(self):
        with self.assertRaisesRegex(validator.ValidationError, "non-empty string `id`"):
            self.load(json.dumps({"rules": [{"description": "x"}]}))


if __name__ == "__main__":
    unittest.main()
