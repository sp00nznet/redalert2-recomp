#!/usr/bin/env python3
"""Relocate/sign/archive the owned T02 Mach-O probe without target execution."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from tools.package_macos import CrossTools, bundle_libs
from tools.packaging.archive import publish_archive, write_manifest
from tools.packaging.compile import inspect_binary
from tools.packaging.state import atomic_json, file_hash


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--probe", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    prefix = args.output / "prefix"
    (prefix / "lib").mkdir(parents=True)
    library = prefix / "lib/libprobe.dylib"
    shutil.copy2(args.probe / "libprobe.dylib", library)
    root = args.output / "Probe's relocated package"
    (root / "Probe.app/Contents/MacOS").mkdir(parents=True)
    exe = root / "Probe.app/Contents/MacOS/plain"
    shutil.copy2(args.probe / "plain", exe)
    tools = CrossTools(prefix.resolve(), {"lib/libprobe.dylib": file_hash(library)})
    frameworks = root / "Probe.app/Contents/Frameworks"
    bundle_libs(str(exe), str(frameworks), tools)
    write_manifest(root, {"platform": "owned-macho-probe"})
    checks = []

    def validate(extracted: Any, manifest: Any) -> Any:
        binary = extracted / "Probe.app/Contents/MacOS/plain"
        dylib = extracted / "Probe.app/Contents/Frameworks/libprobe.dylib"
        metadata = inspect_binary(binary, "macos")
        assert "@executable_path/../Frameworks/libprobe.dylib" in metadata["dependencies"]
        assert inspect_binary(dylib, "macos")["dylib_id"] == "@loader_path/libprobe.dylib"
        checks.extend([tools.verify(binary), tools.verify(dylib)])

    result = publish_archive(root, args.output / "probe.zip", validate)
    atomic_json(
        args.output / "probe-package.json",
        {
            "status": "succeeded",
            "archive": result,
            "extracted_signatures": checks,
            "native_execution": "not_run",
        },
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
