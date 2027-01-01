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

    return AuditorConfig(
        phash_threshold=threshold,
        imbalance_ratio=ratio,
        fail_on=fail_on,
        jobs=jobs,
        rules=rules,
        expected_split_proportions=expected,
        split_proportion_tolerance=float(tolerance),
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
