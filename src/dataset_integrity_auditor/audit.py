"""Núcleo de auditoria do Dataset Integrity Auditor.

O módulo é deliberadamente local e determinístico: lê arquivos do disco,
calcula hashes, compara imagens e devolve um dicionário serializável em JSON.
Ele não treina modelos, não corrige o dataset e não envia dados para fora.
"""

from __future__ import annotations

import hashlib
import math
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image, UnidentifiedImageError

from ._version import __version__

SUPPORTED_EXTENSIONS = {
    ".bmp",
    ".gif",
    ".jpeg",
    ".jpg",
    ".png",
    ".tif",
    ".tiff",
    ".webp",
}

SPLIT_ALIASES = {
    "train": "train",
    "training": "train",
    "val": "val",
    "validation": "val",
    "valid": "val",
    "test": "test",
    "testing": "test",
}

CANONICAL_SPLITS = ("train", "val", "test")


class AuditInputError(ValueError):
    """Erro de uso/entrada que deve virar código de saída 2 na CLI."""


def _safe_error(exc: BaseException, root: Path, path: Path) -> str:
    """Remove caminhos absolutos das mensagens que vão para o relatório."""

    message = str(exc)
    for candidate in (str(path), str(root)):
        message = message.replace(candidate, path.relative_to(root).as_posix())
    return message


@dataclass(frozen=True)
class ImageRecord:
    path: str
    split: str
    class_name: str
    size_bytes: int
    sha256: str
    valid: bool
    error: str | None = None
    width: int | None = None
    height: int | None = None
    mode: str | None = None
    format: str | None = None
    dhash: str | None = None


@dataclass(frozen=True)
class Finding:
    severity: str
    kind: str
    message: str
    paths: tuple[str, ...] = ()
    details: dict[str, Any] | None = None


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def compute_dhash(image: Image.Image, hash_size: int = 8) -> int:
    """Calcula dHash: compara pixels vizinhos numa miniatura em tons de cinza."""

    grayscale = image.convert("L").resize(
        (hash_size + 1, hash_size),
        Image.Resampling.LANCZOS,
    )
    pixels = grayscale.tobytes()
    value = 0
    for row in range(hash_size):
        offset = row * (hash_size + 1)
        for col in range(hash_size):
            value <<= 1
            if pixels[offset + col] > pixels[offset + col + 1]:
                value |= 1
    return value


def hamming_distance(left: int, right: int) -> int:
    return (left ^ right).bit_count()


def discover_splits(root: Path) -> dict[str, Path]:
    if not root.exists():
        raise AuditInputError(f"Diretório não encontrado: {root}")
    if not root.is_dir():
        raise AuditInputError(f"O caminho informado não é um diretório: {root}")

    splits: dict[str, Path] = {}
    try:
        children = sorted(root.iterdir(), key=lambda item: item.name.lower())
    except OSError as exc:
        raise AuditInputError(f"Não foi possível ler o diretório do dataset: {exc}") from exc
    for child in children:
        if not child.is_dir():
            continue
        canonical = SPLIT_ALIASES.get(child.name.lower())
        if canonical is None:
            continue
        if canonical in splits:
            raise AuditInputError(
                f"Split duplicado para '{canonical}': {splits[canonical].name} e {child.name}. "
                "Mantenha apenas um diretório por split."
            )
        splits[canonical] = child

    if not splits:
        raise AuditInputError(
            "Nenhum split encontrado. Esperado ao menos um diretório train/, val/ "
            "(ou validation/) ou test/ dentro do dataset."
        )
    return splits


def iter_image_files(split_dir: Path) -> tuple[list[tuple[Path, str]], int]:
    images: list[tuple[Path, str]] = []
    ignored = 0
    for path in sorted(split_dir.rglob("*")):
        if not path.is_file():
            continue
        if path.suffix.lower() not in SUPPORTED_EXTENSIONS:
            ignored += 1
            continue
        relative = path.relative_to(split_dir)
        class_name = relative.parts[0] if len(relative.parts) > 1 else "(sem classe)"
        images.append((path, class_name))
    return images, ignored


def inspect_image(root: Path, split: str, class_name: str, path: Path) -> ImageRecord:
    relative_path = path.relative_to(root).as_posix()
    try:
        digest = sha256_file(path)
        size = path.stat().st_size
    except OSError as exc:
        return ImageRecord(
            path=relative_path,
            split=split,
            class_name=class_name,
            size_bytes=0,
            sha256="",
            valid=False,
            error=f"Não foi possível ler o arquivo: {_safe_error(exc, root, path)}",
        )

    try:
        with Image.open(path) as image:
            image_format = image.format
            mode = image.mode
            width, height = image.size
            image.verify()
        # verify() invalida o objeto; reabrir para decodificar de verdade e calcular dHash.
        with Image.open(path) as image:
            image.load()
            dhash_value = compute_dhash(image)
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
        return ImageRecord(
            path=relative_path,
            split=split,
            class_name=class_name,
            size_bytes=size,
            sha256=digest,
            valid=False,
            error=f"{type(exc).__name__}: {_safe_error(exc, root, path)}",
        )

    return ImageRecord(
        path=relative_path,
        split=split,
        class_name=class_name,
        size_bytes=size,
        sha256=digest,
        valid=True,
        width=width,
        height=height,
        mode=mode,
        format=image_format,
        dhash=f"{dhash_value:016x}",
    )


