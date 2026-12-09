"""Measure shadow-mode AI review agreement against human decisions."""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from math import sqrt
from pathlib import Path
from typing import Any


ACTION_LEVELS = {
    "pass": 0,
    "report": 0,
    "warn": 1,
    "block": 2,
}

# Promotion thresholds. Keep in sync with docs/promotion-criteria.md.
WARN_MIN_CASES = 5
WARN_MIN_AGREEMENT = 0.70
WARN_MAX_FALSE_POSITIVES = 0.25
BLOCK_MIN_CASES = 10
BLOCK_MIN_AGREEMENT = 0.90
BLOCK_MAX_FALSE_POSITIVES = 0.05
BLOCK_MAX_FALSE_NEGATIVES = 0.10

# Strict criteria (`--criteria strict`): the agreement bar applies to the lower
# bound of a 95% Wilson interval instead of the observed rate, so a handful of
# lucky cases cannot promote a rule. Blocking also forbids hard false positives.
# Keep in sync with docs/promotion-criteria.md.
Z_95 = 1.96
STRICT_WARN_MIN_AGREEMENT_LOWER = 0.60
STRICT_BLOCK_MIN_AGREEMENT_LOWER = 0.80
CRITERIA = ("demo", "strict")

# Where a gate run comes from. Runs without `source` are treated as synthetic,
# the conservative choice for data of unknown provenance.
VALID_SOURCES = ("real", "synthetic")
DEFAULT_SOURCE = "synthetic"
NOT_RECORDED = "not recorded"


class MetricsError(Exception):
    pass


