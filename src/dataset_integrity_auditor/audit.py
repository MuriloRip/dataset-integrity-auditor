"""Núcleo de auditoria do Dataset Integrity Auditor.

O módulo é deliberadamente local e determinístico: lê arquivos do disco,
calcula hashes, compara imagens e devolve um dicionário serializável em JSON.
Ele não treina modelos, não corrige o dataset e não envia dados para fora.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from PIL import Image, ImageOps, UnidentifiedImageError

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
    exif_orientation: int | None = None
    orientation_applied: bool = False


@dataclass(frozen=True)
class Finding:
    severity: str
    kind: str
    message: str
    paths: tuple[str, ...] = ()
    details: dict[str, Any] | None = None


def finding_fingerprint(finding: dict[str, Any]) -> str:
    """Identifica um achado sem depender da mensagem ou da ordem das chaves."""

    payload = {
        "severity": finding.get("severity"),
        "kind": finding.get("kind"),
        "paths": sorted(str(path) for path in finding.get("paths", [])),
        "details": finding.get("details", {}),
    }
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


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
            image.verify()
        # verify() invalida o objeto; reabrir para decodificar de verdade.
        # A orientação EXIF é aplicada antes das dimensões e do dHash: uma
        # foto de celular girada só no metadado precisa comparar igual à
        # mesma foto já gravada em pé.
        with Image.open(path) as image:
            image.load()
            exif = image.getexif()
            raw_orientation = exif.get(274) if exif else None
            exif_orientation = (
                int(raw_orientation)
                if isinstance(raw_orientation, int) and 1 <= raw_orientation <= 8
                else None
            )
            oriented = ImageOps.exif_transpose(image)
            orientation_applied = exif_orientation not in (None, 1)
            width, height = oriented.size
            dhash_value = compute_dhash(oriented)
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
        exif_orientation=exif_orientation,
        orientation_applied=orientation_applied,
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


def _band_keys(value: int, threshold: int) -> list[tuple[int, int, int]]:
    """Divide o hash em threshold+1 bandas.

    Se dois hashes diferem em no máximo `threshold` bits, pelo menos uma
    banda é idêntica. Isso permite gerar candidatos por índice em vez de
    comparar todos os pares quando o limiar é pequeno.
    """

    bands = threshold + 1
    keys: list[tuple[int, int, int]] = []
    remaining_bits = 64
    shift = 64
    for band in range(bands):
        width = remaining_bits // (bands - band)
        shift -= width
        mask = (1 << width) - 1
        keys.append((band, width, (value >> shift) & mask))
        remaining_bits -= width
    return keys


def _candidate_hash_pairs(
    hashes: list[int], threshold: int
) -> tuple[set[tuple[int, int]], str]:
    unique = sorted(set(hashes))
    candidates: set[tuple[int, int]] = {(value, value) for value in unique}
    if threshold > 10:
        # Com limiar alto as bandas ficam pequenas demais e quase tudo vira
        # candidato. Nesse caso a varredura completa é mais previsível.
        for index, left in enumerate(unique):
            for right in unique[index + 1 :]:
                candidates.add((left, right))
        return candidates, "all-pairs"

    buckets: dict[tuple[int, int, int], list[int]] = defaultdict(list)
    for value in unique:
        for key in _band_keys(value, threshold):
            buckets[key].append(value)
    for values in buckets.values():
        ordered = sorted(set(values))
        for index, left in enumerate(ordered):
            for right in ordered[index + 1 :]:
                candidates.add((left, right))
    return candidates, "banded-index"


def visual_duplicate_analysis(
    records: list[ImageRecord],
    threshold: int,
) -> tuple[list[list[ImageRecord]], list[dict[str, Any]], dict[str, Any]]:
    valid = [record for record in records if record.valid and record.dhash]
    index_by_id = {id(record): index for index, record in enumerate(valid)}
    records_by_hash: dict[int, list[ImageRecord]] = defaultdict(list)
    for record in valid:
        records_by_hash[int(str(record.dhash), 16)].append(record)

    candidate_pairs, strategy = _candidate_hash_pairs(
        list(records_by_hash), threshold
    )
    union_find = UnionFind(len(valid))
    pairs: list[dict[str, Any]] = []
    checked_hash_pairs = 0

    for left_hash, right_hash in sorted(candidate_pairs):
        distance = hamming_distance(left_hash, right_hash)
        checked_hash_pairs += 1
        if distance > threshold:
            continue
        left_records = records_by_hash[left_hash]
        right_records = records_by_hash[right_hash]
        if left_hash == right_hash:
            record_pairs = [
                (left_records[i], left_records[j])
                for i in range(len(left_records))
                for j in range(i + 1, len(left_records))
            ]
        else:
            record_pairs = [
                (left, right) for left in left_records for right in right_records
            ]
        for left, right in record_pairs:
            if left.sha256 == right.sha256:
                continue
            first, second = sorted((left, right), key=lambda record: record.path)
            union_find.union(index_by_id[id(first)], index_by_id[id(second)])
            pairs.append(
                {
                    "left": first.path,
                    "right": second.path,
                    "distance": distance,
                    "cross_split": first.split != second.split,
                }
            )

    grouped: dict[int, list[ImageRecord]] = defaultdict(list)
    for index, record in enumerate(valid):
        grouped[union_find.find(index)].append(record)
    groups = [group for group in grouped.values() if len(group) > 1]
    groups.sort(key=lambda group: group[0].path)
    pairs.sort(key=lambda pair: (pair["distance"], pair["left"], pair["right"]))
    unique_hashes = len(records_by_hash)
    stats = {
        "strategy": strategy,
        "unique_dhashes": unique_hashes,
        "candidate_hash_pairs_checked": checked_hash_pairs,
        "total_hash_pairs": unique_hashes * (unique_hashes + 1) // 2,
    }
    return groups, pairs, stats


def visual_duplicate_groups(
    records: list[ImageRecord],
    threshold: int,
) -> tuple[list[list[ImageRecord]], list[dict[str, Any]]]:
    groups, pairs, _stats = visual_duplicate_analysis(records, threshold)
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


def serialize_visual_clusters(
    groups: list[list[ImageRecord]], pairs: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Resume cada grupo visual como cluster legível, sem perder os pares.

    O representante é o medoide: a imagem com menor soma de distâncias para
    as outras do cluster. Empate resolve pelo caminho, para o relatório ser
    determinístico.
    """

    clusters: list[dict[str, Any]] = []
    for index, group in enumerate(groups, start=1):
        paths = {record.path for record in group}
        cluster_pairs = [
            pair for pair in pairs if pair["left"] in paths and pair["right"] in paths
        ]
        distance_sum: dict[str, int] = {record.path: 0 for record in group}
        for pair in cluster_pairs:
            distance_sum[pair["left"]] += int(pair["distance"])
            distance_sum[pair["right"]] += int(pair["distance"])
        representative = min(
            group, key=lambda record: (distance_sum[record.path], record.path)
        )
        distances = [int(pair["distance"]) for pair in cluster_pairs]
        base = serialize_group(group)
        clusters.append(
            {
                "id": f"cluster-{index:03d}",
                **base,
                "representative": representative.path,
                "pair_count": len(cluster_pairs),
                "min_distance": min(distances) if distances else None,
                "max_distance": max(distances) if distances else None,
                "mean_distance": (
                    round(sum(distances) / len(distances), 4) if distances else None
                ),
                "members": [
                    {
                        "path": record.path,
                        "split": record.split,
                        "class_name": record.class_name,
                        "dhash": record.dhash,
                    }
                    for record in group
                ],
            }
        )
    return clusters


