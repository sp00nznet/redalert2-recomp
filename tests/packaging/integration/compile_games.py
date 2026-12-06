#!/usr/bin/env python3
"""Compile retained real generations, retaining successes even if another fails."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from tools.packaging.compile import compile_game
from tools.packaging.generate import Generation, run_command
from tools.packaging.state import atomic_json


def runner(argv: list[str], cwd: Path, env: dict[str, str], log: Path) -> int:
    print("+", *argv, "log:", log, flush=True)
    started = time.monotonic()
    result = run_command(argv, cwd, env, log)
    print(f"stage exited {result} after {time.monotonic() - started:.1f}s", flush=True)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--generation", type=Path, required=True)
    parser.add_argument("--cache", type=Path, default=Path("/work"))
    parser.add_argument("--output", type=Path, default=Path("/out"))
    parser.add_argument("--game", choices=("all", "ra2", "yr"), default="all")
    parser.add_argument("--target", choices=("all", "macos", "windows"), default="all")
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--verify-reuse", action="store_true")
    args = parser.parse_args()
    summary = json.loads(args.generation.read_text())
    if summary["status"] != "succeeded":
        parser.error("generation integration check must have succeeded")
    games = ("ra2", "yr") if args.game == "all" else (args.game,)
    targets = ("macos", "windows") if args.target == "all" else (args.target,)
    results, failures = {}, {}
    for game in games:
        workspace = args.cache / summary["games"][game]["workspace"]
        generation = Generation(
            workspace, json.loads((workspace.parent / "generation.json").read_text()), True
        )
        for target in targets:
            name = f"{game}/{target}"
            try:
                result = compile_game(
                    generation,
                    game,
                    target,
                    args.jobs,
                    args.cache,
                    args.output / "evidence",
                    runner=runner,
                )
                results[name] = {
                    "key": result.receipt["key"],
                    "reused": result.reused,
                    "outputs": result.receipt["outputs"],
                    "binary": result.receipt["binary"],
                }
                if args.verify_reuse:
                    warm = compile_game(
                        generation,
                        game,
                        target,
                        args.jobs,
                        args.cache,
                        args.output / "warm-evidence",
                        runner=runner,
                    )
                    if not warm.reused or warm.receipt["key"] != result.receipt["key"]:
                        raise ValueError("warm compilation did not reuse verified output")
                    results[name]["warm_reused"] = True
            except Exception as error:
                failures[name] = str(error)
                print(f"FAILED {name}: {error}", flush=True)
            atomic_json(
                args.output / "compilation-check.json",
                {
                    "schema": 1,
                    "status": "running",
                    "results": results,
                    "failures": failures,
                    "runtime_validation": "not_run",
                },
            )
    receipt = {
        "schema": 1,
        "status": "failed" if failures else "succeeded",
        "results": results,
        "failures": failures,
        "runtime_validation": "not_run",
    }
    atomic_json(args.output / "compilation-check.json", receipt)
    print(json.dumps(receipt, indent=2), flush=True)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
