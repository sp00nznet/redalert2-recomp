"""Create ZIPs with file hashes and executable permissions."""

from __future__ import annotations

import json
import os
import shutil
import stat
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

from .state import atomic_json, file_hash, inventory
from .types import (
    PackageValidator,
    PathLike,
    Record,
)


def write_manifest(root: PathLike, metadata: Record) -> Record:
    root = Path(root)
    if (root / "package.json").exists():
        raise ValueError("package staging must be fresh")
    records = inventory(root)
    modes = {name: stat.S_IMODE((root / name).stat().st_mode) for name in records}
    manifest = {"schema": 1, **metadata, "files": records, "modes": modes}
    atomic_json(root / "package.json", manifest)
    return manifest


def extract_checked(archive: PathLike, destination: PathLike) -> tuple[Path, Record]:
    """Inspect the ZIP before extraction and restore its file permissions."""
    destination = Path(destination)
    if destination.exists():
        raise ValueError("extraction destination must be fresh")
    with zipfile.ZipFile(archive) as source:
        names, tops = set(), set()
        for info in source.infolist():
            member = PurePosixPath(info.filename)
            mode = info.external_attr >> 16
            if (
                not info.filename
                or member.is_absolute()
                or ".." in member.parts
                or "\\" in info.filename
                or member.as_posix().rstrip("/") != info.filename.rstrip("/")
                or len(member.parts) < 1
                or stat.S_ISLNK(mode)
                or info.filename in names
                or (mode and stat.S_IFMT(mode) not in (stat.S_IFREG, stat.S_IFDIR))
            ):
                raise ValueError(f"unsafe ZIP member: {info.filename}")
            names.add(info.filename)
            tops.add(member.parts[0])
        if len(tops) != 1 or source.testzip() is not None:
            raise ValueError("ZIP must have one complete package directory")
        top = next(iter(tops))
        manifest = json.loads(source.read(top + "/package.json"))
        if manifest.get("schema") != 1 or not manifest.get("files"):
            raise ValueError("missing package inventory")
        if set(manifest.get("modes", {})) != set(manifest["files"]):
            raise ValueError("package mode inventory differs")
        expected = {top + "/" + name for name in manifest["files"]} | {top + "/package.json"}
        actual = {info.filename for info in source.infolist() if not info.is_dir()}
        if actual != expected:
            raise ValueError("ZIP payload differs from package inventory")
        destination.mkdir(parents=True)
        for info in source.infolist():
            path = destination / info.filename
            if info.is_dir():
                path.mkdir(parents=True, exist_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                with source.open(info) as incoming, path.open("wb") as output:
                    shutil.copyfileobj(incoming, output)
            os.chmod(path, stat.S_IMODE(info.external_attr >> 16))
    root = destination / top
    if inventory(root, manifest["files"]) != manifest["files"]:
        raise ValueError("extracted package hashes differ")
    if any(
        stat.S_IMODE((root / name).stat().st_mode) != mode
        for name, mode in manifest["modes"].items()
    ):
        raise ValueError("extracted executable modes differ")
    return root, manifest


def publish_archive(root: PathLike, destination: PathLike, validator: PackageValidator) -> Record:
    root, destination = Path(root), Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        raise ValueError("refusing to overwrite an existing package")
    handle, name = tempfile.mkstemp(prefix=".package-", suffix=".zip", dir=destination.parent)
    os.close(handle)
    temporary = Path(name)
    try:
        with zipfile.ZipFile(
            temporary, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6
        ) as archive:
            archive.write(root, root.name + "/")
            for path in sorted(root.rglob("*")):
                if path.is_symlink():
                    raise ValueError("package symlinks are forbidden")
                archive.write(path, root.name + "/" + path.relative_to(root).as_posix())
        with tempfile.TemporaryDirectory(prefix="verify-", dir=destination.parent) as directory:
            extracted, manifest = extract_checked(
                temporary, Path(directory) / "relocated package's files"
            )
            validator(extracted, manifest)
        os.replace(temporary, destination)
        return {
            "path": destination.name,
            "sha256": file_hash(destination),
            "bytes": destination.stat().st_size,
        }
    finally:
        temporary.unlink(missing_ok=True)
