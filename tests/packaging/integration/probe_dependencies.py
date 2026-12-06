#!/usr/bin/env python3
"""Link the selected Mac stack and publish structural/library provenance."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shlex
import struct
import subprocess
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
PREFIX = Path("/opt/ra2-macos")
MODULES = ("sdl2", "SDL2_ttf", "libavformat", "libavcodec", "libavutil", "libswresample")


def command(*args: str) -> str:
    print("+", *map(str, args), flush=True)
    result = subprocess.run(list(map(str, args)), capture_output=True, text=True)
    print(result.stdout, end="", flush=True)
    print(result.stderr, end="", flush=True)
    result.check_returncode()
    return result.stdout


def inspect(path: Path) -> Any:
    if struct.unpack_from("<II", path.read_bytes()) != (0xFEEDFACF, 0x0100000C):
        raise ValueError(f"not arm64 Mach-O: {path.name}")
    loads = command("otool", "-l", path)
    minimum = re.search(r"\bminos\s+(\d+(?:\.\d+)*)", loads)
    if minimum is None or tuple(map(int, minimum[1].split("."))) not in ((11, 0), (11, 0, 0)):
        raise ValueError(f"unexpected deployment target: {path.name}")
    dependencies = []
    for line in command("otool", "-L", path).splitlines()[1:]:
        name = line.strip().split(" (", 1)[0]
        if not name:
            continue
        if name.startswith("@rpath/") or name.startswith("@loader_path/"):
            if not (PREFIX / "lib" / name.rsplit("/", 1)[1]).is_file():
                raise ValueError(f"unresolved target dylib: {name}")
        elif name.startswith(str(PREFIX) + "/lib/"):
            if not Path(name).is_file():
                raise ValueError(f"unresolved target dylib: {name}")
        elif not (name.startswith("/usr/lib/") or name.startswith("/System/Library/")):
            raise ValueError(f"unexpected dependency path: {name}")
        if any(part in name for part in ("linux-gnu", "homebrew", "/opt/homebrew/", ".so")):
            raise ValueError(f"host library contamination: {name}")
        dependencies.append(name)
    return {"architecture": "arm64", "deployment_target": minimum[1], "dependencies": dependencies}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("/tmp/ra2-dependency-probe"))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    os.environ["PKG_CONFIG_LIBDIR"] = str(PREFIX / "lib/pkgconfig")
    os.environ.pop("PKG_CONFIG_PATH", None)
    versions = {module: command("pkg-config", "--modversion", module).strip() for module in MODULES}
    flags = command("pkg-config", "--cflags", "--libs", *MODULES)
    if any(path in flags for path in ("/usr/include", "/usr/lib", "homebrew", "linux-gnu")):
        raise ValueError("pkg-config returned host dependency flags")
    probe = args.output / "dependencies"
    command(
        "/osxcross/bin/oa64-clang",
        "-mmacosx-version-min=11.0",
        ROOT / "tests/packaging/integration/dependencies.c",
        "-o",
        probe,
        *shlex.split(flags),
        "/opt/cross/lib/libclang_rt.availability.a",
    )
    probe_metadata = inspect(probe)
    inventory = []
    for path in sorted((PREFIX / "lib").glob("*.dylib")):
        if not path.is_symlink():
            inventory.append(
                {
                    "path": str(path.relative_to(PREFIX)),
                    "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                    **inspect(path),
                }
            )
    sdl3 = PREFIX / "lib/libSDL3.0.dylib"
    if not sdl3.is_file() or str(sdl3.resolve().relative_to(PREFIX)) not in {
        row["path"] for row in inventory
    }:
        raise ValueError("dynamically loaded SDL3 is missing")
    configuration = (PREFIX / "share/build-config/config_components.h").read_text()
    required = (
        "BINK_DEMUXER",
        "MP3_DEMUXER",
        "BINK_DECODER",
        "BINKAUDIO_DCT_DECODER",
        "BINKAUDIO_RDFT_DECODER",
        "MP3_DECODER",
        "MP3FLOAT_DECODER",
        "MPEGAUDIO_PARSER",
        "FILE_PROTOCOL",
    )
    for feature in required:
        if f"#define CONFIG_{feature} 1" not in configuration:
            raise ValueError(f"required FFmpeg feature missing: {feature}")
    notices = {}
    for project in ("SDL3", "sdl2-compat", "freetype", "SDL2_ttf", "ffmpeg", "compiler-rt"):
        files = [p for p in (PREFIX / "share/notices" / project).rglob("*") if p.is_file()]
        if not files:
            raise ValueError(f"missing notices: {project}")
        notices.update(
            {str(p.relative_to(PREFIX)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
        )
    lock = ROOT / "docker/dependencies.lock.json"
    locked = json.loads(lock.read_text())
    projects = locked["macos_libraries"]
    runtime = Path("/opt/cross/lib/libclang_rt.availability.a")
    receipt = {
        "schema": 1,
        "status": "succeeded",
        "builder_architecture": platform.machine(),
        "projects": {
            name: {key: record[key] for key in ("version", "sha256")}
            for name, record in projects.items()
        },
        "compiler_runtime": {
            "component": locked["compiler_rt"]["component"],
            "version": locked["compiler_rt"]["version"],
            "sha256": hashlib.sha256(runtime.read_bytes()).hexdigest(),
        },
        "dependency_lock_sha256": hashlib.sha256(lock.read_bytes()).hexdigest(),
        "sdk_system_libraries": json.loads(
            (PREFIX / "share/sdk-system-libraries.json").read_text()
        ),
        "pkg_config_versions": versions,
        "libraries": inventory,
        "notices": notices,
        "probe": {"sha256": hashlib.sha256(probe.read_bytes()).hexdigest(), **probe_metadata},
        "dynamic_loads": [
            {
                "from": "libSDL2-2.0.0.dylib",
                "library": "libSDL3.dylib",
                "source": "lib/libSDL3.0.dylib",
            }
        ],
        "runtime_validation": "not_run",
    }
    (args.output / "libraries.json").write_text(
        json.dumps(receipt, indent=2, sort_keys=True) + "\n"
    )


if __name__ == "__main__":
    main()
