"""Leitura de manifesto CSV/JSON de splits.

O manifesto é a alternativa para dataset que não está organizado em
pastas train/val/test: cada linha aponta uma imagem, o split e a classe.
Os caminhos são resolvidos em relação à pasta do manifesto.
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .audit import SPLIT_ALIASES, SUPPORTED_EXTENSIONS, AuditInputError

_PATH_KEYS = ("path", "filepath", "file", "image", "image_path", "caminho", "arquivo")
_SPLIT_KEYS = ("split", "subset", "partition", "conjunto")
_CLASS_KEYS = ("class", "class_name", "label", "classe", "rotulo", "rótulo")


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


def _entries_from_rows(rows: list[dict[str, Any]], manifest: Path) -> list[ManifestEntry]:
    if not rows:
        raise AuditInputError("Manifesto vazio: nenhuma imagem listada.")
    entries: list[ManifestEntry] = []
    seen: dict[Path, ManifestEntry] = {}
    base = manifest.parent
    for index, row in enumerate(rows, start=1):
        line = index + 1 if manifest.suffix.lower() == ".csv" else index
        if not isinstance(row, dict):
            raise AuditInputError(f"Manifesto linha {line}: cada item deve ser um objeto.")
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
        if resolved.suffix.lower() not in SUPPORTED_EXTENSIONS:
            raise AuditInputError(
                f"Manifesto linha {line}: extensão não suportada em {raw_path!r}. "
                f"Aceitas: {', '.join(sorted(SUPPORTED_EXTENSIONS))}."
            )
        try:
            report_path = resolved.relative_to(base.resolve()).as_posix()
        except ValueError:
            # Fora da pasta do manifesto: mantém o caminho como escrito,
            # sem expor caminho absoluto da máquina no relatório.
            report_path = given.as_posix() if not given.is_absolute() else given.name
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


def load_manifest(path: Path) -> list[ManifestEntry]:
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
        return _entries_from_rows(rows, path.resolve())
    if suffix == ".json":
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise AuditInputError(f"Manifesto JSON inválido: {exc}") from exc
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
        return _entries_from_rows(data, path.resolve())
    raise AuditInputError("O manifesto deve ser um arquivo .csv ou .json.")
