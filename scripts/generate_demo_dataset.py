#!/usr/bin/env python3
"""Gera um dataset sintético pequeno, determinístico e sem baixar dados.

O dataset contém de propósito:
- vazamento exato entre train e test;
- duplicata visual entre validation e test;
- cópia recortada e girada entre validation e test, para o hash robusto;
- uma imagem corrompida;
- desbalanceamento e classe ausente em um split;
- imagem quase em branco, borrada, miniatura abaixo do mínimo e faixa
  com proporção extrema;
- manifestos CSV, JSONL e COCO equivalentes às pastas.
"""

from __future__ import annotations

import argparse
import csv
import json
import shutil
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter


def make_image(
    path: Path, base: tuple[int, int, int], accent: tuple[int, int, int], seed: int
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", (96, 96), base)
    draw = ImageDraw.Draw(image)
    for index in range(6):
        x = (seed * 13 + index * 17) % 72
        y = (seed * 19 + index * 11) % 72
        draw.ellipse((x, y, x + 24, y + 24), fill=accent)
    draw.rectangle((8, 72, 88, 84), fill=(245, 245, 245))
    image.save(path, format="PNG")


def brighten(source: Path, destination: Path, delta: int = 8) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(source) as image:
        rgb = image.convert("RGB")
        brightened = rgb.point(lambda value: min(255, value + delta))
        brightened.save(destination, format="PNG")


MARKER = ".dataset-integrity-demo"


def generate(output: Path, force: bool = False) -> None:
    output = output.expanduser()
    if output.exists():
        if not output.is_dir():
            raise SystemExit(f"A saída já existe e não é um diretório: {output}")
        if not force:
            raise SystemExit(f"O diretório já existe: {output}. Use --force para recriar.")
        resolved = output.resolve()
        protected = {Path(resolved.anchor), Path.home().resolve(), Path.cwd().resolve()}
        if resolved in protected or not (output / MARKER).is_file():
            raise SystemExit(
                "--force só recria um diretório gerado por este script "
                f"(marcador {MARKER} ausente ou caminho protegido): {output}"
            )
        shutil.rmtree(output)

    # Train: muitos gatos, poucos cachorros.
    for index in range(6):
        make_image(
            output / "train" / "gatos" / f"gato-{index:02d}.png",
            (32 + index * 8, 96, 160),
            (240, 180, 64),
            seed=index + 1,
        )
    make_image(
        output / "train" / "cachorros" / "cachorro-00.png", (96, 64, 32), (240, 240, 240), 20
    )

    # Validation usa o alias aceito pela ferramenta.
    make_image(output / "validation" / "gatos" / "gato-val.png", (40, 140, 90), (250, 220, 90), 31)
    make_image(
        output / "validation" / "cachorros" / "cachorro-val.png",
        (120, 72, 140),
        (90, 220, 250),
        32,
    )

    # Test: vazamento exato do train e duplicata visual da validation.
    (output / "test" / "gatos").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(
        output / "train" / "gatos" / "gato-00.png",
        output / "test" / "gatos" / "gato-vazado.png",
    )
    brighten(
        output / "validation" / "cachorros" / "cachorro-val.png",
        output / "test" / "cachorros" / "cachorro-quase-igual.png",
    )
    make_image(
        output / "test" / "cachorros" / "cachorro-test.png", (70, 70, 70), (255, 120, 120), 41
    )

    # Qualidade: branco, miniatura e faixa extrema.
    blank = output / "train" / "gatos" / "branco.png"
    Image.new("RGB", (96, 96), (255, 255, 255)).save(blank, format="PNG")
    tiny = output / "validation" / "cachorros" / "miniatura.png"
    tiny_image = Image.new("RGB", (16, 16), (20, 80, 160))
    ImageDraw.Draw(tiny_image).rectangle((2, 2, 13, 13), outline=(255, 200, 40), width=2)
    tiny_image.save(tiny, format="PNG")
    strip = output / "test" / "cachorros" / "faixa.png"
    strip_image = Image.new("RGB", (320, 16), (40, 40, 40))
    strip_draw = ImageDraw.Draw(strip_image)
    for x in range(0, 320, 32):
        strip_draw.rectangle((x, 0, x + 15, 15), fill=(240, 120, 40))
    strip_image.save(strip, format="PNG")

    # Recorte central de 80% girado 90 graus e gravado nos pixels: o dHash
    # perde, o hash robusto multivista encontra.
    cropped_rotated = output / "test" / "gatos" / "gato-recortado-girado.png"
    with Image.open(output / "validation" / "gatos" / "gato-val.png") as image:
        rgb = image.convert("RGB")
        side = round(min(rgb.size) * 0.8)
        offset = (min(rgb.size) - side) // 2
        rgb.crop((offset, offset, offset + side, offset + side)).transpose(
            Image.Transpose.ROTATE_90
        ).save(cropped_rotated, format="PNG")

    blurred = output / "validation" / "gatos" / "borrada.png"
    with Image.open(output / "validation" / "gatos" / "gato-val.png") as image:
        image.convert("RGB").filter(ImageFilter.GaussianBlur(radius=8)).save(
            blurred, format="PNG"
        )

    # Corrompida: extensão de imagem, conteúdo inválido.
    corrupt = output / "test" / "gatos" / "quebrada.png"
    corrupt.write_bytes(b"isto nao e uma imagem PNG valida")
    (output / MARKER).write_text("dataset sintético gerado\n", encoding="utf-8")

    # Manifesto equivalente: mesmos splits/classes sem depender das pastas.
    rows = []
    for split_dir, split in (("train", "train"), ("validation", "val"), ("test", "test")):
        for path in sorted((output / split_dir).rglob("*.png")):
            rows.append(
                {
                    "path": path.relative_to(output).as_posix(),
                    "split": split,
                    "class": path.parent.name,
                }
            )
    with (output / "manifest.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["path", "split", "class"])
        writer.writeheader()
        writer.writerows(rows)
    with (output / "manifest.jsonl").open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")

    categories = [
        {"id": index, "name": name}
        for index, name in enumerate(sorted({row["class"] for row in rows}), start=1)
    ]
    category_ids = {category["name"]: category["id"] for category in categories}
    coco = {
        "images": [
            {"id": index, "file_name": row["path"], "split": row["split"]}
            for index, row in enumerate(rows, start=1)
        ],
        "annotations": [
            {
                "id": index,
                "image_id": index,
                "category_id": category_ids[row["class"]],
            }
            for index, row in enumerate(rows, start=1)
        ],
        "categories": categories,
    }
    (output / "annotations.coco.json").write_text(
        json.dumps(coco, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Gera o dataset sintético de demonstração.")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("examples/synthetic-dataset"),
        help="Diretório de saída (padrão: examples/synthetic-dataset).",
    )
    parser.add_argument(
        "--force", action="store_true", help="Recria o diretório se ele já existir."
    )
    args = parser.parse_args()
    generate(args.output, force=args.force)
    print(f"Dataset sintético gerado em: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
