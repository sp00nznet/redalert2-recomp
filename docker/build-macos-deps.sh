#!/bin/bash
# Build one locked project per Docker layer; no release fallback or host tools.
set -euo pipefail
project=${1:?expected locked dependency name}
prefix=/opt/ra2-macos
sources=/tmp/ra2-macos-sources
toolchain=/opt/project/cmake/macos-cross.cmake
export MACOSX_DEPLOYMENT_TARGET=11.0
export PKG_CONFIG_LIBDIR=$prefix/lib/pkgconfig
unset PKG_CONFIG_PATH
mkdir -p "$sources" "$prefix/lib/pkgconfig" "$prefix/share/build-config" "$prefix/share/notices/$project"
cp -R /opt/cross/share/notices/compiler-rt "$prefix/share/notices/"

python3 - "$project" "$sources" <<'PY'
from pathlib import Path
import shutil
import sys
import tempfile

sys.path.insert(0, '/opt/project/docker')
from provision import LOCK, download, unpack

name, sources = sys.argv[1], Path(sys.argv[2])
with tempfile.TemporaryDirectory(dir=sources) as temporary:
    directory = Path(temporary)
    archive = download(LOCK['macos_libraries'][name], directory)
    extracted = directory / 'extracted'
    unpack(archive, extracted)
    entries = list(extracted.iterdir())
    if len(entries) != 1 or not entries[0].is_dir():
        raise ValueError('unexpected dependency source archive layout')
    shutil.move(entries[0], sources / name)
PY

mapfile -t locked_flags < <(python3 - "$project" <<'PY'
import json
import sys
from pathlib import Path
lock = json.loads(Path('/opt/project/docker/dependencies.lock.json').read_text())
print('\n'.join(lock['macos_libraries'][sys.argv[1]]['flags']))
PY
)

log="$prefix/share/build-config/$project.log"
if [ "$project" = ffmpeg ]; then
    triple=$(/osxcross/bin/oa64-clang -dumpmachine)
    cd "$sources/$project"
    ./configure --prefix="$prefix" --enable-cross-compile --target-os=darwin --arch=aarch64 \
        --cc=/osxcross/bin/oa64-clang --cxx=/osxcross/bin/oa64-clang++ \
        --ld=/osxcross/bin/oa64-clang --ar=/opt/cross/bin/ar \
        --nm="/osxcross/bin/$triple-nm" --ranlib=/opt/cross/bin/ranlib --strip=/opt/cross/bin/strip \
        --sysroot=/opt/cross/sdk --install-name-dir=@rpath \
        --extra-cflags=-mmacosx-version-min=11.0 \
        '--extra-ldflags=-mmacosx-version-min=11.0 -Wl,-headerpad_max_install_names' \
        --extra-libs=/opt/cross/lib/libclang_rt.availability.a \
        "${locked_flags[@]}" 2>&1 | tee "$log"
    make -j2 2>&1 | tee -a "$log"
    make install 2>&1 | tee -a "$log"
    cp ffbuild/config.log "$prefix/share/build-config/ffmpeg-config.log"
    cp config.h config_components.h "$prefix/share/build-config/"
else
    cmake -S "$sources/$project" -B "$sources/$project/build" -G Ninja \
        -DCMAKE_TOOLCHAIN_FILE="$toolchain" -DCMAKE_BUILD_TYPE=Release \
        -DCMAKE_INSTALL_PREFIX="$prefix" -DCMAKE_PREFIX_PATH="$prefix" \
        -DCMAKE_INSTALL_NAME_DIR=@rpath -DCMAKE_INSTALL_RPATH=@loader_path \
        -DCMAKE_SHARED_LINKER_FLAGS=-Wl,-headerpad_max_install_names \
        "${locked_flags[@]}" 2>&1 | tee "$log"
    cmake --build "$sources/$project/build" --parallel 2 2>&1 | tee -a "$log"
    cmake --install "$sources/$project/build" 2>&1 | tee -a "$log"
    cp "$sources/$project/build/CMakeCache.txt" "$prefix/share/build-config/$project-CMakeCache.txt"
fi
if [ "$project" = sdl2-compat ]; then
    ln -s sdl2-compat.pc "$prefix/lib/pkgconfig/sdl2.pc"
fi

# Keep all upstream top-level licence/notice files, plus FreeType's terms.
python3 - "$sources/$project" "$prefix/share/notices/$project" <<'PY'
from pathlib import Path
import shutil
import sys
source, destination = map(Path, sys.argv[1:])
files = set()
for pattern in ('COPYING*', 'LICENSE*', 'LICENCE*', 'NOTICE*', 'docs/FTL.TXT', 'docs/GPLv2.TXT'):
    files.update(p for p in source.glob(pattern) if p.is_file())
if not files:
    raise ValueError('upstream dependency licence texts missing')
for path in files:
    target = destination / path.relative_to(source)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, target)
PY
