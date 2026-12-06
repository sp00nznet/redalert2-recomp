#!/usr/bin/env python3
"""Package the Mac executable and the libraries that it needs.

Native builds use a folder picker for game data.
Docker builds use the adjacent game/ folder.
The package contains no game data.
Individual executable files have local signatures. The app is not notarized."""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import re
import shutil
import stat
import struct
import subprocess
import sys
import zlib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from tools.packaging.compile import Compilation
    from tools.packaging.types import PathLike, Record

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
BREW = "/opt/homebrew"

# target: title, exe, slug, bundle id, the build the host was lifted from
TITLES = {
    "gamemd": (
        "Yuri's Revenge",
        "gamemd.exe",
        "yr",
        "net.sp00nz.redalert2-recomp.yr",
        "Yuri's Revenge 1.001",
    ),
    "game": (
        "Red Alert 2",
        "game.exe",
        "ra2",
        "net.sp00nz.redalert2-recomp.ra2",
        "Red Alert 2 1.006",
    ),
}


def run(*cmd: str, check: bool = True, capture: bool = True) -> str:
    r = subprocess.run(cmd, capture_output=capture, text=True)
    if check and r.returncode:
        sys.exit(f"{' '.join(cmd)}\n{r.stderr}")
    return r.stdout if capture else ""


@dataclass
class CrossTools:
    prefix: Path
    libraries: dict[str, str]
    otool: str = "/opt/cross/bin/otool"
    install_name_tool: str = "/opt/cross/bin/install_name_tool"
    signer: str = "rcodesign"
    transcript: bool = False

    def source(self, path: PathLike) -> str:
        from tools.packaging.state import file_hash

        path = Path(path).resolve(strict=True)
        prefix = self.prefix.resolve(strict=True)
        if not path.is_relative_to(prefix):
            raise ValueError(f"dependency escapes declared prefix: {path.name}")
        relative = path.relative_to(prefix).as_posix()
        if relative not in self.libraries or file_hash(path) != self.libraries[relative]:
            raise ValueError(f"dependency absent/changed in target inventory: {relative}")
        from tools.packaging.compile import inspect_binary

        inspect_binary(path, "macos")
        return str(path)

    def call(self, tool: str, *args: PathLike) -> str:
        cmd = [getattr(self, tool), *map(str, args)]
        result = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if self.transcript:
            print("+ " + " ".join(cmd), flush=True)
            print(result.stdout, end="", flush=True)
            print(result.stderr, end="", flush=True)
        if result.returncode:
            raise ValueError(f"{tool} failed ({result.returncode}): {result.stderr.strip()}")
        return result.stdout

    def sign(self, path: PathLike) -> Record:
        self.call("signer", "sign", path)
        return self.verify(path)

    def verify(self, path: PathLike) -> Record:
        from tools.packaging.signatures import verify_code_pages

        if "CodeSignatureFlags(ADHOC)" not in self.call("signer", "print-signature-info", path):
            raise ValueError("expected an ad-hoc Mach-O signature")
        result = subprocess.run(
            [self.signer, "extract", "code-directory-raw", str(path)],
            capture_output=True,
            check=True,
        )
        return verify_code_pages(Path(path).read_bytes(), result.stdout)


def tool_run(tools: CrossTools | None, tool: str, *args: PathLike) -> str:
    return tools.call(tool, *args) if tools else run(tool, *map(str, args))


def otool_deps(path: PathLike, tools: CrossTools | None = None) -> list[str]:
    """List the libraries that a Mach-O file loads."""
    out = tool_run(tools, "otool", "-L", path).splitlines()[1:]
    names = [line.strip().split(" (")[0] for line in out if line.strip()]
    own_id = tool_run(tools, "otool", "-D", path).splitlines()[1:]
    return [n for n in names if n not in own_id]


def is_bundled_dep(name: str) -> bool:
    """Return whether the package needs a copy of this library."""
    return not (name.startswith("/usr/lib/") or name.startswith("/System/"))


def rpaths(path: PathLike, tools: CrossTools | None = None) -> list[str]:
    out = tool_run(tools, "otool", "-l", path).splitlines()
    return [
        out[i + 2].split("path ", 1)[1].split(" (")[0]
        for i, line in enumerate(out)
        if line.strip() == "cmd LC_RPATH"
    ]


