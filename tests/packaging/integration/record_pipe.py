"""Compile the recording pipe helper and exercise literal argv/failure behavior."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    project = Path(__file__).resolve().parents[3]
    binary = output / "record-pipe"
    subprocess.run(
        [
            "cc",
            "-std=c11",
            "-D_POSIX_C_SOURCE=200809L",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-I",
            str(project / "src/linux"),
            str(Path(__file__).with_suffix(".c")),
            "-o",
            str(binary),
        ],
        check=True,
    )
    fake = output / "owned ffmpeg's executable"
    capture = output / "argv.json"
    fake.write_text(
        "#!" + sys.executable + "\nimport json,os,sys\n"
        'with open(os.environ["RA2_CAPTURE"],"w") as f:\n'
        ' json.dump({"argv":sys.argv[1:],"stdin":sys.stdin.read()},f)\n'
        "sys.exit(7)\n"
    )
    fake.chmod(0o755)
    injected = output / "unwanted-shell-command"
    filename = "record's $(touch " + str(injected) + "); & !.mp4"
    env = dict(os.environ, RA2_CAPTURE=str(capture))
    result = subprocess.run([str(binary), str(fake), filename], env=env, check=False)
    assert result.returncode == 7
    observed = json.loads(capture.read_text())
    assert observed == {"argv": ["--owned-output", filename], "stdin": "owned recording probe"}
    assert not injected.exists()
    result = subprocess.run(
        [str(binary), str(output / "missing executable"), filename], check=False
    )
    assert result.returncode == 1
    (output / "result.json").write_text(
        json.dumps(
            {
                "status": "passed",
                "literal_filename": True,
                "pipe_stdin": True,
                "child_exit_status": 7,
                "missing_executable_exit_status": 1,
                "shell_was_not_executed": True,
            },
            indent=2,
        )
        + "\n"
    )
    print("Recording pipe: literal argv, stdin, child failure and missing executable passed.")


if __name__ == "__main__":
    main()
