"""Select source files for Docker and source hashes."""

from __future__ import annotations

import argparse
import json
from pathlib import Path, PurePosixPath

from .types import (
    PathLike,
    SourcePolicy,
)


def policy(project: PathLike) -> SourcePolicy:
    value = json.loads((Path(project) / "docker/source-policy.json").read_text())
    if value.get("schema") != 1:
        raise ValueError("unsupported source policy schema")
    for key, names in value.items():
        if key == "schema":
            continue
        if not isinstance(names, list) or len(names) != len(set(names)):
            raise ValueError(f"invalid source policy: {key}")
        for name in names:
            if not isinstance(name, str) or not name or any(c in name for c in "/\\*?![]\n\r"):
                raise ValueError(f"invalid source policy name: {name}")
    return value


def selected(name: str, rules: SourcePolicy) -> bool:
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        return False
    if name not in rules["files"] and path.parts[0] not in rules["directories"]:
        return False
    if any(
        part in rules["excluded_directories"]
        or part.startswith(tuple(rules["excluded_directory_prefixes"]))
        for part in path.parts[:-1]
    ):
        return False
    return (
        path.name not in rules["excluded_files"]
        and not path.name.startswith(tuple(rules["excluded_name_prefixes"]))
        and not path.name.lower().endswith(tuple(rules["excluded_suffixes"]))
    )


def dockerignore(rules: SourcePolicy) -> str:
    lines = [
        "# Generated from docker/source-policy.json by python3 -m tools.packaging.source.",
        "**",
    ]
    lines.extend("!" + name for name in rules["files"])
    for name in rules["directories"]:
        lines.extend([f"!{name}/", f"!{name}/**"])
    for name in rules["excluded_directories"]:
        lines.append(f"**/{name}/**")
    for prefix in rules["excluded_directory_prefixes"]:
        lines.append(f"**/{prefix}*/**")
    lines.extend("**/" + name for name in rules["excluded_files"])
    lines.extend("**/" + prefix + "*" for prefix in rules["excluded_name_prefixes"])
    for suffix in rules["excluded_suffixes"]:
        pattern = "".join(f"[{c.lower()}{c.upper()}]" if c.isalpha() else c for c in suffix)
        lines.append("**/*" + pattern)
    return "\n".join(lines) + "\n"


def source_files(project: PathLike) -> list[str]:
    project = Path(project)
    rules = policy(project)
    if (project / ".dockerignore").read_text() != dockerignore(rules):
        raise ValueError(
            "Docker rules differ from source policy; run python3 -m tools.packaging.source"
        )
    paths = set(rules["files"])
    for name in rules["directories"]:
        directory = project / name
        if directory.is_symlink():
            raise ValueError(f"unsafe source directory symlink: {name}")
        if directory.exists():
            paths.update(
                p.relative_to(project).as_posix()
                for p in directory.rglob("*")
                if p.is_file() or p.is_symlink()
            )
    result = []
    for name in sorted(paths):
        if not selected(name, rules):
            continue
        path = project / name
        if path.is_symlink() or any(p.is_symlink() for p in path.parents if p != project.parent):
            raise ValueError(f"unsafe authored source symlink: {name}")
        if not path.is_file() or not path.resolve().is_relative_to(project.resolve()):
            raise ValueError(f"missing/nonregular authored source: {name}")
        result.append(name)
    if not result:
        raise ValueError("empty authored source tree")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, default=Path.cwd())
    args = parser.parse_args()
    (args.project / ".dockerignore").write_text(dockerignore(policy(args.project)))
    print(f"Docker source policy updated; {len(source_files(args.project))} authored files")


if __name__ == "__main__":
    main()
