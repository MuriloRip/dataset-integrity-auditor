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
from collections.abc import Iterator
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
    try:
        replacement = path.relative_to(root).as_posix()
    except ValueError:
        replacement = path.name
    for candidate in (str(path), str(root)):
        message = message.replace(candidate, replacement)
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
    robust_hashes: tuple[str, ...] = ()
    luminance_histogram: tuple[float, ...] = ()
    exif_orientation: int | None = None
    orientation_applied: bool = False
    error_kind: str | None = None
    luminance_mean: float | None = None
    luminance_stddev: float | None = None
    near_white_ratio: float | None = None
    sharpness_score: float | None = None
    aspect_ratio: float | None = None


@dataclass(frozen=True)
class Finding:
    severity: str
    kind: str
    message: str
    paths: tuple[str, ...] = ()
    details: dict[str, Any] | None = None


def finding_fingerprint(finding: dict[str, Any]) -> str:
    """Identifica um achado sem depender da mensagem ou da ordem das chaves."""

    details = dict(finding.get("details", {}))
    # cluster_id é ordinal de apresentação: inserir outro cluster antes
    # não pode transformar achado conhecido em achado novo na baseline.
    details.pop("cluster_id", None)
    payload = {
        "severity": finding.get("severity"),
        "kind": finding.get("kind"),
        "paths": sorted(str(path) for path in finding.get("paths", [])),
        "details": details,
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

    grayscale = _grayscale_on_white(image).resize(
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


def _grayscale_on_white(image: Image.Image) -> Image.Image:
    """Tons de cinza com transparência composta sobre branco."""

    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        background.alpha_composite(rgba)
        return background.convert("L")
    return image.convert("L")


# Recortes centrais e rotações de quarto de volta. A combinação cobre a
# cópia recortada/girada gravada nos pixels sem depender de metadado: o
# recorte de 80% da imagem original é a vista inteira da cópia recortada.
ROBUST_CROP_FRACTIONS = (1.0, 0.8, 0.64)
ROBUST_ROTATIONS: tuple[Image.Transpose | None, ...] = (
    None,
    Image.Transpose.ROTATE_90,
    Image.Transpose.ROTATE_180,
    Image.Transpose.ROTATE_270,
)
_DCT_COSINES = tuple(
    tuple(math.cos((2 * x + 1) * u * math.pi / 64) for x in range(32))
    for u in range(8)
)


def compute_phash(image: Image.Image) -> int:
    """pHash DCT 8x8 de uma vista quadrada da imagem.

    As frequências baixas mudam pouco com recompressão, leve recorte e
    pequena rotação. O bit do coeficiente DC guarda se a vista é clara ou
    escura no geral; os outros 63 comparam cada coeficiente com a mediana.
    """

    gray = _grayscale_on_white(image).resize((32, 32), Image.Resampling.LANCZOS)
    pixels = gray.tobytes()
    rows: list[list[float]] = []
    for y in range(32):
        row = pixels[y * 32 : (y + 1) * 32]
        rows.append(
            [sum(row[x] * _DCT_COSINES[u][x] for x in range(32)) for u in range(8)]
        )
    coefficients: list[float] = []
    for v in range(8):
        for u in range(8):
            coefficients.append(
                sum(rows[y][u] * _DCT_COSINES[v][y] for y in range(32))
            )
    ordered = sorted(coefficients[1:])
    median = ordered[len(ordered) // 2]
    value = 0
    for index, coefficient in enumerate(coefficients):
        value <<= 1
        if index == 0:
            if sum(pixels) / len(pixels) >= 128:
                value |= 1
        elif coefficient > median:
            value |= 1
    return value


def compute_robust_hashes(image: Image.Image) -> tuple[int, ...]:
    """pHashes das vistas recortadas/giradas usadas na comparação robusta."""

    gray = _grayscale_on_white(image)
    width, height = gray.size
    side = min(width, height)
    left = (width - side) // 2
    top = (height - side) // 2
    square = gray.crop((left, top, left + side, top + side))
    hashes: list[int] = []
    for fraction in ROBUST_CROP_FRACTIONS:
        crop_side = max(1, round(side * fraction))
        offset = (side - crop_side) // 2
        view = square.crop(
            (offset, offset, offset + crop_side, offset + crop_side)
        )
        for rotation in ROBUST_ROTATIONS:
            hashes.append(compute_phash(view if rotation is None else view.transpose(rotation)))

    # Vista alinhada pelo eixo principal dos momentos de brilho. Girar a
    # imagem gira o eixo junto, então a vista canônica dos dois lados se
    # aproxima mesmo quando a rotação gravada não é múltipla de 90 graus.
    # A ambiguidade de 180 graus entra como segunda orientação. Em imagem
    # quase simétrica o eixo é instável; o limiar conservador e o
    # histograma evitam transformar essa instabilidade em falso positivo.
    thumb = square.resize((64, 64), Image.Resampling.LANCZOS)
    pixels = thumb.tobytes()
    mean = sum(pixels) / len(pixels)
    weight_sum = x_sum = y_sum = xx_sum = yy_sum = xy_sum = 0.0
    for y in range(64):
        offset = y * 64
        for x in range(64):
            weight = abs(pixels[offset + x] - mean) + 1.0
            weight_sum += weight
            x_sum += weight * x
            y_sum += weight * y
            xx_sum += weight * x * x
            yy_sum += weight * y * y
            xy_sum += weight * x * y
    mean_x = x_sum / weight_sum
    mean_y = y_sum / weight_sum
    covariance_xx = xx_sum / weight_sum - mean_x * mean_x
    covariance_yy = yy_sum / weight_sum - mean_y * mean_y
    covariance_xy = xy_sum / weight_sum - mean_x * mean_y
    angle = 0.5 * math.degrees(
        math.atan2(2 * covariance_xy, covariance_xx - covariance_yy)
    )
    for extra in (0.0, 180.0):
        aligned = square.rotate(
            angle + extra,
            resample=Image.Resampling.BICUBIC,
            fillcolor=int(mean),
        )
        for fraction in ROBUST_CROP_FRACTIONS:
            crop_side = max(1, round(side * fraction))
            offset = (side - crop_side) // 2
            hashes.append(
                compute_phash(
                    aligned.crop(
                        (offset, offset, offset + crop_side, offset + crop_side)
                    )
                )
            )
    return tuple(hashes)


def image_quality_metrics(
    image: Image.Image,
) -> tuple[float, float, float, float, tuple[float, ...]]:
    """Brilho médio, desvio, fração quase branca, nitidez e histograma.

    A miniatura limita o custo em imagem grande sem mudar a conclusão de
    "quase sólida". O histograma de 16 faixas serve de trava conservadora
    para o hash robusto: vista parecida com distribuição de brilho muito
    diferente não vira duplicata só pelo pHash.
    """

    gray = _grayscale_on_white(image)
    gray.thumbnail((256, 256), Image.Resampling.LANCZOS)
    histogram = gray.histogram()
    total = sum(histogram)
    if not total:
        return 0.0, 0.0, 0.0, 0.0, (0.0,) * 16
    mean = sum(value * count for value, count in enumerate(histogram)) / total
    variance = sum(((value - mean) ** 2) * count for value, count in enumerate(histogram)) / total
    near_white = sum(histogram[248:]) / total

    # Energia média do gradiente: borda nítida gera diferença grande entre
    # pixels vizinhos; borrão espalha a mesma transição e derruba a média.
    # É uma medida comparável dentro do mesmo dataset, não um veredito
    # absoluto sobre a foto, por isso o limiar é configurável.
    width, height = gray.size
    pixels = gray.tobytes()
    gradient_total = 0
    gradient_count = 0
    for row in range(height):
        offset = row * width
        for col in range(width - 1):
            difference = pixels[offset + col + 1] - pixels[offset + col]
            gradient_total += difference * difference
            gradient_count += 1
    for row in range(height - 1):
        offset = row * width
        for col in range(width):
            difference = pixels[offset + width + col] - pixels[offset + col]
            gradient_total += difference * difference
            gradient_count += 1
    sharpness = gradient_total / gradient_count if gradient_count else 0.0
    coarse_histogram = tuple(
        round(sum(histogram[band * 16 : (band + 1) * 16]) / total, 6)
        for band in range(16)
    )
    return (
        round(mean, 4),
        round(math.sqrt(variance), 4),
        round(near_white, 6),
        round(sharpness, 4),
        coarse_histogram,
    )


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


def inspect_image(
    root: Path,
    split: str,
    class_name: str,
    path: Path,
    report_path: str | None = None,
    robust_visual_hash: bool = True,
) -> ImageRecord:
    relative_path = report_path or path.relative_to(root).as_posix()
    if not path.is_file():
        return ImageRecord(
            path=relative_path,
            split=split,
            class_name=class_name,
            size_bytes=0,
            sha256="",
            valid=False,
            error="Arquivo listado não existe no disco.",
            error_kind="missing_file",
        )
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
            error_kind="unreadable_file",
        )

    try:
        with Image.open(path) as image:
            image_format = image.format
            mode = image.mode
            pixel_limit = Image.MAX_IMAGE_PIXELS
            if pixel_limit is not None and image.width * image.height > pixel_limit:
                raise Image.DecompressionBombError(
                    "Imagem excede o limite de pixels antes da decodificação: "
                    f"{image.width}x{image.height} > {pixel_limit} pixels."
                )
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
            robust_values = (
                compute_robust_hashes(oriented) if robust_visual_hash else ()
            )
            (
                luminance_mean,
                luminance_stddev,
                near_white_ratio,
                sharpness_score,
                luminance_histogram,
            ) = image_quality_metrics(oriented)
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
        return ImageRecord(
            path=relative_path,
            split=split,
            class_name=class_name,
            size_bytes=size,
            sha256=digest,
            valid=False,
            error=f"{type(exc).__name__}: {_safe_error(exc, root, path)}",
            error_kind="corrupt_image",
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
        robust_hashes=tuple(f"{value:016x}" for value in robust_values),
        luminance_histogram=luminance_histogram,
        exif_orientation=exif_orientation,
        orientation_applied=orientation_applied,
        luminance_mean=luminance_mean,
        luminance_stddev=luminance_stddev,
        near_white_ratio=near_white_ratio,
        sharpness_score=sharpness_score,
        aspect_ratio=round(max(width, height) / min(width, height), 4),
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


def _candidate_strategy(threshold: int) -> str:
    return "all-pairs" if threshold > 10 else "banded-index"


def _iter_candidate_hash_pairs(
    hashes: list[int], threshold: int
) -> Iterator[tuple[int, int]]:
    """Gera pares candidatos únicos sem materializar o conjunto de pares.

    No índice por bandas, um par pode aparecer em vários baldes. Ele só é
    emitido no primeiro balde em que as bandas coincidem; os outros são
    descartados na hora. A memória fica nos baldes (hashes x bandas), não
    no número de pares candidatos.
    """

    unique = sorted(set(hashes))
    for value in unique:
        yield value, value
    if threshold > 10:
        # Com limiar alto as bandas ficam pequenas demais e quase tudo vira
        # candidato. Nesse caso a varredura completa é mais previsível.
        for index, left in enumerate(unique):
            for right in unique[index + 1 :]:
                yield left, right
        return

    band_keys = {value: _band_keys(value, threshold) for value in unique}
    buckets: dict[tuple[int, int, int], list[int]] = defaultdict(list)
    for value in unique:
        for key in band_keys[value]:
            buckets[key].append(value)
    for key in sorted(buckets):
        values = sorted(set(buckets[key]))
        for index, left in enumerate(values):
            for right in values[index + 1 :]:
                first_equal = next(
                    (
                        left_key
                        for left_key, right_key in zip(
                            band_keys[left], band_keys[right], strict=True
                        )
                        if left_key == right_key
                    ),
                    None,
                )
                if first_equal == key:
                    yield left, right


def _candidate_hash_pairs(
    hashes: list[int], threshold: int
) -> tuple[set[tuple[int, int]], str]:
    """Compatibilidade: materializa candidatos só para quem pede o conjunto."""

    return set(_iter_candidate_hash_pairs(hashes, threshold)), _candidate_strategy(
        threshold
    )


def _combinations(count: int) -> int:
    return count * (count - 1) // 2


def _dhash_edge_pair_count(
    left_records: list[ImageRecord],
    right_records: list[ImageRecord],
    *,
    self_edge: bool,
) -> int:
    """Pares de registros da aresta, excluindo duplicata exata por SHA-256."""

    if self_edge:
        sha_counts = Counter(record.sha256 for record in left_records)
        return _combinations(len(left_records)) - sum(
            _combinations(count) for count in sha_counts.values()
        )
    left_sha = Counter(record.sha256 for record in left_records)
    right_sha = Counter(record.sha256 for record in right_records)
    exact = sum(left_sha[sha] * right_sha.get(sha, 0) for sha in left_sha)
    return len(left_records) * len(right_records) - exact


def _dhash_edge_cross_split_count(
    left_records: list[ImageRecord],
    right_records: list[ImageRecord],
    *,
    self_edge: bool,
    total_pairs: int,
) -> int:
    if self_edge:
        within = 0
        for split in {record.split for record in left_records}:
            split_records = [r for r in left_records if r.split == split]
            sha_counts = Counter(record.sha256 for record in split_records)
            within += _combinations(len(split_records)) - sum(
                _combinations(count) for count in sha_counts.values()
            )
        return total_pairs - within
    within = 0
    for split in {record.split for record in left_records} & {
        record.split for record in right_records
    }:
        left_split = [r for r in left_records if r.split == split]
        right_split = [r for r in right_records if r.split == split]
        left_sha = Counter(record.sha256 for record in left_split)
        right_sha = Counter(record.sha256 for record in right_split)
        exact = sum(left_sha[sha] * right_sha.get(sha, 0) for sha in left_sha)
        within += len(left_split) * len(right_split) - exact
    return total_pairs - within


def _dhash_pair_at_ordinal(
    left_records: list[ImageRecord],
    right_records: list[ImageRecord],
    *,
    self_edge: bool,
    ordinal: int,
    distance: int,
) -> dict[str, Any]:
    """Materializa um único par pelo ordinal, sem enumerar os anteriores."""

    remaining = ordinal
    if self_edge:
        for index, left in enumerate(left_records):
            partners = [
                record
                for record in left_records[index + 1 :]
                if record.sha256 != left.sha256
            ]
            if remaining < len(partners):
                right = partners[remaining]
                break
            remaining -= len(partners)
        else:  # pragma: no cover - ordinal vem da contagem da própria aresta
            raise IndexError(ordinal)
    else:
        for left in left_records:
            partners = [
                record for record in right_records if record.sha256 != left.sha256
            ]
            if remaining < len(partners):
                right = partners[remaining]
                break
            remaining -= len(partners)
        else:  # pragma: no cover - ordinal vem da contagem da própria aresta
            raise IndexError(ordinal)
    first, second = sorted((left, right), key=lambda record: record.path)
    return {
        "left": first.path,
        "right": second.path,
        "distance": distance,
        "method": "dhash",
        "cross_split": first.split != second.split,
    }


ROBUST_HISTOGRAM_MAX_DISTANCE = 0.4


def _robust_match(
    left: ImageRecord,
    right: ImageRecord,
    *,
    robust_threshold: int,
    dhash_threshold: int,
) -> tuple[int, int, int, float | None] | None:
    """Melhor casamento robusto canônico entre dois registros, se houver.

    Devolve distância, índices das vistas e distância de histograma. Par já
    encontrado pelo dHash ou duplicata exata não entra de novo: o hash
    robusto é adicional, para recorte/rotação que o dHash perdeu.
    """

    if left.sha256 == right.sha256:
        return None
    if left.dhash and right.dhash:
        dhash_distance = hamming_distance(
            int(left.dhash, 16), int(right.dhash, 16)
        )
        if dhash_distance <= dhash_threshold:
            return None
    if not left.robust_hashes or not right.robust_hashes:
        return None
    best: tuple[int, int, int] | None = None
    for left_index, left_hash in enumerate(left.robust_hashes):
        left_value = int(left_hash, 16)
        for right_index, right_hash in enumerate(right.robust_hashes):
            distance = hamming_distance(left_value, int(right_hash, 16))
            candidate = (distance, left_index, right_index)
            if best is None or candidate < best:
                best = candidate
                if distance == 0 and left_index == 0 and right_index == 0:
                    break
    if best is None or best[0] > robust_threshold:
        return None
    histogram_distance: float | None = None
    if left.luminance_histogram and right.luminance_histogram:
        histogram_distance = round(
            sum(
                abs(a - b)
                for a, b in zip(
                    left.luminance_histogram,
                    right.luminance_histogram,
                    strict=True,
                )
            )
            / 2,
            4,
        )
        if histogram_distance > ROBUST_HISTOGRAM_MAX_DISTANCE:
            return None
    return best[0], best[1], best[2], histogram_distance


def _iter_robust_matches(
    valid: list[ImageRecord],
    *,
    robust_threshold: int,
    dhash_threshold: int,
    stats: dict[str, int],
) -> Iterator[tuple[int, int, int, float | None]]:
    """Gera cada casamento robusto uma vez, sem conjunto de pares.

    As vistas entram num índice por bandas. Um mesmo par de registros pode
    ser gerado por várias combinações de vistas; ele só é emitido quando a
    combinação geradora é a canônica (menor distância, depois menores
    índices), então não é preciso guardar pares já vistos.
    """

    entries_by_hash: dict[int, list[tuple[int, int]]] = defaultdict(list)
    for record_index, record in enumerate(valid):
        for variant_index, value in enumerate(record.robust_hashes):
            entries_by_hash[int(value, 16)].append((record_index, variant_index))
    stats["unique_robust_hashes"] = len(entries_by_hash)

    for left_hash, right_hash in _iter_candidate_hash_pairs(
        list(entries_by_hash), robust_threshold
    ):
        if hamming_distance(left_hash, right_hash) > robust_threshold:
            continue
        left_entries = entries_by_hash[left_hash]
        right_entries = entries_by_hash[right_hash]
        if left_hash == right_hash:
            entry_pairs = [
                (left_entries[i], left_entries[j])
                for i in range(len(left_entries))
                for j in range(i + 1, len(left_entries))
            ]
        else:
            entry_pairs = [
                (left_entry, right_entry)
                for left_entry in left_entries
                for right_entry in right_entries
            ]
        for (left_index, left_variant), (right_index, right_variant) in entry_pairs:
            if left_index == right_index:
                continue
            stats["robust_candidate_pairs_checked"] += 1
            first_index, second_index = sorted((left_index, right_index))
            first_variant, second_variant = (
                (left_variant, right_variant)
                if left_index == first_index
                else (right_variant, left_variant)
            )
            match = _robust_match(
                valid[first_index],
                valid[second_index],
                robust_threshold=robust_threshold,
                dhash_threshold=dhash_threshold,
            )
            if match is None:
                continue
            distance, canonical_first, canonical_second, histogram_distance = match
            if (first_variant, second_variant) != (
                canonical_first,
                canonical_second,
            ):
                continue
            yield first_index, second_index, distance, histogram_distance


def visual_duplicate_analysis(
    records: list[ImageRecord],
    threshold: int,
    *,
    max_reported_pairs: int = 10000,
    robust_threshold: int = 2,
    robust_enabled: bool = True,
) -> tuple[list[list[ImageRecord]], list[dict[str, Any]], dict[str, Any]]:
    """Grupos, amostra de pares e estatísticas sem materializar todos os pares.

    A primeira passada conta pares por multiplicidade dos grupos de hash e
    une os componentes. A segunda regenera as arestas para somar as
    estatísticas por cluster e materializar só os pares amostrados, pelo
    ordinal. `max_reported_pairs=0` é o único modo que lista todos os
    pares, porque foi isso que o usuário pediu.
    """

    valid = [record for record in records if record.valid and record.dhash]
    index_by_id = {id(record): index for index, record in enumerate(valid)}
    records_by_hash: dict[int, list[ImageRecord]] = defaultdict(list)
    for record in valid:
        records_by_hash[int(str(record.dhash), 16)].append(record)
    for group in records_by_hash.values():
        group.sort(key=lambda record: record.path)

    union_find = UnionFind(len(valid))
    distance_sum: dict[str, int] = {record.path: 0 for record in valid}
    checked_hash_pairs = 0
    dhash_pairs_total = 0

    def dhash_edges() -> Iterator[tuple[list[ImageRecord], list[ImageRecord], bool, int, int]]:
        nonlocal checked_hash_pairs
        for left_hash, right_hash in _iter_candidate_hash_pairs(
            list(records_by_hash), threshold
        ):
            checked_hash_pairs += 1
            distance = hamming_distance(left_hash, right_hash)
            if distance > threshold:
                continue
            left_records = records_by_hash[left_hash]
            right_records = records_by_hash[right_hash]
            self_edge = left_hash == right_hash
            pair_count = _dhash_edge_pair_count(
                left_records, right_records, self_edge=self_edge
            )
            if pair_count:
                yield left_records, right_records, self_edge, distance, pair_count

    for left_records, right_records, self_edge, distance, pair_count in dhash_edges():
        dhash_pairs_total += pair_count
        members = left_records if self_edge else left_records + right_records
        first_index = index_by_id[id(members[0])]
        for record in members[1:]:
            union_find.union(first_index, index_by_id[id(record)])
        if self_edge:
            sha_counts = Counter(record.sha256 for record in left_records)
            for record in left_records:
                partners = len(left_records) - sha_counts[record.sha256]
                distance_sum[record.path] += distance * partners
        else:
            left_sha = Counter(record.sha256 for record in left_records)
            right_sha = Counter(record.sha256 for record in right_records)
            for record in left_records:
                partners = len(right_records) - right_sha.get(record.sha256, 0)
                distance_sum[record.path] += distance * partners
            for record in right_records:
                partners = len(left_records) - left_sha.get(record.sha256, 0)
                distance_sum[record.path] += distance * partners
    dhash_checked_first_pass = checked_hash_pairs

    robust_stats: dict[str, int] = {
        "robust_candidate_pairs_checked": 0,
        "unique_robust_hashes": 0,
    }
    robust_pairs_total = 0
    if robust_enabled:
        for first_index, second_index, distance, _hist in _iter_robust_matches(
            valid,
            robust_threshold=robust_threshold,
            dhash_threshold=threshold,
            stats=robust_stats,
        ):
            robust_pairs_total += 1
            union_find.union(first_index, second_index)
            distance_sum[valid[first_index].path] += distance
            distance_sum[valid[second_index].path] += distance
    robust_checked_first_pass = robust_stats["robust_candidate_pairs_checked"]

    grouped: dict[int, list[ImageRecord]] = defaultdict(list)
    for index, record in enumerate(valid):
        grouped[union_find.find(index)].append(record)
    groups = [group for group in grouped.values() if len(group) > 1]
    for group in groups:
        group.sort(key=lambda record: record.path)
    groups.sort(key=lambda group: group[0].path)
    group_index_by_root = {
        union_find.find(index_by_id[id(group[0])]): index
        for index, group in enumerate(groups)
    }

    total_pairs = dhash_pairs_total + robust_pairs_total
    if max_reported_pairs == 0 or total_pairs <= max_reported_pairs:
        sample_targets: set[int] | None = None
    elif max_reported_pairs == 1:
        sample_targets = {0}
    else:
        sample_targets = {
            round(index * (total_pairs - 1) / (max_reported_pairs - 1))
            for index in range(max_reported_pairs)
        }

    cluster_stats: list[dict[str, Any]] = [
        {
            "pair_count": 0,
            "dhash_pair_count": 0,
            "robust_pair_count": 0,
            "cross_split_pair_count": 0,
            "distance_total": 0,
            "min_distance": None,
            "max_distance": None,
            "dhash_distance_total": 0,
            "dhash_min_distance": None,
            "dhash_max_distance": None,
            "robust_distance_total": 0,
            "robust_min_distance": None,
            "robust_max_distance": None,
        }
        for _group in groups
    ]

    def add_cluster_stats(
        group_index: int,
        *,
        method: str,
        distance: int,
        pair_count: int,
        cross_split_pair_count: int,
    ) -> None:
        stats = cluster_stats[group_index]
        stats["pair_count"] += pair_count
        stats[f"{method}_pair_count"] += pair_count
        stats["cross_split_pair_count"] += cross_split_pair_count
        stats["distance_total"] += distance * pair_count
        stats[f"{method}_distance_total"] += distance * pair_count
        for prefix in ("", f"{method}_"):
            minimum = stats[f"{prefix}min_distance"]
            maximum = stats[f"{prefix}max_distance"]
            stats[f"{prefix}min_distance"] = (
                distance if minimum is None else min(minimum, distance)
            )
            stats[f"{prefix}max_distance"] = (
                distance if maximum is None else max(maximum, distance)
            )

    reported_pairs: list[dict[str, Any]] = []
    ordinal = 0
    checked_hash_pairs = 0
    for left_records, right_records, self_edge, distance, pair_count in dhash_edges():
        root = union_find.find(index_by_id[id(left_records[0])])
        group_index = group_index_by_root[root]
        add_cluster_stats(
            group_index,
            method="dhash",
            distance=distance,
            pair_count=pair_count,
            cross_split_pair_count=_dhash_edge_cross_split_count(
                left_records,
                right_records,
                self_edge=self_edge,
                total_pairs=pair_count,
            ),
        )
        if sample_targets is None:
            targets = range(pair_count)
        else:
            targets = sorted(
                target - ordinal
                for target in sample_targets
                if ordinal <= target < ordinal + pair_count
            )
        for target in targets:
            reported_pairs.append(
                _dhash_pair_at_ordinal(
                    left_records,
                    right_records,
                    self_edge=self_edge,
                    ordinal=target,
                    distance=distance,
                )
            )
        ordinal += pair_count

    if robust_enabled:
        robust_stats["robust_candidate_pairs_checked"] = 0
        for first_index, second_index, distance, histogram_distance in _iter_robust_matches(
            valid,
            robust_threshold=robust_threshold,
            dhash_threshold=threshold,
            stats=robust_stats,
        ):
            first = valid[first_index]
            second = valid[second_index]
            root = union_find.find(first_index)
            add_cluster_stats(
                group_index_by_root[root],
                method="robust",
                distance=distance,
                pair_count=1,
                cross_split_pair_count=1 if first.split != second.split else 0,
            )
            if sample_targets is None or ordinal in sample_targets:
                left, right = sorted((first, second), key=lambda record: record.path)
                reported_pairs.append(
                    {
                        "left": left.path,
                        "right": right.path,
                        "distance": distance,
                        "method": "robust",
                        "cross_split": left.split != right.split,
                        "histogram_distance": histogram_distance,
                    }
                )
            ordinal += 1

    for group, stats in zip(groups, cluster_stats, strict=True):
        representative = min(
            group, key=lambda record: (distance_sum[record.path], record.path)
        )
        stats["representative"] = representative.path
        stats["representative_distance_sum"] = distance_sum[representative.path]
        for prefix in ("", "dhash_", "robust_"):
            count = stats[f"{prefix}pair_count"] if prefix else stats["pair_count"]
            stats[f"{prefix}mean_distance"] = (
                round(stats[f"{prefix}distance_total"] / count, 4) if count else None
            )

    reported_pairs.sort(
        key=lambda pair: (pair["distance"], pair["left"], pair["right"], pair["method"])
    )
    unique_hashes = len(records_by_hash)
    stats: dict[str, Any] = {
        "strategy": _candidate_strategy(threshold),
        "unique_dhashes": unique_hashes,
        "candidate_hash_pairs_checked": dhash_checked_first_pass,
        "total_hash_pairs": unique_hashes * (unique_hashes + 1) // 2,
        "dhash_duplicate_pairs_total": dhash_pairs_total,
        "robust_enabled": robust_enabled,
        "robust_threshold": robust_threshold if robust_enabled else None,
        "robust_strategy": _candidate_strategy(robust_threshold)
        if robust_enabled
        else None,
        "unique_robust_hashes": robust_stats["unique_robust_hashes"],
        "robust_candidate_pairs_checked": robust_checked_first_pass,
        "robust_duplicate_pairs_total": robust_pairs_total,
        "duplicate_pairs_total": total_pairs,
        "duplicate_pairs_reported": len(reported_pairs),
        "pairs_materialized": len(reported_pairs),
        "cluster_stats": cluster_stats,
    }
    return groups, reported_pairs, stats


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
    groups: list[list[ImageRecord]],
    pairs: list[dict[str, Any]] | None = None,
    cluster_stats: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Resume cada grupo visual como cluster legível.

    Com `cluster_stats`, as estatísticas vêm da contagem por multiplicidade
    e não dependem da lista de pares, que pode estar amostrada. Sem elas,
    o resumo é calculado dos pares recebidos, como nas versões anteriores.
    """

    clusters: list[dict[str, Any]] = []
    for index, group in enumerate(groups, start=1):
        base = serialize_group(group)
        if cluster_stats is not None:
            stats = cluster_stats[index - 1]
            summary = {
                "representative": stats["representative"],
                "representative_distance_sum": stats["representative_distance_sum"],
                "pair_count": stats["pair_count"],
                "dhash_pair_count": stats["dhash_pair_count"],
                "robust_pair_count": stats["robust_pair_count"],
                "cross_split_pair_count": stats["cross_split_pair_count"],
                "min_distance": stats["min_distance"],
                "max_distance": stats["max_distance"],
                "mean_distance": stats["mean_distance"],
                "dhash_min_distance": stats["dhash_min_distance"],
                "dhash_max_distance": stats["dhash_max_distance"],
                "dhash_mean_distance": stats["dhash_mean_distance"],
                "robust_min_distance": stats["robust_min_distance"],
                "robust_max_distance": stats["robust_max_distance"],
                "robust_mean_distance": stats["robust_mean_distance"],
            }
        else:
            paths = {record.path for record in group}
            cluster_pairs = [
                pair
                for pair in (pairs or [])
                if pair["left"] in paths and pair["right"] in paths
            ]
            distance_sum: dict[str, int] = {record.path: 0 for record in group}
            for pair in cluster_pairs:
                distance_sum[pair["left"]] += int(pair["distance"])
                distance_sum[pair["right"]] += int(pair["distance"])
            representative = min(
                group, key=lambda record: (distance_sum[record.path], record.path)
            )
            distances = [int(pair["distance"]) for pair in cluster_pairs]
            summary = {
                "representative": representative.path,
                "representative_distance_sum": distance_sum[representative.path],
                "pair_count": len(cluster_pairs),
                "dhash_pair_count": sum(
                    1 for pair in cluster_pairs if pair.get("method", "dhash") == "dhash"
                ),
                "robust_pair_count": sum(
                    1 for pair in cluster_pairs if pair.get("method") == "robust"
                ),
                "cross_split_pair_count": sum(
                    1 for pair in cluster_pairs if pair.get("cross_split")
                ),
                "min_distance": min(distances) if distances else None,
                "max_distance": max(distances) if distances else None,
                "mean_distance": (
                    round(sum(distances) / len(distances), 4) if distances else None
                ),
            }
        clusters.append(
            {
                "id": f"cluster-{index:03d}",
                **base,
                **summary,
                "members": [
                    {
                        "path": record.path,
                        "split": record.split,
                        "class_name": record.class_name,
                        "dhash": record.dhash,
                        "robust_hashes": list(record.robust_hashes),
                    }
                    for record in group
                ],
            }
        )
    return clusters


def sample_duplicate_pairs(
    pairs: list[dict[str, Any]], limit: int
) -> list[dict[str, Any]]:
    """Amostra determinística e espalhada dos pares para o relatório.

    Pegar só os primeiros enviesaria a amostra para a menor distância e
    para os primeiros caminhos. Os índices igualmente espaçados cobrem o
    conjunto ordenado inteiro. `limit=0` significa sem limite.
    """

    if limit == 0 or len(pairs) <= limit:
        return list(pairs)
    if limit == 1:
        return [pairs[0]]
    indexes = {
        round(index * (len(pairs) - 1) / (limit - 1)) for index in range(limit)
    }
    return [pairs[index] for index in sorted(indexes)]


DEFAULT_RULES = {
    "corrupt_images": True,
    "exact_duplicates": True,
    "visual_duplicates": True,
    "leakage": True,
    "missing_classes": True,
    "class_imbalance": True,
    "split_proportions": True,
    "image_quality": True,
    "blur": True,
    "resolution": True,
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
    manifest_path: Path | None = None,
    manifest_default_split: str | None = None,
    blank_white_ratio: float = 0.98,
    solid_stddev: float = 2.0,
    min_image_dimension: int = 32,
    max_image_dimension: int = 8192,
    max_aspect_ratio: float = 10.0,
    blur_threshold: float = 10.0,
    max_reported_duplicate_pairs: int = 10000,
    robust_visual_hash: bool = True,
    robust_hash_threshold: int = 2,
    allow_external_manifest_paths: bool = False,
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

    if not math.isfinite(blank_white_ratio) or not 0 < blank_white_ratio <= 1:
        raise AuditInputError("--blank-white-ratio deve estar entre 0 (exclusivo) e 1.")
    if not math.isfinite(solid_stddev) or not 0 <= solid_stddev <= 255:
        raise AuditInputError("--solid-stddev deve estar entre 0 e 255.")
    for name, value in (
        ("--min-dimension", min_image_dimension),
        ("--max-dimension", max_image_dimension),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise AuditInputError(f"{name} deve ser um inteiro positivo.")
    if max_image_dimension < min_image_dimension:
        raise AuditInputError("--max-dimension não pode ser menor que --min-dimension.")
    if not math.isfinite(max_aspect_ratio) or max_aspect_ratio < 1:
        raise AuditInputError("--max-aspect-ratio deve ser finito e maior ou igual a 1.")
    if not math.isfinite(blur_threshold) or blur_threshold < 0:
        raise AuditInputError("--blur-threshold deve ser finito e maior ou igual a 0.")
    if not isinstance(robust_visual_hash, bool):
        raise AuditInputError("robust_visual_hash deve ser true ou false.")
    if (
        isinstance(robust_hash_threshold, bool)
        or not isinstance(robust_hash_threshold, int)
        or not 0 <= robust_hash_threshold <= 16
    ):
        raise AuditInputError(
            "--robust-hash-threshold deve ser um inteiro entre 0 e 16. "
            "O padrão conservador é 2."
        )
    if not isinstance(allow_external_manifest_paths, bool):
        raise AuditInputError(
            "allow_external_manifest_paths deve ser true ou false."
        )
    if (
        isinstance(max_reported_duplicate_pairs, bool)
        or not isinstance(max_reported_duplicate_pairs, int)
        or max_reported_duplicate_pairs < 0
    ):
        raise AuditInputError(
            "--max-duplicate-pairs deve ser um inteiro maior ou igual a 0 "
            "(0 = sem limite)."
        )

    given_root = root.expanduser()
    if manifest_path is not None and given_root.is_file():
        raise AuditInputError(
            "Informe o manifesto como caminho principal ou com --manifest, não os dois."
        )
    manifest_file = manifest_path
    if manifest_file is None and given_root.is_file():
        if given_root.suffix.lower() not in {".csv", ".json", ".jsonl", ".xml"}:
            raise AuditInputError(
                "O caminho principal deve ser o diretório do dataset ou um "
                "manifesto .csv, .json, .jsonl ou .xml."
            )
        manifest_file = given_root

    tasks: list[tuple[str, str, Path, str | None]] = []
    ignored_files = 0
    split_labels: dict[str, str] = {}
    if manifest_file is not None:
        from .manifest import load_manifest, manifest_format

        manifest_resolved = manifest_file.expanduser().resolve()
        root = manifest_resolved.parent
        entries = load_manifest(
            manifest_resolved,
            manifest_default_split,
            allow_external_paths=allow_external_manifest_paths,
        )
        for entry in entries:
            split_labels[entry.split] = "(manifesto)"
            tasks.append(
                (entry.split, entry.class_name, entry.resolved_path, entry.report_path)
            )
        input_info: dict[str, Any] = {
            "type": "manifest",
            "format": manifest_format(manifest_resolved),
            "name": manifest_resolved.name,
            "entries": len(entries),
        }
        dataset_name = manifest_resolved.name
    else:
        root = given_root.resolve()
        split_dirs = discover_splits(root)
        for split in CANONICAL_SPLITS:
            split_dir = split_dirs.get(split)
            if split_dir is None:
                continue
            split_labels[split] = split_dir.name
            image_files, ignored = iter_image_files(split_dir)
            ignored_files += ignored
            tasks.extend(
                (split, class_name, path, None) for path, class_name in image_files
            )
        input_info = {"type": "directory", "name": root.name, "entries": len(tasks)}
        dataset_name = root.name

    def inspect_task(task: tuple[str, str, Path, str | None]) -> ImageRecord:
        split, class_name, path, report_path = task
        return inspect_image(
            root,
            split,
            class_name,
            path,
            report_path,
            robust_visual_hash=robust_visual_hash,
        )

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
        records,
        phash_threshold,
        max_reported_pairs=max_reported_duplicate_pairs,
        robust_threshold=robust_hash_threshold,
        robust_enabled=robust_visual_hash,
    )

    exact_leakage = [group for group in exact_groups if len({r.split for r in group}) > 1]
    visual_leakage = [group for group in visual_groups if len({r.split for r in group}) > 1]

    all_classes = sorted({record.class_name for record in records})
    split_summaries: dict[str, Any] = {}
    findings: list[Finding] = []

    for split in CANONICAL_SPLITS:
        if split not in split_labels:
            continue
        split_records = [record for record in records if record.split == split]
        split_valid = [record for record in split_records if record.valid]
        class_counts = Counter(record.class_name for record in split_valid)
        counts = {class_name: class_counts.get(class_name, 0) for class_name in all_classes}
        present_counts = [count for count in counts.values() if count > 0]
        ratio = (max(present_counts) / min(present_counts)) if present_counts else None
        missing_classes = [class_name for class_name, count in counts.items() if count == 0]

        split_summaries[split] = {
            "directory": split_labels[split],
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
        missing = record.error_kind == "missing_file"
        findings.append(
            Finding(
                severity="critical",
                kind="missing_file" if missing else "corrupt_image",
                message=(
                    f"Arquivo do manifesto não encontrado: {record.path}"
                    if missing
                    else f"Imagem corrompida ou ilegível: {record.path}"
                ),
                paths=(record.path,),
                details={
                    "error": record.error,
                    "split": record.split,
                    "class_name": record.class_name,
                },
            )
        )

    def is_blank(record: ImageRecord) -> bool:
        return bool(
            record.valid
            and record.near_white_ratio is not None
            and record.near_white_ratio >= blank_white_ratio
            and (record.luminance_stddev or 0) <= max(solid_stddev, 5.0)
        )

    def is_solid(record: ImageRecord) -> bool:
        return bool(
            record.valid
            and record.luminance_stddev is not None
            and record.luminance_stddev <= solid_stddev
        )

    def is_blurry(record: ImageRecord) -> bool:
        # Imagem em branco/sólida já tem alerta próprio; borrão é para a
        # imagem que tem conteúdo, mas perdeu as bordas.
        return bool(
            record.valid
            and record.sharpness_score is not None
            and record.sharpness_score < blur_threshold
            and not is_blank(record)
            and not is_solid(record)
            and (record.width or 0) >= 16
            and (record.height or 0) >= 16
        )

    def resolution_reasons(record: ImageRecord) -> list[str]:
        if not record.valid or not record.width or not record.height:
            return []
        reasons = []
        smallest = min(record.width, record.height)
        largest = max(record.width, record.height)
        if smallest < min_image_dimension:
            reasons.append(
                f"menor lado com {smallest}px, abaixo do mínimo de {min_image_dimension}px"
            )
        if largest > max_image_dimension:
            reasons.append(
                f"maior lado com {largest}px, acima do máximo de {max_image_dimension}px"
            )
        if record.aspect_ratio is not None and record.aspect_ratio > max_aspect_ratio:
            reasons.append(
                f"proporção {record.aspect_ratio:.2f}:1, acima do máximo de "
                f"{max_aspect_ratio:.2f}:1"
            )
        return reasons

    if active_rules["image_quality"]:
        for record in valid_records:
            details = {
                "split": record.split,
                "class_name": record.class_name,
                "luminance_mean": record.luminance_mean,
                "luminance_stddev": record.luminance_stddev,
                "near_white_ratio": record.near_white_ratio,
            }
            if is_blank(record):
                findings.append(
                    Finding(
                        severity="warning",
                        kind="near_blank_image",
                        message=(
                            f"Imagem quase em branco: {record.path} "
                            f"({(record.near_white_ratio or 0):.1%} de pixels quase brancos)."
                        ),
                        paths=(record.path,),
                        details=details,
                    )
                )
            elif is_solid(record):
                findings.append(
                    Finding(
                        severity="warning",
                        kind="near_solid_image",
                        message=(
                            f"Imagem quase sólida, sem variação útil: {record.path} "
                            f"(desvio de brilho {record.luminance_stddev})."
                        ),
                        paths=(record.path,),
                        details=details,
                    )
                )
    if active_rules["blur"]:
        for record in valid_records:
            if is_blurry(record):
                findings.append(
                    Finding(
                        severity="warning",
                        kind="blurry_image",
                        message=(
                            f"Imagem possivelmente borrada: {record.path} "
                            f"(nitidez {record.sharpness_score}, limiar {blur_threshold})."
                        ),
                        paths=(record.path,),
                        details={
                            "split": record.split,
                            "class_name": record.class_name,
                            "sharpness_score": record.sharpness_score,
                            "blur_threshold": blur_threshold,
                            "luminance_stddev": record.luminance_stddev,
                        },
                    )
                )
    if active_rules["resolution"]:
        for record in valid_records:
            reasons = resolution_reasons(record)
            if reasons:
                findings.append(
                    Finding(
                        severity="warning",
                        kind="extreme_resolution",
                        message=f"Resolução extrema em {record.path}: " + "; ".join(reasons) + ".",
                        paths=(record.path,),
                        details={
                            "split": record.split,
                            "class_name": record.class_name,
                            "width": record.width,
                            "height": record.height,
                            "aspect_ratio": record.aspect_ratio,
                            "reasons": reasons,
                        },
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

    visual_clusters = serialize_visual_clusters(
        visual_groups, visual_pairs, visual_stats["cluster_stats"]
    )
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
            "dhash_pair_count": cluster["dhash_pair_count"],
            "robust_pair_count": cluster["robust_pair_count"],
            "cross_split_pair_count": cluster["cross_split_pair_count"],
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
                        "robust_threshold": robust_hash_threshold
                        if robust_visual_hash
                        else None,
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
                        "robust_threshold": robust_hash_threshold
                        if robust_visual_hash
                        else None,
                        **cluster_details,
                    },
                )
            )

    def _median(values: list[float]) -> float | None:
        if not values:
            return None
        ordered = sorted(values)
        middle = len(ordered) // 2
        if len(ordered) % 2:
            return round(ordered[middle], 4)
        return round((ordered[middle - 1] + ordered[middle]) / 2, 4)

    def _mean(values: list[float]) -> float | None:
        return round(sum(values) / len(values), 4) if values else None

    exact_paths = {record.path for group in exact_groups for record in group}
    visual_paths = {record.path for group in visual_groups for record in group}
    leakage_paths = {
        record.path for group in exact_leakage + visual_leakage for record in group
    }
    class_quality: dict[str, Any] = {}
    for class_name in all_classes:
        class_records = [r for r in records if r.class_name == class_name]
        class_valid = [r for r in class_records if r.valid]
        widths = [float(r.width) for r in class_valid if r.width]
        heights = [float(r.height) for r in class_valid if r.height]
        aspects = [r.aspect_ratio for r in class_valid if r.aspect_ratio is not None]
        class_quality[class_name] = {
            "total_images": len(class_records),
            "valid_images": len(class_valid),
            "corrupt_images": len(class_records) - len(class_valid),
            "splits": {
                split: sum(1 for r in class_valid if r.split == split)
                for split in CANONICAL_SPLITS
                if split in split_labels
            },
            "width": {
                "min": int(min(widths)) if widths else None,
                "median": _median(widths),
                "max": int(max(widths)) if widths else None,
            },
            "height": {
                "min": int(min(heights)) if heights else None,
                "median": _median(heights),
                "max": int(max(heights)) if heights else None,
            },
            "aspect_ratio": {"median": _median(aspects), "max": max(aspects) if aspects else None},
            "luminance_mean": _mean(
                [r.luminance_mean for r in class_valid if r.luminance_mean is not None]
            ),
            "luminance_stddev_mean": _mean(
                [r.luminance_stddev for r in class_valid if r.luminance_stddev is not None]
            ),
            "near_blank_images": sum(1 for r in class_valid if is_blank(r)),
            "near_solid_images": sum(
                1 for r in class_valid if is_solid(r) and not is_blank(r)
            ),
            "extreme_resolution_images": sum(
                1 for r in class_valid if resolution_reasons(r)
            ),
            "blurry_images": sum(1 for r in class_valid if is_blurry(r)),
            "sharpness_score_median": _median(
                [r.sharpness_score for r in class_valid if r.sharpness_score is not None]
            ),
            "exact_duplicate_images": sum(1 for r in class_records if r.path in exact_paths),
            "visual_duplicate_images": sum(
                1 for r in class_records if r.path in visual_paths
            ),
            "leakage_images": sum(1 for r in class_records if r.path in leakage_paths),
        }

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
        "missing_files": sum(1 for r in records if r.error_kind == "missing_file"),
        "near_blank_images": sum(1 for r in valid_records if is_blank(r)),
        "near_solid_images": sum(
            1 for r in valid_records if is_solid(r) and not is_blank(r)
        ),
        "extreme_resolution_images": sum(
            1 for r in valid_records if resolution_reasons(r)
        ),
        "blurry_images": sum(1 for r in valid_records if is_blurry(r)),
        "visual_duplicate_pairs_total": visual_stats["duplicate_pairs_total"],
        "dhash_duplicate_pairs_total": visual_stats[
            "dhash_duplicate_pairs_total"
        ],
        "robust_duplicate_pairs_total": visual_stats[
            "robust_duplicate_pairs_total"
        ],
        "visual_duplicate_pairs_reported": len(visual_pairs),
        "visual_duplicate_pairs_truncated": (
            visual_stats["duplicate_pairs_total"] > len(visual_pairs)
        ),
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
        "schema_version": "6.0",
        "tool": "Dataset Integrity Auditor",
        "tool_version": __version__,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "dataset_root": dataset_name,
        "input": input_info,
        "config": {
            "phash_algorithm": "dHash 8x8",
            "phash_threshold": phash_threshold,
            "imbalance_ratio": imbalance_ratio,
            "fail_on": fail_on,
            "jobs": jobs,
            "rules": active_rules,
            "expected_split_proportions": expected_proportions,
            "split_proportion_tolerance": split_proportion_tolerance,
            "blank_white_ratio": blank_white_ratio,
            "solid_stddev": solid_stddev,
            "min_image_dimension": min_image_dimension,
            "max_image_dimension": max_image_dimension,
            "max_aspect_ratio": max_aspect_ratio,
            "blur_threshold": blur_threshold,
            "max_reported_duplicate_pairs": max_reported_duplicate_pairs,
            "robust_visual_hash": robust_visual_hash,
            "robust_hash_algorithm": (
                "pHash DCT multivista: recortes centrais 100/80/64%, "
                "rotações de 90 graus e eixo principal; histograma de "
                "brilho como trava"
                if robust_visual_hash
                else None
            ),
            "robust_hash_threshold": robust_hash_threshold
            if robust_visual_hash
            else None,
            "robust_histogram_max_distance": ROBUST_HISTOGRAM_MAX_DISTANCE
            if robust_visual_hash
            else None,
            "allow_external_manifest_paths": allow_external_manifest_paths,
            "visual_search": {
                key: value
                for key, value in visual_stats.items()
                if key != "cluster_stats"
            },
            "supported_extensions": sorted(SUPPORTED_EXTENSIONS),
        },
        "summary": summary,
        "splits": split_summaries,
        "class_quality": class_quality,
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
