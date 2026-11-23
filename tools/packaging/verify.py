"""Inspect retained build files and ZIPs without network access."""

from __future__ import annotations

import json
import re
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

from .compile import inspect_binary
from .generate import _outputs, _stats
from .pipeline import stage_specs
from .stage import validate_archive
from .state import atomic_json, authored_digest, authored_files, file_hash, inventory, json_hash
from .types import (
    PathLike,
    Record,
)

SLUGS = {"ra2": "red-alert-2", "yr": "yuris-revenge"}
SUFFIXES = {"macos": "macos-arm64.app.zip", "windows": "windows-x86.zip"}


def run_id(value: str) -> str:
    if not re.fullmatch(r"\d{8}_\d{4}_(?:build|native-packages)-[0-9a-f]{12}", value):
        raise ValueError(
            "run must be a dated run ID directly under building/dist, without path components"
        )
    return value


def receipt(path: PathLike) -> Record:
    value = json.loads(Path(path).read_text())
    if (
        value.get("schema") != 1
        or value.get("status") != "succeeded"
        or value.get("key") != json_hash(value.get("identity"))
    ):
        raise ValueError(f"invalid/incomplete receipt: {path}")
    return value


def source_receipt(
    root: Path, game: str, record: Record, *, toolkit: Path = Path("/opt/pcrecomp")
) -> Record:
    source = root / "evidence/source" / game
    generation = receipt(source / "generation.json")
    identity = generation["identity"]
    if (
        identity["game"] != game
        or identity["authored_source_sha256"] != record["source"]["authored_source_sha256"]
        or identity["pcrecomp_commit"] != record["toolkit_commit"]
        or identity["dependency_lock_sha256"] != record["dependency_lock_sha256"]
        or identity["exe_sha256"] != record["inputs"]["executables"][game]["sha256"]
    ):
        raise ValueError("generation/run provenance differs")
    if json_hash(inventory(toolkit)) != identity["toolkit_inventory_sha256"]:
        raise ValueError("verification toolkit differs from recorded source tool inventory")
    candidates = [
        p
        for pattern in ("generated-*/workspace", "reused-*/workspace")
        for p in source.glob(pattern)
    ]
    valid = []
    for workspace in candidates:
        if workspace.is_symlink():
            raise ValueError("unsafe retained source symlink")
        if (
            authored_digest(workspace) == identity["authored_source_sha256"]
            and _outputs(workspace, game, authored_files(workspace)) == generation["outputs"]
            and _stats(workspace / ("work/game" if game == "ra2" else "work") / "lift_stats.json")
            == generation["statistics"]
        ):
            runtime = workspace.parent / "pcrecomp/runtime"
            if all(
                (runtime / name).is_dir()
                and inventory(runtime / name) == inventory(toolkit / "runtime" / name)
                for name in ("native32", "recomp32", "win32hle")
            ):
                valid.append(workspace)
    if not valid:
        raise ValueError("complete used source/runtime evidence is missing or changed")
    return generation


def verify_package(root: Path, row: Record, record: Record, generation: Record) -> Record:
    game, target = row["game"], row["target"]
    archive = root / row["path"]
    if (
        archive.is_symlink()
        or file_hash(archive) != row["sha256"]
        or archive.stat().st_size != row["bytes"]
    ):
        raise ValueError("published archive hash/size differs")
    compilation_root = root / "evidence/compilation" / game / target
    compilation = receipt(compilation_root / "compile.json")
    binary_name = "ra2" if target == "macos" else "ra2.exe"
    relative = "build/" + binary_name
    executable = compilation_root / binary_name
    identity = compilation["identity"]
    if (
        compilation["executable"] != relative
        or identity["game"] != game
        or identity["target"] != target
        or identity["generation_key"] != generation["key"]
        or identity["source_inventory_sha256"] != json_hash(generation["outputs"])
        or identity["toolchain"]["dependency_lock_sha256"] != record["dependency_lock_sha256"]
        or executable.is_symlink()
        or file_hash(executable) != compilation["outputs"][relative]["sha256"]
        or inspect_binary(executable, target) != compilation["binary"]
    ):
        raise ValueError("compilation/source/binary provenance differs")
    cached = receipt(root / "evidence/packages" / game / target / "package.json")
    bindings = {
        "compile_key": compilation["key"],
        "compiled_sha256": file_hash(executable),
        "generation_key": generation["key"],
        "authored_source_sha256": record["source"]["authored_source_sha256"],
    }
    if (
        any(cached["identity"].get(k) != v for k, v in bindings.items())
        or cached["identity"]["target"] != target
    ):
        raise ValueError("package cache/run provenance differs")
    result = cached["result"]
    if (
        result["archive"] != {k: row[k] for k in ("sha256", "bytes")} | {"path": archive.name}
        or result["key"] != result["manifest"]["key"]
        or result["key"] != json_hash(result["manifest"]["identity"])
        or any(result["manifest"]["identity"].get(k) != v for k, v in bindings.items())
        or result["manifest"]["game"] != game
        or result["manifest"]["required_original"]["sha256"]
        != record["inputs"]["executables"][game]["sha256"]
    ):
        raise ValueError("archive/package manifest provenance differs")
    validate_archive(archive, target, result["manifest"])
    return {
        "path": row["path"],
        "sha256": row["sha256"],
        "structural_validation": "passed",
        "source_validation": "passed",
        "runtime_validation": "not_run",
    }


