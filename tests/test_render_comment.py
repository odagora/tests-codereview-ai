import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../scripts")))

import render_ai_review_comment as render  # noqa: E402


def verdict(*rule_ids):
    return {
        "action": "block",
        "model": "m",
        "diff_summary": "s",
        "findings": [
            {"title": f"T{i}", "rule_id": r, "action": "block", "severity": "high",
             "category": "security", "file": "a.py", "line": i}
            for i, r in enumerate(rule_ids, 1)
        ],
    }


def policy(**stages):
    return {"schema_version": "1.0", "default_stage": "shadow",
            "rules": {k.replace("_", "-"): {"stage": v} for k, v in stages.items()}}


class RenderPolicyTests(unittest.TestCase):
    def test_without_policy_output_has_no_rule_line(self):
        out = render.render_comment(verdict("security-sql-injection"), "shadow")
        self.assertNotIn("Etapa:", out)
        self.assertIn("modo sombra", out)

    def test_shadow_rule_is_recorded_only(self):
        out = render.render_comment(verdict("security-sql-injection"), "shadow", policy())
        self.assertIn("Etapa: `shadow` | Resultado: solo se registra", out)
        self.assertIn("modo sombra", out)

    def test_block_rule_fails_the_check(self):
        out = render.render_comment(
            verdict("security-sql-injection"), "shadow", policy(security_sql_injection="block"))
        self.assertIn("Etapa: `block` | Resultado: hace fallar el check", out)
        self.assertIn("**Modo de rollout:** `por regla`", out)
        self.assertNotIn("`shadow`\n", out.split("###")[0])
        self.assertIn("1 hallazgo(s) pertenecen a reglas en etapa `block`", out)

    def test_each_finding_shows_its_own_rule(self):
        out = render.render_comment(
            verdict("security-sql-injection", "other"), "shadow", policy(security_sql_injection="block"))
        self.assertIn("Regla: `other` | Etapa: `shadow`", out)
        self.assertIn("Regla: `security-sql-injection` | Etapa: `block`", out)


if __name__ == "__main__":
    unittest.main()
