#!/usr/bin/env python3
"""Install the pinned tools inside the builder image."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request
from pathlib import Path

LOCK = json.loads(Path(__file__).with_name("dependencies.lock.json").read_text())


def run(*args: str) -> None:
    print("+", *args, flush=True)
    subprocess.run(args, check=True)


def download(record: dict[str, str], directory: Path) -> Path:
    path = directory / record["url"].rsplit("/", 1)[1]
    print("Download:", record["url"], flush=True)
    digest = hashlib.sha256()
    with urllib.request.urlopen(record["url"], timeout=120) as response, path.open("wb") as output:
        while chunk := response.read(1024 * 1024):
            output.write(chunk)
            digest.update(chunk)
    if digest.hexdigest() != record["sha256"]:
        raise ValueError(f"SHA-256 mismatch for {path.name}: {digest.hexdigest()}")
    return path


def unpack(archive: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive) as source:
        source.extractall(destination, filter="data")


def shared(arch: str) -> None:
    packages = LOCK["apt"]["packages"][arch]
    run(
        "apt-get",
        "install",
        "--no-install-recommends",
        "-y",
        *(name + "=" + data["version"] for name, data in packages.items()),
    )
    run("python3", "-m", "venv", "/opt/python")
    with tempfile.TemporaryDirectory() as temporary:
        directory = Path(temporary)
        for package in LOCK["python"].values():
            wheel = download(package["wheels"][arch], directory)
            run(
                "/opt/python/bin/python",
                "-m",
                "pip",
                "install",
                "--no-index",
                "--no-deps",
                str(wheel),
            )
        for name, record in LOCK["tools"].items():
            archive = download(record["binaries"][arch], directory)
            extracted = directory / name
            unpack(archive, extracted)
            matches = [p for p in extracted.rglob(name) if p.is_file()]
            if len(matches) != 1:
                raise ValueError(f"expected one {name} executable in archive")
            shutil.copy2(matches[0], Path("/usr/local/bin") / name)
            run(name, "--version")
        archive = download(LOCK["pcrecomp"], directory)
        extracted = directory / "toolkit"
        unpack(archive, extracted)
        entries = list(extracted.iterdir())
        if len(entries) != 1 or not entries[0].is_dir():
            raise ValueError("unexpected pcrecomp archive layout")
        shutil.move(entries[0], "/opt/pcrecomp")


def macos() -> None:
    sdk = Path("/osxcross/SDK") / LOCK["osxcross"]["sdk"]
    if not sdk.is_dir():
        raise ValueError(f"SDK missing from pinned payload: {sdk}")
    required = ["oa64-clang", "oa64-clang++"]
    for name in required:
        run(str(Path("/osxcross/bin") / name), "--version")
    # Use fixed tool names for the pinned SDK tools.
    tools = Path("/opt/cross/bin")
    tools.mkdir(parents=True, exist_ok=True)
    for name in ("ar", "ranlib", "strip", "install_name_tool", "otool", "lipo"):
        matches = sorted(Path("/osxcross/bin").glob(f"*-apple-darwin*-{name}"))
        if not matches:
            raise ValueError(f"{name} missing from pinned payload")
        (tools / name).symlink_to(matches[0])
    (Path("/opt/cross") / "sdk").symlink_to(sdk)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("shared", "macos"))
    parser.add_argument("--arch", choices=("arm64", "amd64"), default=os.environ.get("TARGETARCH"))
    args = parser.parse_args()
    if args.stage == "shared":
        if not args.arch:
            parser.error("shared provisioning requires --arch")
        shared(args.arch)
    else:
        macos()
