"""Build portable game packages with Docker."""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path

from .inputs import recheck, validate_installation
from .process import cancellation, exclusive_work, run_stage
from .state import atomic_json, authored_digest, file_hash
from .types import (
    PathLike,
    Record,
    StageRunner,
)

RETRY = "docker compose -f compose.packages.yaml run --build --rm packages"


def positive(value: str) -> int:
    try:
        number = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("jobs must be a positive integer") from error
    if number < 1:
        raise argparse.ArgumentTypeError("jobs must be a positive integer")
    return number


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--target", choices=("all", "macos", "windows"), default="all")
    result.add_argument("--jobs", type=positive, default=2)
    result.add_argument(
        "--packages-only",
        action="store_true",
        help="write only ZIPs to building/dist; discard build details after success",
    )
    result.epilog = "Verify completed outputs: verify --run <dated-run-id>"
    return result


def parse_options(argv: list[str] | None = None) -> argparse.Namespace:
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "verify":
        from .verify import run_id

        result = argparse.ArgumentParser(
            description="Verify retained source, receipts and archives offline"
        )
        result.add_argument("--run", required=True, type=run_id)
        args = result.parse_args(argv[1:])
        args.command = "verify"
        return args
    return parser().parse_args(argv)


def stage_specs(games: Sequence[str], targets: Sequence[str]) -> list[dict[str, str]]:
    result = [{"name": "preflight"}]
    for game in games:
        result.append({"name": "generate", "game": game})
        for target in targets:
            result.extend(
                {"name": name, "game": game, "target": target} for name in ("compile", "package")
            )
    result.append({"name": "finalize"})
    return result


class StageError(ValueError):
    """A failed build step and its exit code."""

    def __init__(self, message: str, exit_code: int) -> None:
        super().__init__(message)
        self.exit_code = exit_code


class Run:
    def __init__(
        self,
        output: PathLike,
        specs: Sequence[dict[str, str]],
        options: Record,
        *,
        project: Path = Path("/opt/project"),
        runner: StageRunner = run_stage,
    ) -> None:
        self.runner = runner
        self.root = Path(output) / (
            datetime.now(timezone.utc).strftime("%Y%m%d_%H%M") + "_build-" + uuid.uuid4().hex[:12]
        )
        self.root.mkdir()
        for directory in ("logs", "evidence", "packages"):
            (self.root / directory).mkdir()
        self.record: Record = {
            "schema": 1,
            "run_id": self.root.name,
            "status": "running",
            "started_at": datetime.now(timezone.utc).isoformat(),
            "source": None,
            "toolkit_commit": None,
            "dependency_lock_sha256": None,
            "builder_architecture": platform.machine(),
            "final_image_digest": None,
            "options": options,
            "stages": [
                {
                    **s,
                    "status": "pending",
                    "exit_code": None,
                    "duration": None,
                    "log": None,
                    "output_hashes": {},
                    "reuse_source": None,
                }
                for s in specs
            ],
            "packages": [],
            "runtime_validation": "not_run",
        }
        self.save()

    def identify(self, project: Path) -> None:
        lock_path = project / "docker/dependencies.lock.json"
        lock = json.loads(lock_path.read_text())
        self.record.update(
            source={**lock["source"], "authored_source_sha256": authored_digest(project)},
            toolkit_commit=lock["pcrecomp"]["commit"],
            dependency_lock_sha256=file_hash(lock_path),
        )
        embedded = Path("/opt/native-builder.json")
        if embedded.is_file():
            self.record["embedded_builder"] = json.loads(embedded.read_text())
        self.save()

    def save(self) -> None:
        atomic_json(self.root / "build.json", self.record)

    def stage(self, index: int, action: Callable[[Path], Record | None]) -> Record:
        stage = self.record["stages"][index]
        label = "/".join(stage[n] for n in ("game", "target", "name") if n in stage)
        print(f"[{index + 1}/{len(self.record['stages'])}] {label}", flush=True)
        started = time.monotonic()
        stage.update(status="running", log=f"logs/{index + 1:02d}-{label.replace('/', '-')}.log")
        self.save()
        try:
            result = action(self.root / stage["log"]) or {}
            stage.update(
                status="reused" if result.get("reused") else "succeeded",
                exit_code=0,
                reuse_source=result.get("reuse_source"),
                output_hashes=result.get("output_hashes", {}),
            )
            print(f"    {stage['status']} ({time.monotonic() - started:.1f}s)", flush=True)
            return result
        except BaseException as error:
            stage.update(
                status="cancelled" if isinstance(error, KeyboardInterrupt) else "failed",
                error=str(error),
                exit_code=getattr(error, "exit_code", None),
            )
            print(f"    {stage['status']}: {error}; log: {self.root / stage['log']}", flush=True)
            raise
        finally:
            stage["duration"] = time.monotonic() - started
            self.save()

    def worker(self, index: int, request: Record) -> Record:
        def invoke(log: Path) -> Record:
            path = self.root / "evidence" / f"stage-{index:02d}.json"
            atomic_json(path, request)
            code = self.runner(
                [sys.executable, "-u", "-m", "tools.packaging.stage", str(path)], log
            )
            if code:
                error_path = path.with_suffix(".error.json")
                detail = (
                    json.loads(error_path.read_text())["error"]
                    if error_path.exists()
                    else "see full stage log"
                )
                error = StageError(f"stage exited {code}: {detail}", code)
                raise error
            return json.loads(path.with_suffix(".result.json").read_text())

        return self.stage(index, invoke)


