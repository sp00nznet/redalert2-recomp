"""Create Windows x86 packages with the existing DLL search behavior."""

from __future__ import annotations

import argparse
import json
import shutil
import uuid
from pathlib import Path

from .archive import publish_archive, write_manifest
from .compile import Compilation, inspect_binary
from .inputs import GAMES
from .state import atomic_json, authored_digest, file_hash, inventory, json_hash
from .types import (
    PathLike,
    Record,
)

ROOT = Path(__file__).resolve().parents[2]
TITLES = {"ra2": "Red Alert 2", "yr": "Yuri's Revenge"}
COMPANIONS = ("binkw32.dll", "Blowfish.dll")

LAUNCHER = r"""@echo off
setlocal DisableDelayedExpansion
set "PACKAGE=%~dp0"
set "GAME=%PACKAGE%game"
set "LOG=%PACKAGE%logs\launch.log"
if not exist "%PACKAGE%logs\" goto unwritable
type nul > "%LOG%" 2>nul
if errorlevel 1 goto unwritable
if not exist "%PACKAGE%bin\ra2.exe" goto missing_binary
set "MISSING=@EXE@"
if not exist "%GAME%\@EXE@" goto missing_game
set "MISSING=binkw32.dll"
if not exist "%GAME%\binkw32.dll" goto missing_game
set "MISSING=Blowfish.dll"
if not exist "%GAME%\Blowfish.dll" goto missing_game
set "MISSING=MIX data (*.mix)"
dir /b /a-d "%GAME%\*.mix" >nul 2>&1
if errorlevel 1 goto missing_game
"%PACKAGE%bin\ra2.exe" --game "%GAME%" --exe "%GAME%\@EXE@" --run >> "%LOG%" 2>&1
set "RESULT=%ERRORLEVEL%"
if "%RESULT%"=="0" exit /b 0
echo The game stopped with exit %RESULT%. >> "%LOG%"
echo The game stopped with exit %RESULT%. Check "%LOG%".
pause
exit /b %RESULT%

:missing_game
echo Copy the COMPLETE supported installation, including @EXE@, binkw32.dll, Blowfish.dll, MIX, movies, music and subdirectories, into "%GAME%".
echo Missing "%MISSING%" in "%GAME%". >> "%LOG%"
echo The package contains instructions only. Check "%LOG%".
pause
exit /b 1

:missing_binary
echo The packaged executable is missing. Extract the entire ZIP again. >> "%LOG%"
echo The packaged executable is missing. Extract the entire ZIP again. Check "%LOG%".
pause
exit /b 1

:unwritable
echo Cannot write the launch log at "%LOG%".
echo Keep the entire package together in a writable Games folder and extract all folders from the ZIP.
pause
exit /b 1
"""


def launcher(game: str) -> str:
    if game not in GAMES:
        raise ValueError("unknown Windows game")
    return LAUNCHER.replace("@EXE@", GAMES[game]["exe"]).replace("\n", "\r\n")


def validate_package(root: PathLike, manifest: Record) -> Record:
    root = Path(root)
    game = manifest["game"]
    if (
        game not in GAMES
        or manifest["platform"] != "windows-x86"
        or root.name != TITLES[game] + " (recomp)"
    ):
        raise ValueError("wrong Windows package identity/layout")
    if inventory(root, manifest["files"]) != manifest["files"]:
        raise ValueError("Windows package hashes changed")
    if (root / "Play.cmd").read_bytes() != launcher(game).encode("ascii"):
        raise ValueError("incorrect Windows launcher")
    if sorted(p.name for p in (root / "game").iterdir()) != ["PUT-GAME-FILES-HERE.txt"]:
        raise ValueError("original game content is forbidden")
    if not (root / "mods" / game).is_dir() or not (root / "logs").is_dir():
        raise ValueError("missing Windows package directories")
    allowed = {
        "Play.cmd",
        "bin/ra2.exe",
        "game/PUT-GAME-FILES-HERE.txt",
        "README.txt",
        "package.json",
    }
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError("Windows package symlink is forbidden")
        if path.is_file():
            relative = path.relative_to(root).as_posix()
            if relative not in allowed and not relative.startswith("notices/"):
                raise ValueError(f"unexpected Windows package content: {relative}")
            if path.suffix.casefold() in (".dll", ".mix", ".bik", ".mp3") or (
                path.suffix.casefold() == ".exe" and relative != "bin/ra2.exe"
            ):
                raise ValueError("original game/extra runtime data is forbidden")
    executable = root / "bin/ra2.exe"
    if file_hash(executable) != manifest["identity"]["compiled_sha256"]:
        raise ValueError("packaged executable differs from compilation")
    binary = inspect_binary(executable, "windows")
    if binary["image_base"] != 0x60000000 or binary != manifest["binary"]:
        raise ValueError("packaged host header/import contract differs")
    return binary


