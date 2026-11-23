#!/usr/bin/env python3
"""Inspect dependency pins and the Docker source file list."""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tools.packaging.source import source_files as selected_source_files


def check_hashes(value: object) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if key.endswith("sha256"):
                if not isinstance(item, str) or not re.fullmatch(r"[0-9a-f]{64}", item):
                    raise ValueError(f"invalid {key}")
            if key.endswith("commit"):
                if not isinstance(item, str) or not re.fullmatch(r"[0-9a-f]{40}", item):
                    raise ValueError(f"invalid {key}")
            if key.endswith("digest") and isinstance(item, str):
                if not re.fullmatch(r"sha256:[0-9a-f]{64}", item):
                    raise ValueError(f"invalid {key}")
            check_hashes(item)
    elif isinstance(value, list):
        for item in value:
            check_hashes(item)


def source_files() -> list[str]:
    return selected_source_files(ROOT)


def main() -> None:
    lock_path = ROOT / "docker/dependencies.lock.json"
    lock = json.loads(lock_path.read_text())
    if lock["schema"] != 1:
        raise ValueError("unsupported dependency schema")
    check_hashes(lock)
    for name in ("ubuntu", "osxcross"):
        if set(lock[name]["linux_children"]) != {"amd64", "arm64"}:
            raise ValueError(f"incomplete builder architectures: {name}")
    for tool in lock["tools"].values():
        if set(tool["binaries"]) != {"amd64", "arm64"}:
            raise ValueError("incomplete tool architectures")
    files = source_files()
    cmake_sources = set(
        re.findall(r"\bsrc/[A-Za-z0-9_./-]+\.[ch]\b", (ROOT / "CMakeLists.txt").read_text())
    )
    missing = cmake_sources - set(files)
    if missing:
        raise ValueError(f"CMake sources missing from Docker context: {sorted(missing)}")
    print(
        json.dumps(
            {
                "schema": 1,
                "authored_files": len(files),
                "lock_sha256": hashlib.sha256(lock_path.read_bytes()).hexdigest(),
            }
        )
    )


if __name__ == "__main__":
    main()
