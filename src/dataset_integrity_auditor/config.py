"""Leitura e validação do arquivo de configuração opcional."""

from __future__ import annotations

import json
import math
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .audit import AuditInputError, validate_expected_split_proportions

RULE_NAMES = (
    "corrupt_images",
    "exact_duplicates",
    "visual_duplicates",
    "leakage",
    "missing_classes",
    "class_imbalance",
    "split_proportions",
    "image_quality",
    "blur",
    "resolution",
)
FAIL_ON_VALUES = ("any", "critical", "warning", "none")


@dataclass(frozen=True)
class AuditorConfig:
    phash_threshold: int = 5
    imbalance_ratio: float = 3.0
    fail_on: str = "any"
    jobs: int = 1
    rules: dict[str, bool] = field(
        default_factory=lambda: {name: True for name in RULE_NAMES}
    )
    expected_split_proportions: dict[str, float] = field(default_factory=dict)
    split_proportion_tolerance: float = 0.05
    blank_white_ratio: float = 0.98
    solid_stddev: float = 2.0
    min_image_dimension: int = 32
    max_image_dimension: int = 8192
    max_aspect_ratio: float = 10.0
    blur_threshold: float = 10.0
    max_reported_duplicate_pairs: int = 10000
    robust_visual_hash: bool = True
    robust_hash_threshold: int = 2
    allow_external_manifest_paths: bool = False


def _require_bool(value: Any, name: str) -> bool:
    if not isinstance(value, bool):
        raise AuditInputError(f"Configuração '{name}' deve ser true ou false.")
    return value


