"""Testes da v6: escala, hash robusto e correções da auditoria externa."""

from __future__ import annotations

import json
import random
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image, ImageDraw

from dataset_integrity_auditor.audit import (
    AuditInputError,
    ImageRecord,
    audit_dataset,
    compute_dhash,
    finding_fingerprint,
    hamming_distance,
    inspect_image,
    serialize_visual_clusters,
    visual_duplicate_analysis,
)
from dataset_integrity_auditor.cli import main
from dataset_integrity_auditor.config import load_config
from dataset_integrity_auditor.manifest import load_manifest
from dataset_integrity_auditor.report import render_sarif


def patterned(path: Path, seed: int) -> Image.Image:
    path.parent.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    image = Image.new(
        "RGB", (256, 256), tuple(rng.randrange(256) for _ in range(3))
    )
    draw = ImageDraw.Draw(image)
    for index in range(18):
        x = rng.randrange(210)
        y = rng.randrange(210)
        width = rng.randrange(15, 70)
        height = rng.randrange(15, 70)
        color = tuple(rng.randrange(256) for _ in range(3))
        shape = draw.ellipse if index % 3 else draw.rectangle
        shape((x, y, x + width, y + height), fill=color)
    image.save(path, format="PNG")
    return image


def record(
    path: str,
    split: str,
    dhash: int,
    sha: str,
) -> ImageRecord:
    return ImageRecord(
        path=path,
        split=split,
        class_name="classe",
        size_bytes=1,
        sha256=sha,
        valid=True,
        width=10,
        height=10,
        dhash=f"{dhash:016x}",
    )


