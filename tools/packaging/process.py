"""Save process logs, lock the cache, and stop child processes."""

from __future__ import annotations

import fcntl
import os
import signal
import subprocess
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from types import FrameType
from typing import NoReturn

from .types import (
    PathLike,
)


@contextmanager
def exclusive_work(work: PathLike) -> Iterator[None]:
    path = Path(work) / ".pipeline.lock"
    if path.is_symlink():
        raise ValueError("unsafe workspace lock")
    with path.open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError(
                "another package invocation owns this work volume; retry after it stops"
            ) from error
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


@contextmanager
def cancellation() -> Iterator[None]:
    def stop(number: int, frame: FrameType | None) -> NoReturn:
        raise KeyboardInterrupt(f"received {signal.Signals(number).name}")

    previous = {number: signal.signal(number, stop) for number in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def _signal(group: int, number: int) -> None:
    try:
        os.killpg(group, number)
    except ProcessLookupError:
        pass


def run_stage(argv: Sequence[str], log: PathLike, *, interval: float = 30) -> int:
    """Save child output to disk. Stop the child group on cancellation."""
    log = Path(log)
    log.parent.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    with log.open("wb") as output:
        child = subprocess.Popen(
            argv, stdout=output, stderr=subprocess.STDOUT, start_new_session=True
        )
        try:
            while True:
                try:
                    return child.wait(timeout=interval)
                except subprocess.TimeoutExpired:
                    print(
                        f"    still running ({time.monotonic() - started:.0f}s); log: {log}",
                        flush=True,
                    )
        except BaseException:
            previous = {
                n: signal.signal(n, signal.SIG_IGN) for n in (signal.SIGINT, signal.SIGTERM)
            }
            try:
                _signal(child.pid, signal.SIGINT)
                try:
                    child.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    _signal(child.pid, signal.SIGTERM)
                    try:
                        child.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        _signal(child.pid, signal.SIGKILL)
                        child.wait()
                _signal(child.pid, signal.SIGKILL)
            finally:
                for number, handler in previous.items():
                    signal.signal(number, handler)
            raise
