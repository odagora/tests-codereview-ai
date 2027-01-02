"""Valida que la politica de calibracion cumpla el contrato de C20."""

from __future__ import annotations

import argparse
import re
import unicodedata
from pathlib import Path

REQUIRED_TITLE = "Política de calibración del AI review"

REQUIRED_SECTIONS = (
    "Propósito",
    "Insumos usados",
    "Trazabilidad operativa",
    "Matriz de confianza",
    "Decisión por categoría",
    "Acciones operativas",
    "Impuesto de alucinación",
    "Zonas NO-IA",
    "Protocolo de override",
    "Promoción del gate",
    "Política de cambio",
    "Cierre",
)

REQUIRED_CATEGORIES = (
    "security-sql-injection",
    "refund-over-refund",
    "tests-missing-critical-path",
    "docs-only-noise-control",
    "dependency-hallucination",
)

REQUIRED_ACTIONS = (
    "auto-aprobar",
    "consultivo",
    "requiere humano",
    "NO-IA",
)

REQUIRED_EVIDENCE = (
    "FAILURE-MODES.md",
    "tests/",
    "prompts/",
    "schemas/ai-review.schema.json",
    "scripts/validate_ai_review.py",
    "scripts/build_regression_dataset.py",
    "samples/ci/review-history.json",
    "docs/override-protocol.md",
    "docs/promotion-criteria.md",
    "docs/cost-latency-report.md",
)


def normalize(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value)
    without_accents = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(without_accents.casefold().split())


def plain(value: str) -> str:
    return value.replace("`", "").replace("**", "").strip()


def find_section(lines: list[str], name: str) -> list[str] | None:
    target = normalize(name)
    for index, line in enumerate(lines):
        match = re.match(r"^##\s+(.+?)\s*$", line)
        if not match or normalize(plain(match.group(1))) != target:
            continue
        body: list[str] = []
        for next_line in lines[index + 1 :]:
            if re.match(r"^#{1,2}\s+", next_line):
                break
            body.append(next_line)
        return body
    return None


def split_cells(row: str) -> list[str]:
    return [plain(cell.strip()) for cell in row.strip().strip("|").split("|")]


def is_separator_row(cells: list[str]) -> bool:
    return bool(cells) and all(
        re.fullmatch(r":?-{3,}:?", cell) for cell in cells if cell
    ) and any(cells)


def parse_table(rows: list[str]) -> list[list[str]]:
    parsed: list[list[str]] = []
    for row in rows:
        cells = split_cells(row)
        if is_separator_row(cells):
            continue
        parsed.append(cells)
    return parsed


def parse_tables(lines: list[str]) -> list[list[list[str]]]:
    tables: list[list[list[str]]] = []
    current: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("|") and stripped.endswith("|"):
            current.append(stripped)
        elif current:
            tables.append(parse_table(current))
            current = []
    if current:
        tables.append(parse_table(current))
    return tables


def matrix_subsections(lines: list[str]) -> dict[str, list[str]]:
    subsections: dict[str, list[str]] = {}
    current: str | None = None
    for line in lines:
        match = re.match(r"^###\s+(.+?)\s*$", line)
        if match:
            current = normalize(plain(match.group(1)))
            subsections[current] = []
        elif current is not None:
            subsections[current].append(line)
    return subsections


def matrix_results(lines: list[str]) -> set[str]:
    found: set[str] = set()
    for table in parse_tables(lines):
        for row in table:
            if row:
                label = row[0].strip().upper()
                if label in {"VP", "FP", "FN", "VN"}:
                    found.add(label)
    return found


def decision_rows(lines: list[str]) -> dict[str, tuple[str, str]]:
    for table in parse_tables(lines):
        if not table:
            continue
        header = [normalize(cell) for cell in table[0]]
        category_index = next(
            (index for index, title in enumerate(header) if title.startswith("categoria")),
            None,
        )
        action_index = next(
            (index for index, title in enumerate(header) if "accion" in title),
            None,
        )
        if category_index is None or action_index is None:
            continue
        decisions: dict[str, tuple[str, str]] = {}
        for row in table[1:]:
            if len(row) <= max(category_index, action_index):
                continue
            decisions[normalize(row[category_index])] = (
                row[category_index],
                row[action_index],
            )
        return decisions
    return {}


def summarize_action(action: str) -> str:
    text = normalize(action)
    labels: list[str] = []
    if "auto-aprobar" in text:
        labels.append("Auto-aprobar")
    if "consultivo" in text:
        labels.append("Consultivo")
    if "no-ia" in text:
        labels.append("NO-IA")
    if "requiere humano" in text:
        labels.append("Requiere humano")
    if "block" in text or "bloqueante" in text:
        labels.append("Bloqueante")
    return " + ".join(dict.fromkeys(labels)) or plain(action)


def expected_action_ok(category: str, action: str) -> bool:
    text = normalize(action)
    if category in {"security-sql-injection", "refund-over-refund"}:
        return "block" in text or "bloqueante" in text
    if category == "tests-missing-critical-path":
        return "consultivo" in text
    if category == "docs-only-noise-control":
        return "auto-aprobar" in text
    if category == "dependency-hallucination":
        return "no-ia" in text
    return True