def resolve(
    name: str, referrer: PathLike, referrer_dir: PathLike, tools: CrossTools | None = None
) -> str:
    """Find a library from its load path and the file that loads it."""
    if name.startswith("/"):
        return tools.source(name) if tools else os.path.realpath(name)
    referrer_dir = str(referrer_dir)
    rel = name.split("/", 1)[1] if "/" in name else name
    dirs = (rpaths(referrer, tools) if name.startswith("@rpath/") else []) + [
        referrer_dir,
        str(tools.prefix / "lib") if tools else os.path.join(BREW, "lib"),
    ]
    for d in dirs:
        d = d.replace("@loader_path", referrer_dir).replace("@executable_path", referrer_dir)
        p = os.path.realpath(os.path.join(d, rel))
        if os.path.exists(p):
            return tools.source(p) if tools else p
    if tools:
        raise ValueError(f"cannot resolve {name} from {referrer}")
    sys.exit(f"cannot resolve {name} from {referrer}")


# sdl2-compat loads SDL3 by name. Include it even without a linked dependency.
DLOPENED = {"libSDL2-2.0.0.dylib": [("libSDL3.0.dylib", "libSDL3.dylib")]}


def bundle_libs(exe: str, frameworks: str, tools: CrossTools | None = None) -> dict[str, str]:
    """Copy the required libraries and change load paths to use those copies."""
    os.makedirs(frameworks, exist_ok=True)
    copied: dict[str, str] = {}
    todo = [(exe, True)]

    def enqueue(base: str, source: str) -> None:
        source = tools.source(source) if tools else os.path.realpath(source)
        if base in copied:
            if copied[base] != source:
                raise ValueError(f"dependency basename collision: {base}")
            return
        copied[base] = source
        dst = os.path.join(frameworks, base)
        shutil.copy2(source, dst)
        os.chmod(dst, 0o755)
        todo.append((dst, False))
        for extra_src, extra_name in DLOPENED.get(base, []):
            beside = os.path.join(os.path.dirname(source), extra_src)
            if not os.path.exists(beside) and not tools:
                beside = os.path.join(BREW, "opt/sdl3/lib", extra_src)
            enqueue(extra_name, beside)

    while todo:
        path, is_exe = todo.pop()
        src_dir = (
            os.path.dirname(os.path.realpath(path))
            if is_exe
            else os.path.dirname(copied[os.path.basename(path)])
        )
        os.chmod(path, os.stat(path).st_mode | stat.S_IWUSR)
        changes = []
        for dep in otool_deps(path, tools):
            if not is_bundled_dep(dep):
                if tools and not dep.startswith(("/usr/lib/", "/System/Library/")):
                    raise ValueError(f"unexpected system dependency: {dep}")
                continue
            base = os.path.basename(dep)
            enqueue(base, resolve(dep, path, src_dir, tools))
            new = f"@executable_path/../Frameworks/{base}" if is_exe else f"@loader_path/{base}"
            changes += ["-change", dep, new]
        if not is_exe:
            changes += ["-id", f"@loader_path/{os.path.basename(path)}"]
        for rp in rpaths(path, tools):
            changes += ["-delete_rpath", rp]
        if changes:
            tool_run(tools, "install_name_tool", *changes, path)
        if tools:
            tools.sign(path)
        else:
            run("codesign", "--force", "--sign", "-", path)
    return copied


def min_macos(paths: Iterable[str]) -> str:
    """Return the highest minimum macOS version among these files."""
    best = (0, 0)
    for p in paths:
        for m in re.finditer(r"minos (\d+)\.(\d+)", run("otool", "-l", p)):
            best = max(best, (int(m.group(1)), int(m.group(2))))
    return f"{best[0]}.{best[1]}"


def pe_icon(exe_path: str) -> tuple[int, int, list[bytes]] | None:
    """Read the largest EXE icon as RGBA rows, or return None."""
    try:
        import pefile
    except ImportError:
        return None
    pe = pefile.PE(exe_path)
    icons: dict[int, bytes] = {}
    groups: dict[int, bytes] = {}
    resources = getattr(pe, "DIRECTORY_ENTRY_RESOURCE", None)
    for entry in resources.entries if resources is not None else []:
        if entry.id not in (3, 14):
            continue
        for e2 in entry.directory.entries:
            e3 = e2.directory.entries[0]
            (icons if entry.id == 3 else groups)[e2.id] = pe.get_data(
                e3.data.struct.OffsetToData, e3.data.struct.Size
            )
    best = None
    for g in groups.values():
        cnt = struct.unpack_from("<HHH", g)[2]
        for i in range(cnt):
            w, h, cc, r, planes, bits, size, iid = struct.unpack_from("<BBBBHHIH", g, 6 + 14 * i)
            key = (w or 256, bits)
            if iid in icons and (best is None or key > best[0]):
                best = (key, icons[iid])
    if not best:
        return None
    return dib_to_rgba(best[1])


