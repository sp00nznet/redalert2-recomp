#!/usr/bin/env python3
"""Make the SDK zlib available to the Mac dependency build."""

import hashlib
import json
import re
from pathlib import Path

sdk = Path("/opt/cross/sdk")
header = sdk / "usr/include/zlib.h"
version = re.search(r'^#define ZLIB_VERSION\s+"([^"]+)"', header.read_text(), re.MULTILINE)
if version is None or not (sdk / "usr/lib/libz.tbd").is_file():
    raise ValueError("pinned SDK lacks the expected system zlib")
prefix = Path("/opt/ra2-macos")
metadata = prefix / "lib/pkgconfig/zlib.pc"
metadata.write_text(
    f"Name: zlib\nDescription: Apple SDK system zlib\nVersion: {version[1]}\nLibs: -lz\nCflags:\n"
)
receipt = {
    "schema": 1,
    "zlib": {
        "version": version[1],
        "provider": "pinned-macos-sdk",
        "header_sha256": hashlib.sha256(header.read_bytes()).hexdigest(),
    },
}
(prefix / "share/sdk-system-libraries.json").write_text(json.dumps(receipt, indent=2) + "\n")
