from __future__ import annotations

from typing import Any
from unittest.mock import patch

from tests.packaging.unit.helpers import FakePipeline, UnitCase, installation, project_and_toolkit
from tools.packaging.generate import generate
from tools.packaging.inputs import validate_installation
from tools.packaging.pipeline import parse_options, stage_specs
from tools.packaging.state import atomic_json
from tools.packaging.verify import run_id, source_receipt, verify_run


class VerifyTests(UnitCase):
    def setUp(self) -> None:
        super().setUp()
        self.run = self.root / "20261109_1200_native-packages-123456789abc"
        (self.run / "packages").mkdir(parents=True)
        self.name = "packages/red-alert-2-windows-x86.zip"
        (self.run / self.name).write_bytes(
            b"owned envelope fixture; validators are separately tested"
        )
        self.record = {
            "schema": 1,
            "status": "succeeded",
            "run_id": self.run.name,
            "options": {"game": "ra2", "target": "windows"},
            "source": {"authored_source_sha256": "a" * 64},
            "dependency_lock_sha256": "b" * 64,
            "stages": [
                {**s, "status": "succeeded", "exit_code": 0}
                for s in stage_specs(("ra2",), ("windows",))
            ],
            "packages": [
                {
                    "game": "ra2",
                    "target": "windows",
                    "path": self.name,
                    "sha256": "c" * 64,
                    "bytes": 1,
                }
            ],
        }

    def verify(self) -> Any:
        atomic_json(self.run / "build.json", self.record)
        with (
            patch("tools.packaging.verify.source_receipt", return_value={"owned": "source"}),
            patch(
                "tools.packaging.verify.verify_package", return_value={"owned": "validated package"}
            ),
        ):
            return verify_run(self.run)

    def test_completed_envelope_keeps_runtime_unqualified(self) -> None:
        self.assertEqual(run_id(self.run.name), self.run.name)
        self.assertEqual(parse_options(["verify", "--run", self.run.name]).run, self.run.name)
        result = self.verify()
        self.assertEqual(result["status"], "succeeded")
        self.assertEqual(result["runtime_validation"], "not_run")
        for name in (
            "../escape",
            "/out/" + self.run.name,
            "ordinary-folder",
            self.run.name + "/nested",
        ):
            with self.assertRaises(ValueError):
                run_id(name)

    def test_partial_cancelled_and_wrong_identity_cannot_be_promoted(self) -> None:
        for status in ("running", "failed", "cancelled"):
            self.record["status"] = status
            with self.assertRaisesRegex(ValueError, "incomplete"):
                self.verify()
        self.record["status"] = "succeeded"
        self.record["run_id"] = "different"
        with self.assertRaisesRegex(ValueError, "mismatched"):
            self.verify()

    def test_pending_failed_and_duplicate_or_missing_packages_are_rejected(self) -> None:
        stage = self.record["stages"][1]
        stage["status"] = "pending"
        with self.assertRaisesRegex(ValueError, "stages"):
            self.verify()
        stage["status"], stage["exit_code"] = "succeeded", 9
        with self.assertRaisesRegex(ValueError, "stages"):
            self.verify()
        stage["exit_code"] = 0
        self.record["packages"] *= 2
        with self.assertRaisesRegex(ValueError, "package set"):
            self.verify()
        self.record["packages"].pop()
        self.record["packages"][0]["path"] = "packages/wrong-name.zip"
        with self.assertRaisesRegex(ValueError, "package set"):
            self.verify()

    def test_retained_runtime_bytes_are_bound_to_the_actual_pinned_toolkit(self) -> None:
        project, toolkit = project_and_toolkit(self.root)
        screened = validate_installation(installation(self.root / "input"))
        generation = generate(
            screened,
            "ra2",
            self.root / "work",
            self.run / "evidence/source",
            project=project,
            toolkit=toolkit,
            runner=FakePipeline(),
        )
        identity = generation.receipt["identity"]
        record = {
            "source": {"authored_source_sha256": identity["authored_source_sha256"]},
            "dependency_lock_sha256": identity["dependency_lock_sha256"],
            "toolkit_commit": identity["pcrecomp_commit"],
            "inputs": screened.record,
        }
        self.assertEqual(
            source_receipt(self.run, "ra2", record, toolkit=toolkit), generation.receipt
        )
        runtime = next(
            (self.run / "evidence/source/ra2").glob("generated-*/pcrecomp/runtime/native32/owned.c")
        )
        runtime.write_text("changed retained runtime")
        with self.assertRaisesRegex(ValueError, "source/runtime evidence"):
            source_receipt(self.run, "ra2", record, toolkit=toolkit)