class UnionFind:
    def __init__(self, size: int) -> None:
        self.parent = list(range(size))

    def find(self, item: int) -> int:
        while self.parent[item] != item:
            self.parent[item] = self.parent[self.parent[item]]
            item = self.parent[item]
        return item

    def union(self, left: int, right: int) -> None:
        left_root = self.find(left)
        right_root = self.find(right)
        if left_root != right_root:
            self.parent[right_root] = left_root


def group_records(records: list[ImageRecord], key: str) -> list[list[ImageRecord]]:
    grouped: dict[str, list[ImageRecord]] = defaultdict(list)
    for record in records:
        value = getattr(record, key)
        if value:
            grouped[str(value)].append(record)
    return [group for group in grouped.values() if len(group) > 1]


def visual_duplicate_groups(
    records: list[ImageRecord],
    threshold: int,
) -> tuple[list[list[ImageRecord]], list[dict[str, Any]]]:
    valid = [record for record in records if record.valid and record.dhash]
    union_find = UnionFind(len(valid))
    pairs: list[dict[str, Any]] = []

    for left_index, left in enumerate(valid):
        left_hash = int(str(left.dhash), 16)
        for right_index in range(left_index + 1, len(valid)):
            right = valid[right_index]
            if left.sha256 == right.sha256:
                continue
            distance = hamming_distance(left_hash, int(str(right.dhash), 16))
            if distance <= threshold:
                union_find.union(left_index, right_index)
                pairs.append(
                    {
                        "left": left.path,
                        "right": right.path,
                        "distance": distance,
                        "cross_split": left.split != right.split,
                    }
                )

    grouped: dict[int, list[ImageRecord]] = defaultdict(list)
    for index, record in enumerate(valid):
        grouped[union_find.find(index)].append(record)
    groups = [group for group in grouped.values() if len(group) > 1]
    groups.sort(key=lambda group: group[0].path)
    pairs.sort(key=lambda pair: (pair["distance"], pair["left"], pair["right"]))
    return groups, pairs


def serialize_group(group: list[ImageRecord]) -> dict[str, Any]:
    splits = sorted({record.split for record in group})
    return {
        "paths": [record.path for record in group],
        "splits": splits,
        "classes": sorted({record.class_name for record in group}),
        "cross_split": len(splits) > 1,
        "count": len(group),
    }


