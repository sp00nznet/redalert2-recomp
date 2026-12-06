#!/usr/bin/env python3
"""Retain real cold/warm generation evidence using read-only container inputs."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from tools.packaging.generate import generate, run_command
from tools.packaging.inputs import recheck, validate_installation
from tools.packaging.state import atomic_json, authored_digest


def runner(argv: list[str], cwd: Path, env: dict[str, str], log: Path) -> int:
    print("+", *argv, "log:", log, flush=True)
    started = time.monotonic()
    result = run_command(argv, cwd, env, log)
    print(f"stage exited {result} after {time.monotonic() - started:.1f}s", flush=True)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=Path("/inputs/game"))
    parser.add_argument("--cache", type=Path, default=Path("/work"))
    parser.add_argument("--output", type=Path, default=Path("/out"))
    parser.add_argument("--game", choices=("all", "ra2", "yr"), default="all")
    parser.add_argument("--verify-reuse", action="store_true")
    args = parser.parse_args()
    games = ("ra2", "yr") if args.game == "all" else (args.game,)
    installation = validate_installation(args.input, games, require_readonly=True)
    atomic_json(args.output / "inputs.json", installation.record)
    results = {}
    for game in games:
        result = generate(installation, game, args.cache, args.output / "evidence", runner=runner)
        results[game] = {
            "key": result.receipt["key"],
            "reused": result.reused,
            "statistics": result.receipt["statistics"],
            "workspace": str(result.workspace.relative_to(args.cache)),
        }
        if args.verify_reuse:
            warm = generate(
                installation, game, args.cache, args.output / "warm-evidence", runner=runner
            )
            if not warm.reused or warm.receipt["key"] != result.receipt["key"]:
                raise ValueError("warm generation did not reuse the verified source")
            results[game]["warm_reused"] = True
    recheck(installation)
    receipt = {
        "schema": 1,
        "status": "succeeded",
        "games": results,
        "source_sha256": authored_digest(ROOT),
        "inputs_readonly": True,
        "critical_inputs_unchanged": True,
        "runtime_validation": "not_run",
    }
    atomic_json(args.output / "generation-check.json", receipt)
    print(json.dumps(receipt, indent=2), flush=True)


if __name__ == "__main__":
    main()
