from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

from tests.packaging.unit.helpers import UnitCase, installation, project_and_toolkit
from tools.packaging import pipeline
from tools.packaging.inputs import validate_installation
from tools.packaging.state import atomic_json


class PipelineTests(UnitCase):
    def test_options_validate_without_work(self) -> None:
        self.assertEqual(
            vars(pipeline.parser().parse_args([])),
            {"target": "all", "jobs": 2, "packages_only": False},
        )
        for value in ("0", "-1", "two", "1.5"):
            with self.assertRaises(argparse.ArgumentTypeError):
                pipeline.positive(value)
        self.assertEqual(pipeline.positive("8"), 8)
        with self.assertRaises(SystemExit):
            pipeline.parser().parse_args(["--game", "yr"])
        self.assertEqual(len(pipeline.stage_specs(("ra2", "yr"), ("macos", "windows"))), 12)

    def prepare(self) -> tuple[Path, Path, Path, Path]:
        project, _ = project_and_toolkit(self.root)
        lock = project / "docker/dependencies.lock.json"
        data = json.loads(lock.read_text())
        data["source"] = {"baseline_commit": "b" * 40, "repository": "owned synthetic fixture"}
        atomic_json(lock, data)
        inputs = installation(self.root / "input")
        output, work = self.root / "out", self.root / "work"
        output.mkdir()
        work.mkdir()
        return project, inputs, output, work

    def test_stage_failure_and_interrupt_are_retained(self) -> None:
        project, _, output, _ = self.prepare()
        for error, status in (
            (ValueError("tool exited 9"), "failed"),
            (KeyboardInterrupt("stop"), "cancelled"),
        ):
            run = pipeline.Run(output, [{"name": "fake"}], {}, project=project)

            def fail(log: Path) -> None:
                log.write_text("retained diagnostics")
                raise error

            with self.assertRaises(type(error)):
                run.stage(0, fail)
            record = json.loads((run.root / "build.json").read_text())
            self.assertEqual(record["stages"][0]["status"], status)
            self.assertEqual(
                (run.root / record["stages"][0]["log"]).read_text(), "retained diagnostics"
            )
            self.assertIsNone(record["stages"][0]["exit_code"])

    def test_partial_failure_attempts_independent_targets_and_preserves_package(self) -> None:
        project, inputs, output, work = self.prepare()
        screened = validate_installation(inputs)
        attempted = []

        def worker(run: Any, index: int, request: Any) -> Any:
            attempted.append((request["game"], request.get("target"), request["kind"]))
            if request["kind"] == "compile" and request["target"] == "macos":
                raise ValueError("owned fake compiler failure")
            if request["kind"] == "package":
                archive = run.root / "packages" / (request["game"] + ".zip")
                archive.write_bytes(b"owned synthetic package")
                from tools.packaging.state import file_hash

                return {
                    "key": "a" * 64,
                    "archive": {
                        "path": archive.name,
                        "sha256": file_hash(archive),
                        "bytes": archive.stat().st_size,
                    },
                }
            return {"key": "a" * 64}

        args = pipeline.parser().parse_args([])
        with (
            patch.object(pipeline, "validate_installation", return_value=screened),
            patch.object(pipeline.Run, "worker", worker),
        ):
            result = pipeline.build(args, project=project, inputs=inputs, output=output, work=work)
        self.assertEqual(result, 1)
        self.assertIn(("ra2", "windows", "package"), attempted)
        record = json.loads(next(output.glob("*/build.json")).read_text())
        self.assertEqual(record["status"], "failed")
        self.assertEqual(len(record["packages"]), 2)
        self.assertEqual(record["runtime_validation"], "not_run")
        self.assertIsNone(record["final_image_digest"])
        self.assertTrue(next(output.glob("*/packages/ra2.zip")).is_file())

    def test_preflight_failure_has_receipt_and_no_workers(self) -> None:
        project, inputs, output, work = self.prepare()
        with (
            patch.object(pipeline, "validate_installation", side_effect=ValueError("missing EXE")),
            patch.object(pipeline.Run, "worker") as worker,
        ):
            result = pipeline.build(
                pipeline.parser().parse_args([]),
                project=project,
                inputs=inputs,
                output=output,
                work=work,
            )
        self.assertEqual(result, 1)
        worker.assert_not_called()
        record = json.loads(next(output.glob("*/build.json")).read_text())
        self.assertEqual(record["status"], "failed")
        self.assertEqual(record["stages"][0]["status"], "failed")

    def test_build_names_and_timestamps_use_utc(self) -> None:
        from datetime import datetime, timezone

        project, _, output, _ = self.prepare()
        instant = datetime(2026, 12, 2, 1, 5, tzinfo=timezone.utc)
        with patch.object(pipeline, "datetime") as clock:
            clock.now.side_effect = lambda zone: instant.astimezone(zone)
            run = pipeline.Run(output, [{"name": "fake"}], {}, project=project)
        self.assertTrue(run.root.name.startswith("20261202_0105_build-"))
        self.assertEqual(run.record["started_at"], "2026-12-02T01:05:00+00:00")
        for call in clock.now.call_args_list:
            self.assertEqual(call.args, (timezone.utc,))

    def successful_worker(
        self, run: pipeline.Run, index: int, request: dict[str, Any]
    ) -> dict[str, Any]:
        import zipfile

        from tools.packaging.state import file_hash

        if request["kind"] != "package":
            return {"key": "a" * 64}
        path = run.root / "packages" / f"{request['game']}-{request['target']}.zip"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("synthetic.txt", "owned test content")
        return {
            "key": "a" * 64,
            "archive": {"path": path.name, "sha256": file_hash(path), "bytes": path.stat().st_size},
        }

    def test_packages_only_publishes_selected_zips_and_removes_diagnostics(self) -> None:
        for target, count in (("all", 4), ("windows", 2), ("macos", 2)):
            with self.subTest(target=target):
                base = self.root / target
                base.mkdir()
                project, _ = project_and_toolkit(base)
                lock = project / "docker/dependencies.lock.json"
                data = json.loads(lock.read_text())
                data["source"] = {"baseline_commit": "b" * 40}
                atomic_json(lock, data)
                inputs = installation(base / "input")
                output, work, logs = (base / name for name in ("out", "work", "logs"))
                for path in (output, work, logs):
                    path.mkdir()
                screened = validate_installation(inputs)
                args = pipeline.parser().parse_args(["--packages-only", "--target", target])
                requests: list[dict[str, Any]] = []

                def worker(
                    run: pipeline.Run, index: int, request: dict[str, Any]
                ) -> dict[str, Any]:
                    requests.append(dict(request))
                    return self.successful_worker(run, index, request)

                with (
                    patch.object(pipeline, "validate_installation", return_value=screened),
                    patch.object(pipeline.Run, "worker", worker),
                ):
                    code = pipeline.build(
                        args, project=project, inputs=inputs, output=output, work=work, logs=logs
                    )
                self.assertEqual(code, 0)
                destinations = list(output.iterdir())
                self.assertEqual(len(destinations), 1)
                files = list(destinations[0].iterdir())
                self.assertEqual(len(files), count)
                self.assertTrue(all(p.is_file() and p.suffix == ".zip" for p in files))
                self.assertEqual(list(logs.iterdir()), [])
                if target != "all":
                    self.assertEqual(
                        {r["target"] for r in requests if r["kind"] != "generate"}, {target}
                    )

    def test_packages_only_keeps_failed_diagnostics_and_publishes_nothing(self) -> None:
        project, inputs, output, work = self.prepare()
        logs = self.root / "logs"
        logs.mkdir()
        args = pipeline.parser().parse_args(["--packages-only"])
        with patch.object(pipeline, "validate_installation", side_effect=ValueError("missing EXE")):
            code = pipeline.build(
                args, project=project, inputs=inputs, output=output, work=work, logs=logs
            )
        self.assertEqual(code, 1)
        self.assertEqual(list(output.iterdir()), [])
        record = json.loads(next(logs.glob("*/build.json")).read_text())
        self.assertEqual(record["status"], "failed")

    def test_packages_only_copy_failure_leaves_no_partial_release(self) -> None:
        project, inputs, output, work = self.prepare()
        logs = self.root / "logs"
        logs.mkdir()
        screened = validate_installation(inputs)
        args = pipeline.parser().parse_args(["--packages-only"])

        def worker(run: pipeline.Run, index: int, request: dict[str, Any]) -> dict[str, Any]:
            return self.successful_worker(run, index, request)

        with (
            patch.object(pipeline, "validate_installation", return_value=screened),
            patch.object(pipeline.Run, "worker", worker),
            patch.object(pipeline.shutil, "copy2", side_effect=OSError("disk full")),
        ):
            code = pipeline.build(
                args, project=project, inputs=inputs, output=output, work=work, logs=logs
            )
        self.assertEqual(code, 1)
        self.assertEqual(list(output.iterdir()), [])
        self.assertEqual(
            json.loads(next(logs.glob("*/build.json")).read_text())["status"], "failed"
        )