class StreamingClusterTests(unittest.TestCase):
    def test_streaming_stats_match_brute_force(self) -> None:
        records = [
            record("train/a.png", "train", 0b0000, "sha-a"),
            record("train/b.png", "train", 0b0001, "sha-b"),
            record("test/c.png", "test", 0b0011, "sha-c"),
            record("test/d.png", "test", 0b0011, "sha-c"),
            record("val/e.png", "val", 0b0111, "sha-e"),
            record("test/f.png", "test", 0xFFFF_FFFF_FFFF_FFFF, "sha-f"),
        ]
        groups, pairs, stats = visual_duplicate_analysis(
            records, 2, max_reported_pairs=0, robust_enabled=False
        )
        brute = []
        for index, left in enumerate(records):
            for right in records[index + 1 :]:
                distance = hamming_distance(
                    int(str(left.dhash), 16), int(str(right.dhash), 16)
                )
                if distance <= 2 and left.sha256 != right.sha256:
                    brute.append((left, right, distance))

        self.assertEqual(len(groups), 1)
        self.assertEqual(stats["duplicate_pairs_total"], len(brute))
        self.assertEqual(len(pairs), len(brute))
        cluster = serialize_visual_clusters(
            groups, pairs, stats["cluster_stats"]
        )[0]
        self.assertEqual(cluster["pair_count"], len(brute))
        self.assertEqual(
            cluster["cross_split_pair_count"],
            sum(1 for left, right, _ in brute if left.split != right.split),
        )
        distances = [distance for _left, _right, distance in brute]
        self.assertEqual(cluster["min_distance"], min(distances))
        self.assertEqual(cluster["max_distance"], max(distances))
        self.assertAlmostEqual(
            cluster["mean_distance"], sum(distances) / len(distances), places=4
        )
        distance_sum = {item.path: 0 for item in records}
        for left, right, distance in brute:
            distance_sum[left.path] += distance
            distance_sum[right.path] += distance
        expected_representative = min(
            groups[0], key=lambda item: (distance_sum[item.path], item.path)
        )
        self.assertEqual(cluster["representative"], expected_representative.path)
        self.assertEqual(
            cluster["representative_distance_sum"],
            distance_sum[expected_representative.path],
        )

    def test_huge_identical_hash_group_counts_without_listing_all_pairs(self) -> None:
        records = [
            record(
                f"{'train' if index % 2 else 'test'}/img-{index:04d}.png",
                "train" if index % 2 else "test",
                12345,
                f"sha-{index}",
            )
            for index in range(1500)
        ]
        groups, pairs, stats = visual_duplicate_analysis(
            records, 5, max_reported_pairs=5, robust_enabled=False
        )
        self.assertEqual(len(groups), 1)
        self.assertEqual(stats["duplicate_pairs_total"], 1500 * 1499 // 2)
        self.assertEqual(len(pairs), 5)
        self.assertEqual(stats["pairs_materialized"], 5)
        cluster = serialize_visual_clusters(
            groups, pairs, stats["cluster_stats"]
        )[0]
        self.assertEqual(cluster["pair_count"], 1500 * 1499 // 2)
        self.assertEqual(cluster["cross_split_pair_count"], 750 * 750)
        self.assertEqual(cluster["mean_distance"], 0)


class RobustHashTests(unittest.TestCase):
    def test_crop_and_rotation_in_pixels_are_found_and_can_be_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            original = patterned(root / "train" / "gatos" / "a.png", seed=7)
            cropped = original.crop((26, 26, 230, 230)).transpose(
                Image.Transpose.ROTATE_90
            )
            destination = root / "test" / "gatos" / "b.png"
            destination.parent.mkdir(parents=True, exist_ok=True)
            cropped.save(destination, format="PNG")
            patterned(root / "test" / "cachorros" / "c.png", seed=99)

            report = audit_dataset(root)
            self.assertEqual(report["summary"]["robust_duplicate_pairs_total"], 1)
            self.assertEqual(report["summary"]["visual_leakage_groups"], 1)
            robust_pairs = [
                pair
                for pair in report["visual_duplicate_pairs"]
                if pair["method"] == "robust"
            ]
            self.assertEqual(len(robust_pairs), 1)
            self.assertLessEqual(robust_pairs[0]["distance"], 2)

            disabled = audit_dataset(root, robust_visual_hash=False)
            self.assertEqual(disabled["summary"]["robust_duplicate_pairs_total"], 0)
            self.assertEqual(disabled["summary"]["visual_leakage_groups"], 0)
            self.assertTrue(
                all(not image["robust_hashes"] for image in disabled["images"])
            )

    def test_distinct_patterns_do_not_match_robust_hash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for index in range(8):
                split = "train" if index % 2 else "test"
                patterned(root / split / "classe" / f"{index}.png", seed=index + 1)
            report = audit_dataset(root)
            self.assertEqual(report["summary"]["robust_duplicate_pairs_total"], 0)

    def test_robust_config_and_invalid_threshold(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / "config.toml"
            config.write_text(
                "robust_visual_hash = false\nrobust_hash_threshold = 3\n",
                encoding="utf-8",
            )
            loaded = load_config(config)
            self.assertFalse(loaded.robust_visual_hash)
            self.assertEqual(loaded.robust_hash_threshold, 3)
            config.write_text("robust_hash_threshold = 17\n", encoding="utf-8")
            with self.assertRaises(AuditInputError):
                load_config(config)


class ExternalAuditFixTests(unittest.TestCase):
    def write_manifest(self, path: Path, rows: list[str]) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "path,split,class\n" + "\n".join(rows) + "\n", encoding="utf-8"
        )
        return path

    def test_corrupt_external_image_still_produces_report(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            external = root / "fora" / "quebrada.png"
            external.parent.mkdir(parents=True)
            external.write_bytes(b"nao e imagem")
            patterned(root / "dados" / "train" / "gatos" / "ok.png", seed=3)
            manifest = self.write_manifest(
                root / "dados" / "manifest.csv",
                [
                    "train/gatos/ok.png,train,gatos",
                    "../fora/quebrada.png,test,gatos",
                ],
            )
            with self.assertRaises(AuditInputError):
                audit_dataset(manifest)
            report = audit_dataset(
                manifest, allow_external_manifest_paths=True
            )
            self.assertEqual(report["summary"]["corrupt_images"], 1)
            corrupt = report["corrupt_images"][0]
            self.assertTrue(corrupt["path"].startswith("@external/"))
            self.assertNotIn(str(root), json.dumps(report, ensure_ascii=False))

    def test_external_paths_need_opt_in_absolute_parent_and_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "fora" / "a.png"
            patterned(image, seed=4)
            manifest_dir = root / "dados"
            absolute = self.write_manifest(
                manifest_dir / "absolute.csv", [f"{image},train,gatos"]
            )
            with self.assertRaisesRegex(AuditInputError, "allow-external"):
                load_manifest(absolute)
            self.assertEqual(
                len(load_manifest(absolute, allow_external_paths=True)), 1
            )

            parent = self.write_manifest(
                manifest_dir / "parent.csv", ["../fora/a.png,train,gatos"]
            )
            with self.assertRaisesRegex(AuditInputError, "allow-external"):
                load_manifest(parent)

            link = manifest_dir / "link.png"
            try:
                link.symlink_to(image)
            except OSError:
                self.skipTest("symlink indisponível neste sistema")
            linked = self.write_manifest(
                manifest_dir / "linked.csv", ["link.png,train,gatos"]
            )
            with self.assertRaisesRegex(AuditInputError, "link simbólico"):
                load_manifest(linked)
            self.assertEqual(
                len(load_manifest(linked, allow_external_paths=True)), 1
            )

    def test_external_same_name_report_paths_do_not_collide(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            first = root / "a" / "mesma.png"
            patterned(first, seed=5)
            second = root / "b" / "mesma.png"
            patterned(second, seed=6)
            manifest = self.write_manifest(
                root / "dados" / "manifest.csv",
                [f"{first},train,gatos", f"{second},test,gatos"],
            )
            entries = load_manifest(manifest, allow_external_paths=True)
            self.assertEqual(len({entry.report_path for entry in entries}), 2)
            self.assertTrue(
                all(entry.report_path.startswith("@external/") for entry in entries)
            )

    def test_output_cannot_overwrite_manifest_image(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "train" / "gatos" / "a.png"
            patterned(image, seed=8)
            original = image.read_bytes()
            manifest = self.write_manifest(
                root / "manifest.csv", ["train/gatos/a.png,train,gatos"]
            )
            code = main(
                [
                    str(manifest),
                    "--json",
                    str(image),
                    "--no-html",
                ]
            )
            self.assertEqual(code, 2)
            self.assertEqual(image.read_bytes(), original)

    def test_giant_image_is_rejected_before_decode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            image = root / "train" / "gatos" / "grande.png"
            patterned(image, seed=9)
            with (
                mock.patch.object(Image, "MAX_IMAGE_PIXELS", 40000),
                mock.patch.object(
                    Image.Image,
                    "load",
                    side_effect=AssertionError("não deveria decodificar"),
                ),
            ):
                inspected = inspect_image(root, "train", "gatos", image)
            self.assertFalse(inspected.valid)
            self.assertIn("DecompressionBombError", inspected.error or "")
            self.assertIn("antes da decodificação", inspected.error or "")

    def test_dhash_treats_transparency_like_quality_metrics(self) -> None:
        transparent_black = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
        white = Image.new("RGB", (64, 64), (255, 255, 255))
        self.assertEqual(
            compute_dhash(transparent_black), compute_dhash(white)
        )

    def test_fingerprint_ignores_cluster_ordinal(self) -> None:
        base = {
            "severity": "critical",
            "kind": "visual_leakage",
            "paths": ["test/a.png", "train/a.png"],
            "details": {"cluster_id": "cluster-001", "pair_count": 1},
        }
        shifted = {
            **base,
            "details": {"cluster_id": "cluster-009", "pair_count": 1},
        }
        self.assertEqual(finding_fingerprint(base), finding_fingerprint(shifted))

    def test_sarif_percent_encodes_uri_and_suppresses_baseline(self) -> None:
        report = {
            "tool_version": "6.0.0",
            "findings": [
                {
                    "severity": "warning",
                    "kind": "visual_duplicate",
                    "message": "Duplicata",
                    "paths": ["train/gato ção #1?.png"],
                    "details": {},
                    "fingerprint": "abc",
                    "known_in_baseline": True,
                }
            ],
        }
        sarif = json.loads(render_sarif(report))
        result = sarif["runs"][0]["results"][0]
        uri = result["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
        self.assertEqual(uri, "train/gato%20%C3%A7%C3%A3o%20%231%3F.png")
        self.assertEqual(result["suppressions"][0]["kind"], "external")
        self.assertEqual(result["suppressions"][0]["status"], "accepted")

    def test_ci_covers_windows_and_macos(self) -> None:
        workflow = (
            Path(__file__).resolve().parents[1]
            / ".github"
            / "workflows"
            / "ci.yml"
        ).read_text(encoding="utf-8")
        self.assertIn("windows-latest", workflow)
        self.assertIn("macos-latest", workflow)
        self.assertIn("ubuntu-latest", workflow)


if __name__ == "__main__":
    unittest.main()
