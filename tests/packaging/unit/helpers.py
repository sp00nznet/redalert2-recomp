from __future__ import annotations

import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tools.packaging.inputs import GAMES


def pe32(timestamp: int, machine: int = 0x14C, magic: int = 0x10B) -> bytes:
    data = bytearray(1024)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 60, 128)
    data[128:132] = b"PE\0\0"
    struct.pack_into("<HHIIIHH", data, 132, machine, 1, timestamp, 0, 0, 224, 0x102)
    struct.pack_into("<H", data, 152, magic)
    struct.pack_into("<III", data, 168, 4096, 4096, 4096)
    struct.pack_into("<III", data, 180, 0x400000, 4096, 512)
    struct.pack_into("<II", data, 208, 8192, 512)
    struct.pack_into("<I", data, 244, 16)
    data[376:384] = b".text\0\0\0"
    struct.pack_into("<IIII", data, 384, 1, 4096, 512, 512)
    struct.pack_into("<I", data, 412, 0x60000020)
    data[512] = 0xC3
    return bytes(data)


def installation(root: Path) -> Path:
    root.mkdir()
    for spec in GAMES.values():
        (root / spec["exe"]).write_bytes(pe32(spec["timestamp"]))
    for name in ("binkw32.dll", "Blowfish.dll", "data.mix"):
        (root / name).write_bytes(b"owned synthetic input")
    return root


class UnitCase(unittest.TestCase):
    def setUp(self) -> None:
        network = patch("socket.socket", side_effect=AssertionError("unit test networking blocked"))
        network.start()
        self.addCleanup(network.stop)
        temporary = tempfile.TemporaryDirectory(prefix="ra2-owned-unit-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)


def project_and_toolkit(root: Path) -> tuple[Path, Path]:
    project = root / "author's project"
    toolkit = root / "pinned toolkit"
    (project / "docker").mkdir(parents=True)
    (project / "src/runtime").mkdir(parents=True)
    (project / "CMakeLists.txt").write_text("owned build source\n")
    (project / "run_lift.py").write_text("owned lift driver placeholder for fake runner\n")
    (project / "src/runtime/host.c").write_text("owned runtime source\n")
    (project / "docker/dependencies.lock.json").write_text(
        json.dumps({"schema": 1, "pcrecomp": {"commit": "a" * 40}})
    )
    from tools.packaging.source import dockerignore, policy

    rules = policy(Path(__file__).resolve().parents[3])
    rules["files"] = [".dockerignore", "CMakeLists.txt", "run_lift.py"]
    (project / "docker/source-policy.json").write_text(json.dumps(rules))
    (project / ".dockerignore").write_text(dockerignore(rules))
    for name in ("native32", "recomp32", "win32hle"):
        directory = toolkit / "runtime" / name
        directory.mkdir(parents=True)
        (directory / "owned.c").write_text("owned toolkit source\n")
    (toolkit / "tools").mkdir()
    (toolkit / "tools/owned.py").write_text("owned tool\n")
    return project, toolkit


class FakePipeline:
    def __init__(
        self, *, errors: int = 0, stubs: int = 0, interrupt: bool = False, exit_code: int = 0
    ) -> None:
        self.calls = []
        self.errors, self.stubs = errors, stubs
        self.interrupt, self.exit_code = interrupt, exit_code

    def __call__(self, argv: list[str], cwd: Path, env: dict[str, str], log: Path) -> int:
        self.calls.append(list(argv))
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("owned fake subprocess diagnostics\n")
        if self.interrupt:
            raise KeyboardInterrupt("synthetic interruption")
        if self.exit_code:
            return self.exit_code
        if "--json" in argv:
            (cwd / argv[argv.index("--json") + 1]).write_text('{"sections": [1]}')
        elif "--seeds" in argv:
            (cwd / argv[argv.index("-o") + 1]).write_text('{"classes": [1]}')
            (cwd / argv[argv.index("--seeds") + 1]).write_text("[4198400]")
        elif "--seed-functions" in argv:
            (cwd / argv[argv.index("-o") + 1]).write_text('{"functions": [{"address": 4198400}]}')
        else:
            target = argv[argv.index("--target") + 1]
            spec = next(s for s in GAMES.values() if s["target"] == target)
            generated = cwd / spec["generated"]
            generated.mkdir(parents=True)
            for name in ("recomp_dispatch.c", "recomp_funcs.h", "recomp_target.h"):
                (generated / name).write_text("owned synthetic generated source\n")
            stats = {
                "lifted": 1,
                "stubs": self.stubs,
                "errors": self.errors,
                "no_terminator": 7,
                "files": 1,
                "lines": 3,
                "unresolved": 2,
            }
            (cwd / spec["work"] / "lift_stats.json").write_text(json.dumps(stats))
        return 0
