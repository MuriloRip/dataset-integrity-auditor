"""Testes da v5: exportações, borrão, comparação e limite de pares."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

from dataset_integrity_auditor.audit import (
    AuditInputError,
    audit_dataset,
    sample_duplicate_pairs,
)
from dataset_integrity_auditor.cli import main
from dataset_integrity_auditor.compare import compare_files, load_snapshot
from dataset_integrity_auditor.config import load_config
from dataset_integrity_auditor.manifest import load_manifest, manifest_format
from dataset_integrity_auditor.report import render_html, render_sarif


def patterned(path: Path, seed: int = 1, size: tuple[int, int] = (128, 128)) -> Image.Image:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = Image.new("RGB", size, (40 + seed * 19 % 100, 110, 160))
    draw = ImageDraw.Draw(image)
    for index in range(8):
        x = (seed * 13 + index * 17) % max(1, size[0] - 30)
        y = (seed * 23 + index * 11) % max(1, size[1] - 30)
        draw.ellipse((x, y, x + 28, y + 28), fill=(245, 190, 60))
    draw.rectangle((4, size[1] - 18, size[0] - 4, size[1] - 6), fill=(250, 250, 250))
    image.save(path, format="PNG")
    return image


class ExportManifestTests(unittest.TestCase):
    def make_images(self, root: Path) -> None:
        patterned(root / "train" / "gatos" / "a.png", seed=1)
        patterned(root / "test" / "cachorros" / "b.png", seed=2)

    def test_coco_with_category_and_split_from_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_images(root)
            manifest = root / "annotations.json"
            manifest.write_text(
                json.dumps(
                    {
                        "images": [
                            {"id": 1, "file_name": "train/gatos/a.png"},
                            {"id": 2, "file_name": "test/cachorros/b.png"},
                        ],
                        "annotations": [
                            {"id": 10, "image_id": 1, "category_id": 7},
                            {"id": 11, "image_id": 2, "category_id": 8},
                        ],
                        "categories": [
                            {"id": 7, "name": "gatos"},
                            {"id": 8, "name": "cachorros"},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            entries = load_manifest(manifest)
            self.assertEqual(
                [(e.split, e.class_name) for e in entries],
                [("train", "gatos"), ("test", "cachorros")],
            )
            self.assertEqual(manifest_format(manifest), "coco-json")
            report = audit_dataset(manifest)
            self.assertEqual(report["input"]["format"], "coco-json")

    def test_coco_multi_label_and_unknown_split_are_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_images(root)
            manifest = root / "annotations.json"
            manifest.write_text(
                json.dumps(
                    {
                        "images": [{"id": 1, "file_name": "a.png"}],
                        "annotations": [
                            {"image_id": 1, "category_id": 1},
                            {"image_id": 1, "category_id": 2},
                        ],
                        "categories": [
                            {"id": 1, "name": "gatos"},
                            {"id": 2, "name": "cachorros"},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(AuditInputError, "mais de uma categoria"):
                load_manifest(manifest)

            manifest.write_text(
                json.dumps(
                    {
                        "images": [{"id": 1, "file_name": "a.png"}],
                        "annotations": [{"image_id": 1, "category_id": 1}],
                        "categories": [{"id": 1, "name": "gatos"}],
                    }
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(AuditInputError, "não dá para saber o split"):
                load_manifest(manifest)

    def test_manifest_default_split_for_separate_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            patterned(root / "a.png", seed=5)
            manifest = root / "instances_train.json"
            manifest.write_text(
                json.dumps(
                    {
                        "images": [{"id": 1, "file_name": "a.png"}],
                        "annotations": [{"image_id": 1, "category_id": 1}],
                        "categories": [{"id": 1, "name": "gatos"}],
                    }
                ),
                encoding="utf-8",
            )
            entries = load_manifest(manifest, default_split="training")
            self.assertEqual(entries[0].split, "train")
            report = audit_dataset(manifest, manifest_default_split="train")
            self.assertEqual(report["splits"]["train"]["valid_images"], 1)
            conflict = root / "conflict.csv"
            conflict.write_text(
                "path,split,class\na.png,train,gatos\n", encoding="utf-8"
            )
            with self.assertRaisesRegex(AuditInputError, "conflita"):
                load_manifest(conflict, default_split="test")

    def test_jsonl_nested_image_and_label_aliases(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_images(root)
            manifest = root / "dataset.jsonl"
            manifest.write_text(
                json.dumps(
                    {
                        "image": {"path": "train/gatos/a.png"},
                        "subset": "training",
                        "label": "gatos",
                    }
                )
                + "\n"
                + json.dumps(
                    {"file_name": "test/cachorros/b.png", "category": "cachorros"}
                )
                + "\n",
                encoding="utf-8",
            )
            report = audit_dataset(manifest)
            self.assertEqual(report["input"]["format"], "jsonl")
            self.assertEqual(report["summary"]["total_images"], 2)

    def test_label_studio_and_remote_refusal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_images(root)
            manifest = root / "label-studio.json"
            manifest.write_text(
                json.dumps(
                    [
                        {
                            "data": {"image": "train/gatos/a.png", "split": "train"},
                            "annotations": [
                                {"result": [{"value": {"choices": ["gatos"]}}]}
                            ],
                        },
                        {
                            "data": {"image": "test/cachorros/b.png"},
                            "annotations": [
                                {"result": [{"value": {"choices": ["cachorros"]}}]}
                            ],
                        },
                    ]
                ),
                encoding="utf-8",
            )
            self.assertEqual(manifest_format(manifest), "label-studio-json")
            self.assertEqual(len(load_manifest(manifest)), 2)

            manifest.write_text(
                json.dumps(
                    [
                        {
                            "data": {"image": "https://example.invalid/a.png"},
                            "annotations": [],
                        }
                    ]
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(AuditInputError, "caminho remoto"):
                load_manifest(manifest)

    def test_cvat_xml_subset_and_label(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self.make_images(root)
            manifest = root / "annotations.xml"
            manifest.write_text(
                """<annotations>
  <image id="0" name="train/gatos/a.png" subset="train">
    <tag label="gatos"/>
  </image>
  <image id="1" name="test/cachorros/b.png">
    <box label="cachorros" xtl="1" ytl="1" xbr="10" ybr="10"/>
  </image>
