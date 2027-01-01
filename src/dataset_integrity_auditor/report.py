"""Renderização dos relatórios HTML, CSV e SARIF."""

from __future__ import annotations

import csv
import html
import io
import json
from typing import Any
from urllib.parse import quote


def _esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def _badge(severity: str) -> str:
    label = "Crítico" if severity == "critical" else "Alerta"
    return f'<span class="badge {severity}">{label}</span>'


def _path_list(paths: list[str]) -> str:
    if not paths:
        return ""
    items = "".join(f"<li><code>{_esc(path)}</code></li>" for path in paths)
    return f"<ul class='paths'>{items}</ul>"


def render_html(report: dict[str, Any]) -> str:
    summary = report["summary"]
    findings = report["findings"]
    splits = report["splits"]

    cards = [
        ("Imagens", summary["total_images"]),
        ("Válidas", summary["valid_images"]),
        ("Corrompidas", summary["corrupt_images"]),
        ("Vazamentos exatos", summary["exact_leakage_groups"]),
        ("Vazamentos visuais", summary["visual_leakage_groups"]),
        ("Achados críticos", summary["critical_findings"]),
        ("Alertas", summary["warning_findings"]),
    ]
    cards_html = "".join(
        f"<section class='card'><strong>{_esc(value)}</strong><span>{_esc(label)}</span></section>"
        for label, value in cards
    )

    split_rows = []
    for split, data in splits.items():
        classes = ", ".join(
            f"{class_name}: {count}" for class_name, count in data["classes"].items()
        )
        ratio = data["imbalance_ratio"]
        ratio_text = f"{ratio:.2f}x" if isinstance(ratio, int | float) else "—"
        proportion = data.get("proportion")
        expected = data.get("expected_proportion")
        if isinstance(proportion, int | float):
            proportion_text = f"{proportion:.1%}"
            if isinstance(expected, int | float):
                proportion_text += f" (esperado {expected:.1%})"
        else:
            proportion_text = "—"
        split_rows.append(
            "<tr>"
            f"<td><code>{_esc(split)}</code></td>"
            f"<td>{_esc(data['total_images'])}</td>"
            f"<td>{_esc(data['valid_images'])}</td>"
            f"<td>{_esc(data['corrupt_images'])}</td>"
            f"<td>{_esc(classes)}</td>"
            f"<td>{_esc(ratio_text)}</td>"
            f"<td>{_esc(proportion_text)}</td>"
            "</tr>"
        )

    if findings:
        finding_rows = []
        for finding in findings:
            finding_rows.append(
                "<article class='finding'>"
                f"<div>{_badge(finding['severity'])} <code>{_esc(finding['kind'])}</code>"
                + (" <span class='badge known'>Conhecido</span>" if finding.get("known_in_baseline") else "")
                + "</div>"
                f"<p>{_esc(finding['message'])}</p>"
                f"{_path_list(finding['paths'])}"
                "</article>"
            )
        findings_html = "".join(finding_rows)
    else:
        findings_html = (
            "<p class='ok'>Nenhum achado. O dataset passou nas verificações configuradas.</p>"
        )

    pair_note = ""
    if summary.get("visual_duplicate_pairs_truncated"):
        pair_note = (
            "<p class='meta'>Lista de pares amostrada para o relatório: "
            f"{_esc(summary.get('visual_duplicate_pairs_reported'))} de "
            f"{_esc(summary.get('visual_duplicate_pairs_total'))} pares. "
            "Grupos, clusters e achados usam todos os pares.</p>"
        )

    clusters = report.get("visual_duplicate_clusters", [])
    if clusters:
        cluster_blocks = []
        for cluster in clusters:
            members = "".join(
                "<li>"
                f"<code>{_esc(member['path'])}</code> "
                f"({_esc(member['split'])} / {_esc(member['class_name'])})"
                "</li>"
                for member in cluster["members"]
            )
            scope = (
                "cruza splits: " + ", ".join(cluster["splits"])
                if cluster["cross_split"]
                else "dentro de " + ", ".join(cluster["splits"])
            )
            cluster_blocks.append(
                "<article class='finding'>"
                f"<div><code>{_esc(cluster['id'])}</code> · {_esc(cluster['count'])} imagens · {_esc(scope)}</div>"
                f"<p>Representante: <code>{_esc(cluster['representative'])}</code> · "
                f"pares próximos: {_esc(cluster['pair_count'])} "
                f"(dHash {_esc(cluster.get('dhash_pair_count', cluster['pair_count']))}, "
                f"robusto {_esc(cluster.get('robust_pair_count', 0))}) · "
                f"distância mín/máx: {_esc(cluster['min_distance'])}/{_esc(cluster['max_distance'])}</p>"
                f"<ul class='paths'>{members}</ul>"
                "</article>"
            )
        clusters_html = "".join(cluster_blocks)
    else:
        clusters_html = "<p class='ok'>Nenhum cluster de duplicatas visuais no limiar configurado.</p>"

    class_rows = []
    for class_name, data in report.get("class_quality", {}).items():
        splits_text = ", ".join(f"{k}: {v}" for k, v in data["splits"].items())
        width = data["width"]
        height = data["height"]
        size_text = (
            f"{width['min']}–{width['max']} × {height['min']}–{height['max']}"
            if width["min"] is not None
            else "—"
        )
        class_rows.append(
            "<tr>"
            f"<td>{_esc(class_name)}</td><td>{_esc(data['valid_images'])}/{_esc(data['total_images'])}</td>"
            f"<td>{_esc(data['corrupt_images'])}</td><td>{_esc(splits_text)}</td>"
            f"<td>{_esc(size_text)}</td><td>{_esc(data['near_blank_images'])}</td>"
            f"<td>{_esc(data['near_solid_images'])}</td>"
            f"<td>{_esc(data['extreme_resolution_images'])}</td>"
            f"<td>{_esc(data.get('blurry_images', 0))}</td>"
            f"<td>{_esc(data['leakage_images'])}</td></tr>"
        )
    class_quality_html = (
        "<table><thead><tr><th>Classe</th><th>Válidas/total</th><th>Corrompidas</th>"
        "<th>Por split</th><th>Largura × altura (px)</th><th>Quase brancas</th>"
        "<th>Quase sólidas</th><th>Resolução extrema</th><th>Borradas</th><th>Em vazamento</th></tr></thead>"
        f"<tbody>{''.join(class_rows)}</tbody></table>"
        if class_rows
        else "<p class='ok'>Sem classes para resumir.</p>"
    )

    config_json = _esc(json.dumps(report["config"], ensure_ascii=False, indent=2))

    return f"""<!doctype html>
<html lang="pt-BR">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Dataset Integrity Auditor — relatório</title>
<style>
:root {{ color-scheme: light; --ink:#17202a; --muted:#5d6d7e; --line:#d5dbdb; --red:#b03a2e; --amber:#9a6b00; --green:#1e8449; --bg:#f7f9fa; }}
* {{ box-sizing: border-box; }}
body {{ margin:0; font-family: Inter, ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; color:var(--ink); background:var(--bg); }}
main {{ max-width:1120px; margin:0 auto; padding:40px 24px 64px; }}
h1 {{ margin:0 0 8px; font-size:clamp(2rem, 5vw, 3.4rem); letter-spacing:-.04em; }}
h2 {{ margin-top:36px; }}
.lead {{ color:var(--muted); max-width:780px; line-height:1.6; }}
.meta {{ color:var(--muted); font-size:.92rem; overflow-wrap:anywhere; }}
.cards {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(140px,1fr)); gap:12px; margin:28px 0; }}
.card {{ background:white; border:1px solid var(--line); border-radius:16px; padding:18px; }}
.card strong {{ display:block; font-size:2rem; line-height:1; }}
.card span {{ color:var(--muted); font-size:.9rem; }}
table {{ width:100%; border-collapse:collapse; background:white; border:1px solid var(--line); border-radius:16px; overflow:hidden; }}
th, td {{ text-align:left; padding:12px 14px; border-bottom:1px solid var(--line); vertical-align:top; }}
th {{ background:#eef2f3; }}
.finding {{ background:white; border:1px solid var(--line); border-radius:16px; padding:16px 18px; margin:12px 0; }}
.finding p {{ margin:10px 0 0; line-height:1.5; }}
.badge {{ display:inline-block; border-radius:999px; padding:3px 9px; font-size:.78rem; font-weight:700; }}
.badge.critical {{ background:#fdedec; color:var(--red); }}
.badge.warning {{ background:#fef9e7; color:var(--amber); }}
.badge.known {{ background:#eaf2f8; color:#21618c; }}
.paths {{ margin:10px 0 0; padding-left:20px; color:var(--muted); overflow-wrap:anywhere; }}
.ok {{ background:#eafaf1; color:var(--green); border:1px solid #a9dfbf; padding:16px; border-radius:16px; }}
pre {{ background:#17202a; color:#ecf0f1; padding:16px; border-radius:16px; overflow:auto; }}
footer {{ color:var(--muted); margin-top:40px; font-size:.9rem; line-height:1.6; }}
</style>
</head>
<body>
<main>
  <h1>Dataset Integrity Auditor</h1>
  <p class="lead">Relatório local de integridade do dataset: imagens corrompidas, duplicatas exatas e visuais, vazamento entre splits e desbalanceamento por classe.</p>
  <p class="meta">Dataset: <code>{_esc(report["dataset_root"])}</code><br>Gerado em: {_esc(report["generated_at"])}</p>

  <div class="cards">{cards_html}</div>

  <h2>Splits e classes</h2>
  <table>
    <thead><tr><th>Split</th><th>Total</th><th>Válidas</th><th>Corrompidas</th><th>Classes válidas</th><th>Desbalanceamento</th><th>Proporção</th></tr></thead>
    <tbody>{"".join(split_rows)}</tbody>
  </table>

  <h2>Qualidade por classe</h2>
  {class_quality_html}

  <h2>Clusters de duplicatas visuais</h2>
  {pair_note}
  {clusters_html}

  <h2>Achados</h2>
  {findings_html}

  <h2>Configuração</h2>
  <pre>{config_json}</pre>

  <footer>
    Duplicata visual usa dHash e hash robusto multivista e é probabilística: imagens parecidas podem ser legítimas, e recorte/rotação fora das vistas calibradas pode escapar.
    Este relatório não prova que o dataset está semanticamente correto; ele verifica integridade estrutural e vazamento detectável por hash.
  </footer>
</main>
</body>
</html>
"""


