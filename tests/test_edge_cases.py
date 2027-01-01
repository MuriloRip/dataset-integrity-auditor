from __future__ import annotations

import contextlib
import io
import json
import math
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image, ImageDraw

from dataset_integrity_auditor import __version__
from dataset_integrity_auditor.audit import AuditInputError, audit_dataset
from dataset_integrity_auditor.cli import main


def make_image(path: Path, color: tuple[int, int, int], seed: int = 1) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", (64, 64), color)
    draw = ImageDraw.Draw(image)
    draw.ellipse((seed, seed, seed + 28, seed + 28), fill=(255, 255, 255))
    draw.rectangle((4, 48, 60, 56), fill=(20, 20, 20))
    image.save(path, format="PNG")


class EdgeCaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name) / "dataset"
        self.root.mkdir()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_rejects_non_finite_imbalance_ratio(self) -> None:
        make_image(self.root / "train" / "gatos" / "gato.png", (20, 90, 150))
        for value in (math.nan, math.inf, -math.inf, 0.5):
            with self.subTest(value=value), self.assertRaises(AuditInputError):
                audit_dataset(self.root, imbalance_ratio=value)

    def test_rejects_duplicate_split_aliases(self) -> None:
        make_image(self.root / "train" / "gatos" / "a.png", (20, 90, 150))
        make_image(self.root / "training" / "gatos" / "b.png", (30, 90, 150), seed=8)
        with self.assertRaisesRegex(AuditInputError, "Split duplicado"):
            audit_dataset(self.root)

    def test_rejects_dataset_without_supported_images(self) -> None:
        split = self.root / "train" / "gatos"
        split.mkdir(parents=True)
        (split / "leiame.txt").write_text("sem imagem", encoding="utf-8")
        with self.assertRaisesRegex(AuditInputError, "Nenhuma imagem suportada"):
            audit_dataset(self.root)

    def test_counts_ignored_files_and_accepts_uppercase_extension(self) -> None:
        make_image(self.root / "train" / "gatos" / "GATO.PNG", (20, 90, 150))
        (self.root / "train" / "gatos" / "notas.txt").write_text("x", encoding="utf-8")
        (self.root / "solto.txt").write_text("fora dos splits", encoding="utf-8")

        report = audit_dataset(self.root)

        self.assertEqual(report["summary"]["total_images"], 1)
        self.assertEqual(report["summary"]["ignored_files"], 1)

    def test_image_directly_in_split_has_no_class(self) -> None:
        make_image(self.root / "train" / "solto.png", (20, 90, 150))
        report = audit_dataset(self.root)
        self.assertEqual(report["images"][0]["class_name"], "(sem classe)")

    def test_exact_duplicate_inside_one_split_is_warning_not_leakage(self) -> None:
        source = self.root / "train" / "gatos" / "a.png"
        make_image(source, (20, 90, 150))
        shutil.copyfile(source, self.root / "train" / "gatos" / "b.png")

        report = audit_dataset(self.root)

        self.assertEqual(report["summary"]["exact_leakage_groups"], 0)
        self.assertIn("exact_duplicate", {f["kind"] for f in report["findings"]})

    def test_report_does_not_leak_absolute_dataset_path(self) -> None:
        make_image(self.root / "train" / "gatos" / "ok.png", (20, 90, 150))
        corrupt = self.root / "train" / "gatos" / "quebrada.png"
        corrupt.write_bytes(b"quebrada")

        report = audit_dataset(self.root)
        serialized = json.dumps(report, ensure_ascii=False)

        self.assertEqual(report["dataset_root"], "dataset")
        self.assertNotIn(str(self.root), serialized)

    def test_oversized_image_is_reported_instead_of_crashing(self) -> None:
        make_image(self.root / "train" / "gatos" / "grande.png", (20, 90, 150))
        with mock.patch.object(Image, "MAX_IMAGE_PIXELS", 10):
            report = audit_dataset(self.root)
        self.assertEqual(report["summary"]["corrupt_images"], 1)
        self.assertIn("DecompressionBombError", report["corrupt_images"][0]["error"])

    def test_cli_refuses_report_inside_dataset(self) -> None:
        make_image(self.root / "train" / "gatos" / "gato.png", (20, 90, 150))
        code = main(
            [
                str(self.root),
                "--json",
                str(self.root / "train" / "gatos" / "relatorio.json"),
                "--no-html",
            ]
        )
        self.assertEqual(code, 2)
        self.assertFalse((self.root / "train" / "gatos" / "relatorio.json").exists())

    def test_cli_refuses_same_path_for_json_and_html(self) -> None:
        make_image(self.root / "train" / "gatos" / "gato.png", (20, 90, 150))
        output = Path(self.temp_dir.name) / "relatorio.out"
        code = main([str(self.root), "--json", str(output), "--html", str(output)])
        self.assertEqual(code, 2)
        self.assertFalse(output.exists())

    def test_cli_no_reports_and_version(self) -> None:
        make_image(self.root / "train" / "gatos" / "gato.png", (20, 90, 150))
        self.assertEqual(main([str(self.root), "--no-json", "--no-html"]), 0)

        output = io.StringIO()
        with contextlib.redirect_stdout(output), self.assertRaises(SystemExit) as raised:
            main(["--version"])
        self.assertEqual(raised.exception.code, 0)
        self.assertIn(__version__, output.getvalue())

    def test_html_escapes_class_names(self) -> None:
        make_image(self.root / "train" / "<script>" / "gato.png", (20, 90, 150))
        html_path = Path(self.temp_dir.name) / "report.html"
        code = main([str(self.root), "--no-json", "--html", str(html_path)])
        self.assertEqual(code, 0)
        html = html_path.read_text(encoding="utf-8")
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn("<script>", html)


if __name__ == "__main__":
    unittest.main()
