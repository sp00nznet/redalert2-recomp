"""Run one build step and write its result."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import uuid
import zipfile
from pathlib import Path

from tools.package_macos import CrossTools

from .archive import extract_checked
from .compile import Compilation, compile_game
from .generate import Generation, generate
from .inputs import Installation, recheck
from .state import atomic_json, authored_digest, file_hash, json_hash
from .types import (
    PackageValidator,
    PathLike,
    Record,
)
from .windows import package_windows, validate_package

PROJECT = Path("/opt/project")
WORK = Path("/work")


def mac_tools() -> CrossTools:
    from tools.package_macos import CrossTools

    prefix = Path("/opt/ra2-macos")
    manifest = json.loads((prefix / "share/validation/libraries.json").read_text())
    return CrossTools(
        prefix, {r["path"]: r["sha256"] for r in manifest["libraries"]}, transcript=True
    )


def validator(target: str) -> PackageValidator:
    if target == "windows":
        return validate_package
    from tools.package_macos import validate_cross_package

    tools = mac_tools()
    return lambda root, manifest: validate_cross_package(root, manifest, tools)


def validate_archive(path: PathLike, target: str, expected: Record | None = None) -> Record:
    with tempfile.TemporaryDirectory(prefix="package-check-", dir=WORK) as directory:
        root, manifest = extract_checked(path, Path(directory) / "relocated package's files")
        validator(target)(root, manifest)
        if expected is not None and manifest != expected:
            raise ValueError("archive manifest differs from package receipt")
        return manifest


def package_cached(
    compilation: Compilation,
    generation: Generation,
    target: str,
    output: Path,
    evidence: Path,
    installation: Installation,
) -> Record:
    identity = {
        "schema": 1,
        "compile_key": compilation.receipt["key"],
        "compiled_sha256": file_hash(compilation.executable),
        "generation_key": generation.receipt["key"],
        "authored_source_sha256": authored_digest(PROJECT),
        "target": target,
        "target_libraries": compilation.receipt["identity"]["toolchain"].get("libraries_sha256"),
        "options": {"layout": "adjacent", "arch": "arm64" if target == "macos" else "i386"},
    }
    key = json_hash(identity)
    entry = WORK / "packages" / key
    marker = entry / "package-cache.json"
    owner = {"schema": 1, "package_key": key}
    if entry.is_symlink():
        raise ValueError("unsafe package cache symlink")
    recheck(installation)
    reused = False
    try:
        cached = json.loads(marker.read_text())
        result = cached["result"]
        manifest = result["manifest"]
        expected_bindings = {
            "compile_key": compilation.receipt["key"],
            "generation_key": generation.receipt["key"],
            "compiled_sha256": identity["compiled_sha256"],
            "authored_source_sha256": identity["authored_source_sha256"],
        }
        if (
            any(manifest["identity"].get(k) != v for k, v in expected_bindings.items())
            or manifest["key"] != json_hash(manifest["identity"])
            or result["key"] != manifest["key"]
            or manifest["game"] != generation.receipt["identity"]["game"]
            or manifest["required_original"]["sha256"]
            != installation.record["executables"][manifest["game"]]["sha256"]
        ):
            raise ValueError("cached package belongs to different stage inputs")
        archive = entry / "packages" / result["archive"]["path"]
        if (
            cached["identity"] != identity
            or cached["key"] != key
            or cached["status"] != "succeeded"
            or Path(result["archive"]["path"]).name != result["archive"]["path"]
            or archive.is_symlink()
            or file_hash(archive) != result["archive"]["sha256"]
            or archive.stat().st_size != result["archive"]["bytes"]
        ):
            raise ValueError("stale package cache")
        validate_archive(archive, target, result["manifest"])
        reused = True
    except (OSError, ValueError, KeyError, TypeError, zipfile.BadZipFile):
        if entry.exists():
            if (
                not (entry / ".owner.json").is_file()
                or json.loads((entry / ".owner.json").read_text()) != owner
            ):
                raise ValueError("refusing to replace unowned package cache")
            shutil.copytree(entry, evidence / ("previous-package-" + uuid.uuid4().hex))
            shutil.rmtree(entry)
        entry.mkdir(parents=True)
        atomic_json(entry / ".owner.json", owner)
        try:
            if target == "windows":
                result = package_windows(compilation, generation.receipt, entry / "packages")
            else:
                from tools.package_macos import package_cross

                result = package_cross(
                    compilation, generation.receipt, entry / "packages", tools=mac_tools()
                )
            cached = {
                "schema": 1,
                "key": key,
                "status": "succeeded",
                "identity": identity,
                "result": result,
            }
            archive = entry / "packages" / result["archive"]["path"]
            recheck(installation)
            atomic_json(marker, cached)
        except BaseException:
            shutil.copytree(entry, evidence / ("failed-package-" + uuid.uuid4().hex))
            raise
    # Inspect cached ZIPs again before copying them to output.
    recheck(installation)
    output.mkdir(parents=True, exist_ok=True)
    destination = output / archive.name
    if destination.exists():
        raise ValueError("refusing to replace a run package")
    temporary = output / (".package-" + uuid.uuid4().hex)
    try:
        shutil.copy2(archive, temporary)
        if file_hash(temporary) != result["archive"]["sha256"]:
            raise ValueError("package copy changed")
        validate_archive(temporary, target, result["manifest"])
        recheck(installation)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
    atomic_json(evidence / "package.json", cached)
    return {
        "key": key,
        "reused": reused,
        "reuse_source": f"packages/{key}" if reused else None,
        "archive": result["archive"],
        "output_hashes": {archive.name: result["archive"]["sha256"]},
    }


def execute(request: Record) -> Record:
    kind, game, target = request["kind"], request["game"], request.get("target")
    evidence = Path(request["evidence"])
    evidence.mkdir(parents=True, exist_ok=True)
    installation = Installation(
        Path("/inputs/game"), json.loads(Path(request["input_record"]).read_text())
    )
    if kind == "generate":
        generated = generate(installation, game, WORK, evidence)
        return {
            "key": generated.receipt["key"],
            "reused": generated.reused,
            "reuse_source": f"generation/{generated.receipt['key']}" if generated.reused else None,
            "output_hashes": {"source_inventory": json_hash(generated.receipt["outputs"])},
        }
    entry = WORK / "generation" / request["generation_key"]
    generation = Generation(
        entry / "workspace", json.loads((entry / "generation.json").read_text()), True
    )
    if target not in ("macos", "windows"):
        raise ValueError("unknown target")
    if kind == "compile":
        recheck(installation)
        result = compile_game(generation, game, target, request["jobs"], WORK, evidence)
        return {
            "key": result.receipt["key"],
            "reused": result.reused,
            "reuse_source": f"compilation/{result.receipt['key']}" if result.reused else None,
            "output_hashes": {result.executable.name: file_hash(result.executable)},
        }
    if kind != "package":
        raise ValueError("unknown internal stage")
    entry = WORK / "compilation" / request["compile_key"]
    receipt = json.loads((entry / "compile.json").read_text())
    relative = Path(receipt["executable"])
    if relative not in (Path("build/ra2"), Path("build/ra2.exe")):
        raise ValueError("invalid compilation executable path")
    compilation = Compilation(entry / relative, receipt, True)
    return package_cached(
        compilation, generation, target, Path(request["packages"]), evidence, installation
    )


def main() -> None:
    request_file = Path(sys.argv[1])
    request = json.loads(request_file.read_text())
    try:
        result = execute(request)
        atomic_json(request_file.with_suffix(".result.json"), result)
    except BaseException as error:
        atomic_json(
            request_file.with_suffix(".error.json"),
            {
                "error": str(error),
                "status": "cancelled" if isinstance(error, KeyboardInterrupt) else "failed",
            },
        )
        raise


if __name__ == "__main__":
    main()
