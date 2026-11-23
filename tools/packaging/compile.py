"""Compile generated code and inspect the output without running it."""

from __future__ import annotations

import json
import os
import platform
import re
import shutil
import struct
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

import pefile

from .generate import Generation, _outputs, _stats, run_command
from .inputs import GAMES
from .state import (
    atomic_json,
    authored_digest,
    authored_files,
    file_hash,
    inventory,
    json_hash,
    matches_inventory,
)
from .types import (
    CommandRunner,
    PathLike,
    Record,
)

SYSTEM_DLLS = frozenset(
    (
        "advapi32.dll",
        "comctl32.dll",
        "comdlg32.dll",
        "ddraw.dll",
        "d3d11.dll",
        "dxgi.dll",
        "gdi32.dll",
        "imm32.dll",
        "kernel32.dll",
        "ntdll.dll",
        "ole32.dll",
        "oleaut32.dll",
        "shell32.dll",
        "shlwapi.dll",
        "user32.dll",
        "version.dll",
        "winmm.dll",
        "ws2_32.dll",
        "wsock32.dll",
        "winspool.drv",
        "setupapi.dll",
        "uuid.dll",
    )
)
GAME_DLLS = frozenset(("binkw32.dll", "blowfish.dll"))


@dataclass(frozen=True)
class Compilation:
    executable: Path
    receipt: Record
    reused: bool


def inspect_binary(path: PathLike, target: str) -> Record:
    """Read the executable headers and the libraries that it needs."""
    path = Path(path)
    data = path.read_bytes()
    if target == "windows":
        try:
            with pefile.PE(data=data, fast_load=True) as pe:
                if pe.FILE_HEADER.Machine != 0x14C or pe.OPTIONAL_HEADER.Magic != 0x10B:
                    raise ValueError("Windows output must be PE32/i386")
                pe.parse_data_directories(
                    directories=[
                        pefile.DIRECTORY_ENTRY[name]
                        for name in (
                            "IMAGE_DIRECTORY_ENTRY_IMPORT",
                            "IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT",
                        )
                    ]
                )
                imports = sorted(
                    {
                        entry.dll.decode("ascii").lower()
                        for attribute in ("DIRECTORY_ENTRY_IMPORT", "DIRECTORY_ENTRY_DELAY_IMPORT")
                        for entry in getattr(pe, attribute, [])
                    }
                )
                if any(
                    re.search(r"(vcruntime|msvcp|ucrtbase|msvcr|api-ms-win-crt)", name)
                    for name in imports
                ):
                    raise ValueError("unexpected dynamic compiler CRT")
                unknown = set(imports) - SYSTEM_DLLS - GAME_DLLS
                if unknown:
                    raise ValueError(f"unclassified Windows imports: {sorted(unknown)}")
                return {
                    "format": "PE32",
                    "architecture": "i386",
                    "imports": imports,
                    "system_imports": sorted(set(imports) & SYSTEM_DLLS),
                    "game_imports": sorted(set(imports) & GAME_DLLS),
                    "dynamic_compiler_crt": False,
                    "image_base": pe.OPTIONAL_HEADER.ImageBase,
                }
        except (pefile.PEFormatError, UnicodeError, AttributeError, struct.error) as error:
            raise ValueError("malformed Windows output") from error
    if target != "macos":
        raise ValueError("unknown compilation target")
    if len(data) < 32 or struct.unpack_from("<II", data) != (0xFEEDFACF, 0x0100000C):
        raise ValueError("Mac output must be thin arm64 Mach-O")
    count, size = struct.unpack_from("<II", data, 16)
    end, offset = 32 + size, 32
    if end > len(data) or count > size // 8:
        raise ValueError("truncated Mach-O load commands")
    dependencies, rpaths, minimum, dylib_id = [], [], None, None
    for _ in range(count):
        command, length = struct.unpack_from("<II", data, offset)
        if length < 8 or offset + length > end:
            raise ValueError("invalid Mach-O load command")
        if command in (0xC, 0xD, 0x80000018, 0x8000001F, 0x20, 0x80000023, 0x8000001C):
            if length < 12:
                raise ValueError("truncated Mach-O string command")
            start = struct.unpack_from("<I", data, offset + 8)[0]
            if not 12 <= start < length:
                raise ValueError("invalid Mach-O string offset")
            raw = data[offset + start : offset + length]
            if b"\0" not in raw:
                raise ValueError("unterminated Mach-O load path")
            name = raw.split(b"\0", 1)[0].decode("utf-8")
            if command == 0x8000001C:
                rpaths.append(name)
            elif command == 0xD:
                dylib_id = name
            else:
                dependencies.append(name)
        elif command == 0x32:
            if length < 24 or struct.unpack_from("<I", data, offset + 8)[0] != 1:
                raise ValueError("expected macOS build-version metadata")
            minimum = struct.unpack_from("<I", data, offset + 12)[0]
        elif command == 0x24:
            if length < 16:
                raise ValueError("truncated deployment metadata")
            minimum = struct.unpack_from("<I", data, offset + 8)[0]
        offset += length
    if offset != end or minimum is None:
        raise ValueError("missing/inconsistent Mach-O deployment metadata")
    version = (minimum >> 16, (minimum >> 8) & 255, minimum & 255)
    if version > (11, 0, 0):
        raise ValueError(f"deployment target exceeds macOS 11.0: {version}")
    for name in dependencies + rpaths:
        if any(part in name for part in ("linux-gnu", "homebrew", ".so")):
            raise ValueError(f"host library contamination: {name}")
    return {
        "format": "Mach-O",
        "architecture": "arm64",
        "deployment_target": ".".join(map(str, version)),
        "dependencies": dependencies,
        "rpaths": rpaths,
        "dylib_id": dylib_id,
    }


