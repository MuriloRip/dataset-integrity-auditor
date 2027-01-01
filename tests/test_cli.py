from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from dataset_integrity_auditor.cli import main


def make_image(path: Path, color: tuple[int, int, int], seed: int = 1) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", (64, 64), color)
    draw = ImageDraw.Draw(image)
    draw.ellipse((seed, seed, seed + 28, seed + 28), fill=(255, 255, 255))
    image.save(path, format="PNG")


class CliTests(unittest.TestCase):
    def test_exit_0_and_reports_for_clean_dataset(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "dataset"
            make_image(root / "train" / "gatos" / "gato.png", (20, 90, 150), seed=1)
            make_image(root / "train" / "cachorros" / "cachorro.png", (150, 90, 30), seed=20)
            json_path = Path(temp) / "report.json"
            html_path = Path(temp) / "report.html"

            code = main([str(root), "--json", str(json_path), "--html", str(html_path)])

            self.assertEqual(code, 0)
            report = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(report["summary"]["total_findings"], 0)
            self.assertIn("Dataset Integrity Auditor", html_path.read_text(encoding="utf-8"))

    def test_exit_1_when_findings_exist(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "dataset"
            make_image(root / "train" / "gatos" / "gato.png", (20, 90, 150), seed=1)
            corrupt = root / "train" / "gatos" / "quebrada.png"
            corrupt.write_bytes(b"quebrada")
            json_path = Path(temp) / "report.json"
            html_path = Path(temp) / "report.html"

            code = main([str(root), "--json", str(json_path), "--html", str(html_path)])

            self.assertEqual(code, 1)
            report = json.loads(json_path.read_text(encoding="utf-8"))
            self.assertEqual(report["summary"]["corrupt_images"], 1)

    def test_exit_2_for_missing_dataset(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            code = main([str(Path(temp) / "nao-existe")])
            self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
