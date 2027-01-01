"""Testes da v4: manifesto, qualidade de imagem e relatório por classe."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from dataset_integrity_auditor.audit import AuditInputError, audit_dataset
from dataset_integrity_auditor.cli import main
from dataset_integrity_auditor.config import load_config
from dataset_integrity_auditor.manifest import load_manifest
from dataset_integrity_auditor.report import render_html, render_sarif


def patterned(path: Path, size: tuple[int, int] = (96, 96), seed: int = 1) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", size, (30 + seed * 17 % 120, 90, 150))
    draw = ImageDraw.Draw(image)
    draw.rectangle((2, 2, max(3, size[0] // 2), max(3, size[1] // 2)), fill=(240, 180, 60))
    draw.ellipse(
        (size[0] // 3, size[1] // 3, size[0] - 3, size[1] - 3), fill=(245, 245, 245)
    )
    image.save(path, format="PNG")


class ManifestTests(unittest.TestCase):
    def test_csv_manifest_with_aliases_and_semicolon(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            patterned(root / "imgs" / "a.png", seed=1)
            patterned(root / "imgs" / "b.png", seed=2)
            manifest = root / "splits.csv"
            manifest.write_text(
                "arquivo;conjunto;classe\n"
                "imgs/a.png;training;gatos\n"
                "imgs/b.png;testing;cachorros\n",
                encoding="utf-8",
            )
            report = audit_dataset(manifest)
            self.assertEqual(report["input"]["type"], "manifest")
            self.assertEqual(report["summary"]["total_images"], 2)
            self.assertEqual(report["splits"]["train"]["directory"], "(manifesto)")
            self.assertEqual(report["class_quality"]["gatos"]["splits"]["train"], 1)

    def test_json_manifest_object_and_missing_file_finding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            patterned(root / "a.png", seed=3)
            manifest = root / "splits.json"
            manifest.write_text(
                json.dumps(
                    {
                        "images": [
                            {"path": "a.png", "split": "train", "label": "gatos"},
                            {"path": "sumiu.png", "split": "test", "label": "gatos"},
                        ]
                    }
                ),
                encoding="utf-8",
            )
            report = audit_dataset(root, manifest_path=manifest)
            self.assertEqual(report["summary"]["missing_files"], 1)
            missing = [f for f in report["findings"] if f["kind"] == "missing_file"]
            self.assertEqual(len(missing), 1)
            self.assertEqual(missing[0]["severity"], "critical")
            sarif = json.loads(render_sarif(report))
            self.assertIn(
                "missing_file",
                {r["ruleId"] for r in sarif["runs"][0]["results"]},
            )

    def test_manifest_conflicts_and_bad_rows_are_input_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            patterned(root / "a.png")
            cases = [
                "path,split,class\na.png,train,gatos\na.png,test,gatos\n",
                "path,split,class\na.png,train,gatos\na.png,train,gatos\n",
                "path,split,class\na.png,treino,gatos\n",
                "path,split,class\na.txt,train,gatos\n",
                "path,split,class\n,train,gatos\n",
                "path,split,class\n",
            ]
            for text in cases:
                manifest = root / "m.csv"
                manifest.write_text(text, encoding="utf-8")
                with self.assertRaises(AuditInputError):
                    load_manifest(manifest)

    def test_cli_manifest_and_output_protection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            patterned(root / "a.png")
            manifest = root / "m.csv"
            manifest.write_text("path,split,class\na.png,train,gatos\n", encoding="utf-8")
            out = root / "report.json"
            self.assertEqual(
                main([str(manifest), "--json", str(out), "--no-html"]), 0
            )
            self.assertTrue(out.is_file())
            # Saída não pode sobrescrever o manifesto.
            self.assertEqual(
                main([str(manifest), "--json", str(manifest), "--no-html"]), 2
            )


class QualityTests(unittest.TestCase):
    def make_quality_dataset(self, root: Path) -> None:
        patterned(root / "train" / "gatos" / "normal.png", seed=5)
        for relative, color in (
            ("train/gatos/branco.png", (255, 255, 255)),
            ("train/cachorros/preto.png", (30, 30, 30)),
        ):
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            Image.new("RGB", (96, 96), color).save(path)
        patterned(root / "test" / "gatos" / "mini.png", size=(16, 16), seed=6)
        patterned(root / "test" / "cachorros" / "faixa.png", size=(320, 16), seed=7)
        patterned(root / "test" / "cachorros" / "normal.png", seed=8)

    def test_blank_solid_and_extreme_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "dataset"
            self.make_quality_dataset(root)
            report = audit_dataset(root)
            kinds = {}
            for finding in report["findings"]:
                kinds.setdefault(finding["kind"], []).append(finding)
            self.assertEqual(len(kinds["near_blank_image"]), 1)
            self.assertEqual(len(kinds["near_solid_image"]), 1)
            self.assertEqual(len(kinds["extreme_resolution"]), 2)
            self.assertEqual(report["summary"]["near_blank_images"], 1)
            self.assertEqual(report["summary"]["extreme_resolution_images"], 2)
            gatos = report["class_quality"]["gatos"]
            self.assertEqual(gatos["near_blank_images"], 1)
            self.assertEqual(gatos["width"]["min"], 16)
            self.assertEqual(gatos["splits"], {"train": 2, "test": 1})
            html = render_html(report)
            self.assertIn("Qualidade por classe", html)
            self.assertIn("near_blank_image", html)

    def test_thresholds_and_rules_are_configurable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "dataset"
            self.make_quality_dataset(root)
            relaxed = audit_dataset(
                root,
                min_image_dimension=8,
                max_aspect_ratio=30,
                rules={"image_quality": False},
            )
            kinds = {f["kind"] for f in relaxed["findings"]}
            self.assertNotIn("near_blank_image", kinds)
            self.assertNotIn("extreme_resolution", kinds)
            # Contagem estrutural continua no relatório mesmo com regra desligada.
            self.assertEqual(relaxed["summary"]["near_blank_images"], 1)

            config_path = Path(tmp) / "audit.toml"
            config_path.write_text(
                "blank_white_ratio = 0.9\nsolid_stddev = 4.0\n"
                "min_image_dimension = 8\nmax_image_dimension = 4096\n"
                "max_aspect_ratio = 30.0\n\n[rules]\nresolution = false\n",
                encoding="utf-8",
            )
            config = load_config(config_path)
            self.assertEqual(config.min_image_dimension, 8)
            self.assertFalse(config.rules["resolution"])

    def test_invalid_quality_thresholds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "dataset"
            patterned(root / "train" / "gatos" / "a.png")
            for kwargs in (
                {"blank_white_ratio": 0},
                {"blank_white_ratio": 1.5},
                {"solid_stddev": -1},
                {"min_image_dimension": 0},
                {"min_image_dimension": 100, "max_image_dimension": 50},
                {"max_aspect_ratio": 0.5},
            ):
                with self.assertRaises(AuditInputError):
                    audit_dataset(root, **kwargs)  # type: ignore[arg-type]

    def test_transparent_png_counts_as_blank(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "dataset"
            path = root / "train" / "gatos" / "transparente.png"
            path.parent.mkdir(parents=True)
            Image.new("RGBA", (64, 64), (0, 0, 0, 0)).save(path)
            report = audit_dataset(root)
            self.assertEqual(report["summary"]["near_blank_images"], 1)


if __name__ == "__main__":
    unittest.main()
