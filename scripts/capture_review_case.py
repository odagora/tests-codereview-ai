"""Captura un caso del AI review en el historial usando plan y verdict."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from build_regression_dataset import (
    ACTION_LEVELS,
    DatasetError,
    classify,
    load_cases,
    validate_case,
)


HUMAN_FIELDS = (
    "case_id",
    "rule",
    "human_action",
    "lesson",
    "improvement",
)


def read_json_object(path: Path, label: str) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise DatasetError(f"Could not read {label} {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise DatasetError(f"{label} {path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise DatasetError(f"{label} {path} must be a JSON object.")
    return data


def required_string(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DatasetError(f"{label} must be a non-empty string.")
    return value.strip()


def find_finding(verdict: dict[str, Any], finding_id: str) -> dict[str, Any]:
    findings = verdict.get("findings")
    if isinstance(findings, list):
        for finding in findings:
            if isinstance(finding, dict) and finding.get("id") == finding_id:
                return finding
    raise DatasetError(f"finding `{finding_id}` was not found in the verdict.")


def primary_finding(verdict: dict[str, Any]) -> dict[str, Any] | None:
    findings = verdict.get("findings")
    if not isinstance(findings, list):
        return None
    selected: dict[str, Any] | None = None
    selected_level = -1
    for finding in findings:
        if not isinstance(finding, dict):
            continue
        level = ACTION_LEVELS.get(str(finding.get("action", "")), -1)
        if level > selected_level:
            selected = finding
            selected_level = level
    return selected


def resolve_model(plan: dict[str, Any], verdict: dict[str, Any]) -> str:
    value = plan.get("selected_model") or verdict.get("model")
    return required_string(value, "plan.selected_model or verdict.model")


def resolve_category(
    verdict: dict[str, Any],
    *,
    category: str | None = None,
    finding_id: str | None = None,
) -> str:
    if category is not None:
        return required_string(category, "category")
    if finding_id is not None:
        finding = find_finding(verdict, finding_id)
        return required_string(finding.get("category"), f"finding `{finding_id}`.category")
    finding = primary_finding(verdict)
    if finding is None:
        return "unknown"
    return required_string(finding.get("category"), "verdict.findings[].category")


def resolve_model_action(
    verdict: dict[str, Any],
    *,
    model_action: str | None = None,
    finding_id: str | None = None,
) -> str:
    if model_action is not None:
        return required_string(model_action, "model_action")
    if finding_id is not None:
        finding = find_finding(verdict, finding_id)
        return required_string(finding.get("action"), f"finding `{finding_id}`.action")
    return required_string(verdict.get("action"), "verdict.action")


def build_case(
    plan: dict[str, Any],
    verdict: dict[str, Any],
    *,
    case_id: str,
    rule: str,
    human_action: str,
    lesson: str,
    improvement: str,
    source: str = "github-pr",
    pr_number: int | None = None,
    category: str | None = None,
    model_action: str | None = None,
    finding_id: str | None = None,
) -> dict[str, Any]:
    route = required_string(plan.get("route"), "plan.route")
    model = resolve_model(plan, verdict)
    resolved_category = resolve_category(verdict, category=category, finding_id=finding_id)
    resolved_model_action = resolve_model_action(
        verdict,
        model_action=model_action,
        finding_id=finding_id,
    )

    if resolved_model_action not in ACTION_LEVELS:
        raise DatasetError(
            f"model_action `{resolved_model_action}` is not supported; "
            f"expected one of {', '.join(sorted(ACTION_LEVELS))}."
        )
    if human_action not in ACTION_LEVELS:
        raise DatasetError(
            f"human_action `{human_action}` is not supported; "
            f"expected one of {', '.join(sorted(ACTION_LEVELS))}."
        )

    outcome = classify(resolved_model_action, human_action)
    case: dict[str, Any] = {
        "case_id": required_string(case_id, "case_id"),
        "source": required_string(source, "source"),
    }
    if pr_number is not None:
        case["pr_number"] = pr_number
    case.update(
        {
            "route": route,
            "model": model,
            "rule": required_string(rule, "rule"),
            "category": resolved_category,
            "model_action": resolved_model_action,
            "human_action": human_action,
            "outcome": outcome,
            "lesson": required_string(lesson, "lesson"),
            "improvement": required_string(improvement, "improvement"),
        }
    )
    validate_case(case, 0, set())
    return case


def build_draft(
    plan: dict[str, Any],
    verdict: dict[str, Any],
    *,
    source: str = "github-pr",
    pr_number: int | None = None,
    category: str | None = None,
    model_action: str | None = None,
    finding_id: str | None = None,
) -> dict[str, Any]:
    draft: dict[str, Any] = {
        "case_id": None,
        "source": source,
    }
    if pr_number is not None:
        draft["pr_number"] = pr_number
    draft.update(
        {
            "route": required_string(plan.get("route"), "plan.route"),
            "model": resolve_model(plan, verdict),
            "rule": None,
            "category": resolve_category(verdict, category=category, finding_id=finding_id),
            "model_action": resolve_model_action(
                verdict,
                model_action=model_action,
                finding_id=finding_id,
            ),
            "human_action": None,
            "outcome": None,
            "lesson": None,
            "improvement": None,
        }
    )
    return draft


def append_case(history_path: Path, case: dict[str, Any]) -> dict[str, Any]:
    cases = load_cases(history_path)
    seen = {existing["case_id"] for existing in cases}
    validate_case(case, len(cases), seen)
    payload = {"schema_version": "1.0", "cases": [*cases, case]}
    try:
        history_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    except OSError as exc:
        raise DatasetError(f"Could not write {history_path}: {exc}") from exc
    return case


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Captura un caso de review usando ai-review-plan.json y ai-review-verdict.json.",
    )
    parser.add_argument("--plan", type=Path, required=True, help="Path to ai-review-plan.json.")
    parser.add_argument("--verdict", type=Path, required=True, help="Path to ai-review-verdict.json.")
    parser.add_argument(
        "--history",
        type=Path,
        default=Path("samples/ci/review-history.json"),
        help="Path to review-history.json.",
    )
    parser.add_argument("--case-id", help="Unique case id for the history entry.")
    parser.add_argument("--rule", help="Rule or pattern name used to group the case.")
    parser.add_argument("--human-action", help="Human decision: pass, report, warn, or block.")
    parser.add_argument("--lesson", help="Lesson learned from the case.")
    parser.add_argument("--improvement", help="Improvement to prompt, policy, routing, or model.")
    parser.add_argument("--source", default="github-pr", help="Origin of the case.")
    parser.add_argument("--pr-number", type=int, help="Pull request number.")
    parser.add_argument("--category", help="Override category derived from the verdict.")
    parser.add_argument("--model-action", help="Override model action derived from the verdict.")
    parser.add_argument("--finding-id", help="Use a specific finding for category and action.")
    parser.add_argument(
        "--draft",
        action="store_true",
        help="Write a draft with automatic fields and null human fields.",
    )
    parser.add_argument("--out", type=Path, help="Output file for --draft.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the completed case without modifying the history file.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        plan = read_json_object(args.plan, "plan")
        verdict = read_json_object(args.verdict, "verdict")

        if args.draft:
            draft = build_draft(
                plan,
                verdict,
                source=args.source,
                pr_number=args.pr_number,
                category=args.category,
                model_action=args.model_action,
                finding_id=args.finding_id,
            )
            content = json.dumps(draft, indent=2, ensure_ascii=False) + "\n"
            if args.out:
                args.out.write_text(content, encoding="utf-8")
                print(f"Borrador escrito en {args.out}")
            else:
                print(content, end="")
            return 0

        missing = [
            f"--{name.replace('_', '-')}"
            for name in HUMAN_FIELDS
            if not getattr(args, name)
        ]
        if missing:
            raise DatasetError("Faltan campos humanos: " + ", ".join(missing))

        case = build_case(
            plan,
            verdict,
            case_id=args.case_id,
            rule=args.rule,
            human_action=args.human_action,
            lesson=args.lesson,
            improvement=args.improvement,
            source=args.source,
            pr_number=args.pr_number,
            category=args.category,
            model_action=args.model_action,
            finding_id=args.finding_id,
        )
        if args.dry_run:
            print(json.dumps(case, indent=2, ensure_ascii=False))
            return 0

        append_case(args.history, case)
        print(f"Caso agregado: {case['case_id']} ({case['outcome']})")
        return 0
    except DatasetError as exc:
        print(f"No se pudo capturar el caso: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
