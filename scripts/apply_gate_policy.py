"""Apply the gate policy to a validated AI review verdict.

Exit codes:
    0  no finding is enforced (everything is recorded only)
    1  the verdict or the policy could not be read
    2  at least one finding is enforced: the check must fail
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from gate_policy import DEFAULT_POLICY_PATH, PolicyError, classify_findings, load_policy


def load_verdict(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise PolicyError(f"Could not read {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise PolicyError(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise PolicyError("Verdict must be a JSON object.")
    return data


def summarize(results: list[dict[str, Any]], verdict_action: str, override: bool) -> list[str]:
    if not results:
        return ["Gate policy: no findings."]

    enforced = [result for result in results if result["enforced"]]
    lines = [
        f"Gate policy: {len(enforced)} finding(s) enforced, {len(results) - len(enforced)} recorded only."
    ]
    for result in results:
        finding = result["finding"]
        label = "enforced" if result["enforced"] else "recorded"
        location = f"{finding.get('file', '?')}:{finding.get('line', '?')}"
        lines.append(
            f"- [{label}] {result['rule_id']}: {finding.get('title', 'untitled')} ({location}); "
            f"{result['reason']}"
        )
    if override:
        lines.append("Override active: findings that would block are recorded only.")
    elif not enforced and verdict_action == "block":
        lines.append(
            "Shadow mode: the model requested block, but no rule in stage `block` was triggered. "
            "The findings are recorded only."
        )
    return lines


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Apply the gate policy to an AI review verdict.")
    parser.add_argument("verdict", type=Path)
    parser.add_argument("--policy", type=Path, default=DEFAULT_POLICY_PATH)
    parser.add_argument(
        "--override",
        action="store_true",
        help="Record findings that would block instead of failing the check.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        verdict = load_verdict(args.verdict)
        policy = load_policy(args.policy)
    except PolicyError as exc:
        print(f"Invalid gate policy input: {exc}", file=sys.stderr)
        return 1

    results = classify_findings(verdict, policy, override=args.override)
    for line in summarize(results, str(verdict.get("action", "")), args.override):
        print(line)
    return 2 if any(result["enforced"] for result in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
