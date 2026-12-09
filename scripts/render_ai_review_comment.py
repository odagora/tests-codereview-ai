"""Render a reviewer-friendly pull request comment for an AI review verdict."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from gate_policy import DEFAULT_POLICY_PATH, PolicyError, classify_findings, load_policy


def load_verdict(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise SystemExit(f"Could not read {path}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise SystemExit(f"{path} is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise SystemExit("Verdict must be a JSON object.")
    return data


def shadow_message(action: str) -> str:
    if action == "block":
        return (
            "El revisor encontro algo que bloquearia el PR en un gate aplicado. "
            "En esta clase el gate esta en modo sombra, asi que el PR no se bloquea todavia por juicio del modelo."
        )
    if action == "warn":
        return (
            "El revisor encontro puntos que merecen atencion humana. "
            "El modo sombra los registra para comparar esa senal contra el criterio del equipo."
        )
    return (
        "El revisor no encontro problemas accionables en este diff. "
        "Ese resultado tambien queda como evidencia de calibracion."
    )


def finding_lines(findings: list[Any], decisions: dict[int, dict[str, Any]] | None = None) -> list[str]:
    if not findings:
        return ["No se reportaron hallazgos."]

    lines: list[str] = []
    for index, finding in enumerate(findings):
        if not isinstance(finding, dict):
            continue
        title = finding.get("title", "Hallazgo sin titulo")
        action = finding.get("action", "report")
        severity = finding.get("severity", "unknown")
        category = finding.get("category", "unknown")
        file_name = finding.get("file", "unknown file")
        line = finding.get("line", "?")
        evidence = finding.get("evidence", "")
        recommendation = finding.get("recommendation", "")

        lines.append(f"- **{title}**")
        lines.append(f"  - Decision solicitada: `{action}` | Severidad: `{severity}` | Categoria: `{category}`")
        lines.append(f"  - Ubicacion: `{file_name}:{line}`")
        decision = (decisions or {}).get(index)
        if decision:
            outcome = "hace fallar el check" if decision["enforced"] else "solo se registra"
            lines.append(
                f"  - Regla: `{decision['rule_id']}` | Etapa: `{decision['stage']}` | Resultado: {outcome}"
            )
        if evidence:
            lines.append(f"  - Evidencia: `{evidence}`")
        if recommendation:
            lines.append(f"  - Siguiente paso sugerido: {recommendation}")
    return lines


def render_comment(verdict: dict[str, Any], mode: str, policy: dict[str, Any] | None = None) -> str:
    action = str(verdict.get("action", "unknown"))
    model = str(verdict.get("model", "unknown"))
    summary = str(verdict.get("diff_summary", "No se recibio resumen del diff."))
    findings = verdict.get("findings", [])
    if not isinstance(findings, list):
        findings = []

    decisions: dict[int, dict[str, Any]] = {}
    enforced_count = 0
    if policy is not None:
        valid = [(i, f) for i, f in enumerate(findings) if isinstance(f, dict)]
        for (index, _), result in zip(valid, classify_findings({"findings": [f for _, f in valid]}, policy)):
            decisions[index] = result
            enforced_count += 1 if result["enforced"] else 0

    if policy is not None and enforced_count:
        meaning = f"{enforced_count} hallazgo(s) pertenecen a reglas en etapa `block`: el check falla hasta resolverlos."
    elif mode == "shadow":
        meaning = shadow_message(action)
    else:
        meaning = "El gate esta corriendo en modo aplicado."

    lines = [
        "## Revision con IA",
        "",
        f"**Modo de rollout:** `{mode if policy is None else 'por regla'}`",
        f"**Veredicto solicitado por el modelo:** `{action}`",
        f"**Modelo:** `{model}`",
        "",
        "### Resumen",
        "",
        summary,
        "",
        "### Que significa",
        "",
        meaning,
        "",
        "Este comentario esta escrito primero para la persona que revisa. El JSON queda abajo solo como evidencia de auditoria.",
        "",
        "### Hallazgos",
        "",
        *finding_lines(findings, decisions),
        "",
        "<details>",
        "<summary>JSON crudo del veredicto</summary>",
        "",
        "```json",
        json.dumps(verdict, indent=2, ensure_ascii=False),
        "```",
        "",
        "</details>",
    ]
    return "\n".join(lines) + "\n"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Render an AI review PR comment.")
    parser.add_argument("verdict", type=Path)
    parser.add_argument("--mode", choices=["enforced", "shadow"], default="enforced")
    parser.add_argument(
        "--policy",
        type=Path,
        nargs="?",
        const=DEFAULT_POLICY_PATH,
        help="Show the stage of each rule and whether the finding fails the check.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    policy = None
    if args.policy is not None:
        try:
            policy = load_policy(args.policy)
        except PolicyError as exc:
            raise SystemExit(f"Invalid gate policy: {exc}") from exc
    print(render_comment(load_verdict(args.verdict), args.mode, policy), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