DEFAULT_RULES = {
    "corrupt_images": True,
    "exact_duplicates": True,
    "visual_duplicates": True,
    "leakage": True,
    "missing_classes": True,
    "class_imbalance": True,
    "split_proportions": True,
}


def validate_expected_split_proportions(
    expected: dict[str, float] | None,
    tolerance: float,
) -> dict[str, float]:
    if not math.isfinite(tolerance) or not 0 <= tolerance <= 1:
        raise AuditInputError(
            "--split-tolerance deve ser um número finito entre 0 e 1."
        )
    if expected is None:
        return {}
    if not isinstance(expected, dict) or not expected:
        raise AuditInputError(
            "Proporções esperadas dos splits devem ser um objeto não vazio."
        )
    unknown = sorted(set(expected) - set(CANONICAL_SPLITS))
    if unknown:
        raise AuditInputError(
            "Splits desconhecidos nas proporções esperadas: "
            + ", ".join(unknown)
            + ". Use train, val e test."
        )
    normalized: dict[str, float] = {}
    for split in CANONICAL_SPLITS:
        if split not in expected:
            continue
        value = expected[split]
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise AuditInputError(
                f"Proporção esperada de '{split}' deve ser um número entre 0 e 1."
            )
        value = float(value)
        if not math.isfinite(value) or not 0 <= value <= 1:
            raise AuditInputError(
                f"Proporção esperada de '{split}' deve ser um número entre 0 e 1."
            )
        normalized[split] = value
    total = sum(normalized.values())
    if abs(total - 1.0) > 0.001:
        raise AuditInputError(
            "As proporções esperadas dos splits devem somar 1 "
            f"(soma informada: {total:.4f})."
        )
    return normalized


