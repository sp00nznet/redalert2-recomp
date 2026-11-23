from __future__ import annotations

import os
import stat
import zipfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests.packaging.unit.helpers import UnitCase
from tests.packaging.unit.test_compile import macho
from tools import package_macos as mac
from tools.packaging.archive import extract_checked, publish_archive, write_manifest
from tools.packaging.state import file_hash


class FakeTools(mac.CrossTools):
    def __init__(self, prefix: Any, libraries: Any, metadata: Any) -> None:
        super().__init__(prefix, libraries)
        self.metadata, self.rewritten, self.signed = metadata, [], []

    def call(self, tool: str, *args: str | Path) -> str:
        path = Path(args[-1])
        if tool == "install_name_tool":
            self.rewritten.append((path.name, list(args[:-1])))
            return ""
        metadata = self.metadata.get(path.name, {})
        if args[0] == "-L":
            return (
                str(path)
                + ":\n"
                + "".join(
                    "\t" + dep + " (compatibility version 1.0.0)\n"
                    for dep in metadata.get("deps", [])
                )
            )
        if args[0] == "-D":
            return str(path) + ":\n" + metadata.get("id", "")
        if args[0] == "-l":
            return "".join(
                " cmd LC_RPATH\n cmdsize 48\n path " + rp + " (offset 12)\n"
                for rp in metadata.get("rpaths", [])
            )
        raise AssertionError((tool, args))

    def sign(self, path: Path) -> Any:
        self.signed.append(Path(path).name)


