"""Read game files without changing them. Timestamps only test version compatibility."""

from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import pefile

from .state import file_hash
from .types import (
    GameSpec,
    PathLike,
    Record,
)

GAMES: dict[str, GameSpec] = {
    "ra2": {
        "target": "game",
        "exe": "game.exe",
        "timestamp": 0x3B1EBBED,
        "work": "work/game",
        "generated": "src/recomp/gen_game",
    },
    "yr": {
        "target": "gamemd",
        "exe": "gamemd.exe",
        "timestamp": 0x3BDF544E,
        "work": "work",
        "generated": "src/recomp/gen",
    },
}
COMPANIONS = ("binkw32.dll", "blowfish.dll", "wsock32.dll")


@dataclass(frozen=True)
class Installation:
    root: Path
    record: Record

    def executable(self, game: str) -> Path:
        return self.root / self.record["executables"][game]["path"]


def _files(root: Path) -> dict[str, Path]:
    result, folded = {}, set()

    def visit(directory: Path, ancestors: set[Path]) -> None:
        resolved = directory.resolve(strict=True)
        if not resolved.is_relative_to(root) or resolved in ancestors:
            raise ValueError("escaping or cyclic installation symlink")
        for path in sorted(directory.iterdir()):
            name = path.relative_to(root).as_posix()
            if name.casefold() in folded:
                raise ValueError(f"ambiguous case-folded installation path: {name}")
            folded.add(name.casefold())
            target = path.resolve(strict=True)
            if not target.is_relative_to(root):
                raise ValueError(f"installation symlink escapes input root: {name}")
            if path.is_dir():
                visit(path, ancestors | {resolved})
            elif stat.S_ISREG(path.stat().st_mode):
                result[name] = path
            else:
                raise ValueError(f"nonregular installation file: {name}")

    visit(root, set())
    return result


def validate_installation(
    root: PathLike,
    games: Sequence[str] = ("ra2", "yr"),
    targets: Sequence[str] = ("macos", "windows"),
    *,
    require_readonly: bool = False,
) -> Installation:
    root = Path(root).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("input must be the complete game installation directory")
    if not games or any(game not in GAMES for game in games):
        raise ValueError("unknown or empty game selection")
    if not targets or any(target not in ("macos", "windows") for target in targets):
        raise ValueError("unknown or empty target selection")
    if require_readonly and not os.statvfs(root).f_flag & os.ST_RDONLY:
        raise ValueError("mount the complete installation read-only at /inputs/game")
    files = _files(root)
    top = {name.casefold(): path for name, path in files.items() if "/" not in name}
    executables = {}
    for game in games:
        spec = GAMES[game]
        path = top.get(spec["exe"])
        if path is None:
            raise ValueError(f"missing {spec['exe']}; copy the complete supported installation")
        data = path.read_bytes()
        try:
            with pefile.PE(data=data, fast_load=True) as pe:
                if pe.FILE_HEADER.Machine != 0x14C or pe.OPTIONAL_HEADER.Magic != 0x10B:
                    raise ValueError(f"{path.name} must be PE32/i386")
                extent = (
                    pe.DOS_HEADER.e_lfanew
                    + 24
                    + pe.FILE_HEADER.SizeOfOptionalHeader
                    + 40 * pe.FILE_HEADER.NumberOfSections
                )
                if extent > len(data) or not pe.FILE_HEADER.NumberOfSections:
                    raise ValueError(f"truncated PE headers: {path.name}")
                timestamp = pe.FILE_HEADER.TimeDateStamp
        except (pefile.PEFormatError, AttributeError, IndexError) as error:
            raise ValueError(f"malformed executable: {path.name}") from error
        if timestamp != spec["timestamp"]:
            raise ValueError(
                f"unsupported {path.name} timestamp 0x{timestamp:08X}; expected 0x{spec['timestamp']:08X}"
            )
        executables[game] = {
            "path": path.relative_to(root).as_posix(),
            "sha256": hashlib.sha256(data).hexdigest(),
            "bytes": len(data),
            "timestamp": timestamp,
            "machine": "i386",
            "format": "PE32",
        }
    companions = {
        name: (
            {"path": top[name].relative_to(root).as_posix(), "sha256": file_hash(top[name])}
            if name in top
            else None
        )
        for name in COMPANIONS
    }
    if "windows" in targets:
        for name in ("binkw32.dll", "blowfish.dll"):
            if companions[name] is None:
                raise ValueError(
                    f"missing Windows game companion {name}; copy the complete installation"
                )
    if not any(path.suffix.casefold() == ".mix" for path in files.values()):
        raise ValueError(
            "no MIX assets found; executables alone are insufficient, copy the complete installation"
        )
    record: Record = {
        "schema": 1,
        "games": list(games),
        "targets": list(targets),
        "executables": executables,
        "companions": companions,
        "asset_completeness": "not_proven",
        "compatibility": "timestamp_heuristic_only",
        "warnings": [
            "Copy the complete original installation; filename checks cannot prove asset completeness."
        ],
        "inventory": [
            {"path": name, "bytes": path.stat().st_size} for name, path in sorted(files.items())
        ],
    }
    if companions["wsock32.dll"] is None:
        record["warnings"].append(
            "No game-local wsock32.dll; Windows system-library resolution requires target validation."
        )
    return Installation(root, record)


def recheck(installation: Installation) -> None:
    old = installation.record
    current = validate_installation(installation.root, old["games"], old["targets"])
    if (
        current.record["executables"] != old["executables"]
        or current.record["companions"] != old["companions"]
    ):
        raise ValueError("critical installation inputs changed during the build")