def gate_bullets(lines: list[str]) -> list[str]:
    bullets: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("- "):
            bullets.append(plain(stripped[2:].strip()))
    return bullets


def validate(text: str) -> tuple[list[str], dict[str, object]]:
    lines = text.splitlines()
    errors: list[str] = []

    titles = [line for line in lines if line.startswith("# ")]
    if not titles or normalize(plain(titles[0][2:])) != normalize(REQUIRED_TITLE):
        errors.append(f"Falta titulo: # {REQUIRED_TITLE}")

    headings = {
        normalize(plain(match.group(1)))
        for line in lines
        if (match := re.match(r"^##\s+(.+?)\s*$", line))
    }
    section_bodies: dict[str, list[str] | None] = {}
    for section in REQUIRED_SECTIONS:
        body = find_section(lines, section)
        section_bodies[section] = body
        if normalize(section) not in headings or body is None:
            errors.append(f"Falta seccion: ## {section}")
        elif not any(line.strip() for line in body):
            errors.append(f"Seccion vacia: ## {section}")

    inputs_body = section_bodies.get("Insumos usados")
    if inputs_body is not None:
        inputs_text = normalize("\n".join(inputs_body))
        for reference in REQUIRED_EVIDENCE:
            if normalize(reference) not in inputs_text:
                errors.append(f"Falta referencia de evidencia en Insumos usados: {reference}")

    matrix_body = section_bodies.get("Matriz de confianza")
    found_results: dict[str, set[str]] = {}
    if matrix_body is not None:
        subsections = matrix_subsections(matrix_body)
        for category in REQUIRED_CATEGORIES:
            lines_for_category = subsections.get(normalize(category))
            if lines_for_category is None:
                errors.append(f"Falta subseccion de matriz para: {category}")
                continue
            results = matrix_results(lines_for_category)
            found_results[category] = results
            missing_results = sorted({"VP", "FP", "FN", "VN"} - results)
            if missing_results:
                errors.append(
                    f"Matriz incompleta para {category}: faltan {', '.join(missing_results)}"
                )

    decision_body = section_bodies.get("Decisión por categoría")
    decisions: dict[str, tuple[str, str]] = {}
    if decision_body is not None:
        decisions = decision_rows(decision_body)
        for category in REQUIRED_CATEGORIES:
            entry = decisions.get(normalize(category))
            if entry is None:
                errors.append(f"Falta decision para la categoria: {category}")
                continue
            if not expected_action_ok(category, entry[1]):
                errors.append(f"Accion inesperada para {category}: {entry[1]}")

    actions_body = section_bodies.get("Acciones operativas")
    if actions_body is not None:
        actions_text = normalize("\n".join(actions_body))
        for action in REQUIRED_ACTIONS:
            if normalize(action) not in actions_text:
                errors.append(f"Falta accion operativa: {action}")

    gate_body = section_bodies.get("Promoción del gate")
    if gate_body is not None and "bloqueante" not in normalize("\n".join(gate_body)):
        errors.append("Promocion del gate no explica la condicion bloqueante.")

    context: dict[str, object] = {
        "found_results": found_results,
        "decisions": decisions,
        "gate_bullets": gate_bullets(gate_body or []),
        "inputs_count": len(REQUIRED_EVIDENCE),
    }
    return errors, context


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Valida CALIBRATION-POLICY.md.")
    parser.add_argument("policy", type=Path, help="Ruta a CALIBRATION-POLICY.md.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        text = args.policy.read_text(encoding="utf-8")
    except OSError as exc:
        print(f"No se pudo leer {args.policy}: {exc}")
        return 1

    errors, context = validate(text)
    if errors:
        print("Política de calibración inválida.")
        for error in errors:
            print(f"- {error}")
        return 1

    print("Política de calibración válida.")
    print()
    print(f"Secciones validadas: {len(REQUIRED_SECTIONS)}")
    for section in REQUIRED_SECTIONS:
        print(f"- OK: {section}")

    print()
    print(f"Categorías validadas: {len(REQUIRED_CATEGORIES)}")
    found_results = context["found_results"]
    decisions = context["decisions"]
    if isinstance(found_results, dict) and isinstance(decisions, dict):
        for category in REQUIRED_CATEGORIES:
            results = found_results.get(category, set())
            result_text = "/".join(
                label for label in ("VP", "FP", "FN", "VN") if label in results
            )
            action = decisions.get(normalize(category), (category, "Sin decision"))[1]
            print(
                f"- {category}: {result_text} | {summarize_action(action)}"
            )

    print()
    print("Acciones operativas detectadas:")
    for action in REQUIRED_ACTIONS:
        print(f"- {action}")

    print()
    print("Decisiones del gate:")
    gate_bullets_found = context["gate_bullets"]
    if isinstance(gate_bullets_found, list):
        for bullet in gate_bullets_found:
            print(f"- {bullet}")

    print()
    print("Trazabilidad operativa: OK")
    print("Zonas NO-IA: OK")
    print("Protocolo de override: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
