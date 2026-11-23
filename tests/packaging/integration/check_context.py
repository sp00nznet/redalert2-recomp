#!/usr/bin/env python3
"""Exercise Docker's actual context filtering with harmless local sentinels."""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from tools.packaging.source import source_files


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    name = "context-sentinel-" + uuid.uuid4().hex
    excluded_dirs = [
        "game-input",
        "game",
        "original",
        "src/recomp/gen",
        "src/recomp/gen_game",
        "work",
        "dist",
        "analysis",
        "recordings",
        "artifacts",
        "runs",
        "building",
        "tools/building",
        "tools/game",
        ".git",
    ]
    sentinels, created_dirs = [], []
    try:
        for relative in excluded_dirs:
            directory = ROOT / relative
            if any(p.is_symlink() for p in [directory, *directory.parents]):
                continue
            missing = []
            cursor = directory
            while not cursor.exists():
                missing.append(cursor)
                cursor = cursor.parent
            directory.mkdir(parents=True, exist_ok=True)
            created_dirs.extend(reversed(missing))
            path = directory / name
            path.write_text("Owned harmless Docker context probe; no game content.\n")
            sentinels.append(path)
        for suffix in (".exe", ".DLL", ".mix", ".zip", ".log"):
            path = ROOT / "tools" / (name + suffix)
            path.write_text("Owned harmless excluded data probe.\n")
            sentinels.append(path)
        included = []
        for parent, suffix in (("tools", ".py"), ("src/runtime", ".c"), ("src/runtime", ".h")):
            path = ROOT / parent / (name + suffix)
            path.write_text("/* Owned future source-file inclusion probe. */\n")
            included.append(path)
        sentinels.extend(included)
        cmd = [
            "docker",
            "buildx",
            "build",
            "--target",
            "context-check",
            "-f",
            "docker/Dockerfile.packages",
            "--output",
            f"type=local,dest={output / 'export'}",
            ".",
        ]
        with (output / "build.log").open("w") as log:
            subprocess.run(cmd, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT, check=True)
        exported = output / "export/context"
        actual = sorted(str(p.relative_to(exported)) for p in exported.rglob("*") if p.is_file())
        expected = source_files(ROOT)
        if actual != expected:
            raise ValueError(
                f"context inventory differs: extra={set(actual) - set(expected)}, "
                f"missing={set(expected) - set(actual)}"
            )
        receipt = {
            "schema": 1,
            "status": "succeeded",
            "files": actual,
            "excluded_sentinels": [
                str(p.relative_to(ROOT)) for p in sentinels if p not in included
            ],
            "included_new_sources": [str(p.relative_to(ROOT)) for p in included],
            "command": cmd,
        }
        (output / "context.json").write_text(json.dumps(receipt, indent=2) + "\n")
        print(
            f"Docker context verified: {len(actual)} authored files; {len(sentinels) - len(included)} excluded and {len(included)} new sources included"
        )
    finally:
        for path in sentinels:
            path.unlink(missing_ok=True)
        for directory in reversed(created_dirs):
            directory.rmdir()


if __name__ == "__main__":
    main()