def render_csv(report: dict[str, Any]) -> str:
    """Uma linha por achado, para planilha e automação simples."""

    output = io.StringIO(newline="")
    writer = csv.DictWriter(
        output,
        fieldnames=[
            "severity",
            "kind",
            "message",
            "paths",
            "fingerprint",
            "known_in_baseline",
            "details_json",
        ],
        lineterminator="\n",
    )
    writer.writeheader()
    for finding in report["findings"]:
        writer.writerow(
            {
                "severity": finding["severity"],
                "kind": finding["kind"],
                "message": finding["message"],
                "paths": ";".join(finding["paths"]),
                "fingerprint": finding.get("fingerprint", ""),
                "known_in_baseline": str(
                    bool(finding.get("known_in_baseline", False))
                ).lower(),
                "details_json": json.dumps(
                    finding.get("details", {}),
                    ensure_ascii=False,
                    sort_keys=True,
                    allow_nan=False,
                ),
            }
        )
    return output.getvalue()


_RULE_TEXT = {
    "corrupt_image": ("Imagem corrompida ou ilegível", "Arquivo de imagem que não pôde ser decodificado."),
    "exact_duplicate": ("Duplicata exata", "Mesmo conteúdo byte a byte dentro de um split."),
    "exact_leakage": ("Vazamento exato entre splits", "Mesma imagem em splits diferentes."),
    "visual_duplicate": ("Duplicata visual provável", "Imagens quase idênticas dentro de um split, por dHash ou hash robusto."),
    "visual_leakage": ("Possível vazamento visual entre splits", "Imagens quase idênticas em splits diferentes, por dHash ou hash robusto."),
    "missing_class": ("Classe ausente em split", "Split sem imagem válida de uma classe presente no dataset."),
    "class_imbalance": ("Desbalanceamento de classes", "Razão entre maior e menor classe acima do limiar."),
    "split_proportion_mismatch": ("Proporção de split fora do esperado", "Participação do split nas imagens válidas fora da tolerância configurada."),
    "missing_file": ("Arquivo do manifesto ausente", "Imagem listada no manifesto que não existe no disco."),
    "near_blank_image": ("Imagem quase em branco", "Imagem com fração de pixels quase brancos acima do limiar."),
    "near_solid_image": ("Imagem quase sólida", "Imagem sem variação útil de brilho."),
    "extreme_resolution": ("Resolução extrema", "Imagem abaixo do tamanho mínimo, acima do máximo ou com proporção extrema."),
    "blurry_image": ("Imagem possivelmente borrada", "Nitidez por energia de gradiente abaixo do limiar configurado."),
}


