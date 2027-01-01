"""Baseline de achados conhecidos para uso em CI."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ._version import __version__
from .audit import AuditInputError, finding_fingerprint  # noqa: F401

BASELINE_SCHEMA_VERSION = "1.0"


def build_baseline(report: dict[str, Any]) -> dict[str, Any]:
    findings = []
    for finding in report["findings"]:
        findings.append(
            {
                "fingerprint": finding["fingerprint"],
                "severity": finding["severity"],
                "kind": finding["kind"],
                "paths": finding["paths"],
                "message": finding["message"],
            }
        )
    findings.sort(key=lambda item: item["fingerprint"])
    return {
        "schema_version": BASELINE_SCHEMA_VERSION,
        "tool": "Dataset Integrity Auditor",
        "tool_version": __version__,
        "findings": findings,
    }


def load_baseline(path: Path) -> dict[str, dict[str, Any]]:
    path = path.expanduser()
    if not path.is_file():
        raise AuditInputError(f"Arquivo de baseline não encontrado: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise AuditInputError(f"Não foi possível ler o baseline {path}: {exc}") from exc

    if not isinstance(data, dict):
        raise AuditInputError("O baseline deve ser um objeto JSON.")
    if data.get("schema_version") != BASELINE_SCHEMA_VERSION:
        raise AuditInputError(
            f"Baseline com schema_version não suportado: {data.get('schema_version')!r}."
        )
    raw_findings = data.get("findings")
    if not isinstance(raw_findings, list):
        raise AuditInputError("O baseline precisa de uma lista 'findings'.")

    baseline: dict[str, dict[str, Any]] = {}
    for item in raw_findings:
        if not isinstance(item, dict) or not isinstance(item.get("fingerprint"), str):
            raise AuditInputError("Cada achado do baseline precisa de um fingerprint.")
        fingerprint = item["fingerprint"]
        if fingerprint in baseline:
            raise AuditInputError(f"Fingerprint duplicado no baseline: {fingerprint}")
        baseline[fingerprint] = item
    return baseline


def apply_baseline(
    report: dict[str, Any], baseline: dict[str, dict[str, Any]] | None
) -> dict[str, Any]:
    """Marca achados conhecidos sem removê-los do relatório."""

    current: set[str] = set()
    known = 0
    new = 0
    for finding in report["findings"]:
        fingerprint = finding["fingerprint"]
        current.add(fingerprint)
        is_known = baseline is not None and fingerprint in baseline
        finding["known_in_baseline"] = is_known
        if baseline is not None:
            if is_known:
                known += 1
            else:
                new += 1

    resolved = []
    if baseline is not None:
        resolved = [baseline[key] for key in sorted(set(baseline) - current)]

    report["baseline"] = {
        "used": baseline is not None,
        "known_findings": known,
        "new_findings": new if baseline is not None else len(report["findings"]),
        "resolved_findings": len(resolved),
        "resolved": resolved,
    }
    report["summary"]["known_findings"] = known
    report["summary"]["new_findings"] = report["baseline"]["new_findings"]
    report["summary"]["resolved_findings"] = len(resolved)
    return report