def audit_dataset(
    root: Path,
    *,
    phash_threshold: int = 5,
    imbalance_ratio: float = 3.0,
) -> dict[str, Any]:
    if isinstance(phash_threshold, bool) or not 0 <= phash_threshold <= 64:
        raise AuditInputError("--phash-threshold deve estar entre 0 e 64.")
    if not math.isfinite(imbalance_ratio) or imbalance_ratio < 1:
        raise AuditInputError("--imbalance-ratio deve ser um número finito maior ou igual a 1.")

    root = root.expanduser().resolve()
    split_dirs = discover_splits(root)

    records: list[ImageRecord] = []
    ignored_files = 0
    for split in CANONICAL_SPLITS:
        split_dir = split_dirs.get(split)
        if split_dir is None:
            continue
        image_files, ignored = iter_image_files(split_dir)
        ignored_files += ignored
        for path, class_name in image_files:
            records.append(inspect_image(root, split, class_name, path))

    if not records:
        raise AuditInputError(
            "Nenhuma imagem suportada encontrada nos splits. "
            f"Extensões aceitas: {', '.join(sorted(SUPPORTED_EXTENSIONS))}."
        )

    valid_records = [record for record in records if record.valid]
    corrupt_records = [record for record in records if not record.valid]
    exact_groups = group_records(records, "sha256")
    exact_groups.sort(key=lambda group: group[0].path)
    visual_groups, visual_pairs = visual_duplicate_groups(records, phash_threshold)

    exact_leakage = [group for group in exact_groups if len({r.split for r in group}) > 1]
    visual_leakage = [group for group in visual_groups if len({r.split for r in group}) > 1]

    all_classes = sorted({record.class_name for record in records})
    split_summaries: dict[str, Any] = {}
    findings: list[Finding] = []

    for split in CANONICAL_SPLITS:
        if split not in split_dirs:
            continue
        split_records = [record for record in records if record.split == split]
        split_valid = [record for record in split_records if record.valid]
        class_counts = Counter(record.class_name for record in split_valid)
        counts = {class_name: class_counts.get(class_name, 0) for class_name in all_classes}
        present_counts = [count for count in counts.values() if count > 0]
        ratio = (max(present_counts) / min(present_counts)) if present_counts else None
        missing_classes = [class_name for class_name, count in counts.items() if count == 0]

        split_summaries[split] = {
            "directory": split_dirs[split].name,
            "total_images": len(split_records),
            "valid_images": len(split_valid),
            "corrupt_images": len(split_records) - len(split_valid),
            "classes": counts,
            "imbalance_ratio": round(ratio, 4) if ratio is not None else None,
            "missing_classes": missing_classes,
        }

        if missing_classes:
            findings.append(
                Finding(
                    severity="warning",
                    kind="missing_class",
                    message=(
                        f"Split {split} não tem imagem válida das classes: "
                        f"{', '.join(missing_classes)}."
                    ),
                    details={"split": split, "classes": missing_classes},
                )
            )
        if ratio is not None and ratio >= imbalance_ratio:
            findings.append(
                Finding(
                    severity="warning",
                    kind="class_imbalance",
                    message=(
                        f"Split {split} está desbalanceado: maior/menor classe = "
                        f"{ratio:.2f}x (limiar {imbalance_ratio:.2f}x)."
                    ),
                    details={"split": split, "ratio": round(ratio, 4), "classes": counts},
                )
            )

    overall_class_counts = Counter(record.class_name for record in valid_records)
    overall_counts = {
        class_name: overall_class_counts.get(class_name, 0) for class_name in all_classes
    }
    present_overall = [count for count in overall_counts.values() if count > 0]
    overall_ratio = max(present_overall) / min(present_overall) if present_overall else None

    for record in corrupt_records:
        findings.append(
            Finding(
                severity="critical",
                kind="corrupt_image",
                message=f"Imagem corrompida ou ilegível: {record.path}",
                paths=(record.path,),
                details={"error": record.error},
            )
        )

    for group in exact_groups:
        serialized = serialize_group(group)
        if serialized["cross_split"]:
            findings.append(
                Finding(
                    severity="critical",
                    kind="exact_leakage",
                    message=(
                        "Vazamento exato entre splits: a mesma imagem aparece em "
                        f"{', '.join(serialized['splits'])}."
                    ),
                    paths=tuple(serialized["paths"]),
                    details={"sha256": group[0].sha256, "splits": serialized["splits"]},
                )
            )
        else:
            findings.append(
                Finding(
                    severity="warning",
                    kind="exact_duplicate",
                    message=f"Duplicata exata dentro do split {group[0].split}.",
                    paths=tuple(serialized["paths"]),
                    details={"sha256": group[0].sha256, "split": group[0].split},
                )
            )

    for group in visual_groups:
        serialized = serialize_group(group)
        if serialized["cross_split"]:
            findings.append(
                Finding(
                    severity="critical",
                    kind="visual_leakage",
                    message=(
                        "Possível vazamento visual entre splits: imagens quase idênticas em "
                        f"{', '.join(serialized['splits'])}."
                    ),
                    paths=tuple(serialized["paths"]),
                    details={"splits": serialized["splits"], "threshold": phash_threshold},
                )
            )
        else:
            findings.append(
                Finding(
                    severity="warning",
                    kind="visual_duplicate",
                    message=f"Duplicata visual provável dentro do split {group[0].split}.",
                    paths=tuple(serialized["paths"]),
                    details={"split": group[0].split, "threshold": phash_threshold},
                )
            )

    severity_order = {"critical": 0, "warning": 1}
    findings.sort(
        key=lambda finding: (severity_order[finding.severity], finding.kind, finding.message)
    )

    summary = {
        "total_images": len(records),
        "valid_images": len(valid_records),
        "corrupt_images": len(corrupt_records),
        "ignored_files": ignored_files,
        "classes": overall_counts,
        "overall_imbalance_ratio": round(overall_ratio, 4) if overall_ratio else None,
        "exact_duplicate_groups": len(exact_groups),
        "visual_duplicate_groups": len(visual_groups),
        "exact_leakage_groups": len(exact_leakage),
        "visual_leakage_groups": len(visual_leakage),
        "critical_findings": sum(1 for finding in findings if finding.severity == "critical"),
        "warning_findings": sum(1 for finding in findings if finding.severity == "warning"),
        "total_findings": len(findings),
    }

    return {
        "schema_version": "1.0",
        "tool": "Dataset Integrity Auditor",
        "tool_version": __version__,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "dataset_root": root.name,
        "config": {
            "phash_algorithm": "dHash 8x8",
            "phash_threshold": phash_threshold,
            "imbalance_ratio": imbalance_ratio,
            "supported_extensions": sorted(SUPPORTED_EXTENSIONS),
        },
        "summary": summary,
        "splits": split_summaries,
        "corrupt_images": [asdict(record) for record in corrupt_records],
        "exact_duplicate_groups": [serialize_group(group) for group in exact_groups],
        "visual_duplicate_groups": [serialize_group(group) for group in visual_groups],
        "visual_duplicate_pairs": visual_pairs,
        "leakage": {
            "exact": [serialize_group(group) for group in exact_leakage],
            "visual": [serialize_group(group) for group in visual_leakage],
        },
        "findings": [
            {
                "severity": finding.severity,
                "kind": finding.kind,
                "message": finding.message,
                "paths": list(finding.paths),
                "details": finding.details or {},
            }
            for finding in findings
        ],
        "images": [asdict(record) for record in records],
    }