def validate_config(data: dict[str, Any]) -> AuditorConfig:
    allowed = {
        "phash_threshold",
        "imbalance_ratio",
        "fail_on",
        "jobs",
        "rules",
        "expected_split_proportions",
        "split_proportion_tolerance",
        "blank_white_ratio",
        "solid_stddev",
        "min_image_dimension",
        "max_image_dimension",
        "max_aspect_ratio",
        "blur_threshold",
        "max_reported_duplicate_pairs",
        "robust_visual_hash",
        "robust_hash_threshold",
        "allow_external_manifest_paths",
    }
    unknown = sorted(set(data) - allowed)
    if unknown:
        raise AuditInputError(
            "Chaves desconhecidas na configuração: " + ", ".join(unknown) + "."
        )

    threshold = data.get("phash_threshold", 5)
    if isinstance(threshold, bool) or not isinstance(threshold, int) or not 0 <= threshold <= 64:
        raise AuditInputError(
            "Configuração 'phash_threshold' deve ser um inteiro entre 0 e 64."
        )

    ratio = data.get("imbalance_ratio", 3.0)
    if isinstance(ratio, bool) or not isinstance(ratio, int | float):
        raise AuditInputError("Configuração 'imbalance_ratio' deve ser um número.")
    ratio = float(ratio)
    if not math.isfinite(ratio) or ratio < 1:
        raise AuditInputError(
            "Configuração 'imbalance_ratio' deve ser finita e maior ou igual a 1."
        )

    fail_on = data.get("fail_on", "any")
    if fail_on not in FAIL_ON_VALUES:
        raise AuditInputError(
            "Configuração 'fail_on' deve ser uma destas: " + ", ".join(FAIL_ON_VALUES) + "."
        )

    jobs = data.get("jobs", 1)
    if isinstance(jobs, bool) or not isinstance(jobs, int) or not 1 <= jobs <= 32:
        raise AuditInputError("Configuração 'jobs' deve ser um inteiro entre 1 e 32.")

    raw_rules = data.get("rules", {})
    if not isinstance(raw_rules, dict):
        raise AuditInputError("Configuração 'rules' deve ser uma tabela/objeto.")
    unknown_rules = sorted(set(raw_rules) - set(RULE_NAMES))
    if unknown_rules:
        raise AuditInputError(
            "Regras desconhecidas na configuração: " + ", ".join(unknown_rules) + "."
        )
    rules = {name: True for name in RULE_NAMES}
    for name, value in raw_rules.items():
        rules[name] = _require_bool(value, f"rules.{name}")

    tolerance = data.get("split_proportion_tolerance", 0.05)
    if isinstance(tolerance, bool) or not isinstance(tolerance, int | float):
        raise AuditInputError(
            "Configuração 'split_proportion_tolerance' deve ser um número entre 0 e 1."
        )
    raw_expected = data.get("expected_split_proportions")
    if raw_expected is not None and not isinstance(raw_expected, dict):
        raise AuditInputError(
            "Configuração 'expected_split_proportions' deve ser uma tabela/objeto "
            "com train, val e/ou test."
        )
    expected = validate_expected_split_proportions(raw_expected, float(tolerance))

    def number(name: str, default: float, low: float, high: float, *, low_open: bool = False) -> float:
        value = data.get(name, default)
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise AuditInputError(f"Configuração '{name}' deve ser um número.")
        value = float(value)
        if not math.isfinite(value) or value > high or (value <= low if low_open else value < low):
            raise AuditInputError(f"Configuração '{name}' fora da faixa aceita.")
        return value

    blank_white_ratio = number("blank_white_ratio", 0.98, 0, 1, low_open=True)
    solid_stddev = number("solid_stddev", 2.0, 0, 255)
    max_aspect_ratio = number("max_aspect_ratio", 10.0, 1, 10000)
    blur_threshold = number("blur_threshold", 10.0, 0, 1000000)

    def positive_int(name: str, default: int) -> int:
        value = data.get(name, default)
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise AuditInputError(f"Configuração '{name}' deve ser um inteiro positivo.")
        return value

    max_reported_duplicate_pairs = data.get("max_reported_duplicate_pairs", 10000)
    if (
        isinstance(max_reported_duplicate_pairs, bool)
        or not isinstance(max_reported_duplicate_pairs, int)
        or max_reported_duplicate_pairs < 0
    ):
        raise AuditInputError(
            "Configuração 'max_reported_duplicate_pairs' deve ser um inteiro "
            "maior ou igual a 0 (0 = sem limite)."
        )

    robust_visual_hash = _require_bool(
        data.get("robust_visual_hash", True), "robust_visual_hash"
    )
    robust_hash_threshold = data.get("robust_hash_threshold", 2)
    if (
        isinstance(robust_hash_threshold, bool)
        or not isinstance(robust_hash_threshold, int)
        or not 0 <= robust_hash_threshold <= 16
    ):
        raise AuditInputError(
            "Configuração 'robust_hash_threshold' deve ser um inteiro entre 0 e 16."
        )
    allow_external_manifest_paths = _require_bool(
        data.get("allow_external_manifest_paths", False),
        "allow_external_manifest_paths",
    )

    min_image_dimension = positive_int("min_image_dimension", 32)
    max_image_dimension = positive_int("max_image_dimension", 8192)
    if max_image_dimension < min_image_dimension:
        raise AuditInputError(
            "Configuração 'max_image_dimension' não pode ser menor que 'min_image_dimension'."
        )

    return AuditorConfig(
        phash_threshold=threshold,
        imbalance_ratio=ratio,
        fail_on=fail_on,
        jobs=jobs,
        rules=rules,
        expected_split_proportions=expected,
        split_proportion_tolerance=float(tolerance),
        blank_white_ratio=blank_white_ratio,
        solid_stddev=solid_stddev,
        min_image_dimension=min_image_dimension,
        max_image_dimension=max_image_dimension,
        max_aspect_ratio=max_aspect_ratio,
        blur_threshold=blur_threshold,
        max_reported_duplicate_pairs=max_reported_duplicate_pairs,
        robust_visual_hash=robust_visual_hash,
        robust_hash_threshold=robust_hash_threshold,
        allow_external_manifest_paths=allow_external_manifest_paths,
    )


def load_config(path: Path | None) -> AuditorConfig:
    if path is None:
        return AuditorConfig()
    path = path.expanduser()
    if not path.is_file():
        raise AuditInputError(f"Arquivo de configuração não encontrado: {path}")

    suffix = path.suffix.lower()
    try:
        if suffix == ".json":
            data = json.loads(path.read_text(encoding="utf-8"))
        elif suffix == ".toml":
            if sys.version_info >= (3, 11):
                import tomllib
            else:  # pragma: no cover - exercitado no CI em Python 3.10
                import tomli as tomllib  # type: ignore[import-not-found]

            with path.open("rb") as handle:
                data = tomllib.load(handle)
        else:
            raise AuditInputError("A configuração deve ser um arquivo .toml ou .json.")
    except AuditInputError:
        raise
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise AuditInputError(f"Não foi possível ler a configuração {path}: {exc}") from exc

    if not isinstance(data, dict):
        raise AuditInputError("A configuração deve conter uma tabela/objeto na raiz.")
    return validate_config(data)