def render_sarif(report: dict[str, Any]) -> str:
    """SARIF 2.1.0 para code scanning (GitHub e afins).

    Um resultado por achado. Achado sem caminho próprio (classe ausente,
    desbalanceamento, proporção) aponta para o diretório do split; os
    caminhos completos ficam em properties.
    """

    findings = report["findings"]
    kinds = sorted({finding["kind"] for finding in findings})
    rules = []
    for kind in kinds:
        name, description = _RULE_TEXT.get(kind, (kind, kind))
        rules.append(
            {
                "id": kind,
                "name": "".join(part.capitalize() for part in kind.split("_")),
                "shortDescription": {"text": name},
                "fullDescription": {"text": description},
                "defaultConfiguration": {
                    "level": "error"
                    if any(
                        f["kind"] == kind and f["severity"] == "critical"
                        for f in findings
                    )
                    else "warning"
                },
            }
        )

    results = []
    for finding in findings:
        paths = list(finding.get("paths", []))
        details = finding.get("details", {})
        if paths:
            uri = paths[0]
        elif details.get("split"):
            uri = f"{details['split']}/"
        else:
            uri = "."
        result: dict[str, Any] = {
            "ruleId": finding["kind"],
            "level": "error" if finding["severity"] == "critical" else "warning",
            "message": {"text": finding["message"]},
            "locations": [
                {
                    "physicalLocation": {
                        "artifactLocation": {
                            "uri": quote(uri, safe="/")
                        },
                    }
                }
            ],
            "partialFingerprints": {
                "datasetIntegrityAuditor/v1": finding.get("fingerprint", "")
            },
            "properties": {
                "severity": finding["severity"],
                "paths": paths,
                "known_in_baseline": bool(finding.get("known_in_baseline", False)),
                "details": details,
            },
        }
        if finding.get("known_in_baseline"):
            result["suppressions"] = [
                {
                    "kind": "external",
                    "status": "accepted",
                    "justification": "Achado conhecido registrado na baseline.",
                }
            ]
        results.append(result)

    sarif = {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "Dataset Integrity Auditor",
                        "version": report.get("tool_version", ""),
                        "informationUri": "https://github.com/MuriloRip/dataset-integrity-auditor",
                        "rules": rules,
                    }
                },
                "results": results,
            }
        ],
    }
    return json.dumps(sarif, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
