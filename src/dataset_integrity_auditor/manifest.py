"""Leitura de manifesto de splits e exportações comuns.

O manifesto é a alternativa para dataset que não está organizado em
pastas train/val/test: cada linha aponta uma imagem, o split e a classe.
Os caminhos são resolvidos em relação à pasta do manifesto.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .audit import SPLIT_ALIASES, SUPPORTED_EXTENSIONS, AuditInputError

_PATH_KEYS = ("path", "filepath", "file_path", "file", "filename", "file_name", "image", "image_path", "img", "caminho", "arquivo")
_SPLIT_KEYS = ("split", "subset", "partition", "conjunto", "fold")
_CLASS_KEYS = ("class", "class_name", "label", "category", "category_name", "classe", "rotulo", "rótulo")


@dataclass(frozen=True)
class ManifestEntry:
    report_path: str
    resolved_path: Path
    split: str
    class_name: str
    line: int


def _pick(row: dict[str, Any], keys: tuple[str, ...]) -> Any:
    normalized = {str(key).strip().lower().lstrip("\ufeff"): value for key, value in row.items()}
    for key in keys:
        if key in normalized:
            return normalized[key]
    return None


def _has_symlink_component(base: Path, given: Path) -> bool:
    if given.is_absolute():
        return given.is_symlink()
    current = base
    for part in given.parts:
        if part in ("", "."):
            continue
        current = current / part
        if current.is_symlink():
            return True
    return False


def _entries_from_rows(
    rows: list[dict[str, Any]],
    manifest: Path,
    default_split: str | None = None,
    allow_external_paths: bool = False,
) -> list[ManifestEntry]:
    if not rows:
        raise AuditInputError("Manifesto vazio: nenhuma imagem listada.")
    entries: list[ManifestEntry] = []
    seen: dict[Path, ManifestEntry] = {}
    base = manifest.parent
    for index, row in enumerate(rows, start=1):
        line = index + 1 if manifest.suffix.lower() == ".csv" else index
        if not isinstance(row, dict):
            raise AuditInputError(f"Manifesto linha {line}: cada item deve ser um objeto.")
        row = _complete_row(row, "Manifesto", default_split)
        raw_path = _pick(row, _PATH_KEYS)
        raw_split = _pick(row, _SPLIT_KEYS)
        raw_class = _pick(row, _CLASS_KEYS)
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise AuditInputError(
                f"Manifesto linha {line}: coluna de caminho ausente ou vazia "
                f"(use uma de: {', '.join(_PATH_KEYS)})."
            )
        if not isinstance(raw_split, str) or not raw_split.strip():
            raise AuditInputError(f"Manifesto linha {line}: split ausente ou vazio.")
        split = SPLIT_ALIASES.get(raw_split.strip().lower())
        if split is None:
            raise AuditInputError(
                f"Manifesto linha {line}: split desconhecido {raw_split!r}. "
                "Use train, val/validation ou test."
            )
        if raw_class is None or (isinstance(raw_class, str) and not raw_class.strip()):
            class_name = "(sem classe)"
        elif isinstance(raw_class, str | int | float) and not isinstance(raw_class, bool):
            class_name = str(raw_class).strip()
        else:
            raise AuditInputError(f"Manifesto linha {line}: classe deve ser texto.")
        given = Path(raw_path.strip()).expanduser()
        resolved = (given if given.is_absolute() else base / given).resolve()
        base_resolved = base.resolve()
        try:
            resolved.relative_to(base_resolved)
            inside_manifest_dir = True
        except ValueError:
            inside_manifest_dir = False
        external_reasons = []
        if given.is_absolute():
            external_reasons.append("caminho absoluto")
        if ".." in given.parts:
            external_reasons.append("'..' no caminho")
        if not inside_manifest_dir:
            external_reasons.append("arquivo fora da pasta do manifesto")
        if _has_symlink_component(base, given):
            external_reasons.append("link simbólico no caminho")
        if external_reasons and not allow_external_paths:
            raise AuditInputError(
                f"Manifesto linha {line}: {raw_path!r} usa "
                + ", ".join(external_reasons)
                + ". Por segurança, caminho externo ao manifesto exige "
                "--allow-external-manifest-paths (ou "
                "allow_external_manifest_paths = true na configuração)."
            )
        if resolved.suffix.lower() not in SUPPORTED_EXTENSIONS:
            raise AuditInputError(
                f"Manifesto linha {line}: extensão não suportada em {raw_path!r}. "
                f"Aceitas: {', '.join(sorted(SUPPORTED_EXTENSIONS))}."
            )
        if inside_manifest_dir and not external_reasons:
            report_path = resolved.relative_to(base_resolved).as_posix()
        else:
            # Externa autorizada: nome estável e único sem expor o caminho
            # absoluto. O resumo curto evita colisão entre externas com o
            # mesmo nome em pastas diferentes e não muda se outra externa
            # entrar no manifesto depois.
            digest = hashlib.sha256(
                resolved.as_posix().encode("utf-8")
            ).hexdigest()[:10]
            report_path = f"@external/{digest}/{resolved.name}"
        entry = ManifestEntry(report_path, resolved, split, class_name, line)
        previous = seen.get(resolved)
        if previous is not None:
            if previous.split == split and previous.class_name == class_name:
                raise AuditInputError(
                    f"Manifesto linha {line}: imagem repetida da linha {previous.line} "
                    f"({report_path})."
                )
            raise AuditInputError(
                f"Manifesto linha {line}: {report_path} já está na linha {previous.line} "
                f"como {previous.split}/{previous.class_name}; a mesma imagem não pode "
                f"estar também em {split}/{class_name}."
            )
        seen[resolved] = entry
        entries.append(entry)
    return entries



def _split_from_path(raw_path: str) -> str | None:
    """Split só quando um segmento do caminho diz isso sem ambiguidade."""

    found = {
        SPLIT_ALIASES[part.lower()]
        for part in Path(raw_path.replace("\\", "/")).parts
        if part.lower() in SPLIT_ALIASES
    }
    if len(found) > 1:
        raise AuditInputError(
            f"Caminho com mais de um split possível: {raw_path!r}. "
            "Informe o split explicitamente no manifesto."
        )
    return found.pop() if found else None


def _class_from_path(raw_path: str) -> str | None:
    parts = Path(raw_path.replace("\\", "/")).parts
    for index, part in enumerate(parts[:-1]):
        if part.lower() in SPLIT_ALIASES and index + 1 < len(parts) - 1:
            return parts[index + 1]
    return None


def _complete_row(
    row: dict[str, Any], source: str, default_split: str | None = None
) -> dict[str, Any]:
    """Completa split/classe pelo caminho apenas quando é inequívoco."""

    completed = dict(row)
    raw_path = _pick(completed, _PATH_KEYS)
    if isinstance(raw_path, dict):
        # Exportações JSONL costumam aninhar {"image": {"path": ...}}.
        nested = _pick(raw_path, ("path", "file", "filename", "file_name"))
        if isinstance(nested, str):
            completed["path"] = nested
            raw_path = nested
    if not isinstance(raw_path, str):
        return completed
    if raw_path.strip().lower().startswith(("http://", "https://", "data:")):
        raise AuditInputError(
            f"{source}: caminho remoto não é importado ({raw_path!r}). "
            "Baixe as imagens e aponte para os arquivos locais."
        )
    explicit_split = _pick(completed, _SPLIT_KEYS)
    path_split = _split_from_path(raw_path)
    if default_split is not None:
        normalized_default = SPLIT_ALIASES.get(default_split.strip().lower())
        if normalized_default is None:
            raise AuditInputError(
                f"Split padrão desconhecido {default_split!r}. "
                "Use train, val/validation ou test."
            )
        explicit_normalized = (
            SPLIT_ALIASES.get(str(explicit_split).strip().lower())
            if isinstance(explicit_split, str)
            else None
        )
        conflicts = {
            split
            for split in (explicit_normalized, path_split)
            if split is not None and split != normalized_default
        }
        if conflicts:
            raise AuditInputError(
                f"{source}: --manifest-split {normalized_default} conflita com "
                f"o split de {raw_path!r} ({', '.join(sorted(conflicts))})."
            )
        completed["split"] = normalized_default
    elif explicit_split is None:
        if path_split is None:
            raise AuditInputError(
                f"{source}: não dá para saber o split de {raw_path!r}. "
                "A exportação precisa trazer split/subset, caminho com "
                "train, val/validation ou test, ou --manifest-split."
            )
        completed["split"] = path_split
    if _pick(completed, _CLASS_KEYS) is None:
        class_name = _class_from_path(raw_path)
        if class_name:
            completed["class"] = class_name
    return completed


def _rows_from_coco(
    data: dict[str, Any], default_split: str | None = None
) -> list[dict[str, Any]]:
    categories: dict[Any, str] = {}
    for category in data.get("categories", []):
        if isinstance(category, dict) and "id" in category:
            categories[category["id"]] = str(category.get("name") or category["id"])
    labels: dict[Any, set[str]] = {}
    for annotation in data.get("annotations", []):
        if not isinstance(annotation, dict) or "image_id" not in annotation:
            continue
        category_id = annotation.get("category_id")
        if category_id in categories:
            labels.setdefault(annotation["image_id"], set()).add(categories[category_id])
    rows: list[dict[str, Any]] = []
    for image in data.get("images", []):
        if not isinstance(image, dict):
            raise AuditInputError("COCO: cada item de 'images' deve ser um objeto.")
        image_labels = labels.get(image.get("id"), set())
        if len(image_labels) > 1:
            raise AuditInputError(
                "COCO: imagem com mais de uma categoria "
                f"({', '.join(sorted(image_labels))}) não cabe num auditor de "
                "classificação de rótulo único. Exporte um rótulo por imagem."
            )
        row: dict[str, Any] = {
            "path": image.get("file_name") or image.get("path"),
            "split": image.get("split") or image.get("subset"),
        }
        if image_labels:
            row["class"] = next(iter(image_labels))
        rows.append(_complete_row(row, "COCO", default_split))
    if not rows:
        raise AuditInputError("COCO sem imagens em 'images'.")
    return rows


def _rows_from_label_studio(
    data: list[Any], default_split: str | None = None
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for task in data:
        if not isinstance(task, dict) or not isinstance(task.get("data"), dict):
            raise AuditInputError("Label Studio: cada tarefa precisa de um objeto 'data'.")
        task_data = task["data"]
        labels: set[str] = set()
        for annotation in task.get("annotations", []) or []:
            if not isinstance(annotation, dict):
                continue
            for result in annotation.get("result", []) or []:
                if not isinstance(result, dict):
                    continue
                value = result.get("value", {})
                if not isinstance(value, dict):
                    continue
                for key in ("choices", "labels"):
                    choices = value.get(key)
                    if isinstance(choices, list):
                        labels.update(str(choice) for choice in choices if choice)
        if len(labels) > 1:
            raise AuditInputError(
                "Label Studio: tarefa com mais de um rótulo "
                f"({', '.join(sorted(labels))}) não cabe num auditor de "
                "classificação de rótulo único."
            )
        row: dict[str, Any] = {
            "path": task_data.get("image") or task_data.get("path") or task_data.get("file"),
            "split": task_data.get("split") or task_data.get("subset"),
        }
        if labels:
            row["class"] = next(iter(labels))
        rows.append(_complete_row(row, "Label Studio", default_split))
    return rows


def _rows_from_cvat(
    text: str, default_split: str | None = None
) -> list[dict[str, Any]]:
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise AuditInputError(f"Manifesto XML inválido: {exc}") from exc
    images = root.findall(".//image")
    if not images:
        raise AuditInputError(
            "XML sem elementos <image>: esperado exportação CVAT com "
            "name, subset opcional e tag/box com label."
        )
    rows: list[dict[str, Any]] = []
    for image in images:
        labels = {
            element.attrib["label"]
            for element in image.iter()
            if element is not image and element.attrib.get("label")
        }
        if len(labels) > 1:
            raise AuditInputError(
                "CVAT: imagem com mais de um rótulo "
                f"({', '.join(sorted(labels))}) não cabe num auditor de "
                "classificação de rótulo único."
            )
        row: dict[str, Any] = {
            "path": image.attrib.get("name"),
            "split": image.attrib.get("subset") or image.attrib.get("split"),
        }
        if labels:
            row["class"] = next(iter(labels))
        rows.append(_complete_row(row, "CVAT", default_split))
    return rows


def manifest_format(path: Path) -> str:
    """Nome do formato detectado, para o relatório não fingir que era CSV."""

    suffix = path.suffix.lower()
    if suffix == ".csv":
        return "csv"
    if suffix == ".jsonl":
        return "jsonl"
    if suffix == ".xml":
        return "cvat-xml"
    if suffix == ".json":
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeDecodeError, ValueError):
            return "json"
        if isinstance(data, dict) and isinstance(data.get("images"), list) and (
            "annotations" in data or "categories" in data
        ):
            return "coco-json"
        if isinstance(data, list) and data and isinstance(data[0], dict) and "data" in data[0]:
            return "label-studio-json"
        return "json"
    return suffix.lstrip(".") or "desconhecido"


def load_manifest(
    path: Path,
    default_split: str | None = None,
    *,
    allow_external_paths: bool = False,
) -> list[ManifestEntry]:
    path = path.expanduser()
    if not path.is_file():
        raise AuditInputError(f"Manifesto não encontrado: {path}")
    suffix = path.suffix.lower()
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeDecodeError) as exc:
        raise AuditInputError(f"Não foi possível ler o manifesto {path}: {exc}") from exc
    if suffix == ".csv":
        sample = text[:4096]
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        reader = csv.DictReader(io.StringIO(text), dialect=dialect)
        if not reader.fieldnames:
            raise AuditInputError("Manifesto CSV sem cabeçalho.")
        rows = [dict(row) for row in reader if any((v or "").strip() for v in row.values() if v)]
        return _entries_from_rows(rows, path.resolve(), default_split, allow_external_paths=allow_external_paths)
    if suffix == ".jsonl":
        rows = []
        for number, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                item = json.loads(line)
            except ValueError as exc:
                raise AuditInputError(f"Manifesto JSONL inválido na linha {number}: {exc}") from exc
            if not isinstance(item, dict):
                raise AuditInputError(f"Manifesto JSONL linha {number}: cada linha deve ser um objeto.")
            rows.append(item)
        return _entries_from_rows(rows, path.resolve(), default_split, allow_external_paths=allow_external_paths)
    if suffix == ".xml":
        return _entries_from_rows(_rows_from_cvat(text, default_split), path.resolve(), default_split, allow_external_paths=allow_external_paths)
    if suffix == ".json":
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise AuditInputError(f"Manifesto JSON inválido: {exc}") from exc
        if isinstance(data, dict) and isinstance(data.get("images"), list) and (
            "annotations" in data or "categories" in data
        ):
            return _entries_from_rows(_rows_from_coco(data, default_split), path.resolve(), default_split, allow_external_paths=allow_external_paths)
        if (
            isinstance(data, list)
            and data
            and isinstance(data[0], dict)
            and isinstance(data[0].get("data"), dict)
            and "annotations" in data[0]
        ):
            return _entries_from_rows(
                _rows_from_label_studio(data, default_split), path.resolve(), default_split, allow_external_paths=allow_external_paths
            )
        if isinstance(data, dict):
            for key in ("images", "items", "entries", "data"):
                if isinstance(data.get(key), list):
                    data = data[key]
                    break
            else:
                raise AuditInputError(
                    "Manifesto JSON deve ser uma lista ou um objeto com a lista em "
                    "'images', 'items' ou 'entries'."
                )
        if not isinstance(data, list):
            raise AuditInputError("Manifesto JSON deve ser uma lista de objetos.")
        return _entries_from_rows(data, path.resolve(), default_split, allow_external_paths=allow_external_paths)
    raise AuditInputError("O manifesto deve ser .csv, .json, .jsonl ou .xml (CVAT).")