def load_runs(path: Path) -> list[dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise MetricsError(f"Could not read {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise MetricsError(f"{path} is not valid JSON: {exc}") from exc

    if not isinstance(data, dict):
        raise MetricsError("Metrics input must be a JSON object.")
    if data.get("schema_version") != "1.0":
        raise MetricsError("schema_version must be `1.0`.")
    runs = data.get("runs")
    if not isinstance(runs, list) or not runs:
        raise MetricsError("runs must be a non-empty array.")

    for index, run in enumerate(runs):
        validate_run(run, index)
    return runs


def require_string(run: dict[str, Any], key: str, index: int) -> str:
    value = run.get(key)
    if not isinstance(value, str) or not value.strip():
        raise MetricsError(f"runs[{index}].{key} must be a non-empty string.")
    return value


def validate_run(run: Any, index: int) -> None:
    if not isinstance(run, dict):
        raise MetricsError(f"runs[{index}] must be an object.")

    require_string(run, "id", index)
    require_string(run, "pr", index)
    require_string(run, "rule", index)
    require_string(run, "category", index)
    require_string(run, "lesson", index)
    ai_action = require_string(run, "ai_action", index)
    human_action = require_string(run, "human_action", index)

    if ai_action not in ACTION_LEVELS:
        raise MetricsError(f"runs[{index}].ai_action has unsupported value `{ai_action}`.")
    if human_action not in ACTION_LEVELS:
        raise MetricsError(f"runs[{index}].human_action has unsupported value `{human_action}`.")

    source = run.get("source", DEFAULT_SOURCE)
    if not isinstance(source, str) or source not in VALID_SOURCES:
        raise MetricsError(
            f"runs[{index}].source has unsupported value `{source}`; use one of {', '.join(VALID_SOURCES)}."
        )
    model = run.get("model")
    if model is not None and (not isinstance(model, str) or not model.strip()):
        raise MetricsError(f"runs[{index}].model must be a non-empty string when present.")
    if source == "real" and model is None:
        raise MetricsError(f"runs[{index}].model is required when source is `real`.")


def run_source(run: dict[str, Any]) -> str:
    return run.get("source", DEFAULT_SOURCE)


def filter_runs(
    runs: list[dict[str, Any]],
    source: str = "all",
    model: str | None = None,
) -> list[dict[str, Any]]:
    """Keep only the runs of one source and/or one model. `all` keeps every source."""
    selected = runs
    if source != "all":
        selected = [run for run in selected if run_source(run) == source]
    if model is not None:
        selected = [run for run in selected if run.get("model") == model]
    return selected


def recorded_models(runs: list[dict[str, Any]]) -> list[str]:
    return sorted({run["model"] for run in runs if run.get("model")})


def describe_sources(runs: list[dict[str, Any]]) -> str:
    return ", ".join(
        f"{source} {sum(1 for run in runs if run_source(run) == source)}" for source in VALID_SOURCES
    )


def describe_models(runs: list[dict[str, Any]]) -> str:
    counts: dict[str, int] = defaultdict(int)
    for run in runs:
        counts[run.get("model") or NOT_RECORDED] += 1
    if set(counts) == {NOT_RECORDED}:
        return "none recorded"
    return ", ".join(f"{model} ({count})" for model, count in sorted(counts.items()))


def classify(run: dict[str, Any]) -> str:
    ai_level = ACTION_LEVELS[run["ai_action"]]
    human_level = ACTION_LEVELS[run["human_action"]]
    if ai_level == human_level:
        return "agreement"
    if ai_level > human_level:
        return "false_positive"
    return "false_negative"


def is_hard_false_positive(run: dict[str, Any]) -> bool:
    """The AI asked for two levels more than the human, for example block against pass."""
    return ACTION_LEVELS[run["ai_action"]] - ACTION_LEVELS[run["human_action"]] >= 2


def wilson_lower_bound(successes: int, total: int, z: float = Z_95) -> float:
    """Lower end of the Wilson score interval for a proportion."""
    rate = successes / total
    z_squared = z * z
    centre = rate + z_squared / (2 * total)
    margin = z * sqrt(rate * (1 - rate) / total + z_squared / (4 * total * total))
    return (centre - margin) / (1 + z_squared / total)


def percent(part: int, total: int) -> str:
    return f"{(part / total) * 100:.1f}%"


def promotion_hint(total: int, agreement: int, false_positive: int, false_negative: int) -> str:
    """Apply the thresholds documented in docs/promotion-criteria.md."""
    agreement_rate = agreement / total
    false_positive_rate = false_positive / total
    false_negative_rate = false_negative / total

    if (
        total >= BLOCK_MIN_CASES
        and agreement_rate >= BLOCK_MIN_AGREEMENT
        and false_positive_rate <= BLOCK_MAX_FALSE_POSITIVES
        and false_negative_rate <= BLOCK_MAX_FALSE_NEGATIVES
    ):
        return "candidate: block"
    if (
        total >= WARN_MIN_CASES
        and agreement_rate >= WARN_MIN_AGREEMENT
        and false_positive_rate <= WARN_MAX_FALSE_POSITIVES
    ):
        return "candidate: warn"
    return "keep: shadow"


def strict_promotion_hint(
    total: int,
    agreement: int,
    false_positive: int,
    hard_false_positive: int,
    false_negative: int,
) -> str:
    """Interval-based thresholds from docs/promotion-criteria.md (`--criteria strict`)."""
    agreement_lower = wilson_lower_bound(agreement, total)
    false_positive_rate = false_positive / total
    false_negative_rate = false_negative / total

    if (
        agreement_lower >= STRICT_BLOCK_MIN_AGREEMENT_LOWER
        and hard_false_positive == 0
        and false_positive_rate <= BLOCK_MAX_FALSE_POSITIVES
        and false_negative_rate <= BLOCK_MAX_FALSE_NEGATIVES
    ):
        return "candidate: block"
    if (
        agreement_lower >= STRICT_WARN_MIN_AGREEMENT_LOWER
        and false_positive_rate <= WARN_MAX_FALSE_POSITIVES
    ):
        return "candidate: warn"
    return "keep: shadow"


def print_metrics(runs: list[dict[str, Any]], criteria: str = "demo") -> None:
    strict = criteria == "strict"
    by_rule: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for run in runs:
        by_rule[run["rule"]].append(run)

    totals = {"agreement": 0, "false_positive": 0, "false_negative": 0}
    for run in runs:
        totals[classify(run)] += 1

    total = len(runs)
    print(f"Gate runs: {total}")
    print(f"Sources: {describe_sources(runs)}")
    print(f"Models: {describe_models(runs)}")
    if strict:
        print("Criteria: strict (95% lower bound of agreement; no hard false positives to block)")
    print(f"Operational agreement: {totals['agreement']}/{total} ({percent(totals['agreement'], total)})")
    print(f"False positives: {totals['false_positive']}")
    if strict:
        print(f"Hard false positives: {sum(1 for run in runs if is_hard_false_positive(run))}")
    print(f"False negatives: {totals['false_negative']}")
    print("Decision: keep the gate in shadow except rules with strong agreement.")
    if any(run_source(run) == "synthetic" for run in runs):
        print("Note: synthetic runs are demo data and should not justify promoting a rule in production.")
    print()
    print("By rule:")

    for rule in sorted(by_rule):
        rule_runs = by_rule[rule]
        rule_totals = {"agreement": 0, "false_positive": 0, "false_negative": 0}
        for run in rule_runs:
            rule_totals[classify(run)] += 1

        count = len(rule_runs)
        if strict:
            hard = sum(1 for run in rule_runs if is_hard_false_positive(run))
            hint = strict_promotion_hint(
                count,
                rule_totals["agreement"],
                rule_totals["false_positive"],
                hard,
                rule_totals["false_negative"],
            )
            lower = wilson_lower_bound(rule_totals["agreement"], count)
            print(
                "- "
                f"{rule}: {rule_totals['agreement']}/{count} agreement "
                f"({percent(rule_totals['agreement'], count)}, 95% lower bound {lower * 100:.1f}%), "
                f"FP {rule_totals['false_positive']} (hard {hard}), "
                f"FN {rule_totals['false_negative']} -> {hint}"
            )
        else:
            hint = promotion_hint(
                count,
                rule_totals["agreement"],
                rule_totals["false_positive"],
                rule_totals["false_negative"],
            )
            print(
                "- "
                f"{rule}: {rule_totals['agreement']}/{count} agreement "
                f"({percent(rule_totals['agreement'], count)}), "
                f"FP {rule_totals['false_positive']}, "
                f"FN {rule_totals['false_negative']} -> {hint}"
            )
        models = recorded_models(rule_runs)
        if len(models) > 1:
            print(
                f"  warning: runs from different models ({', '.join(models)}); "
                "calibration may not transfer between models."
            )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Measure AI review gate agreement.")
    parser.add_argument("runs", type=Path, help="Path to gate-runs.json.")
    parser.add_argument(
        "--source",
        choices=["all", *VALID_SOURCES],
        default="all",
        help="Count only runs from this source (default: %(default)s).",
    )
    parser.add_argument(
        "--model",
        help="Count only runs produced by this model, for example baidu/ernie-5.5-flash-preview.",
    )
    parser.add_argument(
        "--criteria",
        choices=CRITERIA,
        default="demo",
        help="Promotion criteria: `demo` uses observed rates, `strict` uses 95%% confidence "
        "lower bounds and forbids hard false positives to block (default: %(default)s).",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        runs = load_runs(args.runs)
    except MetricsError as exc:
        print(f"Invalid gate metrics input: {exc}")
        return 1

    runs = filter_runs(runs, args.source, args.model)
    if not runs:
        print(f"No gate runs match the filters (source={args.source}, model={args.model or 'any'}).")
        return 1

    print_metrics(runs, args.criteria)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
