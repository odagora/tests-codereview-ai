import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import capture_review_case as capture
from build_regression_dataset import DatasetError, load_cases


def sample_plan(route="security-sensitive", model="model/strong"):
    return {
        "schema_version": "1.0",
        "route": route,
        "selected_model": model,
        "selected_model_source": "OPENROUTER_MODEL_STRONG",
    }


def sample_verdict(action="block", findings=None, model="model/strong"):
    return {
        "schema_version": "1.0",
        "review_mode": "pull_request",
        "model": model,
        "diff_summary": "Resumen del diff.",
        "action": action,
        "findings": findings or [],
    }


def existing_case():
    return {
        "case_id": "n15-sql-injection-block",
        "source": "class-15-pr",
        "pr_number": 8,
        "route": "security-sensitive",
        "model": "openrouter-configured",
        "rule": "security-sql-injection",
        "category": "security",
        "model_action": "block",
        "human_action": "block",
        "outcome": "agreement",
        "lesson": "Leccion existente.",
        "improvement": "Mejora existente.",
    }


def write_history(path: Path) -> None:
    path.write_text(
        json.dumps({"schema_version": "1.0", "cases": [existing_case()]}, indent=2)
        + "\n",
        encoding="utf-8",
    )


class TestCaptureReviewCase(unittest.TestCase):
    def test_build_case_autofills_fields_and_classifies_false_positive(self):
        verdict = sample_verdict(
            findings=[{"id": "F1", "category": "tests", "action": "block"}],
        )

        case = capture.build_case(
            sample_plan(),
            verdict,
            case_id="n18-missing-test-block-vs-warn",
            rule="missing-tests",
            human_action="warn",
            lesson="El revisor bloqueo por tests faltantes.",
            improvement="Acotar la regla de tests faltantes.",
            pr_number=11,
        )

        self.assertEqual(case["route"], "security-sensitive")
        self.assertEqual(case["model"], "model/strong")
        self.assertEqual(case["category"], "tests")
        self.assertEqual(case["model_action"], "block")
        self.assertEqual(case["human_action"], "warn")
        self.assertEqual(case["outcome"], "false_positive")
        self.assertEqual(case["pr_number"], 11)

    def test_build_case_classifies_false_negative_and_uses_unknown_category(self):
        case = capture.build_case(
            sample_plan(route="fast", model="model/fast"),
            sample_verdict(action="pass", findings=[], model="model/fast"),
            case_id="n18-refund-fn",
            rule="refund-over-refund",
            human_action="block",
            lesson="El revisor dejo pasar un refund riesgoso.",
            improvement="Reforzar la instruccion de refunds.",
        )

        self.assertEqual(case["model_action"], "pass")
        self.assertEqual(case["category"], "unknown")
        self.assertEqual(case["outcome"], "false_negative")

    def test_finding_id_selects_category_and_model_action(self):
        verdict = sample_verdict(
            findings=[
                {"id": "F1", "category": "maintainability", "action": "warn"},
                {"id": "F2", "category": "tests", "action": "report"},
            ],
        )

        case = capture.build_case(
            sample_plan(),
            verdict,
            case_id="n18-finding-report",
            rule="missing-tests",
            human_action="pass",
            lesson="Se capturo el hallazgo report.",
            improvement="Mantener el hallazgo como report.",
            finding_id="F2",
        )

        self.assertEqual(case["category"], "tests")
        self.assertEqual(case["model_action"], "report")
        self.assertEqual(case["outcome"], "agreement")

    def test_build_case_rejects_unsupported_human_action(self):
        with self.assertRaises(DatasetError):
            capture.build_case(
                sample_plan(),
                sample_verdict(),
                case_id="n18-invalid",
                rule="missing-tests",
                human_action="maybe",
                lesson="Leccion.",
                improvement="Mejora.",
            )

    def test_build_draft_fills_auto_fields_and_leaves_human_fields_null(self):
        verdict = sample_verdict(
            findings=[{"id": "F1", "category": "tests", "action": "block"}],
        )

        draft = capture.build_draft(sample_plan(), verdict, pr_number=11)

        self.assertEqual(draft["route"], "security-sensitive")
        self.assertEqual(draft["model"], "model/strong")
        self.assertEqual(draft["category"], "tests")
        self.assertEqual(draft["model_action"], "block")
        self.assertEqual(draft["pr_number"], 11)
        for field in (
            "case_id",
            "rule",
            "human_action",
            "outcome",
            "lesson",
            "improvement",
        ):
            self.assertIsNone(draft[field])

    def test_append_case_writes_history_and_keeps_existing_cases(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            history_path = Path(temp_dir) / "review-history.json"
            write_history(history_path)
            case = capture.build_case(
                sample_plan(),
                sample_verdict(),
                case_id="n18-new-case",
                rule="missing-tests",
                human_action="warn",
                lesson="Leccion nueva.",
                improvement="Mejora nueva.",
            )

            capture.append_case(history_path, case)

            cases = load_cases(history_path)
            self.assertEqual(len(cases), 2)
            self.assertEqual(cases[1]["case_id"], "n18-new-case")
            self.assertEqual(cases[1]["outcome"], "false_positive")
            self.assertTrue(history_path.read_text(encoding="utf-8").endswith("\n"))

    def test_append_case_rejects_duplicate_case_id(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            history_path = Path(temp_dir) / "review-history.json"
            write_history(history_path)
            case = capture.build_case(
                sample_plan(),
                sample_verdict(),
                case_id="n15-sql-injection-block",
                rule="missing-tests",
                human_action="warn",
                lesson="Leccion duplicada.",
                improvement="Mejora duplicada.",
            )

            with self.assertRaises(DatasetError):
                capture.append_case(history_path, case)

    def test_cli_draft_writes_artifact(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            plan_path = temp_path / "plan.json"
            verdict_path = temp_path / "verdict.json"
            out_path = temp_path / "draft.json"
            plan_path.write_text(json.dumps(sample_plan()), encoding="utf-8")
            verdict_path.write_text(
                json.dumps(
                    sample_verdict(
                        findings=[{"id": "F1", "category": "tests", "action": "block"}],
                    )
                ),
                encoding="utf-8",
            )

            result = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "capture_review_case.py"),
                    "--plan",
                    str(plan_path),
                    "--verdict",
                    str(verdict_path),
                    "--pr-number",
                    "11",
                    "--draft",
                    "--out",
                    str(out_path),
                ],
                capture_output=True,
                text=True,
            )

            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            draft = json.loads(out_path.read_text(encoding="utf-8"))
            self.assertEqual(draft["category"], "tests")
            self.assertEqual(draft["model_action"], "block")
            self.assertIsNone(draft["human_action"])

    def test_cli_appends_case_with_human_fields(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            plan_path = temp_path / "plan.json"
            verdict_path = temp_path / "verdict.json"
            history_path = temp_path / "review-history.json"
            plan_path.write_text(json.dumps(sample_plan()), encoding="utf-8")
            verdict_path.write_text(
                json.dumps(
                    sample_verdict(
                        findings=[{"id": "F1", "category": "tests", "action": "block"}],
                    )
                ),
                encoding="utf-8",
            )
            write_history(history_path)

            result = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "capture_review_case.py"),
                    "--plan",
                    str(plan_path),
                    "--verdict",
                    str(verdict_path),
                    "--history",
                    str(history_path),
                    "--pr-number",
                    "11",
                    "--case-id",
                    "n18-cli-case",
                    "--rule",
                    "missing-tests",
                    "--human-action",
                    "warn",
                    "--lesson",
                    "Leccion CLI.",
                    "--improvement",
                    "Mejora CLI.",
                ],
                capture_output=True,
                text=True,
            )

            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            cases = load_cases(history_path)
            self.assertEqual(len(cases), 2)
            self.assertEqual(cases[1]["case_id"], "n18-cli-case")
            self.assertEqual(cases[1]["outcome"], "false_positive")
