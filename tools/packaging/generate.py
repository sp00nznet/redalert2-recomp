"""Generate game code with the pinned tools and retain the files used."""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import time
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from .inputs import GAMES, Installation, recheck
from .state import (
    atomic_json,
    authored_digest,
    authored_files,
    file_hash,
    inventory,
    json_hash,
    matches_inventory,
)
from .types import (
    CommandRunner,
    Inventory,
    PathLike,
    Record,
)


@dataclass(frozen=True)
class Generation:
    workspace: Path
    receipt: Record
    reused: bool


def run_command(argv: Sequence[str], cwd: Path, env: Mapping[str, str], log: Path) -> int:
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("wb") as output:
        return subprocess.run(
            argv, cwd=cwd, env=env, stdout=output, stderr=subprocess.STDOUT, check=False
        ).returncode


def _json(path: Path) -> object:
    data = json.loads(path.read_text())
    if not isinstance(data, (dict, list)):
        raise ValueError(f"unexpected upstream JSON shape: {path.name}")
    return data


def _stats(path: Path) -> Record:
    data = _json(path)
    if not isinstance(data, dict):
        raise ValueError("lift statistics must be an object")
    for name in ("lifted", "errors", "stubs", "no_terminator", "files", "lines"):
        value = data.get(name)
        if type(value) is not int or value < 0:
            raise ValueError(f"invalid/missing lift statistic: {name}")
    if (
        not data["lifted"]
        or not data["files"]
        or not data["lines"]
        or data["errors"]
        or data["stubs"]
    ):
        raise ValueError(
            f"incomplete lift: errors={data['errors']} stubs={data['stubs']} lifted={data['lifted']}"
        )
    return data


