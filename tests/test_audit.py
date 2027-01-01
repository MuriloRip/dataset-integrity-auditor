from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from dataset_integrity_auditor.audit import AuditInputError, audit_dataset


def make_image(path: Path, color: tuple[int, int, int], seed: int = 1) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", (64, 64), color)
    draw = ImageDraw.Draw(image)
    draw.ellipse((seed, seed, seed + 28, seed + 28), fill=(255, 255, 255))
    draw.rectangle((4, 48, 60, 56), fill=(20, 20, 20))
    image.save(path, format="PNG")


class AuditDatasetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name) / "dataset"
        self.root.mkdir()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_detects_corrupt_image(self) -> None:
        make_image(self.root / "train" / "gatos" / "ok.png", (10, 80, 160))
        corrupt = self.root / "train" / "gatos" / "quebrada.png"
        corrupt.write_bytes(b"nao e imagem")

        report = audit_dataset(self.root)

        self.assertEqual(report["summary"]["corrupt_images"], 1)
        self.assertEqual(report["corrupt_images"][0]["path"], "train/gatos/quebrada.png")
        self.assertIn("corrupt_image", {finding["kind"] for finding in report["findings"]})

    def test_detects_exact_duplicate_and_leakage(self) -> None:
        source = self.root / "train" / "gatos" / "a.png"
        make_image(source, (30, 90, 150), seed=3)
        destination = self.root / "test" / "gatos" / "copia.png"
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)

        report = audit_dataset(self.root)

        self.assertEqual(report["summary"]["exact_duplicate_groups"], 1)
        self.assertEqual(report["summary"]["exact_leakage_groups"], 1)
        self.assertIn("exact_leakage", {finding["kind"] for finding in report["findings"]})

    def test_detects_visual_duplicate_and_leakage(self) -> None:
        source = self.root / "validation" / "cachorros" / "a.png"
        make_image(source, (120, 70, 140), seed=9)
        destination = self.root / "test" / "cachorros" / "quase.png"
        destination.parent.mkdir(parents=True, exist_ok=True)
        with Image.open(source) as image:
            image.convert("RGB").point(lambda value: min(255, value + 6)).save(destination)

        report = audit_dataset(self.root, phash_threshold=5)

        self.assertEqual(report["summary"]["visual_duplicate_groups"], 1)
        self.assertEqual(report["summary"]["visual_leakage_groups"], 1)
        self.assertIn("visual_leakage", {finding["kind"] for finding in report["findings"]})

    def test_counts_imbalance_and_missing_class(self) -> None:
        for index in range(4):
            make_image(
                self.root / "train" / "gatos" / f"gato-{index}.png",
                (20 + index * 30, 90, 150),
                seed=index + 1,
            )
        make_image(self.root / "train" / "cachorros" / "cachorro.png", (150, 90, 30), seed=20)
        make_image(self.root / "test" / "gatos" / "gato-test.png", (40, 140, 90), seed=30)

        report = audit_dataset(self.root, imbalance_ratio=3.0)

        self.assertEqual(report["splits"]["train"]["classes"], {"cachorros": 1, "gatos": 4})
        self.assertEqual(report["splits"]["train"]["imbalance_ratio"], 4.0)
        self.assertEqual(report["splits"]["test"]["missing_classes"], ["cachorros"])
        kinds = {finding["kind"] for finding in report["findings"]}
        self.assertIn("class_imbalance", kinds)
        self.assertIn("missing_class", kinds)

    def test_clean_dataset_has_no_findings(self) -> None:
        make_image(self.root / "train" / "gatos" / "gato.png", (20, 90, 150), seed=1)
        make_image(self.root / "train" / "cachorros" / "cachorro.png", (150, 90, 30), seed=20)
        make_image(self.root / "test" / "gatos" / "gato.png", (40, 140, 90), seed=35)
        make_image(self.root / "test" / "cachorros" / "cachorro.png", (90, 40, 140), seed=45)

        report = audit_dataset(self.root)

        self.assertEqual(report["summary"]["total_findings"], 0)

    def test_rejects_missing_splits(self) -> None:
        with self.assertRaises(AuditInputError):
            audit_dataset(self.root)

    def test_rejects_invalid_threshold(self) -> None:
        make_image(self.root / "train" / "gatos" / "gato.png", (20, 90, 150))
        with self.assertRaises(AuditInputError):
            audit_dataset(self.root, phash_threshold=99)


if __name__ == "__main__":
    unittest.main()
