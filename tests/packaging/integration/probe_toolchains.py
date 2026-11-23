#!/usr/bin/env python3
"""Compile and inspect owned probes; never execute cross-compiled programs."""

from __future__ import annotations

import argparse
import hashlib
import json
import platform
import re
import struct
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
from tools.packaging.signatures import verify_code_pages


def command(*args: str) -> str:
    print("+", *map(str, args), flush=True)
    result = subprocess.run(list(map(str, args)), capture_output=True, text=True)
    print(result.stdout, end="", flush=True)
    print(result.stderr, end="", flush=True)
    result.check_returncode()
    return result.stdout


def macos(output: Path) -> Any:
    build = output / "macos"
    command(
        "cmake",
        "-S",
        FIXTURES / "macos",
        "-B",
        build,
        "-G",
        "Ninja",
        "-DCMAKE_BUILD_TYPE=Release",
        f"-DCMAKE_TOOLCHAIN_FILE={ROOT}/cmake/macos-cross.cmake",
    )
    command("cmake", "--build", build, "--parallel", "2")
    plain, library = build / "plain", build / "libprobe.dylib"
    dependencies = command("otool", "-L", plain)
    if "/unbundled/libprobe.dylib" not in dependencies:
        raise ValueError("probe must exercise an absolute dylib relocation")
    command(
        "install_name_tool",
        "-change",
        "/unbundled/libprobe.dylib",
        "@executable_path/libprobe.dylib",
        plain,
    )
    command("install_name_tool", "-id", "@loader_path/libprobe.dylib", library)
    relocated = command("otool", "-L", plain)
    if "@executable_path/libprobe.dylib" not in relocated or "/unbundled/" in relocated:
        raise ValueError("dylib load-path rewrite failed")
    for path in (plain, library, build / "framework"):
        header = path.read_bytes()[:32]
        if struct.unpack_from("<II", header) != (0xFEEDFACF, 0x0100000C):
            raise ValueError(f"not arm64 Mach-O: {path.name}")
        load_commands = command("otool", "-l", path)
        if not re.search(r"\bminos\s+11\.0(?:\.0)?\b", load_commands):
            raise ValueError(f"deployment target is not macOS 11: {path.name}")
        command("rcodesign", "sign", path)
        signature = command("rcodesign", "print-signature-info", path)
        if "CodeSignatureFlags(ADHOC)" not in signature:
            raise ValueError("signing did not produce an ad-hoc signature")
        # rcodesign 0.29.0 verify rejects its own empty ad-hoc CMS and warns
        # that it is buggy. Inspect the signature and independently check
        # its complete code-page inventory; native policy remains untested.
        result = subprocess.run(
            ["rcodesign", "extract", "code-directory-raw", str(path)],
            capture_output=True,
            check=True,
        )
        print(json.dumps(verify_code_pages(path.read_bytes(), result.stdout)), flush=True)
    return [plain, library, build / "framework"]


def windows(output: Path) -> Any:
    build = output / "windows"
    command(
        "cmake",
        "-S",
        FIXTURES / "windows",
        "-B",
        build,
        "-G",
        "Ninja",
        "-DCMAKE_BUILD_TYPE=Release",
        f"-DCMAKE_TOOLCHAIN_FILE={ROOT}/cmake/clang-cl-x86.cmake",
    )
    command("cmake", "--build", build, "--parallel", "2")
    exe = build / "probe.exe"
    data = exe.read_bytes()
    offset = struct.unpack_from("<I", data, 0x3C)[0]
    if data[:2] != b"MZ" or data[offset : offset + 4] != b"PE\0\0":
        raise ValueError("missing PE headers")
    if struct.unpack_from("<H", data, offset + 4)[0] != 0x14C:
        raise ValueError("Windows probe must be i686")
    if struct.unpack_from("<H", data, offset + 24)[0] != 0x10B:
        raise ValueError("Windows probe must be PE32")
    imports = command("llvm-readobj", "--file-headers", "--coff-imports", exe)
    if re.search(r"(?i)(vcruntime|msvcp|ucrtbase|msvcr)\S*\.dll", imports):
        raise ValueError("probe unexpectedly requires a dynamic CRT")
    intrinsic = next(build.rglob("clang_x86_intrinsics.c.obj"))
    # cdecl's two stack arguments, an FS-segment store, and a plain return.
    instructions = bytes.fromhex("8b4c2404 8b442408 648901 c3")
    if instructions not in intrinsic.read_bytes():
        raise ValueError("Clang intrinsic adapter does not emit the expected x86 instructions")
    command("llvm-objdump", "-d", intrinsic)
    return [exe]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("/tmp/ra2-probes"))
    parser.add_argument("--target", choices=("all", "macos", "windows"), default="all")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    receipt = {
        "schema": 1,
        "status": "running",
        "builder_architecture": platform.machine(),
        "target": args.target,
        "runtime_validation": "not_run",
        "outputs": {},
    }
    receipt_path = args.output / "probes.json"
    start = time.monotonic()
    try:
        command("python3", ROOT / "docker/check_contract.py")
        for tool in ("cmake", "ninja", "clang-cl", "lld-link", "rcodesign", "xwin"):
            command(tool, "--version")
        files = []
        if args.target in ("all", "macos"):
            files.extend(macos(args.output))
        if args.target in ("all", "windows"):
            files.extend(windows(args.output))
        receipt["outputs"] = {
            str(p.relative_to(args.output)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in files
        }
        receipt["status"] = "succeeded"
    except Exception as error:
        receipt.update(status="failed", error=str(error))
        raise
    finally:
        receipt["elapsed_seconds"] = time.monotonic() - start
        receipt_path.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
