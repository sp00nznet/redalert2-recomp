#!/usr/bin/env python3
"""Build the matching Clang support code for Mac version tests."""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from provision import LOCK, download, run, unpack


def main() -> None:
    record = LOCK["compiler_rt"]
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        archive = download(record, directory)
        unpack(archive, directory / "source")
        sources = list((directory / "source").iterdir())
        if len(sources) != 1:
            raise ValueError("unexpected compiler-rt archive layout")
        output = Path("/opt/cross/lib/libclang_rt.availability.a")
        output.parent.mkdir(parents=True, exist_ok=True)
        obj = directory / "os_version_check.o"
        run(
            "/osxcross/bin/oa64-clang",
            *record["build_flags"],
            "-c",
            str(sources[0] / record["component"]),
            "-o",
            str(obj),
        )
        run("/opt/cross/bin/ar", "crs", str(output), str(obj))
        run("/opt/cross/bin/ranlib", str(output))
        notices = Path("/opt/cross/share/notices/compiler-rt")
        notices.mkdir(parents=True, exist_ok=True)
        shutil.copy2(sources[0] / "LICENSE.TXT", notices)
        run("/osxcross/bin/arm64-apple-darwin25.1-nm", str(output))


if __name__ == "__main__":
    main()