def audit_dataset(
    root: Path,
    *,
    phash_threshold: int = 5,
    imbalance_ratio: float = 3.0,
    fail_on: str = "any",
    jobs: int = 1,
    rules: dict[str, bool] | None = None,
    expected_split_proportions: dict[str, float] | None = None,
    split_proportion_tolerance: float = 0.05,
) -> dict[str, Any]:
    if isinstance(phash_threshold, bool) or not 0 <= phash_threshold <= 64:
        raise AuditInputError("--phash-threshold deve estar entre 0 e 64.")
    if not math.isfinite(imbalance_ratio) or imbalance_ratio < 1:
        raise AuditInputError("--imbalance-ratio deve ser um número finito maior ou igual a 1.")
    if fail_on not in {"any", "critical", "warning", "none"}:
        raise AuditInputError("--fail-on deve ser any, critical, warning ou none.")
    if isinstance(jobs, bool) or not isinstance(jobs, int) or not 1 <= jobs <= 32:
        raise AuditInputError("--jobs deve ser um inteiro entre 1 e 32.")
    expected_proportions = validate_expected_split_proportions(
        expected_split_proportions, split_proportion_tolerance
    )
    active_rules = dict(DEFAULT_RULES)
    if rules is not None:
        unknown = sorted(set(rules) - set(DEFAULT_RULES))
        if unknown:
            raise AuditInputError("Regras desconhecidas: " + ", ".join(unknown) + ".")
        for name, value in rules.items():
            if not isinstance(value, bool):
                raise AuditInputError(f"Regra '{name}' deve ser true ou false.")
            active_rules[name] = value

    root = root.expanduser().resolve()
    split_dirs = discover_splits(root)

    tasks: list[tuple[str, str, Path]] = []
    ignored_files = 0
    for split in CANONICAL_SPLITS:
        split_dir = split_dirs.get(split)
        if split_dir is None:
            continue
        image_files, ignored = iter_image_files(split_dir)
        ignored_files += ignored
        tasks.extend((split, class_name, path) for path, class_name in image_files)

    def inspect_task(task: tuple[str, str, Path]) -> ImageRecord:
        split, class_name, path = task
        return inspect_image(root, split, class_name, path)

    if jobs == 1:
        records = [inspect_task(task) for task in tasks]
    else:
        with ThreadPoolExecutor(max_workers=jobs) as executor:
            records = list(executor.map(inspect_task, tasks))

    if not records:
        raise AuditInputError(
            "Nenhuma imagem suportada encontrada nos splits. "
            f"Extensões aceitas: {', '.join(sorted(SUPPORTED_EXTENSIONS))}."
        )

    valid_records = [record for record in records if record.valid]
    corrupt_records = [record for record in records if not record.valid]
    exact_groups = group_records(records, "sha256")
    exact_groups.sort(key=lambda group: group[0].path)
    visual_groups, visual_pairs, visual_stats = visual_duplicate_analysis(
        records, phash_threshold
    )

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
            "proportion": None,
            "expected_proportion": expected_proportions.get(split),
            "proportion_difference": None,
        }

        if missing_classes and active_rules["missing_classes"]:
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
        if ratio is not None and ratio >= imbalance_ratio and active_rules["class_imbalance"]:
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

    total_valid = len(valid_records)
    for split, data in split_summaries.items():
        actual = (data["valid_images"] / total_valid) if total_valid else 0.0
        data["proportion"] = round(actual, 4)
        expected = expected_proportions.get(split)
        if expected is not None:
            data["proportion_difference"] = round(actual - expected, 4)
    if expected_proportions and active_rules["split_proportions"]:
        for split in CANONICAL_SPLITS:
            if split not in expected_proportions:
                continue
            expected = expected_proportions[split]
            data = split_summaries.get(split)
            valid_count = int(data["valid_images"]) if data else 0
            actual = (valid_count / total_valid) if total_valid else 0.0
            difference = actual - expected
            if abs(difference) > split_proportion_tolerance:
                findings.append(
                    Finding(
                        severity="warning",
                        kind="split_proportion_mismatch",
                        message=(
                            f"Split {split} tem {actual:.1%} das imagens válidas, "
                            f"mas o esperado é {expected:.1%} "
                            f"(tolerância de {split_proportion_tolerance:.1%})."
                        ),
                        details={
                            "split": split,
                            "expected_proportion": round(expected, 4),
                            "actual_proportion": round(actual, 4),
                            "difference": round(difference, 4),
                            "tolerance": split_proportion_tolerance,
                            "valid_images": valid_count,
                            "total_valid_images": total_valid,
                        },
                    )
                )

    for record in corrupt_records if active_rules["corrupt_images"] else []:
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
        if serialized["cross_split"] and not active_rules["leakage"]:
            continue
        if not serialized["cross_split"] and not active_rules["exact_duplicates"]:
            continue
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

    visual_clusters = serialize_visual_clusters(visual_groups, visual_pairs)
    cluster_by_paths = {
        tuple(cluster["paths"]): cluster for cluster in visual_clusters
    }
    for group in visual_groups:
        serialized = serialize_group(group)
        cluster = cluster_by_paths[tuple(serialized["paths"])]
        cluster_details = {
            "cluster_id": cluster["id"],
            "representative": cluster["representative"],
            "pair_count": cluster["pair_count"],
            "max_distance": cluster["max_distance"],
        }
        if serialized["cross_split"] and not active_rules["leakage"]:
            continue
        if not serialized["cross_split"] and not active_rules["visual_duplicates"]:
            continue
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
                    details={
                        "splits": serialized["splits"],
                        "threshold": phash_threshold,
                        **cluster_details,
                    },
                )
            )
        else:
            findings.append(
                Finding(
                    severity="warning",
                    kind="visual_duplicate",
                    message=f"Duplicata visual provável dentro do split {group[0].split}.",
                    paths=tuple(serialized["paths"]),
                    details={
                        "split": group[0].split,
                        "threshold": phash_threshold,
                        **cluster_details,
                    },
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
        "visual_duplicate_clusters": len(visual_clusters),
        "exact_leakage_groups": len(exact_leakage),
        "visual_leakage_groups": len(visual_leakage),
        "critical_findings": sum(1 for finding in findings if finding.severity == "critical"),
        "warning_findings": sum(1 for finding in findings if finding.severity == "warning"),
        "total_findings": len(findings),
        "known_findings": 0,
        "new_findings": len(findings),
        "resolved_findings": 0,
        "visual_candidate_hash_pairs_checked": visual_stats[
            "candidate_hash_pairs_checked"
        ],
        "visual_total_hash_pairs": visual_stats["total_hash_pairs"],
    }

    serialized_findings = []
    for finding in findings:
        item: dict[str, Any] = {
            "severity": finding.severity,
            "kind": finding.kind,
            "message": finding.message,
            "paths": list(finding.paths),
            "details": finding.details or {},
        }
        item["fingerprint"] = finding_fingerprint(item)
        item["known_in_baseline"] = False
        serialized_findings.append(item)

    return {
        "schema_version": "3.0",
        "tool": "Dataset Integrity Auditor",
        "tool_version": __version__,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "dataset_root": root.name,
        "config": {
            "phash_algorithm": "dHash 8x8",
            "phash_threshold": phash_threshold,
            "imbalance_ratio": imbalance_ratio,
            "fail_on": fail_on,
            "jobs": jobs,
            "rules": active_rules,
            "expected_split_proportions": expected_proportions,
            "split_proportion_tolerance": split_proportion_tolerance,
            "visual_search": visual_stats,
            "supported_extensions": sorted(SUPPORTED_EXTENSIONS),
        },
        "summary": summary,
        "splits": split_summaries,
        "corrupt_images": [asdict(record) for record in corrupt_records],
        "exact_duplicate_groups": [serialize_group(group) for group in exact_groups],
        "visual_duplicate_groups": [serialize_group(group) for group in visual_groups],
        "visual_duplicate_clusters": visual_clusters,
        "visual_duplicate_pairs": visual_pairs,
        "leakage": {
            "exact": [serialize_group(group) for group in exact_leakage],
            "visual": [serialize_group(group) for group in visual_leakage],
        },
        "findings": serialized_findings,
        "baseline": {
            "used": False,
            "known_findings": 0,
            "new_findings": len(findings),
            "resolved_findings": 0,
            "resolved": [],
        },
        "images": [asdict(record) for record in records],
    }