def _retain(workspace: Path, toolkit: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=False)
    if workspace.is_dir():
        for path in workspace.rglob("*"):
            if path.is_symlink() and path.relative_to(workspace).parts[0] != "game":
                raise ValueError(
                    "unexpected workspace symlink; preserve cache for manual inspection"
                )

        def ignore(directory: str, names: list[str]) -> list[str]:
            return [
                name
                for name in names
                if name == "__pycache__"
                or name.endswith(".pyc")
                or (Path(directory) == workspace and name == "game")
            ]

        shutil.copytree(workspace, destination / "workspace", ignore=ignore)
    runtime = toolkit / "runtime"
    for name in ("native32", "recomp32", "win32hle"):
        directory = runtime / name
        if not directory.is_dir():
            raise ValueError(f"pinned toolkit runtime source missing: {name}")
        shutil.copytree(
            directory,
            destination / "pcrecomp/runtime" / name,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
    for name in ("LICENSE", "LICENSE.md", "LICENSE.txt", "NOTICE.md"):
        path = toolkit / name
        if path.is_file():
            shutil.copy2(path, destination / "pcrecomp" / name)


def _outputs(workspace: Path, game: str, author_files: Iterable[str]) -> Inventory:
    spec = GAMES[game]
    generated = workspace / spec["generated"]
    for name in ("recomp_dispatch.c", "recomp_funcs.h", "recomp_target.h"):
        path = generated / name
        if not path.is_file() or not path.stat().st_size:
            raise ValueError(f"missing/empty generated source: {name}")
    if not any(p.stat().st_size for p in generated.glob("*.c")):
        raise ValueError("lift produced no C")
    work = workspace / spec["work"]
    paths = set(author_files)
    paths.update(p.relative_to(workspace).as_posix() for p in generated.rglob("*") if p.is_file())
    paths.update(
        (work / name).relative_to(workspace).as_posix()
        for name in (
            "pe_analysis.json",
            "rtti.json",
            "rtti_seeds.json",
            "functions.json",
            "lift_stats.json",
        )
    )
    return inventory(workspace, paths)


def _reusable(
    workspace: Path,
    installation: Installation,
    game: str,
    author_files: Iterable[str],
    receipt: Record,
) -> bool:
    try:
        for selected, exe in installation.record["executables"].items():
            alias = workspace / "game" / GAMES[selected]["exe"]
            if not alias.is_symlink() or alias.resolve() != installation.root / exe["path"]:
                return False
        return (
            matches_inventory(workspace, receipt.get("outputs"))
            and _outputs(workspace, game, author_files) == receipt["outputs"]
        )
    except (OSError, ValueError, KeyError, TypeError):
        return False


def generate(
    installation: Installation,
    game: str,
    cache_root: PathLike,
    evidence: PathLike,
    *,
    project: PathLike = Path("/opt/project"),
    toolkit: PathLike = Path("/opt/pcrecomp"),
    runner: CommandRunner = run_command,
) -> Generation:
    if game not in installation.record["executables"]:
        raise ValueError("game was not screened for this installation")
    project, toolkit = Path(project), Path(toolkit)
    lock = json.loads((project / "docker/dependencies.lock.json").read_text())
    author_files = authored_files(project)
    toolkit_files = inventory(toolkit)
    identity = {
        "schema": 1,
        "game": game,
        "target": GAMES[game]["target"],
        "exe_sha256": installation.record["executables"][game]["sha256"],
        "authored_source_sha256": authored_digest(project),
        "pcrecomp_commit": lock["pcrecomp"]["commit"],
        "toolkit_inventory_sha256": json_hash(toolkit_files),
        "dependency_lock_sha256": file_hash(project / "docker/dependencies.lock.json"),
        "builder_architecture": platform.machine(),
        "lift_arguments": ["--all", "--target", GAMES[game]["target"]],
    }
    key = json_hash(identity)
    entry = Path(cache_root) / "generation" / key
    workspace = entry / "workspace"
    receipt_path = entry / "generation.json"
    game_evidence = Path(evidence) / game
    game_evidence.mkdir(parents=True, exist_ok=True)
    if entry.is_symlink() or workspace.is_symlink():
        raise ValueError("unsafe generation cache symlink")
    recheck(installation)
    try:
        receipt = json.loads(receipt_path.read_text())
    except (OSError, ValueError):
        receipt = None
    if (
        isinstance(receipt, dict)
        and receipt.get("schema") == 1
        and receipt.get("status") == "succeeded"
        and receipt.get("identity") == identity
        and receipt.get("key") == key
        and _reusable(workspace, installation, game, author_files, receipt)
    ):
        _stats(workspace / GAMES[game]["work"] / "lift_stats.json")
        recheck(installation)
        _retain(workspace, toolkit, game_evidence / ("reused-" + uuid.uuid4().hex))
        atomic_json(game_evidence / "generation.json", receipt)
        return Generation(workspace, receipt, True)
    if entry.exists():
        owner = entry / ".owner.json"
        if (
            entry.is_symlink()
            or not owner.is_file()
            or json.loads(owner.read_text()) != {"schema": 1, "generation_key": key}
        ):
            raise ValueError("refusing to replace an unowned generation cache")
        _retain(workspace, toolkit, game_evidence / ("previous-" + uuid.uuid4().hex))
        shutil.rmtree(entry)
    entry.mkdir(parents=True)
    atomic_json(entry / ".owner.json", {"schema": 1, "generation_key": key})
    workspace.mkdir()
    for name in author_files:
        path = workspace / name
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(project / name, path)
    (workspace / "game").mkdir()
    for selected, exe in installation.record["executables"].items():
        (workspace / "game" / GAMES[selected]["exe"]).symlink_to(installation.root / exe["path"])
    spec = GAMES[game]
    work = workspace / spec["work"]
    work.mkdir(parents=True, exist_ok=True)
    exe = "game/" + spec["exe"]
    relative_work = spec["work"]
    commands = [
        (
            "pe",
            [
                sys.executable,
                str(toolkit / "tools/pe/pe_analyze.py"),
                exe,
                "--json",
                f"{relative_work}/pe_analysis.json",
            ],
            ["pe_analysis.json"],
        ),
        (
            "rtti",
            [
                sys.executable,
                str(toolkit / "tools/cpp/rtti.py"),
                exe,
                "-o",
                f"{relative_work}/rtti.json",
                "--seeds",
                f"{relative_work}/rtti_seeds.json",
            ],
            ["rtti.json", "rtti_seeds.json"],
        ),
        (
            "catalog",
            [
                sys.executable,
                str(toolkit / "tools/disasm/disasm32.py"),
                exe,
                "-o",
                f"{relative_work}/functions.json",
                "--seed-functions",
                f"{relative_work}/rtti_seeds.json",
            ],
            ["functions.json"],
        ),
        (
            "lift",
            [sys.executable, "run_lift.py", "--all", "--target", spec["target"]],
            ["lift_stats.json"],
        ),
    ]
    env = dict(os.environ, PCRECOMP=str(toolkit), PYTHONDONTWRITEBYTECODE="1")
    stages: list[Record] = []
    try:
        for name, argv, expected in commands:
            log = entry / "logs" / f"{name}.log"
            started = time.monotonic()
            stages.append(
                {
                    "name": name,
                    "argv": argv,
                    "exit_code": None,
                    "log": f"logs/{name}.log",
                    "status": "running",
                }
            )
            code = runner(argv, workspace, env, log)
            stages[-1].update(
                exit_code=code,
                duration=time.monotonic() - started,
                status="succeeded" if code == 0 else "failed",
            )
            if code:
                raise ValueError(f"{name} exited {code}; see {log}")
            for filename in expected:
                _json(work / filename)
        statistics = _stats(work / "lift_stats.json")
        outputs = _outputs(workspace, game, author_files)
        recheck(installation)
        # Reject source or tool changes during generation.
        if (
            authored_digest(project) != identity["authored_source_sha256"]
            or inventory(toolkit) != toolkit_files
        ):
            raise ValueError("source/toolkit identity changed during generation")
        receipt = {
            "schema": 1,
            "status": "succeeded",
            "key": key,
            "identity": identity,
            "workspace": "workspace",
            "statistics": statistics,
            "outputs": outputs,
            "stages": stages,
            "runtime_validation": "not_run",
        }
        retained = game_evidence / ("generated-" + uuid.uuid4().hex)
        _retain(workspace, toolkit, retained)
        shutil.copytree(entry / "logs", retained / "logs")
        atomic_json(retained / "generation.json", receipt)
        atomic_json(game_evidence / "generation.json", receipt)
        atomic_json(receipt_path, receipt)
        return Generation(workspace, receipt, False)
    except BaseException as error:
        if stages and stages[-1]["status"] == "running":
            stages[-1].update(
                status="cancelled" if isinstance(error, KeyboardInterrupt) else "failed",
                duration=time.monotonic() - started,
            )
        failure = {
            "schema": 1,
            "status": "cancelled" if isinstance(error, KeyboardInterrupt) else "failed",
            "key": key,
            "identity": identity,
            "error": str(error),
            "stages": stages,
        }
        atomic_json(entry / "failure.json", failure)
        retained = game_evidence / ("failed-" + uuid.uuid4().hex)
        _retain(workspace, toolkit, retained)
        if (entry / "logs").exists():
            shutil.copytree(entry / "logs", retained / "logs")
        atomic_json(retained / "failure.json", failure)
        raise
