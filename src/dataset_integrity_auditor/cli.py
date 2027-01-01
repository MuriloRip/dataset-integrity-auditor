"""Interface de linha de comando."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ._version import __version__
from .audit import AuditInputError, audit_dataset
from .baseline import apply_baseline, build_baseline, load_baseline
from .config import FAIL_ON_VALUES, load_config
from .report import render_csv, render_html, render_sarif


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
        help="Diretório com train/val/test e subpastas por classe, ou manifesto .csv/.json de splits.",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        help="Manifesto .csv/.json com path, split e class; caminhos relativos ao manifesto.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        help="Arquivo de configuração .toml ou .json. A CLI tem precedência sobre ele.",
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
        "--csv",
        type=Path,
        help="Também gravar um CSV com uma linha por achado neste caminho.",
    )
    parser.add_argument(
        "--sarif",
        type=Path,
        help="Também gravar um relatório SARIF 2.1.0 neste caminho, para code scanning.",
    )
    parser.add_argument(
        "--baseline",
        type=Path,
        help="Baseline JSON de achados conhecidos; só achado novo reprova.",
    )
    parser.add_argument(
        "--write-baseline",
        type=Path,
        help="Gravar os achados atuais como baseline JSON e sair com código 0.",
    )
    parser.add_argument(
        "--phash-threshold",
        type=int,
        help="Distância máxima de Hamming do dHash para duplicata visual (0-64).",
    )
    parser.add_argument(
        "--imbalance-ratio",
        type=float,
        help="Razão maior/menor classe que gera alerta.",
    )
    parser.add_argument(
        "--fail-on",
        choices=FAIL_ON_VALUES,
        help="Quais achados novos geram código 1: any, critical, warning ou none.",
    )
    parser.add_argument(
        "--jobs",
        type=int,
        help="Threads para inspecionar imagens (1-32).",
    )
    parser.add_argument(
        "--expected-splits",
        help=(
            "Proporções esperadas dos splits, ex.: train=0.7,val=0.15,test=0.15. "
            "Precisam somar 1."
        ),
    )
    parser.add_argument(
        "--split-tolerance",
        type=float,
        help="Tolerância da proporção dos splits, em fração (padrão: 0.05 = 5 pontos).",
    )
    parser.add_argument("--blank-white-ratio", type=float, help="Fração de pixels quase brancos para alerta de imagem em branco (0-1).")
    parser.add_argument("--solid-stddev", type=float, help="Desvio máximo de brilho para alerta de imagem quase sólida.")
    parser.add_argument("--min-dimension", type=int, help="Menor lado mínimo aceito, em pixels.")
    parser.add_argument("--max-dimension", type=int, help="Maior lado máximo aceito, em pixels.")
    parser.add_argument("--max-aspect-ratio", type=float, help="Proporção máxima largura/altura aceita.")
    parser.add_argument("--no-json", action="store_true", help="Não gerar relatório JSON.")
    parser.add_argument("--no-html", action="store_true", help="Não gerar relatório HTML.")
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    return parser


def _validate_outputs(
    dataset: Path, outputs: list[Path], protected_files: list[Path]
) -> None:
    resolved_dataset = dataset.expanduser().resolve()
    resolved_outputs = [output.expanduser().resolve() for output in outputs]
    if len(set(resolved_outputs)) != len(resolved_outputs):
        raise AuditInputError("Os arquivos de saída precisam de caminhos diferentes.")
    protected = {path.expanduser().resolve() for path in protected_files}
    for output in resolved_outputs:
        if output in protected:
            raise AuditInputError("A saída não pode sobrescrever manifesto, configuração ou baseline.")
        if resolved_dataset.is_dir() and (
            output == resolved_dataset or resolved_dataset in output.parents
        ):
            raise AuditInputError(
                "A saída não pode ser gravada dentro do dataset auditado. "
                "Escolha um caminho fora dele."
            )


def parse_expected_splits(raw: str | None) -> dict[str, float] | None:
    if raw is None:
        return None
    expected: dict[str, float] = {}
    for part in raw.split(","):
        name, separator, value = part.partition("=")
        name = name.strip()
        if not separator or not name:
            raise AuditInputError(
                "--expected-splits deve usar o formato train=0.7,val=0.15,test=0.15."
            )
        if name in expected:
            raise AuditInputError(f"Split repetido em --expected-splits: {name}.")
        try:
            expected[name] = float(value)
        except ValueError as exc:
            raise AuditInputError(
                f"Proporção inválida em --expected-splits para '{name}': {value!r}."
            ) from exc
    return expected


def _write_text(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _should_fail(report: dict[str, Any], fail_on: str) -> bool:
    if fail_on == "none":
        return False
    for finding in report["findings"]:
        if finding.get("known_in_baseline"):
            continue
        if fail_on == "any":
            return True
        if finding["severity"] == fail_on:
            return True
    return False


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    outputs: list[Path] = []
    if not args.no_json:
        outputs.append(args.json)
    if not args.no_html:
        outputs.append(args.html)
    if args.csv is not None:
        outputs.append(args.csv)
    if args.sarif is not None:
        outputs.append(args.sarif)
    if args.write_baseline is not None:
        outputs.append(args.write_baseline)

    try:
        if args.baseline is not None and args.write_baseline is not None:
            raise AuditInputError("Use --baseline ou --write-baseline, não os dois.")
        _validate_outputs(
            args.dataset,
            outputs,
            [path for path in (args.dataset, args.manifest, args.config, args.baseline) if path],
        )
        config = load_config(args.config)
        threshold = (
            args.phash_threshold
            if args.phash_threshold is not None
            else config.phash_threshold
        )
        ratio = (
            args.imbalance_ratio
            if args.imbalance_ratio is not None
            else config.imbalance_ratio
        )
        fail_on = args.fail_on if args.fail_on is not None else config.fail_on
        jobs = args.jobs if args.jobs is not None else config.jobs
        expected_splits = parse_expected_splits(args.expected_splits)
        if expected_splits is None and config.expected_split_proportions:
            expected_splits = config.expected_split_proportions
        split_tolerance = (
            args.split_tolerance
            if args.split_tolerance is not None
            else config.split_proportion_tolerance
        )

        report = audit_dataset(
            args.dataset,
            phash_threshold=threshold,
            imbalance_ratio=ratio,
            fail_on=fail_on,
            jobs=jobs,
            rules=config.rules,
            expected_split_proportions=expected_splits,
            split_proportion_tolerance=split_tolerance,
            manifest_path=args.manifest,
            blank_white_ratio=(
                args.blank_white_ratio
                if args.blank_white_ratio is not None
                else config.blank_white_ratio
            ),
            solid_stddev=(
                args.solid_stddev if args.solid_stddev is not None else config.solid_stddev
            ),
            min_image_dimension=(
                args.min_dimension
                if args.min_dimension is not None
                else config.min_image_dimension
            ),
            max_image_dimension=(
                args.max_dimension
                if args.max_dimension is not None
                else config.max_image_dimension
            ),
            max_aspect_ratio=(
                args.max_aspect_ratio
                if args.max_aspect_ratio is not None
                else config.max_aspect_ratio
            ),
        )
        baseline = load_baseline(args.baseline) if args.baseline is not None else None
        apply_baseline(report, baseline)

        if not args.no_json:
            _write_text(
                args.json,
                json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
            )
        if not args.no_html:
            _write_text(args.html, render_html(report))
        if args.csv is not None:
            _write_text(args.csv, render_csv(report))
        if args.sarif is not None:
            _write_text(args.sarif, render_sarif(report))
        if args.write_baseline is not None:
            _write_text(
                args.write_baseline,
                json.dumps(
                    build_baseline(report),
                    ensure_ascii=False,
                    indent=2,
                    allow_nan=False,
                )
                + "\n",
            )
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
    if args.baseline is not None:
        print(
            f"Baseline: {summary['known_findings']} conhecidos, "
            f"{summary['new_findings']} novos, "
            f"{summary['resolved_findings']} resolvidos."
        )
    if not args.no_json:
        print(f"JSON: {args.json}")
    if not args.no_html:
        print(f"HTML: {args.html}")
    if args.csv is not None:
        print(f"CSV: {args.csv}")
    if args.sarif is not None:
        print(f"SARIF: {args.sarif}")
    if args.write_baseline is not None:
        print(f"Baseline gravado: {args.write_baseline}")
        return 0
    return 1 if _should_fail(report, fail_on) else 0


if __name__ == "__main__":
    raise SystemExit(main())
