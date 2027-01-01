"""Testes da v3: EXIF, clusters visuais, SARIF e proporção dos splits."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from dataset_integrity_auditor.audit import AuditInputError, audit_dataset
from dataset_integrity_auditor.cli import main, parse_expected_splits
from dataset_integrity_auditor.config import load_config
from dataset_integrity_auditor.report import render_html, render_sarif


def make_image(path: Path, seed: int = 1) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", (96, 64), (30 + seed * 20, 90, 150))
    draw = ImageDraw.Draw(image)
    draw.rectangle((4, 4, 40, 30), fill=(240, 180, 60))
    draw.ellipse((50, 20, 90, 60), fill=(240, 240, 240))
    for index in range(8):
        if seed >> index & 1:
            x = index * 12
            draw.rectangle((x, 0, x + 6, 64), fill=(10, 10, 10))
    image.save(path, format="PNG")


def make_dataset(root: Path, counts: dict[str, int]) -> None:
    seed = 0
    for split, count in counts.items():
        for index in range(count):
            seed += 1
            make_image(root / split / "gatos" / f"img-{index:02d}.png", seed)


class ExifOrientationTests(unittest.TestCase):
    def test_rotated_exif_photo_matches_upright_copy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "dataset"
            upright_dir = root / "train" / "gatos"
            upright_dir.mkdir(parents=True)
            upright = Image.new("RGB", (96, 64), (40, 90, 150))
            draw = ImageDraw.Draw(upright)
            draw.rectangle((4, 4, 40, 30), fill=(240, 180, 60))
            draw.ellipse((50, 20, 90, 60), fill=(240, 240, 240))
            upright.save(upright_dir / "em-pe.jpg", format="JPEG", quality=95)

            # Mesma foto gravada girada, com a orientação só no EXIF (6 =
            # girar 90° no sentido horário para exibir).
            rotated = upright.transpose(Image.Transpose.ROTATE_90)
            exif = Image.Exif()
            exif[274] = 6
            test_dir = root / "test" / "gatos"
            test_dir.mkdir(parents=True)
            rotated.save(
                test_dir / "girada.jpg", format="JPEG", quality=95, exif=exif
            )

            report = audit_dataset(root)
            by_path = {img["path"]: img for img in report["images"]}
            rotated_record = by_path["test/gatos/girada.jpg"]
            self.assertEqual(rotated_record["exif_orientation"], 6)
            self.assertTrue(rotated_record["orientation_applied"])
            self.assertEqual(
                (rotated_record["width"], rotated_record["height"]), (96, 64)
            )
            kinds = {finding["kind"] for finding in report["findings"]}
            self.assertIn("visual_leakage", kinds)


class VisualClusterTests(unittest.TestCase):
    def test_cluster_is_readable_and_keeps_groups(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "dataset"
            make_image(root / "train" / "gatos" / "a.png", 1)
            # Cópias com brilho levemente diferente: mesmo cluster visual.
            for split, name, delta in (
                ("train", "b.png", 6),
                ("test", "c.png", 12),
            ):
                dest = root / split / "gatos" / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                with Image.open(root / "train" / "gatos" / "a.png") as image:
                    image.convert("RGB").point(
                        lambda value, delta=delta: min(255, value + delta)
                    ).save(dest, format="PNG")

            report = audit_dataset(root)
            self.assertEqual(report["summary"]["visual_duplicate_clusters"], 1)
            self.assertEqual(len(report["visual_duplicate_groups"]), 1)
            cluster = report["visual_duplicate_clusters"][0]
            self.assertEqual(cluster["id"], "cluster-001")
            self.assertEqual(cluster["count"], 3)
            self.assertTrue(cluster["cross_split"])
            self.assertEqual(cluster["pair_count"], 3)
            self.assertIn(cluster["representative"], cluster["paths"])
            self.assertEqual(len(cluster["members"]), 3)
            self.assertLessEqual(cluster["min_distance"], cluster["max_distance"])

            leakage = [
                f for f in report["findings"] if f["kind"] == "visual_leakage"
            ]
            self.assertEqual(len(leakage), 1)
            self.assertEqual(leakage[0]["details"]["cluster_id"], "cluster-001")

            html = render_html(report)
            self.assertIn("Clusters de duplicatas visuais", html)
            self.assertIn("cluster-001", html)
            self.assertIn(cluster["representative"], html)


class SarifTests(unittest.TestCase):
    def test_sarif_structure_and_levels(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "dataset"
            make_dataset(root, {"train": 2, "test": 1})
            corrupt = root / "test" / "gatos" / "quebrada.png"
            corrupt.write_bytes(b"nao e imagem")
            report = audit_dataset(
                root,
                expected_split_proportions={"train": 0.5, "test": 0.5},
                split_proportion_tolerance=0.01,
            )
            sarif = json.loads(render_sarif(report))
            self.assertEqual(sarif["version"], "2.1.0")
            run = sarif["runs"][0]
            self.assertEqual(
                run["tool"]["driver"]["name"], "Dataset Integrity Auditor"
            )
            self.assertEqual(run["tool"]["driver"]["version"], "6.0.0")
            rule_ids = {rule["id"] for rule in run["tool"]["driver"]["rules"]}
            results = run["results"]
            self.assertEqual(len(results), len(report["findings"]))
            for result in results:
                self.assertIn(result["ruleId"], rule_ids)
                self.assertIn(result["level"], {"error", "warning"})
                uri = result["locations"][0]["physicalLocation"][
                    "artifactLocation"
                ]["uri"]
                self.assertTrue(uri)
                self.assertNotIn(tmp, uri)
            corrupt_results = [
                r for r in results if r["ruleId"] == "corrupt_image"
            ]
            self.assertEqual(corrupt_results[0]["level"], "error")
            proportion_results = [
                r for r in results if r["ruleId"] == "split_proportion_mismatch"
            ]
            self.assertEqual(len(proportion_results), 2)
            self.assertEqual(proportion_results[0]["level"], "warning")

    def test_cli_writes_sarif(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "dataset"
            make_dataset(root, {"train": 1})
            sarif_path = Path(tmp) / "audit.sarif"
            code = main(
                [
                    str(root),
                    "--no-json",
                    "--no-html",
                    "--sarif",
                    str(sarif_path),
                ]
            )
            self.assertEqual(code, 0)
            sarif = json.loads(sarif_path.read_text(encoding="utf-8"))
            self.assertEqual(sarif["runs"][0]["results"], [])


class SplitProportionTests(unittest.TestCase):
    def test_mismatch_warns_and_summary_shows_proportions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "dataset"
            make_dataset(root, {"train": 8, "val": 1, "test": 1})
            report = audit_dataset(
                root,
                expected_split_proportions={
                    "train": 0.7,
                    "val": 0.15,
                    "test": 0.15,
                },
                split_proportion_tolerance=0.05,
            )
            self.assertEqual(report["splits"]["train"]["proportion"], 0.8)
            self.assertEqual(
                report["splits"]["train"]["expected_proportion"], 0.7
            )
            mismatches = [
                f
                for f in report["findings"]
                if f["kind"] == "split_proportion_mismatch"
            ]
            self.assertEqual(
                {f["details"]["split"] for f in mismatches}, {"train"}
            )

    def test_within_tolerance_and_missing_split(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "dataset"
            make_dataset(root, {"train": 7, "test": 3})
            ok = audit_dataset(
                root,
                expected_split_proportions={"train": 0.7, "test": 0.3},
            )
            self.assertFalse(
                any(
                    f["kind"] == "split_proportion_mismatch"
                    for f in ok["findings"]
                )
            )
            missing = audit_dataset(
                root,
                expected_split_proportions={
                    "train": 0.6,
                    "val": 0.2,
                    "test": 0.2,
                },
                split_proportion_tolerance=0.05,
            )
            splits_flagged = {
                f["details"]["split"]
                for f in missing["findings"]
                if f["kind"] == "split_proportion_mismatch"
            }
            self.assertIn("val", splits_flagged)

    def test_rule_can_disable_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "dataset"
            make_dataset(root, {"train": 9, "test": 1})
            report = audit_dataset(
                root,
                expected_split_proportions={"train": 0.5, "test": 0.5},
                rules={"split_proportions": False},
            )
            self.assertFalse(
                any(
                    f["kind"] == "split_proportion_mismatch"
                    for f in report["findings"]
                )
            )
            # A proporção continua visível no relatório.
            self.assertEqual(report["splits"]["train"]["proportion"], 0.9)

    def test_invalid_proportions_are_input_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "dataset"
            make_dataset(root, {"train": 1})
            for expected in (
                {"train": 0.5, "test": 0.4},
                {"treino": 1.0},
                {"train": 1.5},
                {"train": float("nan")},
                {},
            ):
                with self.assertRaises(AuditInputError):
                    audit_dataset(root, expected_split_proportions=expected)
            with self.assertRaises(AuditInputError):
                audit_dataset(
                    root,
                    expected_split_proportions={"train": 1.0},
                    split_proportion_tolerance=2.0,
                )

    def test_config_and_cli_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "audit.toml"
            config_path.write_text(
                "split_proportion_tolerance = 0.1\n\n"
                "[expected_split_proportions]\n"
                "train = 0.7\nval = 0.15\ntest = 0.15\n\n"
                "[rules]\nvisual_duplicates = false\nleakage = false\n",
                encoding="utf-8",
            )
            config = load_config(config_path)
            self.assertEqual(
                config.expected_split_proportions,
                {"train": 0.7, "val": 0.15, "test": 0.15},
            )
            self.assertEqual(config.split_proportion_tolerance, 0.1)

            root = Path(tmp) / "dataset"
            make_dataset(root, {"train": 5, "test": 5})
            report_path = Path(tmp) / "report.json"
            code = main(
                [
                    str(root),
                    "--config",
                    str(config_path),
                    "--expected-splits",
                    "train=0.5,test=0.5",
                    "--json",
                    str(report_path),
                    "--no-html",
                ]
            )
            self.assertEqual(code, 0)
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(
                report["config"]["expected_split_proportions"],
                {"train": 0.5, "test": 0.5},
            )

    def test_parse_expected_splits_errors(self) -> None:
        self.assertIsNone(parse_expected_splits(None))
        self.assertEqual(
            parse_expected_splits("train=0.7, test=0.3"),
            {"train": 0.7, "test": 0.3},
        )
        for raw in ("train", "train=abc", "train=0.5,train=0.5"):
            with self.assertRaises(AuditInputError):
                parse_expected_splits(raw)


if __name__ == "__main__":
    unittest.main()
