import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "validate_calibration_policy.py"
POLICY = ROOT / "CALIBRATION-POLICY.md"


def run_validator(policy_text: str | None = None) -> subprocess.CompletedProcess[str]:
    with tempfile.TemporaryDirectory() as temp_dir:
        if policy_text is None:
            policy_path = POLICY
        else:
            policy_path = Path(temp_dir) / "CALIBRATION-POLICY.md"
            policy_path.write_text(policy_text, encoding="utf-8")
        return subprocess.run(
            [sys.executable, str(SCRIPT), str(policy_path)],
            capture_output=True,
            text=True,
        )


class TestValidateCalibrationPolicy(unittest.TestCase):
    def test_real_policy_is_valid(self):
        result = run_validator()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Política de calibración válida.", result.stdout)
        self.assertIn("Secciones validadas: 12", result.stdout)
        self.assertIn("Categorías validadas: 5", result.stdout)
        self.assertIn(
            "security-sql-injection: VP/FP/FN/VN | Requiere humano + Bloqueante",
            result.stdout,
        )
        self.assertIn(
            "docs-only-noise-control: VP/FP/FN/VN | Auto-aprobar",
            result.stdout,
        )
        self.assertIn(
            "dependency-hallucination: VP/FP/FN/VN | NO-IA",
            result.stdout,
        )

    def test_unaccented_section_heading_is_accepted(self):
        text = POLICY.read_text(encoding="utf-8").replace(
            "## Propósito",
            "## Proposito",
            1,
        )

        result = run_validator(text)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_missing_section_fails(self):
        text = POLICY.read_text(encoding="utf-8").replace("## Cierre\n", "", 1)

        result = run_validator(text)

        self.assertEqual(result.returncode, 1)
        self.assertIn("Falta seccion: ## Cierre", result.stdout)

    def test_missing_matrix_result_fails(self):
        text = POLICY.read_text(encoding="utf-8").replace("| VN |", "| -- |")

        result = run_validator(text)

        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Matriz incompleta para security-sql-injection: faltan VN",
            result.stdout,
        )

    def test_wrong_decision_action_fails(self):
        text = POLICY.read_text(encoding="utf-8").replace(
            "`consultivo`. Advertir por defecto",
            "`auto-aprobar`. Advertir por defecto",
            1,
        )

        result = run_validator(text)

        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Accion inesperada para tests-missing-critical-path",
            result.stdout,
        )

    def test_missing_evidence_reference_fails(self):
        text = POLICY.read_text(encoding="utf-8").replace("FAILURE-MODES.md", "OTRO.md")

        result = run_validator(text)

        self.assertEqual(result.returncode, 1)
        self.assertIn(
            "Falta referencia de evidencia en Insumos usados: FAILURE-MODES.md",
            result.stdout,
        )
