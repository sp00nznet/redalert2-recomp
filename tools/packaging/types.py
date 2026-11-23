"""Types shared by build steps and their JSON records."""

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Protocol, TypeAlias, TypedDict

# JSON records have different fields at each build step.
Record: TypeAlias = dict[str, Any]
PathLike: TypeAlias = str | Path


class FileRecord(TypedDict):
    bytes: int
    sha256: str


class GameSpec(TypedDict):
    target: str
    exe: str
    timestamp: int
    work: str
    generated: str


class SourcePolicy(TypedDict):
    schema: int
    files: list[str]
    directories: list[str]
    excluded_directories: list[str]
    excluded_directory_prefixes: list[str]
    excluded_files: list[str]
    excluded_name_prefixes: list[str]
    excluded_suffixes: list[str]


class CommandRunner(Protocol):
    def __call__(
        self, argv: Sequence[str], cwd: Path, env: Mapping[str, str], log: Path
    ) -> int: ...


Inventory: TypeAlias = dict[str, FileRecord]
StageRunner: TypeAlias = Callable[[Sequence[str], Path], int]
PackageValidator: TypeAlias = Callable[[Path, Record], object]
