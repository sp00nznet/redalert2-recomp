"""Owned process/locking/cancellation probes; no game files or compiler execution."""

from __future__ import annotations

import argparse
import json
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from tests.packaging.unit.helpers import project_and_toolkit
from tools.packaging.pipeline import Run
from tools.packaging.process import cancellation, exclusive_work, run_stage
from tools.packaging.state import atomic_json


def wait_file(path: Path, child: Any) -> None:
    deadline = time.monotonic() + 15
    while not path.exists():
        if child.poll() is not None or time.monotonic() > deadline:
            raise ValueError(f"fixture failed to become ready: {path}")
        time.sleep(0.05)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--fixture", choices=("lock", "cancel"))
    args = parser.parse_args()
    root = args.output.resolve()
    if args.fixture == "lock":
        with exclusive_work(root):
            (root / "locked").touch()
            time.sleep(30)
        return
    if args.fixture == "cancel":
        project, _ = project_and_toolkit(root)
        lock = project / "docker/dependencies.lock.json"
        data = json.loads(lock.read_text())
        data["source"] = {"baseline_commit": "a" * 40}
        atomic_json(lock, data)
        run = Run(root, [{"name": "fake-long-tool"}], {}, project=project)
        with cancellation():
            try:

                def action(log: Path) -> Any:
                    code = 'import os, subprocess, sys, time; p=subprocess.Popen([sys.executable,"-c","import time; time.sleep(300)"]); open(sys.argv[1],"w").write(str(os.getpid())+" "+str(p.pid)); print("owned retained diagnostic",flush=True); time.sleep(300)'
                    return run_stage(
                        [sys.executable, "-c", code, str(root / "pids")], log, interval=0.2
                    )

                run.stage(0, action)
            except KeyboardInterrupt:
                run.record["status"] = "cancelled"
                run.save()
                return
            raise ValueError("cancellation was not delivered")
    root.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix="owned-process-", dir=root) as temporary:
        work = Path(temporary)
        command = [
            sys.executable,
            "-m",
            "tests.packaging.integration.process_contract",
            "--output",
            str(work),
        ]
        with (root / "lock.log").open("wb") as log:
            child = subprocess.Popen(
                [*command, "--fixture", "lock"], stdout=log, stderr=subprocess.STDOUT
            )
            try:
                wait_file(work / "locked", child)
                try:
                    with exclusive_work(work):
                        raise AssertionError("concurrent cache mutation permitted")
                except ValueError as error:
                    assert "another package invocation" in str(error)
            finally:
                child.terminate()
                child.wait(timeout=10)
            with exclusive_work(work):
                pass
        with (root / "cancel.log").open("wb") as log:
            child = subprocess.Popen(
                [*command, "--fixture", "cancel"], stdout=log, stderr=subprocess.STDOUT
            )
            try:
                wait_file(work / "pids", child)
                child.send_signal(signal.SIGTERM)
                assert child.wait(timeout=30) == 0
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait()
        pids = [int(n) for n in (work / "pids").read_text().split()]
        for pid in pids:
            status = Path(f"/proc/{pid}/stat")
            assert not status.exists() or status.read_text().split()[2] == "Z", (
                f"live child remains: {pid}"
            )
        run_root = next(work.glob("*_build-*"))
        receipt = json.loads((run_root / "build.json").read_text())
        assert receipt["status"] == "cancelled"
        assert receipt["stages"][0]["status"] == "cancelled"
        assert not receipt["packages"]
        import shutil

        shutil.copytree(run_root, root / run_root.name)
        project = next(work.glob("author*project"))

        def failing_runner(argv: list[str], log: Path) -> int:
            return run_stage(
                [
                    sys.executable,
                    "-c",
                    'import sys; print("owned tool error",flush=True); sys.exit(9)',
                ],
                log,
            )

        failed = Run(
            work, [{"name": "fake-failing-tool"}], {}, project=project, runner=failing_runner
        )
        try:
            failed.worker(0, {"kind": "owned fake request"})
            raise AssertionError("failed subprocess accepted")
        except ValueError:
            pass
        failed.record["status"] = "failed"
        failed.save()
        state = json.loads((failed.root / "build.json").read_text())["stages"][0]
        assert state["status"] == "failed" and state["exit_code"] == 9
        assert "owned tool error" in (failed.root / state["log"]).read_text()
        shutil.copytree(failed.root, root / failed.root.name)
    atomic_json(
        root / "process-contract.json",
        {
            "schema": 1,
            "status": "succeeded",
            "concurrent_use_excluded": True,
            "lock_released": True,
            "cancelled_receipt": True,
            "no_live_descendants": True,
            "failed_exit_and_full_log": True,
        },
    )
    print("Process groups, cancellation receipts, file logs and exclusive cache access passed.")


if __name__ == "__main__":
    main()