def package_windows(
    compilation: Compilation,
    generation_receipt: Record,
    output: PathLike,
    *,
    project: PathLike = ROOT,
    toolkit: PathLike = Path("/opt/pcrecomp"),
) -> Record:
    project, toolkit, output = Path(project), Path(toolkit), Path(output)
    receipt = compilation.receipt
    if (
        receipt.get("status") != "succeeded"
        or generation_receipt.get("status") != "succeeded"
        or receipt["identity"]["target"] != "windows"
        or receipt["executable"] != "build/ra2.exe"
        or receipt["key"] != json_hash(receipt["identity"])
        or generation_receipt["key"] != json_hash(generation_receipt["identity"])
        or receipt["identity"]["generation_key"] != generation_receipt["key"]
        or receipt["identity"]["game"] != generation_receipt["identity"]["game"]
    ):
        raise ValueError("incomplete or mismatched Windows compilation/generation")
    game = generation_receipt["identity"]["game"]
    if game not in GAMES:
        raise ValueError("unknown Windows game")
    digest = file_hash(compilation.executable)
    if digest != receipt["outputs"][receipt["executable"]]["sha256"]:
        raise ValueError("compiled Windows executable changed")
    binary = inspect_binary(compilation.executable, "windows")
    if binary != receipt["binary"] or binary["image_base"] != 0x60000000:
        raise ValueError("Windows compilation header/import contract differs")
    output.mkdir(parents=True, exist_ok=True)
    stage = output.parent / "evidence" / ("windows-staging-" + uuid.uuid4().hex)
    root = stage / (TITLES[game] + " (recomp)")
    for name in ("bin", "game", "mods/" + game, "logs", "notices"):
        (root / name).mkdir(parents=True)
    shutil.copy2(compilation.executable, root / "bin/ra2.exe")
    (root / "bin/ra2.exe").chmod(0o755)
    (root / "Play.cmd").write_bytes(launcher(game).encode("ascii"))
    exe = GAMES[game]["exe"]
    instructions = (
        f"Copy the complete supported installation into this game folder.\n"
        f"Include {exe}, binkw32.dll, Blowfish.dll, all MIX files, movies, music, language data, and subfolders.\n"
        "Keep the original companion DLLs here. No game files are included.\n"
    )
    (root / "game/PUT-GAME-FILES-HERE.txt").write_text(instructions)
    (root / "README.txt").write_text(
        f"{TITLES[game]} (recomp)\n\n"
        "Extract the whole ZIP into any writable folder.\n"
        "Keep the package together.\n"
        f"{instructions}\n"
        "Open Play.cmd to play. Docker and developer tools are not needed.\n"
        "The executable targets Windows 10 and 11. Native OS tests remain unperformed.\n\n"
        "Configuration: bin/ra2.ini\n"
        f"Mods: mods/{game}/\n"
        "Launch log: logs/launch.log\n"
        "Saves and game configuration use game/.\n"
        "Windows IPX networking needs the original wsock32.dll in game/.\n"
    )
    for name in ("LICENSE", "NOTICE.md"):
        shutil.copy2(project / name, root / "notices" / name)
    for name in ("LICENSE", "LICENSE.md", "LICENSE.txt", "NOTICE.md"):
        if (toolkit / name).is_file():
            (root / "notices/pcrecomp").mkdir(exist_ok=True)
            shutil.copy2(toolkit / name, root / "notices/pcrecomp" / name)
    identity = {
        "compile_key": receipt["key"],
        "compiled_sha256": digest,
        "generation_key": generation_receipt["key"],
        "authored_source_sha256": authored_digest(project),
        "options": {"platform": "windows-x86", "game_layout": "adjacent", "static_crt": True},
    }
    manifest = write_manifest(
        root,
        {
            "platform": "windows-x86",
            "game": game,
            "key": json_hash(identity),
            "identity": identity,
            "binary": binary,
            "required_original": {
                "name": exe,
                "sha256": generation_receipt["identity"]["exe_sha256"],
            },
            "required_companions": list(COMPANIONS),
            "runtime_validation": "not_run",
        },
    )
    validate_package(root, manifest)
    name = "red-alert-2" if game == "ra2" else "yuris-revenge"
    archive = publish_archive(root, output / (name + "-windows-x86.zip"), validate_package)
    result = {
        "schema": 1,
        "status": "succeeded",
        "key": manifest["key"],
        "archive": archive,
        "manifest": manifest,
        "runtime_validation": "not_run",
    }
    atomic_json(output / (name + "-windows.json"), result)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compile-receipt", type=Path, required=True)
    parser.add_argument("--generation-receipt", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    receipt = json.loads(args.compile_receipt.read_text())
    relative = Path(receipt["executable"])
    if relative != Path("build/ra2.exe"):
        parser.error("expected the validated build/ra2.exe output")
    compilation = Compilation(args.compile_receipt.parent / relative, receipt, True)
    result = package_windows(compilation, json.loads(args.generation_receipt.read_text()), args.out)
    print(json.dumps(result["archive"], indent=2))


if __name__ == "__main__":
    main()