def validate_generation(generation: Generation, game: str, toolkit: Path) -> None:
    receipt, workspace = generation.receipt, generation.workspace
    if (
        receipt.get("schema") != 1
        or receipt.get("status") != "succeeded"
        or receipt.get("identity", {}).get("game") != game
        or receipt.get("key") != json_hash(receipt.get("identity"))
    ):
        raise ValueError("incomplete or mismatched generation receipt")
    if json.loads((workspace.parent / "generation.json").read_text()) != receipt:
        raise ValueError("generation completion marker changed")
    identity = receipt["identity"]
    if (
        authored_digest(workspace) != identity["authored_source_sha256"]
        or _outputs(workspace, game, authored_files(workspace)) != receipt["outputs"]
        or _stats(workspace / GAMES[game]["work"] / "lift_stats.json") != receipt["statistics"]
        or json_hash(inventory(toolkit)) != identity["toolkit_inventory_sha256"]
    ):
        raise ValueError("stale generation or toolkit contents")


def toolchain_identity(target: str, dependency_lock: str, prefix: Path) -> Record:
    tools = {
        name: file_hash(path)
        for name, path in {
            "clang": "/usr/lib/llvm-18/bin/clang",
            "linker": "/usr/lib/llvm-18/bin/lld",
            "cmake": "/usr/bin/cmake",
            "ninja": "/usr/bin/ninja",
        }.items()
    }
    result = {
        "target": target,
        "builder_architecture": platform.machine(),
        "dependency_lock_sha256": dependency_lock,
        "tools": tools,
        "stage_source_sha256": file_hash(__file__),
    }
    if target == "macos":
        manifest = json.loads((prefix / "share/validation/libraries.json").read_text())
        if (
            manifest["status"] != "succeeded"
            or manifest["dependency_lock_sha256"] != dependency_lock
        ):
            raise ValueError("stale target dependency manifest")
        for row in manifest["libraries"]:
            if file_hash(prefix / row["path"]) != row["sha256"]:
                raise ValueError(f"target library changed: {row['path']}")
        runtime = Path("/opt/cross/lib/libclang_rt.availability.a")
        if file_hash(runtime) != manifest["compiler_runtime"]["sha256"]:
            raise ValueError("compiler runtime changed")
        result["libraries_sha256"] = json_hash(manifest)
    elif not Path("/opt/xwin/crt/lib/x86/libcmt.lib").is_file():
        raise ValueError("missing locked x86 Windows SDK/CRT")
    return result


def cmake_options(workspace: Path, game: str, target: str, toolkit: Path) -> list[str]:
    toolchain = "macos-cross.cmake" if target == "macos" else "clang-cl-x86.cmake"
    options = [
        f"-DCMAKE_TOOLCHAIN_FILE={workspace / 'cmake' / toolchain}",
        f"-DPCRECOMP={toolkit}",
        f"-DRA2_TARGET={GAMES[game]['target']}",
        "-DCMAKE_BUILD_TYPE=RelWithDebInfo",
    ]
    if target == "macos":
        options.extend(
            [
                "-DCMAKE_OSX_ARCHITECTURES=arm64",
                "-DCMAKE_OSX_DEPLOYMENT_TARGET=11.0",
                "-DCMAKE_PREFIX_PATH=/opt/ra2-macos",
                "-DWITH_FFMPEG=ON",
            ]
        )
    return options


