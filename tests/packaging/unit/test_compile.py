from __future__ import annotations

import struct
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests.packaging.unit.helpers import (
    FakePipeline,
    UnitCase,
    installation,
    pe32,
    project_and_toolkit,
)
from tools.packaging.compile import cmake_options, compile_game, inspect_binary
from tools.packaging.generate import generate
from tools.packaging.inputs import GAMES, validate_installation


def macho(*dependencies: Any, minimum: Any = 0xB0000, cpu: Any = 0x100000C) -> bytes:
    commands = [struct.pack("<6I", 0x32, 24, 1, minimum, 0x1A0100, 0)]
    for name in dependencies:
        data = name.encode() + b"\0"
        length = (24 + len(data) + 7) // 8 * 8
        commands.append(
            struct.pack("<6I", 0xC, length, 24, 0, 0, 0) + data.ljust(length - 24, b"\0")
        )
    return struct.pack(
        "<8I", 0xFEEDFACF, cpu, 0, 2, len(commands), sum(map(len, commands)), 0, 0
    ) + b"".join(commands)


class FakeCompiler:
    def __init__(self, *, code: Any = 0, output: Path = True, wrong: Any = False) -> None:
        self.calls, self.code, self.output, self.wrong = [], code, output, wrong

    def __call__(self, argv: list[str], cwd: Path, env: dict[str, str], log: Path) -> int:
        self.calls.append(argv)
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text("synthetic compiler diagnostics\n")
        if self.code:
            return self.code
        if "-S" in argv:
            self.build = Path(argv[argv.index("-B") + 1])
            self.target = "macos" if any("macos-cross" in arg for arg in argv) else "windows"
            self.build.mkdir(parents=True)
        elif self.output:
            data = (
                macho("/usr/lib/libSystem.B.dylib")
                if self.target == "macos"
                else pe32(GAMES["ra2"]["timestamp"])
            )
            (self.build / ("ra2" if self.target == "macos" else "ra2.exe")).write_bytes(
                b"ELF" if self.wrong else data
            )
        return 0


