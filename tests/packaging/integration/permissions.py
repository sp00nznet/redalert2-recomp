"""Real privilege-drop and foreign-volume probes; run as root inside Docker."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from tools.packaging.state import atomic_json

SCRIPT = """
from pathlib import Path
import os, sys
from docker.entrypoint import prepare
prepare(Path(sys.argv[1]), Path(sys.argv[2]), logs=Path(sys.argv[3]))
assert os.getuid() == 1000 and os.getgid() == 1000
p = Path(sys.argv[1]) / 'owned-probe'
p.write_text('normal-user output')
assert p.stat().st_uid == 1000
p.unlink()
"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if os.geteuid() != 0:
        raise ValueError("this real-boundary probe must run as container root")
    args.output.mkdir(parents=True, exist_ok=False)
    results = []
    with tempfile.TemporaryDirectory(prefix="owned-permission-") as directory:
        root = Path(directory)
        root.chmod(0o755)
        for case in ("normal", "mapped", "foreign", "incompatible", "denied", "logs-denied"):
            output, work = root / (case + "-out"), root / (case + "-work")
            output.mkdir()
            work.mkdir()
            logs = root / (case + "-logs")
            logs.mkdir()
            if case != "logs-denied":
                os.chown(logs, 1000, 1000)
            if case == "mapped":
                output.chmod(0o777)
            elif case != "denied":
                os.chown(output, 1000, 1000)
            if case == "foreign":
                (work / "valuable").write_text("preserve foreign work")
            if case == "incompatible":
                atomic_json(work / ".native-packages-owner.json", {"schema": 1, "uid": 999})
            result = subprocess.run(
                [sys.executable, "-c", SCRIPT, str(output), str(work), str(logs)],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            (args.output / (case + ".log")).write_text(result.stdout)
            assert (result.returncode == 0) == (case in ("normal", "mapped")), result.stdout
            if case == "foreign":
                assert (work / "valuable").read_text() == "preserve foreign work"
                assert (work / "valuable").stat().st_uid == 0
            results.append(
                {"case": case, "exit_code": result.returncode, "expected_behavior": "passed"}
            )
    atomic_json(
        args.output / "permissions.json", {"schema": 1, "status": "succeeded", "cases": results}
    )
    print(
        "Privilege drop, mapped ownership, foreign/incompatible volumes and denied output checks passed."
    )


if __name__ == "__main__":
    main()
