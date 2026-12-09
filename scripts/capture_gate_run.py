"""Turn a reviewer's PR labels and the model's verdict into gate-runs.json rows.

A reviewer records their own decision per rule with a label named
`gate:<rule_id>:<action>`, for example `gate:security-sql-injection:block`.
When the PR closes, each labelled rule becomes one row comparing what the model
asked for with what the reviewer decided:

- a rule with findings in the verdict and a label: a normal case
- a rule with a label but no finding: the model said `pass`, so a miss is
  recorded as a false negative when the reviewer asked for more

Rules with findings but no label are not captured: no decision, no evidence.

Exit codes:
    0  rows written, or nothing to capture
    1  invalid input (bad label, unreadable file, invalid row)
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from measure_gate_metrics import ACTION_LEVELS, MetricsError, validate_run
from validate_ai_review import DEFAULT_RULES_PATH

LABEL_PREFIX = "gate:"
SCHEMA_VERSION = "1.0"


class CaptureError(Exception):
    pass


def load_catalogue(path: Path = DEFAULT_RULES_PATH) -> dict[str, dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {rule["id"]: rule for rule in data["rules"]}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise CaptureError(f"Could not read the rule catalogue {path}: {exc}") from exc


def parse_labels(labels: list[str], rule_ids: set[str]) -> dict[str, str]:
    """Reviewer decisions per rule. Labels that do not start with `gate:` are ignored."""
    decisions: dict[str, str] = {}
    for label in labels:
        if not isinstance(label, str) or not label.startswith(LABEL_PREFIX):
            continue
        rule_id, separator, action = label[len(LABEL_PREFIX):].rpartition(":")
        if not separator or rule_id not in rule_ids:
            raise CaptureError(f"Label `{label}` does not name a rule in the catalogue.")
        if action not in ACTION_LEVELS:
            raise CaptureError(f"Label `{label}` has unsupported action `{action}`.")
        if rule_id in decisions and decisions[rule_id] != action:
            raise CaptureError(f"Rule `{rule_id}` has conflicting labels.")
        decisions[rule_id] = action
    return decisions


def ai_actions_by_rule(verdict: dict[str, Any]) -> dict[str, str]:
    """Strongest action the model asked for in each rule."""
    actions: dict[str, str] = {}
    for finding in verdict.get("findings", []):
        if not isinstance(finding, dict):
            continue
        rule_id, action = finding.get("rule_id"), finding.get("action")
        if not isinstance(rule_id, str) or action not in ACTION_LEVELS:
            continue
        if rule_id not in actions or ACTION_LEVELS[action] > ACTION_LEVELS[actions[rule_id]]:
            actions[rule_id] = action
    return actions


def build_runs(
    verdict: dict[str, Any],
    labels: list[str],
    pr_number: int,
    catalogue: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    model = verdict.get("model")
    if not isinstance(model, str) or not model.strip():
        raise CaptureError("The verdict has no model; a real run must record it.")

    decisions = parse_labels(labels, set(catalogue))
    ai_actions = ai_actions_by_rule(verdict)

    runs = []
    for rule_id in sorted(decisions):
        ai_action = ai_actions.get(rule_id, "pass")
        human_action = decisions[rule_id]
        run = {
            "id": f"pr-{pr_number}-{rule_id}",
            "pr": f"PR-{pr_number}",
            "rule": rule_id,
            "category": catalogue[rule_id].get("category", "unknown"),
            "source": "real",
            "model": model,
            "ai_action": ai_action,
            "human_action": human_action,
            "lesson": f"Captured from PR labels: the model asked for `{ai_action}` and the reviewer decided `{human_action}`.",
        }
        try:
            validate_run(run, 0)
        except MetricsError as exc:
            raise CaptureError(f"Built an invalid run for `{rule_id}`: {exc}") from exc
        runs.append(run)
    return runs


def read_runs_file(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise CaptureError(f"Could not read {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise CaptureError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("runs"), list):
        raise CaptureError(f"{path} must be an object with a `runs` array.")
    return data


def merge_runs(path: Path, new_runs: list[dict[str, Any]]) -> int:
    """Add rows to a gate-runs file. A row with an existing id replaces it. Returns rows written."""
    data = read_runs_file(path) if path.exists() else {"schema_version": SCHEMA_VERSION, "runs": []}
    by_id = {run.get("id"): run for run in data["runs"]}
    for run in new_runs:
        by_id[run["id"]] = run
    # Keep the original order; new ids go at the end.
    ordered = [by_id.pop(run.get("id")) for run in data["runs"] if run.get("id") in by_id]
    data["runs"] = ordered + list(by_id.values())
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return len(new_runs)


def collect_dir(directory: Path) -> list[dict[str, Any]]:
    runs: list[dict[str, Any]] = []
    for file in sorted(directory.rglob("*.json")):
        runs.extend(read_runs_file(file)["runs"])
    return runs


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Capture reviewer decisions from PR labels.")
    parser.add_argument("--verdict", type=Path, help="ai-review-verdict.json of the PR.")
    parser.add_argument("--labels-json", help="JSON array of the PR label names.")
    parser.add_argument("--pr", type=int, help="Pull request number.")
    parser.add_argument("--out", type=Path, help="Write the captured rows to this new file.")
    parser.add_argument("--append", type=Path, help="Merge the captured rows into this gate-runs.json.")
    parser.add_argument("--merge-dir", type=Path, help="Merge every captured file in this directory into --append.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        if args.merge_dir:
            if not args.append:
                raise CaptureError("--merge-dir needs --append.")
            count = merge_runs(args.append, collect_dir(args.merge_dir))
            print(f"Merged {count} run(s) into {args.append}.")
            return 0

        if not (args.verdict and args.labels_json is not None and args.pr):
            raise CaptureError("--verdict, --labels-json and --pr are required.")
        try:
            labels = json.loads(args.labels_json)
        except json.JSONDecodeError as exc:
            raise CaptureError(f"--labels-json is not valid JSON: {exc}") from exc
        if not isinstance(labels, list):
            raise CaptureError("--labels-json must be a JSON array.")

        verdict = json.loads(args.verdict.read_text(encoding="utf-8"))
        runs = build_runs(verdict, labels, args.pr, load_catalogue())
        if not runs:
            print("No `gate:<rule>:<action>` labels on the PR; nothing captured.")
            return 0

        document = {"schema_version": SCHEMA_VERSION, "runs": runs}
        if args.out:
            args.out.write_text(json.dumps(document, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        if args.append:
            merge_runs(args.append, runs)
        for run in runs:
            print(f"Captured {run['id']}: model {run['ai_action']}, reviewer {run['human_action']}.")
        return 0
    except (CaptureError, OSError, json.JSONDecodeError) as exc:
        print(f"Capture failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