class CompilationTests(UnitCase):
    def setUp(self) -> None:
        super().setUp()
        self.project, self.toolkit = project_and_toolkit(self.root)
        screened = validate_installation(installation(self.root / "game's input"))
        self.cache, self.evidence = self.root / "cache", self.root / "evidence"
        self.generation = generate(
            screened,
            "ra2",
            self.cache,
            self.evidence,
            project=self.project,
            toolkit=self.toolkit,
            runner=FakePipeline(),
        )
        self.compiler = FakeCompiler()
        self.tools = {"locked_toolchain": "first"}
        mock = patch(
            "tools.packaging.compile.toolchain_identity", side_effect=lambda *args: dict(self.tools)
        )
        mock.start()
        self.addCleanup(mock.stop)

    def compile(self, target: str = "macos", jobs: Any = 2) -> Any:
        return compile_game(
            self.generation,
            "ra2",
            target,
            jobs,
            self.cache,
            self.evidence,
            toolkit=self.toolkit,
            runner=self.compiler,
        )

    def test_four_way_options_and_target_isolation(self) -> None:
        for game in GAMES:
            for target in ("macos", "windows"):
                options = cmake_options(self.generation.workspace, game, target, self.toolkit)
                self.assertIn(f"-DRA2_TARGET={GAMES[game]['target']}", options)
                self.assertIn(f"-DPCRECOMP={self.toolkit}", options)
                if target == "macos":
                    self.assertIn("-DWITH_FFMPEG=ON", options)
                    self.assertIn("-DCMAKE_OSX_DEPLOYMENT_TARGET=11.0", options)
                else:
                    self.assertTrue(any("clang-cl-x86.cmake" in option for option in options))
        mac, windows = self.compile(), self.compile("windows")
        self.assertNotEqual(mac.executable.parent, windows.executable.parent)
        count = len(self.compiler.calls)
        self.assertTrue(self.compile().reused)
        self.assertTrue(self.compile("windows").reused)
        self.assertEqual(count, len(self.compiler.calls))
        self.assertEqual(mac.receipt["binary"]["architecture"], "arm64")
        self.assertEqual(windows.receipt["binary"]["architecture"], "i386")

    def test_changed_compiler_and_corrupt_output_do_not_reuse(self) -> None:
        first = self.compile()
        first.executable.write_bytes(b"corrupt")
        self.assertFalse(self.compile().reused)
        self.assertTrue(list(self.evidence.glob("ra2/macos/previous-*")))
        self.tools["locked_toolchain"] = "second"
        changed = self.compile()
        self.assertNotEqual(first.executable, changed.executable)

    def test_invalid_generation_and_jobs_fail_before_configure(self) -> None:
        for jobs in (0, -1, True, 1.5):
            with self.subTest(jobs=jobs), self.assertRaises(ValueError):
                self.compile(jobs=jobs)
        (self.generation.workspace / "src/recomp/gen_game/recomp_dispatch.c").write_text("dirty")
        with self.assertRaisesRegex(ValueError, "stale"):
            self.compile()
        self.assertEqual(self.compiler.calls, [])

    def test_failed_missing_and_wrong_outputs_never_publish_success(self) -> None:
        for compiler, error in (
            (FakeCompiler(code=3), ValueError),
            (FakeCompiler(output=False), FileNotFoundError),
            (FakeCompiler(wrong=True), ValueError),
        ):
            self.compiler = compiler
            with self.subTest(compiler=compiler), self.assertRaises(error):
                self.compile()
            self.assertFalse(list(self.cache.glob("compilation/*/compile.json")))
        self.assertTrue(list(self.evidence.glob("ra2/macos/failed-*/logs/*.log")))

    def test_unowned_cache_is_preserved(self) -> None:
        first = self.compile()
        (first.executable.parent.parent / ".owner.json").unlink()
        first.executable.write_bytes(b"valuable dirty result")
        with self.assertRaisesRegex(ValueError, "unowned"):
            self.compile()
        self.assertEqual(first.executable.read_bytes(), b"valuable dirty result")

    def test_macho_architecture_deployment_and_host_dependencies(self) -> None:
        path = self.root / "owned macho"
        for data in (
            b"not macho",
            macho(cpu=0x1000007),
            macho(minimum=0xC0000),
            macho("/usr/lib/aarch64-linux-gnu/libc.so.6"),
            macho()[:40],
        ):
            path.write_bytes(data)
            with self.subTest(data=data[:8]), self.assertRaises(ValueError):
                inspect_binary(path, "macos")

    def test_pe_import_classification_rejects_dynamic_crt_and_unknown_dlls(self) -> None:
        path = self.root / "owned PE"
        path.write_bytes(pe32(GAMES["ra2"]["timestamp"]))

        class Entry:
            def __init__(self, dll: Any) -> None:
                self.dll = dll

        class PE:
            FILE_HEADER = type("Header", (), {"Machine": 0x14C})
            OPTIONAL_HEADER = type("Optional", (), {"Magic": 0x10B, "ImageBase": 0x60000000})

            def __enter__(self) -> Any:
                return self

            def __exit__(self, *args: Any) -> bool:
                pass

            def parse_data_directories(self, **kwargs: Any) -> Any:
                pass

        for dll, valid in (
            (b"KERNEL32.dll", True),
            (b"BINKW32.dll", True),
            (b"VCRUNTIME140.dll", False),
            (b"libc.so", False),
        ):
            pe = PE()
            pe.DIRECTORY_ENTRY_IMPORT = [Entry(dll)]
            with self.subTest(dll=dll), patch("tools.packaging.compile.pefile.PE", return_value=pe):
                if valid:
                    self.assertIn(dll.decode().lower(), inspect_binary(path, "windows")["imports"])
                else:
                    with self.assertRaises(ValueError):
                        inspect_binary(path, "windows")
