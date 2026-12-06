#!/usr/bin/env python3
"""Give xwin the pinned manifest through its download cache."""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

from provision import LOCK, download, run


def main() -> None:
    config = LOCK["windows"]
    record = config["manifest"]
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        manifest = download(record, directory)
        # xwin skips the manifest checksum from the channel file.
        # Feed the checked bytes through its cache to avoid another download.
        # xwin still checks the SDK and CRT payloads.
        cache = directory / "cache"
        downloads = cache / "dl"
        downloads.mkdir(parents=True)
        shutil.copyfile(manifest, downloads / f"pkg_manifest_{record['sha256']}.vsman")
        channel = directory / "channel.json"
        channel.write_text(
            json.dumps(
                {
                    "channelItems": [
                        {
                            "id": "Microsoft.VisualStudio.Manifests.VisualStudio",
                            "type": "Manifest",
                            "version": "17.14.37827.9",
                            "payloads": [
                                {
                                    "fileName": "VisualStudio.vsman",
                                    "url": record["url"],
                                    "sha256": record["sha256"],
                                    "size": manifest.stat().st_size,
                                }
                            ],
                        }
                    ]
                }
            )
        )
        run(
            "xwin",
            "--accept-license",
            "--arch",
            config["architecture"],
            "--variant",
            config["variant"],
            "--manifest",
            str(channel),
            "--sdk-version",
            config["sdk_version"],
            "--crt-version",
            config["crt_version"],
            "--cache-dir",
            str(cache),
            "splat",
            "--output",
            "/opt/xwin",
        )


if __name__ == "__main__":
    main()