class MacCollectorTests(UnitCase):
    def setUp(self) -> None:
        super().setUp()
        self.prefix = self.root / "target's dependencies"
        self.lib = self.prefix / "lib"
        self.lib.mkdir(parents=True)
        self.exe = self.root / "Yuri's built executable"
        self.exe.write_bytes(macho())
        self.frameworks = self.root / "Relocated app/Contents/Frameworks"

    def tools(self, files: Any, metadata: Any) -> Any:
        for name, data in files.items():
            path = self.lib / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        return FakeTools(
            self.prefix,
            {
                str(p.relative_to(self.prefix)): file_hash(p)
                for p in self.lib.rglob("*")
                if p.is_file()
            },
            metadata,
        )

    def test_transitive_dynamic_closure_rewrites_and_removes_rpaths(self) -> None:
        tools = self.tools(
            {name: macho() for name in ("libSDL2-2.0.0.dylib", "libSDL3.0.dylib", "libtext.dylib")},
            {
                self.exe.name: {
                    "deps": ["@rpath/libSDL2-2.0.0.dylib", "@rpath/libtext.dylib"],
                    "rpaths": [str(self.lib)],
                },
                "libtext.dylib": {
                    "deps": ["@rpath/libSDL2-2.0.0.dylib", "/usr/lib/libSystem.B.dylib"]
                },
                "libSDL2-2.0.0.dylib": {
                    "deps": ["@rpath/libSDL2-2.0.0.dylib"],
                    "id": "@rpath/libSDL2-2.0.0.dylib",
                },
            },
        )
        copied = mac.bundle_libs(str(self.exe), str(self.frameworks), tools)
        self.assertEqual(set(copied), {"libSDL2-2.0.0.dylib", "libSDL3.dylib", "libtext.dylib"})
        self.assertEqual(set(tools.signed), set(copied) | {self.exe.name})
        exe_changes = next(args for name, args in tools.rewritten if name == self.exe.name)
        self.assertIn("@executable_path/../Frameworks/libSDL2-2.0.0.dylib", exe_changes)
        self.assertIn("-delete_rpath", exe_changes)
        self.assertTrue(
            any(
                "@loader_path/libSDL2-2.0.0.dylib" in args
                for name, args in tools.rewritten
                if name == "libtext.dylib"
            )
        )

    def test_missing_dynamic_library_fails(self) -> None:
        tools = self.tools(
            {"libSDL2-2.0.0.dylib": macho()},
            {self.exe.name: {"deps": ["@rpath/libSDL2-2.0.0.dylib"]}},
        )
        with self.assertRaises(FileNotFoundError):
            mac.bundle_libs(str(self.exe), str(self.frameworks), tools)

    def test_prefix_escape_inventory_change_architecture_and_minimum_are_rejected(self) -> None:
        tools = self.tools(
            {
                "good.dylib": macho(),
                "wrong.dylib": macho(cpu=0x1000007),
                "new.dylib": macho(minimum=0xC0000),
            },
            {},
        )
        for path in (self.exe, self.lib / "wrong.dylib", self.lib / "new.dylib"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                tools.source(path)
        (self.lib / "good.dylib").write_bytes(macho() + b"changed")
        with self.assertRaisesRegex(ValueError, "changed"):
            tools.source(self.lib / "good.dylib")

    def test_basename_collision_is_not_silently_reused(self) -> None:
        tools = self.tools(
            {"one/libsame.dylib": macho(), "two/libsame.dylib": macho()},
            {
                self.exe.name: {
                    "deps": [
                        str(self.lib / "one/libsame.dylib"),
                        str(self.lib / "two/libsame.dylib"),
                    ]
                }
            },
        )
        with self.assertRaisesRegex(ValueError, "collision"):
            mac.bundle_libs(str(self.exe), str(self.frameworks), tools)

    def test_native_defaults_and_native_tool_dispatch_are_preserved(self) -> None:
        args = mac.parser().parse_args([])
        self.assertFalse(args.cross)
        self.assertEqual(args.build_dir, "build-macos")
        self.assertEqual(args.game, "game")
        self.assertIsNone(args.game_layout)
        with patch.object(
            mac,
            "run",
            side_effect=[
                "file:\n\t/usr/lib/libSystem.B.dylib (compatibility version 1)\n",
                "file:\n",
            ],
        ):
            self.assertEqual(mac.otool_deps("native app/ra2"), ["/usr/lib/libSystem.B.dylib"])
        self.assertIn("choose folder", mac.LAUNCHER)
        adjacent = mac.adjacent_launcher("gamemd")
        self.assertIn('"$@"', adjacent)
        self.assertIn("gamemd.exe", adjacent)
        self.assertNotIn("choose folder", adjacent)
        self.assertNotIn("@TITLE@", adjacent)

    def test_native_main_keeps_the_original_bundle_and_picker_layout(self) -> None:
        project = self.root / "native project"
        build, output = project / "build-macos", project / "native output"
        build.mkdir(parents=True)
        (build / "CMakeCache.txt").write_text("RA2_TARGET:STRING=gamemd\n")
        (build / "ra2").write_bytes(macho())
        (project / "CHANGELOG.md").write_text("## [1.0.0]\n")
        previous = Path.cwd()
        try:
            with (
                patch.object(mac, "ROOT", str(project)),
                patch.object(mac, "bundle_libs", return_value={}),
                patch.object(mac, "min_macos", return_value="11.0"),
                patch.object(
                    mac, "run", side_effect=lambda *args: "arm64\n" if args[0] == "uname" else ""
                ) as run,
                patch(
                    "sys.argv",
                    ["package_macos.py", "--build-dir", str(build), "--out", str(output)],
                ),
            ):
                mac.main()
            contents = output / "Yuri's Revenge.app/Contents"
            self.assertTrue((contents / "MacOS/ra2").is_file())
            self.assertIn("choose folder", (contents / "MacOS/launch").read_text())
            self.assertTrue((contents / "mods/yr").is_dir())
            self.assertTrue(any(call.args[:2] == ("ditto", "-c") for call in run.call_args_list))
        finally:
            os.chdir(previous)


class ArchiveTests(UnitCase):
    def setUp(self) -> None:
        super().setUp()
        self.root_package = self.root / "Yuri's Revenge (recomp)"
        self.root_package.mkdir()
        (self.root_package / "launch").write_text("owned fake launcher")
        (self.root_package / "launch").chmod(0o755)
        (self.root_package / "logs").mkdir()

    def test_modes_single_root_inventory_and_atomic_publication(self) -> None:
        write_manifest(self.root_package, {"platform": "owned-fixture"})
        target = self.root / "test.zip"
        result = publish_archive(self.root_package, target, lambda root, manifest: None)
        extracted, manifest = extract_checked(target, self.root / "a different path's extraction")
        self.assertEqual(extracted.name, self.root_package.name)
        self.assertEqual(stat.S_IMODE((extracted / "launch").stat().st_mode), 0o755)
        self.assertTrue((extracted / "logs").is_dir())
        self.assertEqual(result["sha256"], file_hash(target))
        with self.assertRaisesRegex(ValueError, "overwrite"):
            publish_archive(self.root_package, target, lambda root, manifest: None)

    def test_bad_archive_traversal_corrupt_payload_and_failed_validation(self) -> None:
        write_manifest(self.root_package, {"platform": "owned-fixture"})
        target = self.root / "never-published.zip"

        def fail(root: Path, manifest: Any) -> None:
            raise ValueError("fixture rejects package")

        with self.assertRaisesRegex(ValueError, "rejects"):
            publish_archive(self.root_package, target, fail)
        self.assertFalse(target.exists())
        bad = self.root / "bad.zip"
        with zipfile.ZipFile(bad, "w") as archive:
            archive.writestr("../outside", "owned sentinel")
        with self.assertRaises(ValueError):
            extract_checked(bad, self.root / "unsafe extraction")
        good = self.root / "good.zip"
        publish_archive(self.root_package, good, lambda root, manifest: None)
        with zipfile.ZipFile(good) as source, zipfile.ZipFile(bad, "w") as archive:
            for info in source.infolist():
                archive.writestr(
                    info, b"changed" if info.filename.endswith("/launch") else source.read(info)
                )
        with self.assertRaisesRegex(ValueError, "hashes"):
            extract_checked(bad, self.root / "changed extraction")
