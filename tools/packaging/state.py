"""Hash files and write build records without partial updates."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Iterable
from pathlib import Path

from .types import (
    Inventory,
    PathLike,
)


def json_hash(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        ).encode()
    ).hexdigest()


def file_hash(path: PathLike) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        while chunk := source.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_json(path: PathLike, value: object) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix=".receipt-", delete=False
        ) as output:
            temporary = Path(output.name)
            json.dump(value, output, indent=2, sort_keys=True, allow_nan=False)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def inventory(root: PathLike, paths: Iterable[str] | None = None) -> Inventory:
    root = Path(root).resolve()
    if paths is None:
        paths = [
            p.relative_to(root).as_posix()
            for p in root.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"
        ]
    records: Inventory = {}
    for name in sorted(paths):
        relative = Path(name)
        path = root / relative
        if relative.is_absolute() or ".." in relative.parts or path.is_symlink():
            raise ValueError(f"unsafe source/output path: {name}")
        if not path.resolve().is_relative_to(root) or not path.is_file():
            raise ValueError(f"missing/nonregular source/output: {name}")
        records[relative.as_posix()] = {"bytes": path.stat().st_size, "sha256": file_hash(path)}
    return records


def matches_inventory(root: PathLike, records: Inventory | None) -> bool:
    try:
        return records is not None and bool(records) and inventory(root, records) == records
    except (OSError, ValueError, TypeError):
        return False


def authored_files(project: PathLike) -> list[str]:
    from .source import source_files

    files = source_files(project)
    inventory(project, files)
    return files


def authored_digest(project: PathLike) -> str:
    digest = hashlib.sha256()
    for name in authored_files(project):
        encoded = name.encode("utf-8")
        content = (Path(project) / name).read_bytes()
        digest.update(len(encoded).to_bytes(8, "big") + encoded)
        digest.update(len(content).to_bytes(8, "big") + content)
    return digest.hexdigest()
