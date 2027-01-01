"""Comparação entre dois relatórios ou baselines de auditoria.

A pergunta que isto responde é simples: o que mudou desde a última vez?
Achado novo, achado resolvido e achado que continua lá, identificados pelo
mesmo fingerprint do baseline. Relatório completo também traz a diferença
das métricas do resumo.
"""

from __future__ import annotations

import csv
import html
import io
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ._version import __version__
from .audit import AuditInputError, finding_fingerprint

COMPARISON_SCHEMA_VERSION = "1.0"


def load_snapshot(path: Path) -> dict[str, Any]:
    """Lê um relatório JSON da ferramenta ou um baseline."""

    path = path.expanduser()
    if not path.is_file():
        raise AuditInputError(f"Arquivo de comparação não encontrado: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise AuditInputError(f"Não foi possível ler {path}: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("findings"), list):
        raise AuditInputError(
            f"{path.name} não parece um relatório nem um baseline: "
            "falta a lista 'findings'."
        )
    tool = data.get("tool")
    if tool is not None and tool != "Dataset Integrity Auditor":
        raise AuditInputError(f"{path.name} foi gerado por outra ferramenta: {tool!r}.")

    findings: dict[str, dict[str, Any]] = {}
    for item in data["findings"]:
        if not isinstance(item, dict):
            raise AuditInputError(f"{path.name}: cada achado deve ser um objeto.")
        finding = {
            "severity": item.get("severity"),
            "kind": item.get("kind"),
            "message": item.get("message", ""),
            "paths": item.get("paths", []),
            "details": item.get("details", {}),
        }
        if finding["severity"] not in {"critical", "warning"} or not finding["kind"]:
            raise AuditInputError(
                f"{path.name}: achado sem severity/kind válido não dá para comparar."
            )
        # Relatório completo traz detalhes: recalcular normaliza fingerprints
        # antigos que incluíam cluster_id ordinal. Baseline não traz
        # detalhes, então usa o fingerprint gravado.
        fingerprint = (
            finding_fingerprint(finding)
            if item.get("details")
            else item.get("fingerprint") or finding_fingerprint(finding)
        )
        if not isinstance(fingerprint, str) or not fingerprint:
            raise AuditInputError(f"{path.name}: fingerprint inválido.")
        if fingerprint in findings:
            raise AuditInputError(f"{path.name}: fingerprint duplicado {fingerprint}.")
        finding["fingerprint"] = fingerprint
        findings[fingerprint] = finding

    is_baseline = "summary" not in data
    return {
        "name": path.name,
        "kind": "baseline" if is_baseline else "report",
        "schema_version": data.get("schema_version"),
        "tool_version": data.get("tool_version"),
        "generated_at": data.get("generated_at"),
        "findings": findings,
        "summary": data.get("summary") if isinstance(data.get("summary"), dict) else {},
    }


