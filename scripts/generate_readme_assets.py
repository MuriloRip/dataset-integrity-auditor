#!/usr/bin/env python3
"""Gera as imagens do README a partir do relatório demo versionado."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "docs" / "assets"
REPORT = json.loads((ROOT / "examples" / "demo-report.json").read_text(encoding="utf-8"))

INK = "#17202a"
MUTED = "#5d6d7e"
LINE = "#d5dbdb"
BG = "#f7f9fa"
RED = "#b03a2e"
AMBER = "#9a6b00"

SANS = "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"
SANS_BOLD = "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf"
MONO = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"
MONO_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"


def font(path: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(path, size)


def wrap(draw: ImageDraw.ImageDraw, text: str, fnt: ImageFont.FreeTypeFont, width: int) -> list[str]:
    words, lines, current = text.split(), [], ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if draw.textlength(candidate, font=fnt) <= width:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    return lines


def draw_wrapped(draw, xy, text, fnt, fill, width, leading=1.45):
    x, y = xy
    for line in wrap(draw, text, fnt, width):
        draw.text((x, y), line, font=fnt, fill=fill)
        y += int(fnt.size * leading)
    return y


def rounded(draw, box, radius=16, fill="white", outline=LINE, width=1):
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)


def report_image() -> None:
    img = Image.new("RGB", (1280, 980), BG)
    d = ImageDraw.Draw(img)
    x, width = 72, 1136
    d.text((x, 48), "Dataset Integrity Auditor", font=font(SANS_BOLD, 52), fill=INK)
    y = draw_wrapped(
        d, (x, 122),
        "Relatório local de integridade do dataset: imagens corrompidas, duplicatas exatas e visuais, vazamento entre splits e desbalanceamento por classe.",
        font(SANS, 22), MUTED, 900,
    )
    d.text((x, y + 8), "Dataset: synthetic-dataset", font=font(MONO, 19), fill=MUTED)

    summary = REPORT["summary"]
    cards = [
        (summary["total_images"], "Imagens"),
        (summary["valid_images"], "Válidas"),
        (summary["corrupt_images"], "Corrompidas"),
        (summary["exact_leakage_groups"], "Vazamentos exatos"),
        (summary["visual_leakage_groups"], "Vazamentos visuais"),
        (summary["critical_findings"], "Achados críticos"),
        (summary["warning_findings"], "Alertas"),
    ]
    card_y, gap = 292, 12
    card_w = (width - gap * 6) // 7
    for i, (value, label) in enumerate(cards):
        cx = x + i * (card_w + gap)
        rounded(d, (cx, card_y, cx + card_w, card_y + 112))
        d.text((cx + 18, card_y + 16), str(value), font=font(SANS_BOLD, 38), fill=INK)
        draw_wrapped(d, (cx + 18, card_y + 66), label, font(SANS, 16), MUTED, card_w - 30, 1.25)

    d.text((x, 448), "Splits e classes", font=font(SANS_BOLD, 30), fill=INK)
    table_y = 500
    rounded(d, (x, table_y, x + width, table_y + 190))
    cols = [120, 80, 90, 120, 280, 180, 266]
    headers = ["Split", "Total", "Válidas", "Corrompidas", "Classes válidas", "Desbalanceamento", "Proporção"]
    cx = x
    d.rounded_rectangle((x, table_y, x + width, table_y + 48), radius=16, fill="#eef2f3")
    d.rectangle((x, table_y + 32, x + width, table_y + 48), fill="#eef2f3")
    for col, header in zip(cols, headers):
        d.text((cx + 14, table_y + 12), header, font=font(SANS_BOLD, 16), fill=INK)
        cx += col
    rows = []
    for name in ("train", "val", "test"):
        split = REPORT["splits"][name]
        classes = ", ".join(f"{k}: {v}" for k, v in split["classes"].items())
        rows.append([
            name, str(split["total_images"]), str(split["valid_images"]),
            str(split["corrupt_images"]), classes,
            f"{split['imbalance_ratio']:.2f}x",
            f"{split['proportion'] * 100:.1f}% (esperado {split['expected_proportion'] * 100:.1f}%)",
        ])
    for r, row in enumerate(rows):
        ry = table_y + 48 + r * 47
        if r:
            d.line((x, ry, x + width, ry), fill=LINE)
        cx = x
        for col, value in zip(cols, row):
            d.text((cx + 14, ry + 12), value, font=font(MONO if cx == x else SANS, 16), fill=INK)
            cx += col

    d.text((x, 730), "Achados", font=font(SANS_BOLD, 30), fill=INK)
    finding_y = 782
    for finding in REPORT["findings"][:2]:
        rounded(d, (x, finding_y, x + width, finding_y + 78))
        critical = finding["severity"] == "critical"
        label = "Crítico" if critical else "Alerta"
        badge_fill = "#fdedec" if critical else "#fef9e7"
        badge_ink = RED if critical else AMBER
        d.rounded_rectangle((x + 18, finding_y + 16, x + 104, finding_y + 44), radius=14, fill=badge_fill)
        d.text((x + 31, finding_y + 20), label, font=font(SANS_BOLD, 15), fill=badge_ink)
        d.text((x + 118, finding_y + 18), finding["kind"], font=font(MONO, 17), fill=INK)
        d.text((x + 18, finding_y + 49), finding["message"], font=font(SANS, 17), fill=INK)
        finding_y += 90

    img.save(ASSETS / "relatorio-html.png", optimize=True)


def terminal_image() -> None:
    command = [
        sys.executable, "-m", "dataset_integrity_auditor",
        "examples/synthetic-dataset",
        "--config", "examples/dataset-audit.toml",
        "--json", "examples/demo-report.json",
        "--html", "examples/demo-report.html",
        "--csv", "examples/demo-report.csv",
        "--sarif", "examples/demo-report.sarif",
    ]
    env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
    proc = subprocess.run(command, cwd=ROOT, env=env, text=True, capture_output=True, check=False)
    shown_command = (
        "$ dataset-integrity-auditor examples/synthetic-dataset \\\n"
        "    --config examples/dataset-audit.toml \\\n"
        "    --json examples/demo-report.json \\\n"
        "    --html examples/demo-report.html \\\n"
        "    --csv examples/demo-report.csv \\\n"
        "    --sarif examples/demo-report.sarif"
    )
    output = (proc.stdout + proc.stderr).strip()
    output_lines = []
    for line in output.splitlines():
        output_lines.extend(textwrap.wrap(line, width=92) or [""])
    lines = shown_command.splitlines() + ["", *output_lines, "$ echo $?", str(proc.returncode)]

    img = Image.new("RGB", (1280, 680), "#11161d")
    d = ImageDraw.Draw(img)
    rounded(d, (36, 36, 1244, 644), radius=18, fill="#17202a", outline="#2c3e50")
    for i, color in enumerate(("#e74c3c", "#f1c40f", "#2ecc71")):
        cx = 72 + i * 34
        d.ellipse((cx, 62, cx + 16, 78), fill=color)
    d.text((190, 58), "terminal — dataset sintético de demonstração", font=font(SANS, 18), fill="#aeb6bf")
    d.line((36, 96, 1244, 96), fill="#2c3e50")
    y = 122
    for line in lines:
        color = "#ecf0f1"
        if line.startswith("$"):
            color = "#82e0aa"
        elif "críticos" in line:
            color = "#f5b7b1"
        elif line == "1":
            color = "#f9e79f"
        d.text((72, y), line, font=font(MONO, 20), fill=color)
        y += 34
    img.save(ASSETS / "terminal-demo.png", optimize=True)


def flow_image() -> None:
    img = Image.new("RGB", (1280, 520), "white")
    d = ImageDraw.Draw(img)
    d.text((64, 44), "Como a auditoria funciona", font=font(SANS_BOLD, 38), fill=INK)
    d.text((64, 98), "Tudo roda na máquina local. Nenhuma imagem sai do dataset.", font=font(SANS, 21), fill=MUTED)

    boxes = [
        ("Dataset", "pastas train/val/test\nou manifesto/exportação", "#eaf2f8"),
        ("Auditoria", "SHA-256 + dHash + robusto\nEXIF, qualidade e splits", "#fef9e7"),
        ("Relatórios", "HTML · JSON · CSV · SARIF\nbaseline para CI", "#eafaf1"),
    ]
    box_w, box_h, y = 330, 190, 190
    xs = [64, 475, 886]
    for (title, body, fill), bx in zip(boxes, xs):
        rounded(d, (bx, y, bx + box_w, y + box_h), radius=20, fill=fill)
        d.text((bx + 28, y + 28), title, font=font(SANS_BOLD, 30), fill=INK)
        for i, line in enumerate(body.splitlines()):
            d.text((bx + 28, y + 82 + i * 34), line, font=font(SANS, 21), fill=MUTED)
    for bx in (394, 805):
        d.line((bx + 12, y + 95, bx + 62, y + 95), fill=INK, width=4)
        d.polygon([(bx + 62, y + 95), (bx + 44, y + 84), (bx + 44, y + 106)], fill=INK)

    d.text((64, 430), "Código de saída:  0 sem achado novo  ·  1 achado que reprova  ·  2 erro de entrada", font=font(MONO, 20), fill=INK)
    img.save(ASSETS / "fluxo-auditoria.png", optimize=True)


def main() -> None:
    ASSETS.mkdir(parents=True, exist_ok=True)
    report_image()
    terminal_image()
    flow_image()
    for path in sorted(ASSETS.glob("*.png")):
        print(path.relative_to(ROOT), path.stat().st_size)


if __name__ == "__main__":
    main()
