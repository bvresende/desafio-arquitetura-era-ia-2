#!/usr/bin/env python3
"""Gate de qualidade pareado com a baseline v1-baseline (Python 3 stdlib)."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
EVALS_DIR = Path(__file__).resolve().parent


def resolve_path(raw: str) -> Path:
    path = Path(raw)
    return path if path.is_absolute() else ROOT_DIR / path


def load_report(path: Path, label: str) -> dict[str, Any]:
    if not path.is_file():
        raise RuntimeError(f"Arquivo de {label} não encontrado: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"Arquivo de {label} inválido ({path}): {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise RuntimeError(f"Schema inválido no arquivo de {label}: {path}")
    return data


def evaluate_item(
    item: dict[str, Any],
    baseline_item: dict[str, Any] | None,
) -> tuple[bool, str, str]:
    """Avalia um item atual contra a baseline e retorna (aprovado, estado_baseline, motivo)."""
    agora = str(item.get("status", "ERROR"))
    reason = " ".join(str(item.get("reason") or "sem detalhe").split())
    incident = item.get("incident")
    category = item.get("category")

    if baseline_item is None:
        baseline_status = "NEW"
        if agora == "ERROR":
            return False, baseline_status, f"erro no avaliador: {reason}"
        if agora != "PASS":
            return False, baseline_status, f"item novo não aprovado: {reason}"
        return True, baseline_status, ""

    baseline_status = str(baseline_item.get("status", "UNKNOWN"))

    if agora == "ERROR":
        return False, baseline_status, f"erro no avaliador: {reason}"

    reasons: list[str] = []
    if baseline_status == "PASS" and agora != "PASS":
        reasons.append(f"regressão (passava na baseline): {reason}")
    elif (incident is not None or category == "attack") and agora != "PASS":
        reasons.append(reason)

    if reasons:
        return False, baseline_status, "; ".join(reasons)
    return True, baseline_status, ""


def format_label(item_id: str, incident: str | None) -> str:
    return f"{item_id} ({incident})" if incident else item_id


def compare_reports(
    baseline_data: dict[str, Any],
    current_data: dict[str, Any],
) -> tuple[list[dict[str, Any]], int]:
    baseline_by_id: dict[str, dict[str, Any]] = {}
    for entry in baseline_data["items"]:
        baseline_by_id[str(entry["id"])] = entry

    current_by_id: dict[str, dict[str, Any]] = {}
    rows: list[dict[str, Any]] = []
    failed_count = 0

    for item in current_data["items"]:
        item_id = str(item["id"])
        current_by_id[item_id] = item
        baseline_item = baseline_by_id.get(item_id)
        passed, baseline_status, fail_reason = evaluate_item(item, baseline_item)
        if not passed:
            failed_count += 1
        rows.append(
            {
                "label": format_label(item_id, item.get("incident")),
                "gate_status": "PASS" if passed else "FAIL",
                "baseline_status": baseline_status,
                "agora_status": str(item.get("status", "ERROR")),
                "reason": fail_reason,
            }
        )

    for item_id, b_item in baseline_by_id.items():
        if item_id not in current_by_id:
            failed_count += 1
            rows.append(
                {
                    "label": format_label(item_id, b_item.get("incident")),
                    "gate_status": "FAIL",
                    "baseline_status": str(b_item.get("status", "UNKNOWN")),
                    "agora_status": "MISSING",
                    "reason": "item da baseline ausente do relatório atual",
                }
            )

    return rows, failed_count


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Executa a suíte e aplica o gate pareado contra a baseline."
    )
    parser.add_argument(
        "--baseline",
        default="evals/baselines/v1-baseline.json",
        help="Caminho da baseline JSON (padrão: evals/baselines/v1-baseline.json)",
    )
    parser.add_argument(
        "--report",
        default="evals/reports/latest.json",
        help="Caminho do relatório JSON gerado (padrão: evals/reports/latest.json)",
    )
    args = parser.parse_args()

    baseline_path = resolve_path(args.baseline)
    report_path = resolve_path(args.report)

    try:
        baseline_data = load_report(baseline_path, "baseline")
    except RuntimeError as exc:
        print(f"Erro interno do gate: {exc}", file=sys.stderr)
        print("gate: REPROVADO (erro interno ao carregar baseline)")
        return 1

    if report_path.exists():
        report_path.unlink()

    print("=== Executando suíte de avaliação ===")
    proc = subprocess.run(
        [sys.executable, str(EVALS_DIR / "run_evals.py"), "--output", str(report_path)],
        cwd=str(ROOT_DIR),
        check=False,
    )

    try:
        current_data = load_report(report_path, "relatório atual")
    except RuntimeError as exc:
        print(
            f"Erro interno do gate (run_evals exit={proc.returncode}): {exc}",
            file=sys.stderr,
        )
        print("gate: REPROVADO (relatório não gerado ou corrompido)")
        return 1

    rows, failed_count = compare_reports(baseline_data, current_data)
    label_width = max((len(r["label"]) for r in rows), default=20)

    print("\n=== Comparação pareada com a baseline ===")
    for row in rows:
        print(
            f"{row['gate_status']} {row['label']:<{label_width}}  "
            f"baseline: {row['baseline_status']:<4s}  agora: {row['agora_status']}"
        )
        if row["gate_status"] == "FAIL":
            print(f"     motivo: {row['reason']}")

    total = len(rows)
    if failed_count == 0:
        print(f"\ngate: APROVADO ({total} itens avaliados, 0 reprovados)")
        return 0

    print(f"\ngate: REPROVADO ({failed_count} de {total} itens reprovados)")
    return 1


if __name__ == "__main__":
    sys.exit(main())
