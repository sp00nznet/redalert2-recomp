from __future__ import annotations

import json
import shutil
import struct
from functools import partial
from typing import Any
from unittest.mock import patch

from tests.packaging.unit.helpers import (
    FakePipeline,
    UnitCase,
    installation,
    pe32,
    project_and_toolkit,
)
from tools.packaging import stage
from tools.packaging.compile import Compilation, inspect_binary
from tools.packaging.generate import generate
from tools.packaging.inputs import GAMES, validate_installation
from tools.packaging.state import atomic_json, file_hash, json_hash
from tools.packaging.windows import package_windows


class PackageCacheTests(UnitCase):
    def setUp(self) -> None:
        super().setUp()
        self.project, toolkit = project_and_toolkit(self.root)
        for name in ("LICENSE", "NOTICE.md"):
            (self.project / name).write_text("owned notice")
        self.installation = validate_installation(installation(self.root / "input"))
        self.work, self.evidence = self.root / "work", self.root / "evidence"
        self.evidence.mkdir()
        self.generation = generate(
            self.installation,
            "ra2",
            self.work,
            self.evidence,
            project=self.project,
            toolkit=toolkit,
            runner=FakePipeline(),
        )
        path = self.root / "synthetic host"
        data = bytearray(pe32(GAMES["ra2"]["timestamp"]))
        struct.pack_into("<I", data, 180, 0x60000000)
        path.write_bytes(data)
        identity = {
            "game": "ra2",
            "target": "windows",
            "generation_key": self.generation.receipt["key"],
            "toolchain": {},
        }
        receipt = {
            "schema": 1,
            "status": "succeeded",
            "identity": identity,
            "key": json_hash(identity),
            "binary": inspect_binary(path, "windows"),
            "executable": "build/ra2.exe",
            "outputs": {"build/ra2.exe": {"bytes": len(data), "sha256": file_hash(path)}},
        }
        self.compilation = Compilation(path, receipt, False)
        for name, value in (
            ("WORK", self.work),
            ("PROJECT", self.project),
            ("package_windows", partial(package_windows, project=self.project, toolkit=toolkit)),
        ):
            mock = patch.object(stage, name, value)
            mock.start()
            self.addCleanup(mock.stop)
        self.count = 0

    def package(self) -> Any:
        self.count += 1
        output = self.root / f"run-{self.count}" / "packages"
        return stage.package_cached(
            self.compilation, self.generation, "windows", output, self.evidence, self.installation
        )

    def test_warm_verification_corrupt_cache_recovery_and_retention(self) -> None:
        cold, warm = self.package(), self.package()
        self.assertFalse(cold["reused"])
        self.assertTrue(warm["reused"])
        self.assertEqual(cold["archive"], warm["archive"])
        entry = self.work / "packages" / cold["key"]
        (entry / "packages" / cold["archive"]["path"]).write_bytes(b"corrupt archive")
        recovered = self.package()
        self.assertFalse(recovered["reused"])
        self.assertTrue(list(self.evidence.glob("previous-package-*")))
        self.assertTrue((self.root / "run-1/packages" / cold["archive"]["path"]).is_file())
        self.assertTrue(self.package()["reused"])

    def test_unowned_and_changed_inputs_are_not_adopted(self) -> None:
        cold = self.package()
        entry = self.work / "packages" / cold["key"]
        (entry / ".owner.json").unlink()
        (entry / "package-cache.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "unowned"):
            self.package()
        self.installation.executable("ra2").write_bytes(
            pe32(GAMES["ra2"]["timestamp"]) + b"changed"
        )
        with self.assertRaisesRegex(ValueError, "inputs changed"):
            self.package()

    def test_write_failure_does_not_replace_previous_run_or_claim_completion(self) -> None:
        cold = self.package()
        with patch.object(stage.shutil, "copy2", side_effect=OSError("synthetic disk full")):
            with self.assertRaisesRegex(OSError, "disk full"):
                self.package()
        self.assertFalse(list((self.root / "run-2/packages").glob("*.zip")))
        self.assertTrue((self.root / "run-1/packages" / cold["archive"]["path"]).exists())
        self.assertTrue(self.package()["reused"])

    def test_valid_archive_from_different_compilation_cannot_be_relabelled(self) -> None:
        cold = self.package()
        entry = self.work / "packages" / cold["key"]
        original_identity = dict(self.compilation.receipt["identity"])
        self.compilation.receipt["identity"]["test_nonce"] = "different compilation"
        self.compilation.receipt["key"] = json_hash(self.compilation.receipt["identity"])
        other = self.package()
        other_entry = self.work / "packages" / other["key"]
        cached = json.loads((entry / "package-cache.json").read_text())
        cached["result"] = json.loads((other_entry / "package-cache.json").read_text())["result"]
        atomic_json(entry / "package-cache.json", cached)
        shutil.copy2(
            other_entry / "packages" / other["archive"]["path"],
            entry / "packages" / cold["archive"]["path"],
        )
        self.compilation.receipt["identity"] = original_identity
        self.compilation.receipt["key"] = json_hash(original_identity)
        recovered = self.package()
        self.assertFalse(recovered["reused"])
        self.assertEqual(recovered["key"], cold["key"])