def verify_run(root: PathLike) -> Record:
    root = Path(root)
    if root.is_symlink():
        raise ValueError("run directory must not be a symlink")
    record = json.loads((root / "build.json").read_text())
    if (
        record.get("schema") != 1
        or record.get("status") != "succeeded"
        or record.get("run_id") != root.name
    ):
        raise ValueError(
            "run is incomplete or mismatched; verification cannot promote partial results"
        )
    options = record["options"]
    selected_game = options.get("game", "all")
    games = ("ra2", "yr") if selected_game == "all" else (selected_game,)
    targets = ("macos", "windows") if options["target"] == "all" else (options["target"],)
    expected = {
        (game, target): f"packages/{SLUGS[game]}-{SUFFIXES[target]}"
        for game in games
        for target in targets
    }
    specs = stage_specs(games, targets)
    stages = record["stages"]
    if len(stages) != len(specs) or any(
        any(stage.get(k) != v for k, v in spec.items())
        or stage["status"] not in ("succeeded", "reused")
        or stage["exit_code"] != 0
        for stage, spec in zip(stages, specs)
    ):
        raise ValueError("selected stages did not all complete successfully")
    rows = record["packages"]
    actual = {(row["game"], row["target"]): row["path"] for row in rows}
    if (
        actual != expected
        or len(rows) != len(expected)
        or {p.name for p in (root / "packages").iterdir()}
        != {Path(name).name for name in expected.values()}
    ):
        raise ValueError("selected package set/names differ")
    generations = {game: source_receipt(root, game, record) for game in games}
    packages = [verify_package(root, row, record, generations[row["game"]]) for row in rows]
    return {
        "schema": 1,
        "status": "succeeded",
        "run_id": root.name,
        "source": record["source"],
        "dependency_lock_sha256": record["dependency_lock_sha256"],
        "packages": packages,
        "runtime_validation": "not_run",
    }


def main() -> None:
    root = Path(sys.argv[1])
    path = root / "evidence" / ("verification-" + uuid.uuid4().hex + ".json")
    try:
        result = verify_run(root)
    except BaseException as error:
        atomic_json(
            path,
            {
                "schema": 1,
                "status": "cancelled" if isinstance(error, KeyboardInterrupt) else "failed",
                "error": str(error),
                "runtime_validation": "not_run",
            },
        )
        raise
    result["checked_at"] = datetime.now(timezone.utc).isoformat()
    atomic_json(path, result)
    print(
        f"All {len(result['packages'])} selected archives, source and receipts verified; native runtime checks remain not_run."
    )


def command(value: str) -> int:
    """Run the file tests without changing the build result."""
    from .process import cancellation, exclusive_work, run_stage

    root = Path("/out") / run_id(value)
    if root.is_symlink() or not (root / "build.json").is_file():
        print("Verification requires a detailed build under building/dist.", file=sys.stderr)
        return 1
    log = root / "logs" / ("verify-" + uuid.uuid4().hex + ".log")
    try:
        with cancellation(), exclusive_work("/work"):
            print(f"Verifying {value}; log: {log}", flush=True)
            code = run_stage([sys.executable, "-u", "-m", "tools.packaging.verify", str(root)], log)
            if code:
                print(f"Verification failed (exit {code}); see {log}", file=sys.stderr)
                return 1
            print(
                "Archives, retained source and receipts passed structural verification; native runtime remains not_run.",
                flush=True,
            )
            return 0
    except BaseException as error:
        print(f"Verification stopped: {error}; log: {log}", file=sys.stderr)
        return 130 if isinstance(error, KeyboardInterrupt) else 1


if __name__ == "__main__":
    main()
