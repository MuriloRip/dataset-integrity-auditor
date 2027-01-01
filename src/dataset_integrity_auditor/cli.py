"""Interface de linha de comando."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from ._version import __version__
from .audit import AuditInputError, audit_dataset
from .report import render_html


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dataset-integrity-auditor",
        description=(
            "Audita um dataset de classificação de imagens em train/val/test: "
            "corrupção, duplicatas, vazamento entre splits e desbalanceamento."
        ),
    )
    parser.add_argument(
        "dataset",
        type=Path,
        help="Diretório raiz com train/, val/ ou validation/ e test/, com subpastas por classe.",
    )
    parser.add_argument(
        "--json",
        type=Path,
        default=Path("dataset-audit.json"),
        help="Caminho do relatório JSON (padrão: dataset-audit.json).",
    )
    parser.add_argument(
        "--html",
        type=Path,
        default=Path("dataset-audit.html"),
        help="Caminho do relatório HTML autocontido (padrão: dataset-audit.html).",
    )
    parser.add_argument(
        "--phash-threshold",
        type=int,
        default=5,
        help="Distância máxima de Hamming do dHash para duplicata visual (0-64; padrão: 5).",
    )
    parser.add_argument(
        "--imbalance-ratio",
        type=float,
        default=3.0,
        help="Razão maior/menor classe que gera alerta (padrão: 3.0).",
    )
    parser.add_argument(
        "--no-json",
        action="store_true",
        help="Não gerar relatório JSON.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    parser.add_argument(
        "--no-html",
        action="store_true",
        help="Não gerar relatório HTML.",
    )
    return parser



def _validate_outputs(dataset: Path, outputs: list[Path]) -> None:
    resolved_dataset = dataset.expanduser().resolve()
    resolved_outputs = [output.expanduser().resolve() for output in outputs]
    if len(set(resolved_outputs)) != len(resolved_outputs):
        raise AuditInputError("Os relatórios JSON e HTML precisam de caminhos diferentes.")
    for output in resolved_outputs:
        if output == resolved_dataset or resolved_dataset in output.parents:
            raise AuditInputError(
                "O relatório não pode ser gravado dentro do dataset auditado. "
                "Escolha um caminho fora dele."
            )


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    outputs = []
    if not args.no_json:
        outputs.append(args.json)
    if not args.no_html:
        outputs.append(args.html)

    try:
        _validate_outputs(args.dataset, outputs)
        report = audit_dataset(
            args.dataset,
            phash_threshold=args.phash_threshold,
            imbalance_ratio=args.imbalance_ratio,
        )
        if not args.no_json:
            args.json.parent.mkdir(parents=True, exist_ok=True)
            args.json.write_text(
                json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
                encoding="utf-8",
            )
        if not args.no_html:
            args.html.parent.mkdir(parents=True, exist_ok=True)
            args.html.write_text(render_html(report), encoding="utf-8")
    except AuditInputError as exc:
        print(f"Erro de entrada: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"Erro ao ler/escrever arquivos: {exc}", file=sys.stderr)
        return 2

    summary = report["summary"]
    print(
        "Dataset Integrity Auditor: "
        f"{summary['total_images']} imagens, "
        f"{summary['valid_images']} válidas, "
        f"{summary['corrupt_images']} corrompidas, "
        f"{summary['critical_findings']} achados críticos, "
        f"{summary['warning_findings']} alertas."
    )
    if not args.no_json:
        print(f"JSON: {args.json}")
    if not args.no_html:
        print(f"HTML: {args.html}")
    return 1 if summary["total_findings"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
