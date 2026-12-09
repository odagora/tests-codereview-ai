"""Gate policy: which rules may fail the check and which findings are enforced.

The policy lives in `gate-policy.json`. Every rule has a stage:

    shadow  recorded only, never fails the check
    warn    shown as a warning to address, never fails the check
    block   a finding with `action: block` fails the check

Rules that are not listed use `default_stage`. The `other` rule can never leave
`shadow`: a catch-all category has no stable meaning to calibrate.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from validate_ai_review import ValidationError, load_rule_ids


STAGES = ("shadow", "warn", "block")
NEVER_PROMOTED = frozenset({"other"})
POLICY_SCHEMA_VERSION = "1.0"
DEFAULT_POLICY_PATH = Path(__file__).resolve().parent.parent / "gate-policy.json"


class PolicyError(Exception):
    pass


def require_stage(value: Any, where: str) -> str:
    if not isinstance(value, str) or value not in STAGES:
        raise PolicyError(f"{where} must be one of {', '.join(STAGES)}.")
    return value


def validate_calibration(rule_id: str, calibration: Any) -> None:
    if not isinstance(calibration, dict):
        raise PolicyError(f"rules.{rule_id}.calibrated_with must be an object.")
    for key in ("model", "prompt_sha"):
        value = calibration.get(key)
        if not isinstance(value, str) or not value.strip():
            raise PolicyError(f"rules.{rule_id}.calibrated_with.{key} must be a non-empty string.")


def load_policy(path: Path = DEFAULT_POLICY_PATH, rule_ids: set[str] | None = None) -> dict[str, Any]:
    try:
        policy = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise PolicyError(f"Could not read {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise PolicyError(f"{path} is not valid JSON: {exc}") from exc

    if not isinstance(policy, dict):
        raise PolicyError("The policy must be a JSON object.")
    if policy.get("schema_version") != POLICY_SCHEMA_VERSION:
        raise PolicyError(f"schema_version must be `{POLICY_SCHEMA_VERSION}`.")
    require_stage(policy.get("default_stage"), "default_stage")

    rules = policy.get("rules")
    if not isinstance(rules, dict):
        raise PolicyError("rules must be an object keyed by rule id.")

    if rule_ids is None:
        try:
            rule_ids = load_rule_ids()
        except ValidationError as exc:
            raise PolicyError(str(exc)) from exc

    for rule_id, entry in rules.items():
        if rule_id not in rule_ids:
            raise PolicyError(f"rules.{rule_id} is not in the rule catalogue.")
        if not isinstance(entry, dict):
            raise PolicyError(f"rules.{rule_id} must be an object.")
        stage = require_stage(entry.get("stage"), f"rules.{rule_id}.stage")
        if rule_id in NEVER_PROMOTED and stage != "shadow":
            raise PolicyError(f"rules.{rule_id}.stage must stay `shadow`.")
        if "calibrated_with" in entry:
            validate_calibration(rule_id, entry["calibrated_with"])

    return policy


def stage_for(policy: dict[str, Any], rule_id: Any) -> str:
    """Stage that applies to a rule. Unlisted and never-promoted rules fall back safely."""
    if isinstance(rule_id, str) and rule_id in NEVER_PROMOTED:
        return "shadow"
    entry = policy["rules"].get(rule_id) if isinstance(rule_id, str) else None
    if entry is not None:
        return entry["stage"]
    return policy["default_stage"]


def classify_findings(
    verdict: dict[str, Any],
    policy: dict[str, Any],
    override: bool = False,
) -> list[dict[str, Any]]:
    """Decide, finding by finding, whether it fails the check.

    A finding is enforced only if the model asked to block it AND its rule is in
    stage `block` AND no override is active.
    """
    findings = verdict.get("findings", [])
    if not isinstance(findings, list):
        return []

    results: list[dict[str, Any]] = []
    for finding in findings:
        if not isinstance(finding, dict):
            continue
        rule_id = finding.get("rule_id")
        stage = stage_for(policy, rule_id)
        action = finding.get("action")
        enforced = False
        if action != "block":
            reason = f"the finding action is `{action}`"
        elif stage != "block":
            reason = f"the rule stage is `{stage}`"
        elif override:
            reason = "an override is active"
        else:
            enforced = True
            reason = "the rule is in stage `block`"
        results.append(
            {"finding": finding, "rule_id": rule_id, "stage": stage, "enforced": enforced, "reason": reason}
        )
    return results
