#!/usr/bin/env python3
"""Run the adjacent launcher against harmless argv/dialog probes on Linux."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from tools.package_macos import adjacent_launcher


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="ra2-launcher-") as temporary:
        base = Path(temporary)
        base.chmod(0o755)
        package = base / "Yuri's Revenge & friends (recomp)"
        here = package / "Yuri's Revenge.app/Contents/MacOS"
        here.mkdir(parents=True)
        (here.parent / "mods/yr").mkdir(parents=True)
        (package / "game").mkdir()
        (package / "logs").mkdir()
        for path in package.rglob("*"):
            if path.is_dir():
                path.chmod(0o777)
        package.chmod(0o777)
        launcher = here / "launch"
        launcher.write_text(adjacent_launcher("gamemd"))
        launcher.chmod(0o755)
        subprocess.run(["sh", "-n", str(launcher)], check=True)
        fake = here / "ra2"
        fake.write_text(
            f"#!{sys.executable}\nimport json,os,sys\nfrom pathlib import Path\nPath(os.environ['ARGV_LOG']).write_text(json.dumps({{'argv':sys.argv[1:],'cwd':os.getcwd()}}))\nraise SystemExit(int(os.environ.get('PROBE_EXIT','0')))\n"
        )
        fake.chmod(0o755)
        tools = base / "tools"
        tools.mkdir()
        home = base / "private home"
        home.mkdir(mode=0o777)
        home.chmod(0o777)
        dialog = tools / "osascript"
        dialog.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$DIALOG_LOG"\ncat >/dev/null\n')
        dialog.chmod(0o755)
        env = dict(
            os.environ,
            HOME=str(home),
            PATH=str(tools) + os.pathsep + os.environ["PATH"],
            ARGV_LOG=str(package / "argv.json"),
            DIALOG_LOG=str(package / "dialog.txt"),
        )

        def drop_uid() -> Any:
            if os.geteuid() == 0:
                os.setgid(65534)
                os.setuid(65534)

        def invoke(*args: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                ["sh", str(launcher), *args],
                cwd="/",
                env=env,
                preexec_fn=drop_uid,
                capture_output=True,
                text=True,
            )

        missing = invoke()
        assert (
            missing.returncode == 1 and "complete supported" in (package / "dialog.txt").read_text()
        )
        assert not (package / "argv.json").exists()
        (package / "game/GAMEMD.EXE").write_text("owned harmless executable placeholder")
        (package / "game/DATA.MIX").write_text("owned harmless data placeholder")
        args = [
            "space argument",
            "apostrophe's",
            "ampersand & parens (x)",
            "!value",
            "literal $(unchanged)",
        ]
        normal = invoke("-psn_fixture", *args)
        assert normal.returncode == 0, normal.stderr
        recorded = json.loads((package / "argv.json").read_text())
        assert recorded["argv"] == ["--game", str(package / "game"), "--run", *args], recorded
        assert recorded["cwd"] == "/", recorded
        env["PROBE_EXIT"] = "7"
        failure = invoke()
        assert failure.returncode == 7
        assert "exit 7" in (package / "dialog.txt").read_text()
        (package / "game").chmod(0o555)
        unwritable = invoke()
        assert unwritable.returncode == 1 and "Cannot write" in (package / "dialog.txt").read_text()
        (package / "game").chmod(0o777)
        (package / "logs/launch.log").unlink()
        (package / "logs").chmod(0o555)
        unwritable_logs = invoke()
        assert unwritable_logs.returncode == 1
        fallback = home / "Library/Logs/Red Alert 2 Recomp/yr-launcher.log"
        assert "Cannot write" in fallback.read_text()
        assert str(fallback) in (package / "dialog.txt").read_text()
        (package / "logs").chmod(0o777)
        translocated = base / "AppTranslocation/fixture"
        translocated.parent.mkdir()
        package.rename(translocated)
        launcher = translocated / "Yuri's Revenge.app/Contents/MacOS/launch"
        env["DIALOG_LOG"] = str(translocated / "dialog.txt")
        translocation = invoke()
        assert (
            translocation.returncode == 1
            and "translocated" in (translocated / "dialog.txt").read_text()
        )
        print(
            json.dumps(
                {
                    "status": "succeeded",
                    "shell_syntax": True,
                    "arguments": recorded,
                    "missing_data": True,
                    "unwritable_game": True,
                    "exit_status": 7,
                    "translocation": True,
                    "native_macos": "not_run",
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