def publish_packages(run: Run, output: Path) -> Path:
    """Copy the complete ZIP set before showing a result in dist."""
    destination = output / run.root.name
    if destination.exists() or destination.is_symlink():
        raise ValueError("refusing to replace an existing build")
    temporary = Path(tempfile.mkdtemp(prefix=".build-", dir=output))
    try:
        for package in run.record["packages"]:
            path = temporary / Path(package["path"]).name
            shutil.copy2(run.root / package["path"], path)
            if file_hash(path) != package["sha256"]:
                raise ValueError("ZIP changed while copying to dist")
        os.rename(temporary, destination)
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    return destination


def build(
    args: argparse.Namespace,
    *,
    output: Path = Path("/out"),
    work: Path = Path("/work"),
    project: Path = Path("/opt/project"),
    inputs: Path = Path("/inputs/game"),
    logs: Path = Path("/logs"),
) -> int:
    games = ("ra2", "yr")
    targets = ("macos", "windows") if args.target == "all" else (args.target,)
    run = None
    try:
        with cancellation(), exclusive_work(work):
            run = Run(
                logs if args.packages_only else output,
                stage_specs(games, targets),
                vars(args),
                project=project,
            )
            installation = None

            def screen(log: Path) -> None:
                nonlocal installation
                run.identify(project)
                installation = validate_installation(inputs, games, targets, require_readonly=True)
                atomic_json(run.root / "evidence/inputs.json", installation.record)
                log.write_text(
                    "Input mount is read-only.\n"
                    + "\n".join(installation.record["warnings"])
                    + "\n"
                )
                run.record["inputs"] = {
                    k: v for k, v in installation.record.items() if k != "inventory"
                }
                for warning in installation.record["warnings"]:
                    print(f"    {warning}", flush=True)

            run.stage(0, screen)
            assert installation is not None
            index, failures = 1, []
            for game in games:
                request = {
                    "game": game,
                    "input_record": str(run.root / "evidence/inputs.json"),
                    "evidence": str(run.root / "evidence/source"),
                    "kind": "generate",
                }
                try:
                    generation = run.worker(index, request)
                except Exception as error:
                    failures.append(str(error))
                    index += 1 + 2 * len(targets)
                    continue
                index += 1
                for target in targets:
                    request.update(
                        target=target,
                        generation_key=generation["key"],
                        jobs=args.jobs,
                        evidence=str(run.root / "evidence/compilation"),
                        kind="compile",
                    )
                    try:
                        compilation = run.worker(index, request)
                    except Exception as error:
                        failures.append(str(error))
                        index += 2
                        continue
                    index += 1
                    request.update(
                        compile_key=compilation["key"],
                        kind="package",
                        packages=str(run.root / "packages"),
                        evidence=str(run.root / "evidence/packages" / game / target),
                    )
                    try:
                        result = run.worker(index, request)
                        run.record["packages"].append(
                            {
                                **result["archive"],
                                "game": game,
                                "target": target,
                                "path": "packages/" + result["archive"]["path"],
                                "structural_validation": "passed",
                                "runtime_validation": "not_run",
                            }
                        )
                        run.save()
                    except Exception as error:
                        failures.append(str(error))
                    index += 1

            def finalize(log: Path) -> None:
                assert installation is not None
                recheck(installation)
                for package in run.record["packages"]:
                    if file_hash(run.root / package["path"]) != package["sha256"]:
                        raise ValueError("published package changed before finalization")
                if failures or len(run.record["packages"]) != len(games) * len(targets):
                    raise ValueError("selected packages incomplete: " + "; ".join(failures))
                log.write_text(
                    "Critical input hashes unchanged; all selected verified packages are present.\n"
                )

            run.stage(len(run.record["stages"]) - 1, finalize)
            destination = (
                publish_packages(run, output) if args.packages_only else run.root / "packages"
            )
            run.record["status"] = "succeeded"
            run.save()
            print(f"Complete: {destination}", flush=True)
            for package in run.record["packages"]:
                print(destination / Path(package["path"]).name, flush=True)
            if args.packages_only:
                shutil.rmtree(run.root)
            print(
                "Extract each ZIP; copy the complete installation into its adjacent game/ folder.",
                flush=True,
            )
            return 0
    except BaseException as error:
        cancelled = isinstance(error, KeyboardInterrupt)
        if run:
            run.record.update(status="cancelled" if cancelled else "failed", error=str(error))
            run.save()
            print(
                f"Run {run.record['status']}; retained partial outputs: {run.root}",
                file=sys.stderr,
                flush=True,
            )
        print(f"{error}\nRetry: {RETRY}", file=sys.stderr, flush=True)
        return 130 if cancelled else 1


def main() -> int:
    args = parse_options()
    if getattr(args, "command", None) == "verify":
        from .verify import command

        return command(args.run)
    return build(args)