</annotations>
""",
                encoding="utf-8",
            )
            entries = load_manifest(manifest)
            self.assertEqual([entry.split for entry in entries], ["train", "test"])
            self.assertEqual(manifest_format(manifest), "cvat-xml")


class BlurTests(unittest.TestCase):
    def make_dataset(self, root: Path) -> None:
        sharp = patterned(root / "train" / "gatos" / "nitida.png", seed=3)
        blurred_path = root / "train" / "gatos" / "borrada.png"
        sharp.filter(ImageFilter.GaussianBlur(radius=5)).save(blurred_path)
        solid = root / "test" / "gatos" / "solida.png"
        solid.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (128, 128), (90, 90, 90)).save(solid)
        patterned(root / "test" / "cachorros" / "normal.png", seed=9)

    def test_blurry_image_alert_and_metrics(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "dataset"
            self.make_dataset(root)
            report = audit_dataset(root)
            blurry = [f for f in report["findings"] if f["kind"] == "blurry_image"]
            self.assertEqual(len(blurry), 1)
            self.assertEqual(blurry[0]["paths"], ["train/gatos/borrada.png"])
            self.assertEqual(report["summary"]["blurry_images"], 1)
            self.assertEqual(report["class_quality"]["gatos"]["blurry_images"], 1)
            scores = {image["path"]: image["sharpness_score"] for image in report["images"]}
            self.assertGreater(
                scores["train/gatos/nitida.png"], scores["train/gatos/borrada.png"]
            )
            self.assertIn("Borradas", render_html(report))
            sarif = json.loads(render_sarif(report))
            self.assertIn(
                "blurry_image", {r["ruleId"] for r in sarif["runs"][0]["results"]}
            )

    def test_blur_threshold_rule_and_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "dataset"
            self.make_dataset(root)
            relaxed = audit_dataset(root, blur_threshold=0)
            self.assertEqual(relaxed["summary"]["blurry_images"], 0)
            disabled = audit_dataset(root, rules={"blur": False})
            self.assertNotIn("blurry_image", {f["kind"] for f in disabled["findings"]})
            self.assertEqual(disabled["summary"]["blurry_images"], 1)

            config_path = Path(tmp) / "audit.toml"
            config_path.write_text(
                "blur_threshold = 4.5\nmax_reported_duplicate_pairs = 25\n\n"
                "[rules]\nblur = false\n",
                encoding="utf-8",
            )
            config = load_config(config_path)
            self.assertEqual(config.blur_threshold, 4.5)
            self.assertEqual(config.max_reported_duplicate_pairs, 25)
            self.assertFalse(config.rules["blur"])

    def test_invalid_blur_and_pair_limits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "dataset"
            patterned(root / "train" / "gatos" / "a.png")
            for kwargs in (
                {"blur_threshold": -1},
                {"blur_threshold": float("nan")},
                {"max_reported_duplicate_pairs": -1},
                {"max_reported_duplicate_pairs": True},
            ):
                with self.assertRaises(AuditInputError):
                    audit_dataset(root, **kwargs)  # type: ignore[arg-type]


class PairSamplingTests(unittest.TestCase):
    def test_sample_is_deterministic_and_spread(self) -> None:
        pairs = [{"left": str(index), "right": str(index + 1)} for index in range(101)]
        sampled = sample_duplicate_pairs(pairs, 5)
        self.assertEqual([pair["left"] for pair in sampled], ["0", "25", "50", "75", "100"])
        self.assertEqual(sample_duplicate_pairs(pairs, 0), pairs)
        self.assertEqual(sample_duplicate_pairs(pairs, 1), pairs[:1])

    def test_report_caps_pairs_without_hiding_groups_or_findings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "dataset"
            base = patterned(root / "train" / "gatos" / "base.png", seed=4)
            for index in range(8):
                path = root / "train" / "gatos" / f"parecida-{index}.png"
                base.point(lambda value, delta=index: min(255, value + delta)).save(path)
            report = audit_dataset(root, max_reported_duplicate_pairs=5)
            self.assertGreater(report["summary"]["visual_duplicate_pairs_total"], 5)
            self.assertEqual(report["summary"]["visual_duplicate_pairs_reported"], 5)
            self.assertTrue(report["summary"]["visual_duplicate_pairs_truncated"])
            self.assertEqual(len(report["visual_duplicate_pairs"]), 5)
            self.assertEqual(len(report["visual_duplicate_groups"]), 1)
            self.assertIn("visual_duplicate", {f["kind"] for f in report["findings"]})
            self.assertIn("Lista de pares amostrada", render_html(report))

            unlimited = audit_dataset(root, max_reported_duplicate_pairs=0)
            self.assertFalse(unlimited["summary"]["visual_duplicate_pairs_truncated"])
            self.assertEqual(
                len(unlimited["visual_duplicate_pairs"]),
                unlimited["summary"]["visual_duplicate_pairs_total"],
            )


class CompareTests(unittest.TestCase):
    def write_snapshot(
        self, path: Path, findings: list[dict[str, object]], summary: dict[str, object]
    ) -> None:
        path.write_text(
            json.dumps(
                {
                    "schema_version": "5.0",
                    "tool": "Dataset Integrity Auditor",
                    "tool_version": "5.0.0",
                    "summary": summary,
                    "findings": findings,
                }
            ),
            encoding="utf-8",
        )

    def finding(self, kind: str, severity: str, path: str) -> dict[str, object]:
        return {
            "severity": severity,
            "kind": kind,
            "message": f"{kind} em {path}",
            "paths": [path],
            "details": {},
        }

    def test_compare_reports_added_resolved_unchanged_and_metrics(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = root / "old.json"
            new = root / "new.json"
            kept = self.finding("blurry_image", "warning", "train/a.png")
            self.write_snapshot(
                old,
                [kept, self.finding("corrupt_image", "critical", "test/b.png")],
                {"total_images": 10, "critical_findings": 1},
            )
            self.write_snapshot(
                new,
                [kept, self.finding("visual_leakage", "critical", "test/c.png")],
                {"total_images": 12, "critical_findings": 1},
            )
            comparison = compare_files(old, new)
            self.assertEqual(comparison["summary"]["added"]["total"], 1)
            self.assertEqual(comparison["summary"]["resolved"]["total"], 1)
            self.assertEqual(comparison["summary"]["unchanged"]["total"], 1)
            self.assertEqual(comparison["metric_deltas"]["total_images"]["delta"], 2)

            out_json = root / "comparison.json"
            out_html = root / "comparison.html"
            out_csv = root / "comparison.csv"
            self.assertEqual(
                main(
                    [
                        "compare",
                        str(old),
                        str(new),
                        "--json",
                        str(out_json),
                        "--html",
                        str(out_html),
                        "--csv",
                        str(out_csv),
                    ]
                ),
                1,
            )
            self.assertTrue(out_json.is_file())
            self.assertIn("Achados novos", out_html.read_text(encoding="utf-8"))
            self.assertIn("added,critical,visual_leakage", out_csv.read_text(encoding="utf-8"))
            self.assertEqual(
                main(["compare", str(old), str(new), "--fail-on-added", "warning"]), 0
            )

    def test_compare_baseline_against_report_and_invalid_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            baseline = root / "baseline.json"
            baseline.write_text(
                json.dumps(
                    {
                        "schema_version": "1.0",
                        "tool": "Dataset Integrity Auditor",
                        "findings": [
                            {
                                "fingerprint": "abc",
                                "severity": "warning",
                                "kind": "blurry_image",
                                "paths": ["train/a.png"],
                                "message": "borrada",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            snapshot = load_snapshot(baseline)
            self.assertEqual(snapshot["kind"], "baseline")
            comparison = compare_files(baseline, baseline)
            self.assertEqual(comparison["summary"]["unchanged"]["total"], 1)
            self.assertEqual(main(["compare", str(baseline), str(baseline)]), 0)

            invalid = root / "invalid.json"
            invalid.write_text('{"findings": [{"severity": "info"}]}', encoding="utf-8")
            self.assertEqual(main(["compare", str(baseline), str(invalid)]), 2)
            self.assertEqual(
                main(["compare", str(baseline), str(baseline), "--json", str(baseline)]),
                2,
            )


if __name__ == "__main__":
    unittest.main()