def dib_to_rgba(d: bytes) -> tuple[int, int, list[bytes]]:
    """Convert an icon bitmap to RGBA rows."""
    hdr = struct.unpack_from("<IiiHHIIiiII", d)
    w, h2, bits, colors_used = hdr[1], hdr[2], hdr[4], hdr[9]
    h = h2 // 2
    off = hdr[0]
    pal = []
    if bits <= 8:
        n = colors_used or (1 << bits)
        pal = [tuple(d[off + 4 * i : off + 4 * i + 3]) for i in range(n)]
        off += 4 * n
    stride = ((w * bits + 31) // 32) * 4
    mask_off = off + stride * h
    mask_stride = ((w + 31) // 32) * 4
    rows = []
    for y in range(h):
        src = h - 1 - y
        row = bytearray()
        for x in range(w):
            if bits == 32:
                b, g, r, a = d[off + src * stride + 4 * x : off + src * stride + 4 * x + 4]
            else:
                if bits == 8:
                    idx = d[off + src * stride + x]
                elif bits == 4:
                    byte = d[off + src * stride + x // 2]
                    idx = byte >> 4 if x % 2 == 0 else byte & 15
                else:
                    byte = d[off + src * stride + x // 8]
                    idx = (byte >> (7 - x % 8)) & 1
                b, g, r = pal[idx]
                a = 255
            mbyte = d[mask_off + src * mask_stride + x // 8]
            if (mbyte >> (7 - x % 8)) & 1:
                a = 0
            row += bytes((r, g, b, a))
        rows.append(bytes(row))
    return w, h, rows


def write_png(path: str, w: int, h: int, rows: Iterable[bytes]) -> None:
    def chunk(tag: bytes, data: bytes) -> bytes:
        c = tag + data
        return struct.pack(">I", len(data)) + c + struct.pack(">I", zlib.crc32(c) & 0xFFFFFFFF)

    raw = b"".join(b"\0" + r for r in rows)
    with open(path, "wb") as f:
        f.write(
            b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9))
            + chunk(b"IEND", b"")
        )


def make_icns(rgba: tuple[int, int, list[bytes]], out_icns: str, work: str) -> None:
    """Create a Mac icon with nearest-neighbor scaling."""
    w, h, rows = rgba
    iconset = os.path.join(work, "app.iconset")
    shutil.rmtree(iconset, ignore_errors=True)
    os.makedirs(iconset)
    for size, name in [
        (16, "16x16"),
        (32, "16x16@2x"),
        (32, "32x32"),
        (64, "32x32@2x"),
        (128, "128x128"),
        (256, "128x128@2x"),
        (256, "256x256"),
        (512, "256x256@2x"),
        (512, "512x512"),
        (1024, "512x512@2x"),
    ]:
        big = []
        for y in range(size):
            src = rows[y * h // size]
            big.append(
                b"".join(src[4 * (x * w // size) : 4 * (x * w // size) + 4] for x in range(size))
            )
        write_png(os.path.join(iconset, f"icon_{name}.png"), size, size, big)
    run("iconutil", "-c", "icns", iconset, "-o", out_icns)


LAUNCHER = r"""#!/bin/sh
# @TITLE@ (recomp): asks for the game folder once, then runs the host.
HERE=$(cd "$(dirname "$0")" && pwd)
TITLE="@TITLE@"
EXE="@EXE@"
SUPPORT="$HOME/Library/Application Support/Red Alert 2 Recomp"
CONF="$SUPPORT/@SLUG@-game-folder"
LOG="$HOME/Library/Logs/@TITLE@ (recomp).log"
mkdir -p "$SUPPORT" "$HOME/Library/Logs"

dialog() {   # dialog TEXT [stop]
    osascript - "$TITLE" "$1" "$2" >/dev/null 2>&1 <<'APPLESCRIPT'
on run argv
    set t to item 1 of argv
    set msg to item 2 of argv
    if item 3 of argv is "stop" then
        display dialog msg with title t buttons {"OK"} default button 1 with icon stop
    else
        display dialog msg with title t buttons {"OK"} default button 1 with icon note
    end if
end run
APPLESCRIPT
}
has_exe() { [ -n "$1" ] && [ -d "$1" ] && [ -n "$(find "$1" -maxdepth 1 -iname "$EXE" -print -quit 2>/dev/null)" ]; }

case "$HERE" in */AppTranslocation/*)
    dialog "macOS is running this app from a temporary read-only copy, because it was just downloaded. Move the app somewhere with Finder (Applications, or anywhere), then open it from there." stop
    exit 1 ;;
esac

GAME=$(cat "$CONF" 2>/dev/null)
if ! has_exe "$GAME"; then
    dialog "$TITLE needs your own copy of Red Alert 2 (the folder with $EXE, from Steam or the EA App). Choose that folder next; the app will remember it."
    while :; do
        GAME=$(osascript -e 'POSIX path of (choose folder with prompt "Choose the Red Alert 2 folder (the one with '"$EXE"')")' 2>/dev/null)
        [ -z "$GAME" ] && exit 0        # cancelled
        GAME=${GAME%/}
        has_exe "$GAME" && break
        dialog "No $EXE in $GAME. Choose the folder that has it." stop
    done
    printf '%s' "$GAME" > "$CONF"
fi

# Pass terminal arguments to the game. Ignore Finder launch arguments.
ARGS=""
for a in "$@"; do case "$a" in -psn_*) ;; *) ARGS="$ARGS $a" ;; esac; done
: > "$LOG"
# shellcheck disable=SC2086
"$HERE/ra2" --game "$GAME" --run $ARGS >> "$LOG" 2>&1
STATUS=$?
if [ $STATUS -ne 0 ]; then
    TAIL=$(grep -v '^\[record\]' "$LOG" | tail -n 12)
    case "$TAIL" in
        *"not the build this host was lifted from"*)
            rm -f "$CONF"
            dialog "The $EXE in $GAME is a different build from the one this app was made from. It needs the Steam or EA App release of @BUILD@ (or that same build). The folder choice has been forgotten; launch again to pick another.

$TAIL" stop ;;
        *) dialog "$TITLE stopped (exit $STATUS). The log is at $LOG

$TAIL" stop ;;
    esac
fi
exit $STATUS
"""

README = """{title} (recomp) for macOS
{underline}

This is the native macOS build of redalert2-recomp, a static recompilation of
Command & Conquer: Red Alert 2 / Yuri's Revenge (https://github.com/sp00nznet/redalert2-recomp).

{game_note}

Needs: an Apple Silicon Mac on macOS {minos} or newer.

First launch: unzip, then move the app somewhere with Finder (Applications,
or any folder) before opening it; a downloaded app opened in place runs from a
read-only copy. The app is not notarized, so macOS blocks it once: either
right-click the app and choose Open, or open it, then go to System Settings >
Privacy & Security and click "Open Anyway" next to the message about it.

Keys: F11 toggles fullscreen, F12 cycles the scaling, F10 HD vehicles,
F9 switches mods (put mods in the app's Contents/mods/{slug}/).

If it stops, the log is in ~/Library/Logs/{title} (recomp).log. To choose a
different game folder, delete
~/Library/Application Support/Red Alert 2 Recomp/{slug}-game-folder.
"""


GAME_NOTE = """It contains no game data. You need your own copy of the game: the folder with
{exe} from the Steam or EA App release (Command & Conquer: The Ultimate
Collection). The app asks for that folder the first time and remembers it.
Saves, settings and the game's own INI files are written into that folder, so
keep it somewhere you own, like ~/Games."""


ADJACENT_LAUNCHER = r"""#!/bin/sh
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P) || exit 1
PACKAGE=$(CDPATH= cd -- "$HERE/../../.." && pwd -P) || exit 1
TITLE="@TITLE@"
GAME="$PACKAGE/game"
LOG="$PACKAGE/logs/launch.log"
dialog() {
    osascript - "$TITLE" "$1" >/dev/null 2>&1 <<'APPLESCRIPT'
on run argv
    display dialog (item 2 of argv) with title (item 1 of argv) buttons {"OK"} default button 1 with icon stop
end run
APPLESCRIPT
}
fail() {
    printf '%s\n' "$1" >&2
    ERROR_LOG="$LOG"
    if ! { printf '%s\n' "$1" >> "$ERROR_LOG"; } 2>/dev/null; then
        FALLBACK="$HOME/Library/Logs/Red Alert 2 Recomp"
        ERROR_LOG="$FALLBACK/@SLUG@-launcher.log"
        if ! { mkdir -p "$FALLBACK" && printf '%s\n' "$1" >> "$ERROR_LOG"; } 2>/dev/null; then
            ERROR_LOG="unavailable; move the package to a writable Games folder"
        fi
    fi
    dialog "$1

Log: $ERROR_LOG"
    exit 1
}
case "$PACKAGE" in */AppTranslocation/*)
    fail "Move the entire $TITLE (recomp) folder with Finder into a writable location such as Games, then open it there. macOS is running a translocated copy." ;;
esac
for directory in "$PACKAGE" "$HERE" "$HERE/../mods/@SLUG@" "$GAME" "$PACKAGE/logs"; do
    [ -d "$directory" ] && [ -w "$directory" ] || fail "Keep the entire package together in a writable Games folder. Cannot write: $directory"
done
ORIGINAL=$(find "$GAME" -maxdepth 1 -type f -iname '@EXE@' -print -quit 2>/dev/null)
[ -n "$ORIGINAL" ] || fail "Copy your complete supported game installation, including @EXE@ and all data, into $GAME. The package contains instructions only."
ASSET=$(find "$GAME" -maxdepth 1 -type f -iname '*.mix' -print -quit 2>/dev/null)
[ -n "$ASSET" ] || fail "No MIX data found. Copy the complete supported game installation into $GAME."
[ -x "$HERE/ra2" ] || fail "The packaged executable is absent or cannot run: $HERE/ra2. Extract the entire ZIP again."
: > "$LOG" || fail "Cannot write the launch log: $LOG"
while [ "$#" -gt 0 ]; do
    case "$1" in -psn_*) shift ;; *) break ;; esac
done
"$HERE/ra2" --game "$GAME" --run "$@" >> "$LOG" 2>&1
STATUS=$?
if [ "$STATUS" -ne 0 ]; then
    dialog "$TITLE stopped (exit $STATUS). Check $LOG. Copy the complete supported installation into $GAME; keep the package in a writable Games folder."
fi
exit "$STATUS"
"""


def adjacent_launcher(target: str) -> str:
    title, exe, slug, _ident, _build = TITLES[target]
    return ADJACENT_LAUNCHER.replace("@TITLE@", title).replace("@EXE@", exe).replace("@SLUG@", slug)


def validate_cross_package(
    root: PathLike, manifest: Record, tools: CrossTools
) -> dict[str, Record]:
    from tools.packaging.compile import inspect_binary
    from tools.packaging.state import inventory

    root = Path(root)
    target = manifest["existing_target"]
    title, exe, slug, _ident, _build = TITLES[target]
    if manifest["platform"] != "macos-arm64" or root.name != title + " (recomp)":
        raise ValueError("wrong Mac package identity/layout")
    if inventory(root, manifest["files"]) != manifest["files"]:
        raise ValueError("package payload hashes changed")
    contents = root / (title + ".app/Contents")
    plist = plistlib.loads((contents / "Info.plist").read_bytes())
    if (
        plist["LSMinimumSystemVersion"] != "11.0"
        or plist["LSArchitecturePriority"] != ["arm64"]
        or plist["CFBundleExecutable"] != "launch"
        or "CFBundleIconFile" in plist
    ):
        raise ValueError("invalid target app metadata")
    if (contents / "MacOS/launch").read_text() != adjacent_launcher(target):
        raise ValueError("unexpected adjacent-game launcher")
    if sorted(p.name for p in (root / "game").iterdir()) != ["PUT-GAME-FILES-HERE.txt"]:
        raise ValueError("game input leaked into package")
    if not (contents / "mods" / slug).is_dir() or not (root / "logs").is_dir():
        raise ValueError("missing writable package directories")
    frameworks = contents / "Frameworks"
    expected = {Path(name).name for name in manifest["libraries"]}
    if {p.name for p in frameworks.iterdir()} != expected or "libSDL3.dylib" not in expected:
        raise ValueError("incomplete library closure/dynamic SDL3")
    allowed = {
        "README.txt",
        "package.json",
        "game/PUT-GAME-FILES-HERE.txt",
        title + ".app/Contents/Info.plist",
        title + ".app/Contents/MacOS/launch",
        title + ".app/Contents/MacOS/ra2",
    }
    signatures = {}
    for path in [contents / "MacOS/ra2", *sorted(frameworks.iterdir())]:
        metadata = inspect_binary(path, "macos")
        if metadata["rpaths"]:
            raise ValueError("obsolete build rpaths remain")
        for name in metadata["dependencies"]:
            if not is_bundled_dep(name):
                if not name.startswith(("/usr/lib/", "/System/Library/")):
                    raise ValueError(f"unexpected system dependency: {name}")
                continue
            prefix = "@executable_path/../Frameworks/" if path.name == "ra2" else "@loader_path/"
            if not name.startswith(prefix) or name[len(prefix) :] not in expected:
                raise ValueError(f"unresolved/unrelocated load: {name}")
        if path.name != "ra2" and metadata["dylib_id"] != "@loader_path/" + path.name:
            raise ValueError("unrelocated dylib identity")
        signatures[path.relative_to(root).as_posix()] = tools.verify(path)
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError("unexpected package symlink")
        if path.is_file():
            relative = path.relative_to(root).as_posix()
            if (
                relative not in allowed
                and not relative.startswith("notices/")
                and relative not in manifest["libraries"]
            ):
                raise ValueError(f"unexpected package content: {relative}")
            if path.suffix.casefold() in (".exe", ".dll", ".mix", ".bik", ".mp3"):
                raise ValueError("original game data is forbidden")
    return signatures


def package_cross(
    compilation: Compilation,
    generation_receipt: Record,
    output: PathLike,
    *,
    tools: CrossTools,
    arch: str = "arm64",
    minimum: str = "11.0",
) -> Record:
    import uuid

    from tools.packaging.archive import publish_archive, write_manifest
    from tools.packaging.compile import inspect_binary
    from tools.packaging.state import atomic_json, authored_digest, file_hash, json_hash

    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    receipt = compilation.receipt
    if (
        arch != "arm64"
        or minimum != "11.0"
        or receipt.get("status") != "succeeded"
        or receipt["identity"]["target"] != "macos"
        or generation_receipt.get("status") != "succeeded"
        or receipt["identity"]["generation_key"] != generation_receipt["key"]
        or receipt["key"] != json_hash(receipt["identity"])
        or generation_receipt["key"] != json_hash(generation_receipt["identity"])
        or receipt["identity"]["game"] != generation_receipt["identity"]["game"]
    ):
        raise ValueError("incompatible or incomplete cross-package inputs")
    compiled_hash = file_hash(compilation.executable)
    if compiled_hash != receipt["outputs"][receipt["executable"]]["sha256"]:
        raise ValueError("compiled executable changed")
    inspect_binary(compilation.executable, "macos")
    dependency_manifest = json.loads((tools.prefix / "share/validation/libraries.json").read_text())
    if (
        json_hash(dependency_manifest) != receipt["identity"]["toolchain"]["libraries_sha256"]
        or dependency_manifest["dependency_lock_sha256"]
        != generation_receipt["identity"]["dependency_lock_sha256"]
    ):
        raise ValueError("package dependencies differ from the compiled target")
    for name, digest in dependency_manifest["notices"].items():
        if file_hash(tools.prefix / name) != digest:
            raise ValueError(f"changed dependency notice: {name}")
    target = generation_receipt["identity"]["target"]
    title, exe, slug, ident, build = TITLES[target]
    game = generation_receipt["identity"]["game"]
    stage = output.parent / "evidence" / ("macos-staging-" + uuid.uuid4().hex)
    root = stage / (title + " (recomp)")
    contents = root / (title + ".app/Contents")
    for name in ("MacOS", "Frameworks", "Resources", "mods/" + slug):
        (contents / name).mkdir(parents=True)
    for name in ("game", "logs", "notices"):
        (root / name).mkdir()
    shutil.copy2(compilation.executable, contents / "MacOS/ra2")
    os.chmod(contents / "MacOS/ra2", 0o755)
    (contents / "MacOS/launch").write_text(adjacent_launcher(target))
    os.chmod(contents / "MacOS/launch", 0o755)
    copied = bundle_libs(str(contents / "MacOS/ra2"), str(contents / "Frameworks"), tools)
    version_match = re.search(
        r"^## \[(\d[^\]]*)\]", (Path(ROOT) / "CHANGELOG.md").read_text(), re.M
    )
    version = version_match[1] if version_match else "0.0.0"
    plist = {
        "CFBundleName": title,
        "CFBundleDisplayName": title,
        "CFBundleIdentifier": ident,
        "CFBundleVersion": version,
        "CFBundleShortVersionString": version,
        "CFBundleExecutable": "launch",
        "CFBundlePackageType": "APPL",
        "CFBundleInfoDictionaryVersion": "6.0",
        "LSMinimumSystemVersion": minimum,
        "LSArchitecturePriority": [arch],
        "LSApplicationCategoryType": "public.app-category.strategy-games",
        "NSHighResolutionCapable": True,
        "NSHumanReadableCopyright": "The game is EA's; bring your own copy.",
    }
    (contents / "Info.plist").write_bytes(plistlib.dumps(plist))
    instructions = (
        f"Copy the complete supported {build} installation into this game folder.\n"
        f"Include {exe}, all MIX files, movies, music, language files, and subfolders.\n"
        "No game files are included.\n"
    )
    (root / "game/PUT-GAME-FILES-HERE.txt").write_text(instructions)
    (root / "README.txt").write_text(
        f"{title} (recomp)\n\n"
        "Extract the whole ZIP into any writable folder.\n"
        "Keep the app, game, and logs folders together.\n"
        f"{instructions}\n"
        f"Open {title}.app to play. No Finder move is otherwise required.\n"
        "If macOS reports App Translocation, move the whole package with Finder and open it again.\n"
        "App Translocation runs a temporary read-only copy.\n\n"
        "The app targets Apple Silicon and macOS 11.0 or later.\n"
        "Native OS tests remain unperformed.\n"
        "Playing needs no Wine, Docker, or developer tools.\n\n"
        "Individual executable files have local signatures. The app is not notarized or sealed.\n"
        "If macOS blocks the app, use the system's Open Anyway action.\n"
        "The launcher does not remove quarantine.\n\n"
        "Configuration: Contents/MacOS/ra2.ini inside the app\n"
        f"Mods: Contents/mods/{slug}/ inside the app\n"
        "Saves and game configuration use game/.\n"
        "Launch failures appear in a dialog and logs/launch.log.\n"
        "If that log is not writable, the dialog gives another log path.\n"
        "That path is under ~/Library/Logs/Red Alert 2 Recomp/.\n"
    )
    for name in ("LICENSE", "NOTICE.md"):
        shutil.copy2(Path(ROOT) / name, root / "notices" / name)
    shutil.copytree(tools.prefix / "share/notices", root / "notices/dependencies")
    toolkit = Path("/opt/pcrecomp")
    for name in ("LICENSE", "LICENSE.md", "LICENSE.txt", "NOTICE.md"):
        if (toolkit / name).is_file():
            (root / "notices/pcrecomp").mkdir(exist_ok=True)
            shutil.copy2(toolkit / name, root / "notices/pcrecomp" / name)
    libraries = {
        str((contents / "Frameworks" / base).relative_to(root)): {
            "source": str(Path(source).relative_to(tools.prefix)),
            "source_sha256": file_hash(source),
        }
        for base, source in sorted(copied.items())
    }
    identity = {
        "compile_key": receipt["key"],
        "compiled_sha256": compiled_hash,
        "generation_key": generation_receipt["key"],
        "libraries": libraries,
        "options": {"arch": arch, "minimum_macos": minimum, "game_layout": "adjacent"},
        "authored_source_sha256": authored_digest(Path(ROOT)),
        "packager_sha256": file_hash(__file__),
    }
    manifest = write_manifest(
        root,
        {
            "platform": "macos-arm64",
            "game": game,
            "existing_target": target,
            "required_original": {
                "name": exe,
                "sha256": generation_receipt["identity"]["exe_sha256"],
            },
            "key": json_hash(identity),
            "identity": identity,
            "libraries": libraries,
            "runtime_validation": "not_run",
            "signing_scope": "individual Mach-O files; bundle unsealed",
        },
    )
    signatures = validate_cross_package(root, manifest, tools)
    name = "red-alert-2" if game == "ra2" else "yuris-revenge"
    archive = publish_archive(
        root,
        output / (name + "-macos-arm64.app.zip"),
        lambda extracted, record: validate_cross_package(extracted, record, tools),
    )
    result = {
        "schema": 1,
        "status": "succeeded",
        "key": manifest["key"],
        "archive": archive,
        "signatures": signatures,
        "manifest": manifest,
        "runtime_validation": "not_run",
    }
    atomic_json(output / (name + "-macos.json"), result)
    return result


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--build-dir", default="build-macos", help="a built host (build-macos.sh)")
    ap.add_argument("--game", default="game", help="a game folder, for the icon in its exe")
    ap.add_argument("--out", default="dist")
    ap.add_argument("--cross", action="store_true", help="package a validated Linux cross-build")
    ap.add_argument("--deps-prefix", type=Path, default=Path("/opt/ra2-macos"))
    ap.add_argument("--arch", choices=("arm64",), default="arm64")
    ap.add_argument("--minimum-macos", default="11.0")
    ap.add_argument("--game-layout", choices=("picker", "adjacent"), default=None)
    ap.add_argument("--generation-receipt", type=Path)
    ap.add_argument("--otool", default="/opt/cross/bin/otool")
    ap.add_argument("--install-name-tool", default="/opt/cross/bin/install_name_tool")
    ap.add_argument("--sign-tool", default="rcodesign")
    return ap


def main() -> None:
    ap = parser()
    a = ap.parse_args()
    if a.cross:
        from tools.packaging.compile import Compilation

        if a.game_layout not in (None, "adjacent") or a.generation_receipt is None:
            ap.error("--cross needs --generation-receipt and the adjacent game layout")
        build_dir = Path(a.build_dir).resolve()
        receipt = json.loads((build_dir.parent / "compile.json").read_text())
        compilation = Compilation(build_dir / "ra2", receipt, True)
        manifest = json.loads((a.deps_prefix / "share/validation/libraries.json").read_text())
        tools = CrossTools(
            a.deps_prefix.resolve(),
            {row["path"]: row["sha256"] for row in manifest["libraries"]},
            a.otool,
            a.install_name_tool,
            a.sign_tool,
        )
        result = package_cross(
            compilation,
            json.loads(a.generation_receipt.read_text()),
            a.out,
            tools=tools,
            arch=a.arch,
            minimum=a.minimum_macos,
        )
        print(json.dumps(result["archive"], indent=2))
        return
    if a.game_layout not in (None, "picker"):
        ap.error("adjacent layout requires --cross")
    os.chdir(ROOT)
    cache = open(os.path.join(a.build_dir, "CMakeCache.txt")).read()
    target_match = re.search(r"RA2_TARGET:STRING=(\w+)", cache)
    target = target_match.group(1) if target_match else "gamemd"
    title, exe_name, slug, ident, build = TITLES[target]
    ra2 = os.path.join(a.build_dir, "ra2")
    if not os.path.exists(ra2):
        sys.exit(f"no {ra2}: build first (build-macos.sh)")
    m = re.search(r"^## \[(\d[^\]]*)\]", open("CHANGELOG.md").read(), re.M)
    version = m.group(1) if m else "0.0.0"

    app = os.path.join(a.out, f"{title}.app")
    contents = os.path.join(app, "Contents")
    shutil.rmtree(app, ignore_errors=True)
    for d in ["MacOS", "Frameworks", "Resources", f"mods/{slug}"]:
        os.makedirs(os.path.join(contents, d))
    shutil.copy2(ra2, os.path.join(contents, "MacOS", "ra2"))
    launcher = os.path.join(contents, "MacOS", "launch")
    with open(launcher, "w") as f:
        f.write(
            LAUNCHER.replace("@TITLE@", title)
            .replace("@EXE@", exe_name)
            .replace("@SLUG@", slug)
            .replace("@BUILD@", build)
        )
    os.chmod(launcher, 0o755)
    open(os.path.join(contents, "mods", slug, "README.txt"), "w").write(
        "Mods go here, one folder each (docs in the repository's mods/README.md). F9 at the main menu switches.\n"
    )

    copied = bundle_libs(
        os.path.join(contents, "MacOS", "ra2"), os.path.join(contents, "Frameworks")
    )
    print(f"bundled {len(copied)} libraries")
    minos = min_macos(
        [os.path.join(contents, "MacOS", "ra2")]
        + [os.path.join(contents, "Frameworks", b) for b in copied]
    )

    icon_file = None
    exe_path = os.path.join(a.game, exe_name)
    if os.path.exists(exe_path):
        rgba = pe_icon(exe_path)
        if rgba:
            make_icns(rgba, os.path.join(contents, "Resources", "app.icns"), a.out)
            icon_file = "app"
    plist = {
        "CFBundleName": title,
        "CFBundleDisplayName": title,
        "CFBundleIdentifier": ident,
        "CFBundleVersion": version,
        "CFBundleShortVersionString": version,
        "CFBundleExecutable": "launch",
        "CFBundlePackageType": "APPL",
        "CFBundleInfoDictionaryVersion": "6.0",
        "LSMinimumSystemVersion": minos,
        "LSApplicationCategoryType": "public.app-category.strategy-games",
        "NSHighResolutionCapable": True,
        "LSArchitecturePriority": [run("uname", "-m").strip()],
        "NSHumanReadableCopyright": "redalert2-recomp; the game is EA's, bring your own copy.",
    }
    if icon_file:
        plist["CFBundleIconFile"] = icon_file
    with open(os.path.join(contents, "Info.plist"), "wb") as plist_file:
        plistlib.dump(plist, plist_file)
    for binary_path in [os.path.join(contents, "MacOS", "ra2")] + [
        os.path.join(contents, "Frameworks", b) for b in copied
    ]:
        run(
            "codesign", "--verify", "--strict", binary_path
        )  # Inspect each file. The app bundle is not sealed.

    readme = os.path.join(a.out, f"README - {title}.txt")
    note = GAME_NOTE.format(exe=exe_name)
    open(readme, "w").write(
        README.format(
            title=title,
            underline="=" * (len(title) + 19),
            exe=exe_name,
            slug=slug,
            minos=minos,
            game_note=note,
        )
    )
    zip_path = os.path.join(a.out, f"{title} (recomp) macOS {version}.zip")
    if os.path.exists(zip_path):
        os.remove(zip_path)
    run("ditto", "-c", "-k", "--keepParent", app, zip_path)
    run("zip", "-qj", zip_path, readme)
    print(f"{app}\n{zip_path}\nminimum macOS {minos}, {run('uname', '-m').strip()} only")


if __name__ == "__main__":
    main()
