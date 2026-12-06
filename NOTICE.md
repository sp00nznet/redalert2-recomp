# Notice

The MIT licence in [LICENSE](LICENSE) covers what is ours in this repository:
the host, the setup scripts, the tools, the analysis summaries and the
documentation. It does not cover the games.

*Command & Conquer: Red Alert 2* and *Yuri's Revenge* are © 2000-2001
Westwood Studios / Electronic Arts, and are not ours to license. Their
executables, data, movies, music and art are not in this repository and are
excluded by `.gitignore`.

- You need your own copy of the game to use any of this. Setup links or copies
  your install into `game/`; the pipeline reads it from there.
- Lifted code is a derivative work of the binary it came from. Anything the
  pipeline writes into `work/` or `src/recomp/gen*/` carries whatever licence
  the original carries, not this one. The MIT grant stops at our own work.

The personal Docker cross-builder uses the embedded MacOSX26.1 SDK from the
pinned crazy-max/docker-osxcross payload. Download and image identities are in
`docker/dependencies.lock.json`; SDK provenance is
https://github.com/joseluisq/macosx-sdks/releases/tag/26.1. Apple's SDK terms
apply (https://www.apple.com/legal/sla/); this project's MIT licence grants no
SDK redistribution rights. Microsoft SDK/CRT downloads through xwin likewise
remain subject to Microsoft's terms. Builder provisioning accepts those tool
licences for the local build; neither SDK belongs in the playable packages.

The cross-toolchain builds the unmodified Darwin availability-check component
from LLVM compiler-rt 18.1.3, under Apache-2.0 with LLVM exceptions. Its source
identity is locked with the tools; its licence is retained with the dependency
notices under `/opt/ra2-macos/share/notices/compiler-rt` in the builder.
