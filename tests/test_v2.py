from __future__ import annotations

import csv
import io
import json
import random
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from dataset_integrity_auditor.audit import (
    AuditInputError,
    ImageRecord,
    audit_dataset,
    hamming_distance,
    visual_duplicate_analysis,
)
from dataset_integrity_auditor.cli import main
from dataset_integrity_auditor.config import load_config, validate_config


def save_image(path: Path, color: tuple[int, int, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (32, 32), color).save(path)


def make_dataset(root: Path) -> Path:
    dataset = root / "dataset"
    save_image(dataset / "train" / "gatos" / "a.png", (10, 20, 30))
    save_image(dataset / "test" / "gatos" / "b.png", (200, 210, 220))
    return dataset


class ConfigTests(unittest.TestCase):
    def test_toml_and_json_config(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            toml = root / "audit.toml"
            toml.write_text(
                'phash_threshold = 2\nfail_on = "critical"\njobs = 4\n'
                "[rules]\nclass_imbalance = false\n",
                encoding="utf-8",
            )
            config = load_config(toml)
            self.assertEqual(config.phash_threshold, 2)
            self.assertEqual(config.fail_on, "critical")
            self.assertFalse(config.rules["class_imbalance"])

            json_path = root / "audit.json"
            json_path.write_text('{"imbalance_ratio": 2.5}', encoding="utf-8")
            self.assertEqual(load_config(json_path).imbalance_ratio, 2.5)

    def test_invalid_config_is_rejected(self) -> None:
        for data in (
            {"desconhecido": 1},
            {"phash_threshold": 65},
            {"imbalance_ratio": float("nan")},
            {"fail_on": "talvez"},
            {"jobs": 0},
            {"rules": {"leakage": "sim"}},
            {"rules": {"outra": True}},
        ):
            with self.subTest(data=data), self.assertRaises(AuditInputError):
                validate_config(data)

    def test_cli_overrides_config_and_config_overrides_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dataset = make_dataset(root)
            # Quatro gatos contra um cachorro no treino: razão 4.
            for index in range(3):
                save_image(
                    dataset / "train" / "gatos" / f"extra-{index}.png",
                    (30 + index * 40, 10, 10),
                )
            save_image(dataset / "train" / "cachorros" / "c.png", (1, 2, 3))
            config = root / "audit.toml"
            config.write_text("imbalance_ratio = 10.0\n", encoding="utf-8")
            report_path = root / "report.json"

            code = main(
                [
                    str(dataset),
                    "--config",
                    str(config),
                    "--json",
                    str(report_path),
                    "--no-html",
                ]
            )
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(report["config"]["imbalance_ratio"], 10.0)
            self.assertNotIn(
                "class_imbalance", {item["kind"] for item in report["findings"]}
            )
            self.assertIn(code, (0, 1))

            code = main(
                [
                    str(dataset),
                    "--config",
                    str(config),
                    "--imbalance-ratio",
                    "3.0",
                    "--json",
                    str(report_path),
                    "--no-html",
                ]
            )
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertEqual(code, 1)
            self.assertEqual(report["config"]["imbalance_ratio"], 3.0)
            self.assertIn(
                "class_imbalance", {item["kind"] for item in report["findings"]}
            )


class BaselineAndCsvTests(unittest.TestCase):
    def test_baseline_known_new_resolved_and_csv(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dataset = make_dataset(root)
            broken = dataset / "test" / "gatos" / "quebrada.png"
            broken.write_bytes(b"nao e imagem")
            baseline = root / "baseline.json"
            report_path = root / "report.json"
            csv_path = root / "report.csv"

            code = main(
                [
                    str(dataset),
                    "--write-baseline",
                    str(baseline),
                    "--json",
                    str(report_path),
                    "--csv",
                    str(csv_path),
                    "--no-html",
                ]
            )
            self.assertEqual(code, 0)
            self.assertTrue(baseline.is_file())

            code = main(
                [
                    str(dataset),
                    "--baseline",
                    str(baseline),
                    "--json",
                    str(report_path),
                    "--csv",
                    str(csv_path),
                    "--no-html",
                ]
            )
            self.assertEqual(code, 0)
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertGreater(report["summary"]["total_findings"], 0)
            self.assertEqual(report["summary"]["new_findings"], 0)
            self.assertTrue(
                all(item["known_in_baseline"] for item in report["findings"])
            )
            rows = list(csv.DictReader(io.StringIO(csv_path.read_text(encoding="utf-8"))))
            self.assertEqual(len(rows), report["summary"]["total_findings"])
            self.assertTrue(all(row["known_in_baseline"] == "true" for row in rows))
            self.assertTrue(all(row["fingerprint"] for row in rows))

            save_image(dataset / "train" / "gatos" / "copia.png", (10, 20, 30))
            code = main(
                [
                    str(dataset),
                    "--baseline",
                    str(baseline),
                    "--json",
                    str(report_path),
                    "--no-html",
                ]
            )
            self.assertEqual(code, 1)
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertGreater(report["summary"]["new_findings"], 0)

            broken.unlink()
            code = main(
                [
                    str(dataset),
                    "--baseline",
                    str(baseline),
                    "--json",
                    str(report_path),
                    "--no-html",
                ]
            )
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertGreaterEqual(report["summary"]["resolved_findings"], 1)

    def test_invalid_baseline_is_input_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dataset = make_dataset(root)
            baseline = root / "baseline.json"
            baseline.write_text('{"schema_version": "9", "findings": []}', encoding="utf-8")
            code = main(
                [str(dataset), "--baseline", str(baseline), "--no-json", "--no-html"]
            )
            self.assertEqual(code, 2)


class VisualIndexTests(unittest.TestCase):
    def test_banded_index_matches_brute_force(self) -> None:
        rng = random.Random(20270101)
        records = []
        hashes = [rng.getrandbits(64) for _ in range(180)]
        # Plantar vizinhos próximos para o teste não ser vazio.
        for index in range(0, 60, 6):
            hashes.append(hashes[index] ^ (1 << (index % 64)))
            hashes.append(hashes[index] ^ 0b101)
        for index, value in enumerate(hashes):
            records.append(
                ImageRecord(
                    path=f"train/classe/{index:03d}.png",
                    split="train",
                    class_name="classe",
                    size_bytes=1,
                    sha256=f"{index:064x}",
                    valid=True,
                    dhash=f"{value:016x}",
                )
            )

        for threshold in (0, 1, 2, 5, 8, 10, 12):
            with self.subTest(threshold=threshold):
                _groups, pairs, stats = visual_duplicate_analysis(records, threshold)
                expected = set()
                for left in range(len(records)):
                    for right in range(left + 1, len(records)):
                        distance = hamming_distance(hashes[left], hashes[right])
                        if distance <= threshold:
                            expected.add(
                                (records[left].path, records[right].path, distance)
                            )
                actual = {
                    (pair["left"], pair["right"], pair["distance"]) for pair in pairs
                }
                self.assertEqual(actual, expected)
                if threshold <= 5:
                    self.assertLess(
                        stats["candidate_hash_pairs_checked"],
                        stats["total_hash_pairs"],
                    )

    def test_jobs_keep_deterministic_result(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dataset = make_dataset(Path(tmp))
            one = audit_dataset(dataset, jobs=1)
            many = audit_dataset(dataset, jobs=4)
            self.assertEqual(
                [item["path"] for item in one["images"]],
                [item["path"] for item in many["images"]],
            )
            self.assertEqual(one["summary"]["total_images"], many["summary"]["total_images"])


class CompatibilityTests(unittest.TestCase):
    def test_v1_command_and_report_fields_still_exist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dataset = make_dataset(root)
            report_path = root / "report.json"
            html_path = root / "report.html"
            code = main(
                [
                    str(dataset),
                    "--json",
                    str(report_path),
                    "--html",
                    str(html_path),
                    "--phash-threshold",
                    "5",
                    "--imbalance-ratio",
                    "4.0",
                ]
            )
            self.assertIn(code, (0, 1))
            report = json.loads(report_path.read_text(encoding="utf-8"))
            for key in (
                "summary",
                "splits",
                "corrupt_images",
                "exact_duplicate_groups",
                "visual_duplicate_groups",
                "visual_duplicate_pairs",
                "leakage",
                "findings",
                "images",
            ):
                self.assertIn(key, report)
            self.assertEqual(report["tool_version"], "5.0.0")
            self.assertEqual(report["schema_version"], "5.0")


if __name__ == "__main__":
    unittest.main()
