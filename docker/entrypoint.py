"""Prepare the private cache and run as the output folder owner."""

from __future__ import annotations

import fcntl
import json
import os
import sys
import tempfile
from pathlib import Path

from tools.packaging.pipeline import parse_options
from tools.packaging.state import atomic_json

MARKER = ".native-packages-owner.json"


def prepare(
    output: Path = Path("/out"), work: Path = Path("/work"), *, logs: Path | None = None
) -> None:
    if output.is_symlink() or not output.is_dir() or work.is_symlink() or not work.is_dir():
        raise ValueError(
            "create building/dist as your normal user; mount it at /out and a private volume at /work"
        )
    owner = output.stat()
    uid, gid = owner.st_uid, owner.st_gid
    # Docker Desktop can report root ownership for a writable shared folder.
    # Test access as a normal user. Do not change host ownership.
    mapped = uid == 0
    if mapped:
        uid, gid = 1000, 1000
    identity = {
        "schema": 1,
        "application": "redalert2-native-packages",
        "uid": uid,
        "gid": gid,
        "output_owner": [owner.st_uid, owner.st_gid],
        "mapped_root": mapped,
    }
    if (work / ".init.lock").is_symlink():
        raise ValueError("unsafe volume initialization lock")
    with (work / ".init.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        marker = work / MARKER
        if marker.exists():
            if (
                marker.is_symlink()
                or json.loads(marker.read_text()) != identity
                or (work.stat().st_uid, work.stat().st_gid) != (uid, gid)
            ):
                raise ValueError(
                    "foreign/incompatible work volume; use a separate Compose project volume"
                )
        else:
            if set(p.name for p in work.iterdir()) != {".init.lock"}:
                raise ValueError(
                    "nonempty unowned work volume; refusing adoption; use a separate Compose project"
                )
            atomic_json(marker, identity)
            os.chown(work, uid, gid)
    os.setgroups([])
    os.setgid(gid)
    os.setuid(uid)
    os.environ["HOME"] = str(work / "home")
    (work / "home").mkdir(exist_ok=True)
    try:
        with tempfile.TemporaryFile(dir=output):
            pass
        if logs is not None:
            if logs.is_symlink() or not logs.is_dir():
                raise ValueError("create building/logs as your normal user")
            with tempfile.TemporaryFile(dir=logs):
                pass
    except PermissionError as error:
        raise ValueError(
            "building/dist or building/logs is not writable as the output owner; check Docker sharing and folder permissions"
        ) from error
    print(
        f"Processing as {uid}:{gid}; output owner {owner.st_uid}:{owner.st_gid}"
        + (" (mapped bind mount)" if mapped else ""),
        flush=True,
    )
    os.umask(0o022)


def main() -> int:
    args = parse_options()
    try:
        if os.geteuid() == 0:
            prepare(logs=Path("/logs") if getattr(args, "packages_only", False) else None)
        os.execv(sys.executable, [sys.executable, "-m", "tools.packaging", *sys.argv[1:]])
    except (OSError, ValueError) as error:
        print(f"Package startup failed: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