def compile_game(
    generation: Generation,
    game: str,
    target: str,
    jobs: int,
    cache_root: PathLike,
    evidence: PathLike,
    *,
    toolkit: PathLike = Path("/opt/pcrecomp"),
    prefix: PathLike = Path("/opt/ra2-macos"),
    runner: CommandRunner = run_command,
) -> Compilation:
    if game not in GAMES or target not in ("macos", "windows") or type(jobs) is not int or jobs < 1:
        raise ValueError("invalid game, target or positive job count")
    toolkit, prefix = Path(toolkit), Path(prefix)
    validate_generation(generation, game, toolkit)
    workspace = generation.workspace
    options = cmake_options(workspace, game, target, toolkit)
    tools = toolchain_identity(
        target, generation.receipt["identity"]["dependency_lock_sha256"], prefix
    )
    identity = {
        "schema": 1,
        "generation_key": generation.receipt["key"],
        "game": game,
        "target": target,
        "source_inventory_sha256": json_hash(generation.receipt["outputs"]),
        "toolchain": tools,
        "cmake_options": options,
    }
    key = json_hash(identity)
    entry = Path(cache_root) / "compilation" / key
    build, marker = entry / "build", entry / "compile.json"
    executable = build / ("ra2.exe" if target == "windows" else "ra2")
    destination = Path(evidence) / game / target
    destination.mkdir(parents=True, exist_ok=True)
    if entry.is_symlink() or build.is_symlink():
        raise ValueError("unsafe compilation cache symlink")
    try:
        receipt = json.loads(marker.read_text())
    except (OSError, ValueError):
        receipt = None
    if (
        isinstance(receipt, dict)
        and receipt.get("status") == "succeeded"
        and receipt.get("identity") == identity
        and receipt.get("key") == key
        and matches_inventory(entry, receipt.get("outputs"))
        and inspect_binary(executable, target) == receipt.get("binary")
    ):
        shutil.copy2(executable, destination / executable.name)
        atomic_json(destination / "compile.json", receipt)
        return Compilation(executable, receipt, True)
    owner = {"schema": 1, "compilation_key": key}
    if entry.exists():
        if (
            not (entry / ".owner.json").is_file()
            or json.loads((entry / ".owner.json").read_text()) != owner
        ):
            raise ValueError("refusing to replace an unowned compilation cache")
        # Keep this failed build before replacing its cache entry.
        shutil.copytree(entry, destination / ("previous-" + uuid.uuid4().hex))
        shutil.rmtree(entry)
    entry.mkdir(parents=True)
    atomic_json(entry / ".owner.json", owner)
    env = dict(
        os.environ,
        PCRECOMP=str(toolkit),
        XWIN_DIR="/opt/xwin",
        PYTHONDONTWRITEBYTECODE="1",
        PKG_CONFIG_LIBDIR=str(prefix / "lib/pkgconfig"),
        PKG_CONFIG_PATH="",
    )
    commands = [
        ("configure", ["cmake", "-S", str(workspace), "-B", str(build), "-G", "Ninja", *options]),
        ("build", ["cmake", "--build", str(build), "--parallel", str(jobs)]),
    ]
    stages: list[Record] = []
    try:
        for name, argv in commands:
            log = entry / "logs" / f"{name}.log"
            started = time.monotonic()
            stage: Record = {
                "name": name,
                "argv": argv,
                "status": "running",
                "exit_code": None,
                "log": f"logs/{name}.log",
            }
            stages.append(stage)
            code = runner(argv, workspace, env, log)
            stage.update(
                status="succeeded" if code == 0 else "failed",
                exit_code=code,
                duration=time.monotonic() - started,
            )
            if code:
                raise ValueError(f"{game}/{target} {name} exited {code}; see {log}")
        binary = inspect_binary(executable, target)
        if target == "macos":
            for dependency in binary["dependencies"]:
                if not dependency.startswith(
                    ("/usr/lib/", "/System/Library/", "@rpath/", str(prefix) + "/")
                ):
                    raise ValueError(f"unexpected Mac dependency: {dependency}")
                if (
                    dependency.startswith("@rpath/")
                    and not (prefix / "lib" / dependency[7:]).is_file()
                ):
                    raise ValueError(f"missing target dependency: {dependency}")
        validate_generation(generation, game, toolkit)
        if (
            toolchain_identity(
                target, generation.receipt["identity"]["dependency_lock_sha256"], prefix
            )
            != tools
        ):
            raise ValueError("toolchain/dependencies changed during compilation")
        outputs = inventory(entry, [executable.relative_to(entry).as_posix()])
        receipt = {
            "schema": 1,
            "status": "succeeded",
            "key": key,
            "identity": identity,
            "outputs": outputs,
            "executable": executable.relative_to(entry).as_posix(),
            "binary": binary,
            "jobs": jobs,
            "stages": stages,
            "runtime_validation": "not_run",
        }
        shutil.copy2(executable, destination / executable.name)
        shutil.copytree(entry / "logs", destination / ("logs-" + uuid.uuid4().hex))
        atomic_json(destination / "compile.json", receipt)
        atomic_json(marker, receipt)
        return Compilation(executable, receipt, False)
    except BaseException as error:
        if stages and stages[-1]["status"] == "running":
            stages[-1].update(
                status="cancelled" if isinstance(error, KeyboardInterrupt) else "failed",
                duration=time.monotonic() - started,
            )
        failure = {
            "schema": 1,
            "status": "failed",
            "key": key,
            "identity": identity,
            "error": str(error),
            "jobs": jobs,
            "stages": stages,
        }
        atomic_json(entry / "failure.json", failure)
        shutil.copytree(entry, destination / ("failed-" + uuid.uuid4().hex))
        raise
