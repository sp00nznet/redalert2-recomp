from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests.packaging.unit.helpers import FakePipeline, UnitCase, installation, project_and_toolkit
from tools.packaging.compile import toolchain_identity
from tools.packaging.generate import generate
from tools.packaging.inputs import validate_installation
from tools.packaging.state import atomic_json


class BoundaryTests(UnitCase):
    def test_dependency_lock_change_forces_distinct_generation_without_touching_prior_source(
        self,
    ) -> None:
        project, toolkit = project_and_toolkit(self.root)
        screened = validate_installation(installation(self.root / "input"))
        runner = FakePipeline()

        def build() -> Any:
            return generate(
                screened,
                "ra2",
                self.root / "work",
                self.root / "evidence",
                project=project,
                toolkit=toolkit,
                runner=runner,
            )

        first = build()
        path = project / "docker/dependencies.lock.json"
        lock = json.loads(path.read_text())
        lock["owned_test_tool_version"] = "changed"
        atomic_json(path, lock)
        second = build()
        self.assertNotEqual(first.receipt["key"], second.receipt["key"])
        self.assertFalse(second.reused)
        self.assertTrue(first.workspace.is_dir())
        self.assertTrue(build().reused)
        self.assertEqual(len(runner.calls), 8)

    def test_missing_sdk_and_changed_target_library_are_rejected_before_compilation(self) -> None:
        is_file = Path.is_file

        def available(path: Path) -> Any:
            return False if str(path).startswith("/opt/xwin/") else is_file(path)

        with (
            patch("tools.packaging.compile.file_hash", return_value="a" * 64),
            patch.object(Path, "is_file", available),
        ):
            with self.assertRaisesRegex(ValueError, "missing locked x86 Windows SDK/CRT"):
                toolchain_identity("windows", "b" * 64, self.root / "prefix")
        prefix = self.root / "prefix"
        atomic_json(
            prefix / "share/validation/libraries.json",
            {
                "status": "succeeded",
                "dependency_lock_sha256": "b" * 64,
                "libraries": [{"path": "lib/owned.dylib", "sha256": "c" * 64}],
            },
        )
        with patch("tools.packaging.compile.file_hash", return_value="a" * 64):
            with self.assertRaisesRegex(ValueError, "target library changed"):
                toolchain_identity("macos", "b" * 64, prefix)
        (prefix / "share/validation/libraries.json").unlink()
        with patch("tools.packaging.compile.file_hash", return_value="a" * 64):
            with self.assertRaises(FileNotFoundError):
                toolchain_identity("macos", "b" * 64, prefix)