def _sorted_findings(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    order = {"critical": 0, "warning": 1}
    return sorted(
        findings,
        key=lambda item: (
            order.get(str(item.get("severity")), 2),
            str(item.get("kind")),
            str(item.get("fingerprint")),
        ),
    )


def _counts(findings: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "total": len(findings),
        "critical": sum(1 for item in findings if item["severity"] == "critical"),
        "warning": sum(1 for item in findings if item["severity"] == "warning"),
        "by_kind": dict(sorted(Counter(str(item["kind"]) for item in findings).items())),
    }


def compare_snapshots(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    old_findings: dict[str, dict[str, Any]] = old["findings"]
    new_findings: dict[str, dict[str, Any]] = new["findings"]
    added = _sorted_findings(
        [new_findings[key] for key in new_findings.keys() - old_findings.keys()]
    )
    resolved = _sorted_findings(
        [old_findings[key] for key in old_findings.keys() - new_findings.keys()]
    )
    unchanged = _sorted_findings(
        [new_findings[key] for key in new_findings.keys() & old_findings.keys()]
    )

    metric_deltas: dict[str, dict[str, Any]] = {}
    for key in sorted(set(old["summary"]) | set(new["summary"])):
        before = old["summary"].get(key)
        after = new["summary"].get(key)
        if isinstance(before, bool) or isinstance(after, bool):
            continue
        if isinstance(before, int | float) and isinstance(after, int | float):
            if before != after:
                metric_deltas[key] = {
                    "before": before,
                    "after": after,
                    "delta": round(after - before, 4),
                }

    return {
        "schema_version": COMPARISON_SCHEMA_VERSION,
        "tool": "Dataset Integrity Auditor",
        "tool_version": __version__,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "old": {key: old[key] for key in ("name", "kind", "schema_version", "tool_version")},
        "new": {key: new[key] for key in ("name", "kind", "schema_version", "tool_version")},
        "summary": {
            "added": _counts(added),
            "resolved": _counts(resolved),
            "unchanged": _counts(unchanged),
            "net_change": len(added) - len(resolved),
        },
        "added": added,
        "resolved": resolved,
        "unchanged": unchanged,
        "metric_deltas": metric_deltas,
    }


def compare_files(old_path: Path, new_path: Path) -> dict[str, Any]:
    return compare_snapshots(load_snapshot(old_path), load_snapshot(new_path))


def render_comparison_text(comparison: dict[str, Any]) -> str:
    summary = comparison["summary"]
    lines = [
        f"Comparação: {comparison['old']['name']} -> {comparison['new']['name']}",
        (
            f"Novos: {summary['added']['total']} "
            f"({summary['added']['critical']} críticos, {summary['added']['warning']} alertas) · "
            f"Resolvidos: {summary['resolved']['total']} · "
            f"Continuam: {summary['unchanged']['total']}"
        ),
    ]
    for title, key in (("Novos", "added"), ("Resolvidos", "resolved")):
        if comparison[key]:
            lines.append(f"\n{title}:")
            for finding in comparison[key]:
                paths = ", ".join(finding["paths"]) or "sem caminho"
                lines.append(
                    f"- [{finding['severity']}] {finding['kind']}: "
                    f"{finding['message']} ({paths})"
                )
    if comparison["metric_deltas"]:
        lines.append("\nMétricas que mudaram:")
        for key, delta in comparison["metric_deltas"].items():
            lines.append(f"- {key}: {delta['before']} -> {delta['after']} ({delta['delta']:+})")
    return "\n".join(lines) + "\n"


def render_comparison_csv(comparison: dict[str, Any]) -> str:
    output = io.StringIO(newline="")
    writer = csv.DictWriter(
        output,
        fieldnames=["change", "severity", "kind", "message", "paths", "fingerprint"],
        lineterminator="\n",
    )
    writer.writeheader()
    for change in ("added", "resolved", "unchanged"):
        for finding in comparison[change]:
            writer.writerow(
                {
                    "change": change,
                    "severity": finding["severity"],
                    "kind": finding["kind"],
                    "message": finding["message"],
                    "paths": ";".join(finding["paths"]),
                    "fingerprint": finding["fingerprint"],
                }
            )
    return output.getvalue()


def render_comparison_html(comparison: dict[str, Any]) -> str:
    def esc(value: Any) -> str:
        return html.escape(str(value), quote=True)

    def section(title: str, findings: list[dict[str, Any]], empty: str) -> str:
        if not findings:
            return f"<h2>{esc(title)}</h2><p class='ok'>{esc(empty)}</p>"
        blocks = []
        for finding in findings:
            paths = "".join(f"<li><code>{esc(path)}</code></li>" for path in finding["paths"])
            blocks.append(
                "<article class='finding'>"
                f"<div><span class='badge {esc(finding['severity'])}'>"
                f"{'Crítico' if finding['severity'] == 'critical' else 'Alerta'}</span> "
                f"<code>{esc(finding['kind'])}</code></div>"
                f"<p>{esc(finding['message'])}</p>"
                + (f"<ul>{paths}</ul>" if paths else "")
                + "</article>"
            )
        return f"<h2>{esc(title)} ({len(findings)})</h2>" + "".join(blocks)

    summary = comparison["summary"]
    deltas = "".join(
        f"<tr><td><code>{esc(key)}</code></td><td>{esc(value['before'])}</td>"
        f"<td>{esc(value['after'])}</td><td>{esc(value['delta'])}</td></tr>"
        for key, value in comparison["metric_deltas"].items()
    )
    deltas_html = (
        "<h2>Métricas que mudaram</h2><table><thead><tr><th>Métrica</th><th>Antes</th>"
        f"<th>Depois</th><th>Diferença</th></tr></thead><tbody>{deltas}</tbody></table>"
        if deltas
        else ""
    )
    return f"""<!doctype html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Dataset Integrity Auditor — comparação</title>
<style>
body {{ margin:0; font-family:ui-sans-serif,system-ui,sans-serif; color:#17202a; background:#f7f9fa; }}
main {{ max-width:980px; margin:0 auto; padding:40px 24px 64px; }}
.cards {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:12px; margin:24px 0; }}
.card,.finding {{ background:white; border:1px solid #d5dbdb; border-radius:16px; padding:16px 18px; }}
.card strong {{ display:block; font-size:2rem; }}
.finding {{ margin:12px 0; }}
.badge {{ border-radius:999px; padding:3px 9px; font-size:.78rem; font-weight:700; }}
.badge.critical {{ background:#fdedec; color:#b03a2e; }}
.badge.warning {{ background:#fef9e7; color:#9a6b00; }}
.ok {{ background:#eafaf1; color:#1e8449; border:1px solid #a9dfbf; padding:16px; border-radius:16px; }}
table {{ width:100%; border-collapse:collapse; background:white; }}
th,td {{ text-align:left; padding:10px 12px; border-bottom:1px solid #d5dbdb; }}
code {{ overflow-wrap:anywhere; }}
</style>
</head>
<body><main>
<h1>Comparação de auditorias</h1>
<p><code>{esc(comparison["old"]["name"])}</code> → <code>{esc(comparison["new"]["name"])}</code></p>
<div class="cards">
<section class="card"><strong>{summary["added"]["total"]}</strong>Novos</section>
<section class="card"><strong>{summary["resolved"]["total"]}</strong>Resolvidos</section>
<section class="card"><strong>{summary["unchanged"]["total"]}</strong>Continuam</section>
<section class="card"><strong>{summary["net_change"]:+d}</strong>Saldo</section>
</div>
{section("Achados novos", comparison["added"], "Nenhum achado novo.")}
{section("Achados resolvidos", comparison["resolved"], "Nenhum achado resolvido.")}
{section("Achados que continuam", comparison["unchanged"], "Nenhum achado em comum.")}
{deltas_html}
</main></body></html>
"""
