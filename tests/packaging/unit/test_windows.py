from __future__ import annotations

import ntpath
import struct
import zipfile
from copy import deepcopy
from typing import Any

from tests.packaging.unit.helpers import (
    FakePipeline,
    UnitCase,
    installation,
    pe32,
    project_and_toolkit,
)
from tools.packaging.archive import extract_checked
from tools.packaging.compile import Compilation, inspect_binary
from tools.packaging.generate import generate
from tools.packaging.inputs import GAMES, validate_installation
from tools.packaging.state import file_hash, json_hash
from tools.packaging.windows import COMPANIONS, TITLES, launcher, package_windows, validate_package


class WindowsTests(UnitCase):
    def setUp(self) -> None:
        super().setUp()
        self.project, self.toolkit = project_and_toolkit(self.root)
        for name in ("LICENSE", "NOTICE.md"):
            (self.project / name).write_text("owned synthetic project notice\n")
        self.screened = validate_installation(installation(self.root / "game's input"))
        self.cache, self.evidence = self.root / "cache", self.root / "evidence"
        self.output = self.root / "output/packages"

    def compiled(self, game: str) -> Any:
        generation = generate(
            self.screened,
            game,
            self.cache,
            self.evidence,
            project=self.project,
            toolkit=self.toolkit,
            runner=FakePipeline(),
        )
        path = self.root / (game + " synthetic compiled host")
        data = bytearray(pe32(GAMES[game]["timestamp"]))
        struct.pack_into("<I", data, 180, 0x60000000)
        path.write_bytes(data)
        identity = {"game": game, "target": "windows", "generation_key": generation.receipt["key"]}
        receipt = {
            "schema": 1,
            "status": "succeeded",
            "key": json_hash(identity),
            "identity": identity,
            "binary": inspect_binary(path, "windows"),
            "executable": "build/ra2.exe",
            "outputs": {"build/ra2.exe": {"bytes": len(data), "sha256": file_hash(path)}},
        }
        return Compilation(path, receipt, False), generation.receipt

    def test_both_games_have_distinct_portable_layout_and_exact_binary(self) -> None:
        for game in GAMES:
            compiled, generation = self.compiled(game)
            result = package_windows(
                compiled, generation, self.output, project=self.project, toolkit=self.toolkit
            )
            archive = self.output / result["archive"]["path"]
            root, manifest = extract_checked(archive, self.root / (game + " extraction"))
            self.assertEqual(root.name, TITLES[game] + " (recomp)")
            self.assertEqual(file_hash(root / "bin/ra2.exe"), file_hash(compiled.executable))
            self.assertEqual(manifest["required_original"]["name"], GAMES[game]["exe"])
            self.assertEqual(
                manifest["required_original"]["sha256"], generation["identity"]["exe_sha256"]
            )
            self.assertEqual(manifest["required_companions"], list(COMPANIONS))
            self.assertEqual(
                list((root / "game").iterdir()), [root / "game/PUT-GAME-FILES-HERE.txt"]
            )
            self.assertTrue((root / "mods" / game).is_dir())
            self.assertEqual((root / "Play.cmd").read_bytes(), launcher(game).encode("ascii"))
            self.assertEqual(validate_package(root, manifest)["architecture"], "i386")
            with zipfile.ZipFile(archive) as source:
                self.assertEqual(
                    [name for name in source.namelist() if name.lower().endswith(".exe")],
                    [TITLES[game] + " (recomp)/bin/ra2.exe"],
                )

    def test_explicit_quoted_paths_delayed_expansion_and_exit_status(self) -> None:
        for game in GAMES:
            script = launcher(game)
            self.assertIn("setlocal DisableDelayedExpansion", script)
            self.assertIn('set "PACKAGE=%~dp0"', script)
            command = next(line for line in script.splitlines() if line.startswith('"%PACKAGE%bin'))
            for folder in (
                r"C:\Games\Yuri's Revenge (recomp)",
                r"C:\Games\A & B (x)!",
                r"C:\some path\Red Alert 2",
            ):
                root = folder + "\\"
                game_dir = ntpath.join(root, "game")
                rendered = (
                    command.replace("%PACKAGE%", root)
                    .replace("%GAME%", game_dir)
                    .replace("%LOG%", ntpath.join(root, "logs", "launch.log"))
                )
                self.assertIn('--game "' + game_dir + '"', rendered)
                self.assertIn('--exe "' + ntpath.join(game_dir, GAMES[game]["exe"]) + '"', rendered)
                self.assertIn('"' + ntpath.join(root, "bin", "ra2.exe") + '"', rendered)
            self.assertNotIn("%*", script)
            self.assertNotIn("call ", script.lower())
            self.assertLess(script.index(command), script.index('set "RESULT=%ERRORLEVEL%"'))
            self.assertLess(script.index('set "RESULT=%ERRORLEVEL%"'), script.index("pause"))
            self.assertIn('if "%RESULT%"=="0" exit /b 0', script)
            self.assertIn("exit /b %RESULT%", script)
            for name in (GAMES[game]["exe"], *COMPANIONS):
                self.assertIn('if not exist "%GAME%\\' + name + '" goto missing_game', script)

    def test_added_original_dll_and_changed_binary_are_rejected(self) -> None:
        compiled, generation = self.compiled("yr")
        result = package_windows(
            compiled, generation, self.output, project=self.project, toolkit=self.toolkit
        )
        root, manifest = extract_checked(
            self.output / result["archive"]["path"], self.root / "extracted"
        )
        (root / "bin/ddraw.dll").write_text("owned sentinel")
        with self.assertRaisesRegex(ValueError, "unexpected"):
            validate_package(root, manifest)
        compiled.executable.write_bytes(compiled.executable.read_bytes() + b"changed")
        with self.assertRaisesRegex(ValueError, "changed"):
            package_windows(
                compiled,
                generation,
                self.root / "new packages",
                project=self.project,
                toolkit=self.toolkit,
            )

    def test_invalid_receipt_and_original_image_base_fail_before_publication(self) -> None:
        compiled, generation = self.compiled("ra2")
        failed = deepcopy(generation)
        failed["status"] = "failed"
        with self.assertRaises(ValueError):
            package_windows(
                compiled, failed, self.output, project=self.project, toolkit=self.toolkit
            )
        data = bytearray(compiled.executable.read_bytes())
        struct.pack_into("<I", data, 180, 0x400000)
        compiled.executable.write_bytes(data)
        compiled.receipt["outputs"]["build/ra2.exe"]["sha256"] = file_hash(compiled.executable)
        compiled.receipt["binary"] = inspect_binary(compiled.executable, "windows")
        with self.assertRaisesRegex(ValueError, "contract"):
            package_windows(
                compiled, generation, self.output, project=self.project, toolkit=self.toolkit
            )
        self.assertFalse(list(self.output.glob("*.zip")))
