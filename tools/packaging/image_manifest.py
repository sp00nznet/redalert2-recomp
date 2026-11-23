"""Record source and tool versions in the builder image."""

from __future__ import annotations

import platform
import subprocess
from pathlib import Path

from .state import atomic_json, authored_digest, file_hash


def main() -> None:
    commands = {
        "clang": ["clang", "--version"],
        "cmake": ["cmake", "--version"],
        "ninja": ["ninja", "--version"],
        "python": ["python3", "--version"],
        "rcodesign": ["rcodesign", "--version"],
        "xwin": ["xwin", "--version"],
    }
    tools = {
        name: subprocess.check_output(argv, text=True).strip() for name, argv in commands.items()
    }
    atomic_json(
        "/opt/native-builder.json",
        {
            "schema": 1,
            "architecture": platform.machine(),
            "authored_source_sha256": authored_digest("/opt/project"),
            "dependency_lock_sha256": file_hash("/opt/project/docker/dependencies.lock.json"),
            "tools": tools,
        },
    )
    Path("/opt/native-builder.json").chmod(0o644)


if __name__ == "__main__":
    main()
