from __future__ import annotations

import os

from tests.packaging.unit.helpers import UnitCase, installation, pe32
from tools.packaging.inputs import GAMES, recheck, validate_installation


class InputTests(UnitCase):
    def setUp(self) -> None:
        super().setUp()
        self.install = installation(self.root / "game's input with spaces")

    def test_portable_screening_records_uncertainty_and_preserves_inputs(self) -> None:
        before = {p.name: (p.read_bytes(), p.stat().st_mode) for p in self.install.iterdir()}
        result = validate_installation(self.install)
        self.assertEqual(result.record["compatibility"], "timestamp_heuristic_only")
        self.assertEqual(result.record["asset_completeness"], "not_proven")
        self.assertIsNone(result.record["companions"]["wsock32.dll"])
        self.assertEqual(
            before, {p.name: (p.read_bytes(), p.stat().st_mode) for p in self.install.iterdir()}
        )
        self.assertTrue(all(not row["path"].startswith("/") for row in result.record["inventory"]))

    def test_explicit_root_alias_and_uppercase_executable_are_supported(self) -> None:
        (self.install / "game.exe").rename(self.install / "GAME.EXE")
        alias = self.root / "root alias"
        alias.symlink_to(self.install, target_is_directory=True)
        result = validate_installation(alias)
        self.assertEqual(result.executable("ra2").name, "GAME.EXE")

    def test_case_collisions_and_escaping_links_are_rejected(self) -> None:
        (self.install / "Game.exe").write_bytes((self.install / "game.exe").read_bytes())
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            validate_installation(self.install)
        (self.install / "Game.exe").unlink()
        outside = self.root / "outside"
        outside.write_text("owned outside file")
        (self.install / "escape.mix").symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "escapes"):
            validate_installation(self.install)

    def test_wrong_architecture_version_and_malformed_pe_are_rejected(self) -> None:
        path = self.install / "game.exe"
        for data in (
            pe32(GAMES["ra2"]["timestamp"], machine=0x8664),
            pe32(GAMES["ra2"]["timestamp"], magic=0x20B),
            pe32(1),
            b"MZ",
            b"not a PE",
        ):
            with self.subTest(data=data[:4]):
                path.write_bytes(data)
                with self.assertRaises(ValueError):
                    validate_installation(self.install)

    def test_missing_game_companions_and_assets_are_reported(self) -> None:
        for name, expected in (
            ("game.exe", "missing"),
            ("binkw32.dll", "companion"),
            ("data.mix", "MIX"),
        ):
            path = self.install / name
            data = path.read_bytes()
            path.unlink()
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, expected):
                validate_installation(self.install)
            path.write_bytes(data)

    def test_same_timestamp_content_changes_are_detected(self) -> None:
        screened = validate_installation(self.install)
        path = self.install / "game.exe"
        data = bytearray(path.read_bytes())
        data[-1] ^= 1
        path.write_bytes(data)
        with self.assertRaisesRegex(ValueError, "changed"):
            recheck(screened)
        self.assertNotEqual(
            screened.record["executables"]["ra2"]["sha256"],
            validate_installation(self.install).record["executables"]["ra2"]["sha256"],
        )

    def test_writable_mount_is_rejected_when_required(self) -> None:
        if not os.statvfs(self.install).f_flag & os.ST_RDONLY:
            with self.assertRaisesRegex(ValueError, "read-only"):
                validate_installation(self.install, require_readonly=True)
