# Changelog

All notable changes to this project. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/);
versions follow [SemVer](https://semver.org/).

## [Unreleased]

### Fixed
- Battle menus (pause, load, save, options) on screens larger than 1024x768,
  both games: their art (856x736, made for 1024x768) was drawn at the top left
  while their controls sit in an 800x600 box centred on the screen, so the list
  and labels drifted off it; the art now goes where a centred 1024x768 screen
  puts it. And the strip along the bottom of those menus stopped at 856 pixels
  with a gap of black before its end cap; it now runs to the cap.
  `run_lift.py` BATTLE_MENU, for every host.

## [0.1.4] - 2026-11-21

### Added
- macOS: `tools/package_macos.py` packages the native host as a
  double-clickable .app, with its libraries inside (sdl2-compat's dlopened
  SDL3 among them), the game's icon from its exe, and a first-launch folder
  picker for the player's own game folder, plus a zip with a README. No game
  data goes in. Only the Mach-Os are signed (ad hoc), the bundle is not
  sealed, so the settings inside it may change without macOS calling the app
  damaged.
- macOS: `tools/deps-macos.sh` builds the host's libraries (SDL3, sdl2-compat,
  FreeType, SDL2_ttf, and an ffmpeg cut down to Bink and MP3 decoding) from
  source with a macOS 11 deployment target, each download checked against a
  pinned SHA-256. Homebrew's bottles carry the build machine's macOS as their
  minimum, so an app packaged with them runs nowhere older; built against
  these, it runs on any Apple Silicon Mac.
- F10 > UI scale: the sidebar, radar and the bar under the battlefield drawn
  2x or 3x beside a 1:1 battlefield, for 1440p, ultrawide and 4K screens
  (#44, #50, by @twessman-9).
- Modern controls: attack-move (A, then click), cursor lock in battle,
  middle-drag pan, rebindable keys (`[keys]` in ra2.ini, mouse buttons 4/5),
  and Alt+QWER/ASDF/ZXCV sidebar grid hotkeys (#47, #53, #54, by @twessman-9).
- F10 > Battle info: health bars for damaged or all objects, build % and
  build time on the sidebar; off by default (#56, by @twessman-9).
- Windows: an opt-in WASAPI sound backend (`--audio wasapi`, or `audio=` in
  ra2.ini), and sound in `--record` (#52, by @twessman-9).

### Changed
- Linux and macOS: indirect calls cache their targets (~15-30% faster in big
  skirmishes); `-DRA2_FAST_ICALLS=OFF` for a crash report with the
  indirect-call ring (#65, profiled by @vlad-artyomov). The x87 stack is a
  ring there too (#66, by @cpressland).
- The voxel plotter's pixel reads run natively for a plain surface, on every
  host: 22 to 60 fps at 1440p (#67, by @lynx8989).
- Red Alert 2: F10's resolution asks to restart the game, which is when Red
  Alert 2 changes mode (#48, by @twessman-9).
- The F10 resolution option now reads "(next battle)": it takes effect
  when the next skirmish or mission starts (#30, #34).

### Fixed
- Windows: the blurred bars beside a 4:3 picture showed sharp, repeated
  copies of it instead of a blur. They now blur from a small copy of the
  picture, as on Linux and macOS, and the shader no longer needs a loop that
  Wine's HLSL compiler can't unroll (#38).
- A map smaller than the view (ultrawide) is centred instead of jumping
  every frame and leaving parts drawn twice (#27, #42, by @twessman-9).
- Windows: the Options resolution list was empty on Windows 11 and crashed
  when clicked; a run after `--mute` gets its sound back (#43, by @twessman-9).
- HD vehicles: switching 2x/3x mid-battle, and resolution changes, no longer
  leave units over the menus or corrupt the picture (#34, #39, #49, by
  @twessman-9).

## [0.1.3] - 2026-10-26

### Fixed
- Windows: `ra2.exe` could refuse to start with "The subsystem needed to
  support the image type is not present" (#30). Its frame buffers were
  fixed arrays inside the exe, which took it up to 0x776ED000, over where
  Windows maps the 32-bit ntdll.dll (a different spot each boot, so only some
  PCs hit it). They are allocated at run time now, and the image ends near
  0x68000000.
- Native build: closing the window, Cmd+Q or Quit in the Dock left the process
  running with no window (the game closes its menu on WM_CLOSE and spins
  without exiting), so the app stayed in the Dock until force-quit. The host
  now gives the game 3 seconds to exit on its own, then exits the process (#33).

## [0.1.2] - 2026-10-26

### Added
- HD vehicles: a **1x smooth** option. Units are rendered at 2x and averaged
  back down to the game's own size, so they stay vanilla-sized but lose the
  voxel stair-steps. Off by default: the fourth item in the F10 HD vehicles
  menu, or `hdvox_aa=1` in `ra2.ini`.

### Fixed
- macOS: building on an external drive failed on the `._*`
  metadata files macOS leaves next to each source file. The build and the
  name lift now skip them (#31, with sp00nznet/pcrecomp#133).
- Native build: with HD vehicles at 3x (`hdvoxels=3` in `ra2.ini`) the game
  crashed at startup, before HD was live: the presenter's fallback compose
  buffer is 2x-sized, and a 3x compose wrote past it. The fallback now runs
  only at 2x; at 3x the 1x frame is scaled on the GPU until the overlay has
  units to show, which looks the same. The headless probe sizes its frame by
  the scale too.
- A retail `gamemd.exe` or `game.exe` (the same build as Steam's, with its
  launcher check intact) exited at once with "Launcher not running....Bail!"
  (it looks for `RA2MD.exe`'s mutex). The lift now stubs the launcher check
  and the launcher notify to return success, as the Steam build's own code
  does (`run_lift.py`, `LAUNCHER_SITES`).
- Linux and macOS: after a resolution change in Red Alert 2's Options
  screen, the menu came back blank (the backdrop and empty buttons) until
  you moved to another screen. Closing the box that keeps the new mode now
  repaints the Options screen under it, as on Windows. The fix is
  pcrecomp's; setup offers to update an older clone (#24, reported by
  @dkvdm and @curryking3).

## [0.1.1] - 2026-10-24

### Added
- HD vehicles can draw at **3x** as well as 2x -- sharper voxel units on
  larger displays. "HD vehicles" in the F10 menu becomes a submenu (Off /
  On, 2x / On, 3x); the same setting is `hdvoxels=0|2|3` in `ra2.ini`,
  `--hd-scale 2|3` on the command line, and the `RA2_HD_SCALE` environment
  variable. Units draw solid at 3x: above 2x the voxel rasterizer's sub-pixel
  passes don't fully tile, so an uncovered sub-pixel takes the unit's own
  colour instead of the ground behind it (without that it stippled, with the
  terrain showing through). 2x is byte-for-byte unchanged. The scale steps
  down automatically where a frame would exceed 4096x2160 (3x up to ~720p, 2x
  up to ~1080p), and the overlay the GPU composites stays pixel-for-pixel the
  CPU reference at 3x as it is at 2x.

## [0.1.0] - 2026-10-24

### Added
- Native build: `WITH_FFMPEG=OFF` drops the Bink movie player (and its
  dependency) so hosts where 32-bit ffmpeg is hard to get can still build --
  Arch in particular, where `lib32-ffmpeg` is AUR-only. The movies are
  skipped; everything else is unaffected (#28, reported by @bongjutsu).

### Changed
- HD vehicles are much cheaper to draw. They were upscaled as a whole 2x
  image on the CPU every frame; now the renderer scales the 1x picture (free,
  on the GPU) and the CPU supplies only the units' 2x pixels as an overlay.
  On native x86 at 1080p that cut the per-frame cost from ~3.5 ms to ~0.43 ms
  (-88%), pixel-for-pixel identical to before, which should take most of the
  "chug" out of HD vehicles. The native path needs a current pcrecomp
  (`hle_screen_overlay_hook`); `setup.sh` offers the update.

### Fixed
- HD vehicles: units no longer flicker to 1x while the view scrolls by
  right-drag or the mouse moves over them (#14, #9; reported by @kelno,
  @badrig217 and @dkvdm). A frame's 2x records were published at the
  mouse's own small copies in the middle of a frame, and the Windows
  presenter could pair a picture with the next frame's records. The same
  mismatch most likely drew the shadows seen above tanks. A new playtest,
  `hd-scroll`, counts the pictures with the units at 1x during a minute of
  right-drag scrolling: 0 on Linux and macOS, where it was 2 to 12.

## [0.1.0-alpha.4] - 2026-10-22

### Added
- The installer shows its version (this release's tag) in its window, and
  says when a newer release is out, with a button to download it (#25;
  recomp-launcher 0.3.0).

### Fixed
- Linux and macOS: Red Alert 2 seemed to freeze after a resolution was picked
  in its Options screen, with the music still playing (#24). The box that
  asks to confirm the change was painted under the Options screen, so there
  was nothing to click. Needs a current pcrecomp (window z-order).

## [0.1.0-alpha.3] - 2026-10-21

### Added
- The F10 settings menu on Linux and macOS: scaling, the bars, fullscreen,
  HD vehicles, the game's resolution and the mod, drawn over the picture
  (pcrecomp's `hle_screen_menu`). HD vehicles are off there until turned on,
  and remembered in `ra2.ini`. No Controls entry: Modern controls are the
  Windows presenter's. Needs a current pcrecomp; `setup.sh` offers to update.
- 21:9 sizes in F10's Game resolution: 1720x720, 2560x1080, 3440x1440 and
  3840x1600 (#21, by @andersbusk). And 16:10, 1680x1050 and 2560x1600.
- On Linux and macOS the game's own Options screen lists 1440p, 16:10, the
  ultrawides and 4K, and the display's own size; F10 offers that size too
  (#23). The host adds the game's `[Video] AllowHiResModes=yes` when it is
  missing; without it the game lists nothing past 1024x768.

### Fixed
- A big battle could freeze the game with its sound looping: the line
  clipper looped forever on a line through a corner of its rectangle. It
  gives up after 64 rounds, in both games (#20, found by @andersbusk).
- Red Alert 2's main menus were sliced or off centre at widescreen sizes
  (#21, by @andersbusk).
- Menus showed 21 pictures a second, not 30: the presenter's timer moved in
  15-16 ms steps (#22, by @andersbusk).

## [0.1.0-alpha.2] - 2026-10-19

### Fixed
- `build.cmd` asks vswhere for an install with the C++ tools, as `setup.ps1`
  does. Before, it took the newest Visual Studio product of any kind, which
  could be SQL Server Management Studio or a Visual Studio without C++, and
  Setup stopped at "Compiling" (#19, found and fixed by @andersbusk). It
  names VS 2019 or later, which is what `setup.ps1` accepts.

## [0.1.0-alpha.1] - 2026-10-19

The first tagged build, for the installer.

### Added
- **The installer** (`RA2-Recomp-Installer`, on the releases for Windows,
  Linux and macOS): finds the game in Steam or the EA App, fetches this repo
  and pcrecomp, runs the setup with a progress bar and leaves Play buttons.
  It is [recomp-launcher](https://github.com/sp00nznet/recomp-launcher) with
  `launcher/launcher.json`, built by `.github/workflows/installer.yml`.
  `setup.sh` numbers its steps (`[n/N]`) as `Setup.cmd` does, and stops at a
  Python venv it could not make, naming `python3-venv`.
- **Mods**: a mod is a folder in `mods/yr/` or `mods/ra2/`, laid over the
  game's folder without changing it (its files read first, what the game
  writes going into it, its maps and `expandmd*.mix` listed with the game's).
  `--mod NAME`; the settings menu (F10) on Windows and F9 at the main menu on
  Linux switch mods by restarting the game; the choice is remembered
  (`src/runtime/mods.c`, `src/linux/mods.c`, `mods/README.md`). Tried with
  R.O.T.K., a rules-only mod and a Red Alert 2 map pack.
- **Readable lifted C**: `run_lift.py` names functions from what the binary
  says (pcrecomp's `tools/lift/name_lift.py`: RTTI classes and vtable slots,
  constructors and destructors, debug messages) and gives each a header (its
  strings, Windows calls, `this` class, callers); 7,167 of Yuri's Revenge's
  functions and a share of Red Alert 2's are named. An older pcrecomp leaves
  the address names.
- **Linux, natively** (no Wine): `build-linux/ra2` (Yuri's Revenge) and
  `build-linux-game/ra2` (Red Alert 2), the same lifted C on pcrecomp's
  `runtime/win32hle` (pcrecomp #62): its own kernel32, a window manager with
  the dialogs the menus use, DirectDraw and DirectSound on SDL2, the Bink
  movies on ffmpeg, Winsock with IPXEmu's IPX over UDP, COM, and compound
  files for saves. `src/linux`: the host (`main.c`), Blowfish.dll's cipher
  for the MIX headers (`blowfish.c`, its tables read from the game's DLL) and
  the Windows host's scripted input (`script.c`); `src/runtime/hdvox.c`
  builds for it. `build-linux.sh` and `cmake/linux-i386.cmake` (gcc -m32,
  SDL2, SDL2_ttf, ffmpeg); `setup.sh` builds natively on Linux (`--wine` for
  the Windows exes) and lists the packages; `tools/playtest.py` runs the
  native build when it is there. On Debian 13 in
  Docker the playtest suite passes 30 of 30 for Yuri's Revenge and 30 of 30
  for Red Alert 2.
- **Linux**: the same cross build as the Mac's, played with `wine`. `setup.sh`
  lists the packages to install, offers xwin's release binary, and finds the
  game in your Steam libraries; `play.sh` and the playtests run plain `wine`;
  the toolchain finds clang-cl in Debian's and Ubuntu's `/usr/lib/llvm-*/bin`.
  Under Wine the game's IPXEmu `wsock32.dll` is loaded
  (`WINEDLLOVERRIDES=wsock32=n,b`), so the network screens work, and the
  playtests run those cases one at a time (they share one IPX port). Yuri's
  Revenge passes 30 of 30 under Wine 10.0 on Debian 13, Red Alert 2 29 of 30
  (`skirmish-build`, which the AI often wins on Windows too: it is unseeded).
- **macOS**: cross-compiled with clang-cl and xwin and played under CrossOver
  (`setup.sh`, `build.sh`, `play.sh`, `cmake/clang-cl-x86.cmake`), with the
  playtests and conformance run through Wine. 27 of 30 cases for each game
  on an Apple Silicon Mac. (#1, by [@cpressland](https://github.com/cpressland))
- `run_lift.py` and the host refuse an exe that is not the Steam build
  (`gamemd.exe` 0x3BDF544E, `game.exe` 0x3B1EBBED, their PE timestamps):
  another build lifts, but the patches land in the wrong code and it crashes
  in game. The host says so in a message box.
- `CONTRIBUTORS.md`.
- Setup.cmd builds both games: Yuri's Revenge, then Red Alert 2, each with
  its own shortcut (`Yuri's Revenge (recomp).cmd`, `Red Alert 2
  (recomp).cmd`); `-Games yr` or `-Games ra2` builds one. `Red Alert 2
  (recomp).cmd` used to start Yuri's Revenge; it now starts Red Alert 2.
- Red Alert 2 itself (`game.exe`) as a second target: `run_lift.py --target
  game`, CMake `RA2_TARGET=game`, `recomp_target.h` for what the host needs
  to know about the binary; the sidebar fix, the options object and HD
  vehicles found again by shape; the playtest suite and conformance with
  `RA2_TARGET=game`.
- `--record`'s checksum line prints the game's own frame count, its frame
  rate over each 10 s (bringup.md, section 13).
- `--select` sets a slider; `RA2_PROFILE=1` samples which lifted function
  is running and prints the top 40 when the watchdog ends the run.
- RA2 against RA2 over the LAN, scripted on both PCs (`tools/lan/`, the
  host's and the joiner's side), checked in the game's log and pictured from
  its own frames (docs/testing.md).
- Builds with clang-cl (x86) as well as MSVC; the C runtime is linked in
  (`/MT`), so `ra2.exe` runs without the Visual C++ redistributable, and
  pcrecomp #47 fixes native32's bridge under clang-cl.
- `--mute` (the process's audio session at zero; the playtest suite and
  conformance use it), `--args FILE`, scripts in the presenter, and
  `RA2_EXE` for testing another build.
- `skirmish-build`: deploy, build a power plant and a barracks, train a GI,
  by mouse, checked in the game's event log; `log=` expectations in the
  playtest runner. A `--waitlog` also sees a line printed since the previous
  step began (an order's echo lands while its key is still held).
- Setup.cmd proven from a clean folder (the ZIP download): two bugs fixed on
  the way, a variable that clobbered the toolkit path and a locked log.
- HD voxel animations and debris (VoxelAnimClass), opt-in with
  `RA2_HD_VOXEL_ANIMS=1` until a test puts one on screen (docs/voxels.md).
- Scripted input: `--drag x1,y1,x2,y2@s` (band selection) and modifier
  clicks, `--click c+x,y@s` (Ctrl+click is force-fire); the
  `skirmish-forcefire` case deploys the MCV, selects everything and
  force-fires.
- HD voxels for shadows and aircraft: a unit's shadow at 2x (solid, with a
  2x edge, where RA2's own is a 1x stipple), and voxels drawn straight onto
  the battlefield (aircraft, buildings' voxel parts). 2x images are
  remembered by their 1x pixels, so the extra passes run only for new
  images. `RA2_FRAME_STATS=1` prints the time between frames.
- HD vehicles: voxel units drawn at twice the resolution of the picture.
  The render's last stage runs three more times at half-pixel offsets and
  the four images interleave into one at 2x; the host follows each unit's
  image through the game's own blits and the presenter shows the 2x pixels
  wherever the finished frame still shows the unit (docs/voxels.md). In the
  settings menu, on by default; `--hd-voxels` for headless runs, and
  `--hd-voxels-dump DIR` for 1x/2x renders and 2x frames.
- The voxel renderer, mapped (docs/voxels.md): the draw path from
  TechnoClass's vtable to the rasterizers, the 256x256 colour and depth
  buffers, the shade table and the cache, as groundwork for HD voxels.
- `RA2_HOST_ARGS`: extra host flags for every playtest case.
- The presenter, now the default display: the game in its own Direct3D 11
  window with sharp-bilinear, smooth, CRT, nearest and integer scaling (F12),
  borderless fullscreen (F11, Alt+Enter), native resolution on high-DPI
  screens, and input mapped through the scaling. `--classic` keeps the
  original exclusive-fullscreen DirectDraw.
- A virtual screen: every screen coordinate the game sees is relative to its
  main window, so the game's windows can sit anywhere (offstage moves them).
- High resolution and widescreen: 1280x720, 1920x1080 and 2560x1440 tested
  and 3840x2160 tested in game (`res-*` playtest cases, which set
  `RA2MD.INI` per case). 4K faulted in RA2's own sidebar layout, on the
  shipping code too; the lift caps the sidebar's rows at 30 (docs/hires.md).
- Remaster patches in `run_lift.py`: a line of C after a named instruction,
  for fixes the original cannot have; `--original` stays unpatched.
- The presenter's settings menu (F10, or right-click beside the picture):
  scaling, bars, fullscreen, and the game's resolution, without editing the
  INI. Blurred bars beside the 4:3 menus. Settings and the window's place are
  kept in `build
a2.ini`.
- `tools/present_drive.ps1`: clicks the presenter window like a player, for
  testing it.
- The pipeline for Yuri's Revenge `gamemd.exe` 1.001: RTTI (954 classes), the
  function catalog (24,940 functions), and the lift driver `run_lift.py`
  (24,954 functions, 0 lift errors).
- `run_lift.py --seeds`: entries a run found that the catalog lacks.
- The host, `build/ra2.exe`, on pcrecomp `native32`. Boots through the CRT,
  WinMain, COM registration and DirectDraw setup.
- Headless mode: hidden window, DirectDraw kept out of fullscreen with the
  mode remembered and not applied, `--record out.mp4 --frames N` from the
  primary surface.
- Registration-free COM: `Blowfish.dll` is served from the game folder when it
  is not registered, so no admin step is needed.
- Conformance harness, `tools/conformance.py`: 7/7 boot milestones, up to
  the intro movie playing.
- The Westwood logo and the Yuri's Revenge intro play headless, drawn by Bink
  into the game's primary surface; screenshots in the README.
- The main menu: the recompiled game reaches it after the full intro and draws
  it completely. Conformance 8/8.
- `--debuglog`: the game's own debug log, through `run_lift.py` `HOOKS` (a
  lifted function given a host body).

- `tools/playtest.py`, the playtest suite (civ3's framework adapted): every
  menu screen and way back, a skirmish from setup to the score screen, both
  campaigns into their first mission, in parallel with per-case game folders,
  logs, recordings and contact sheets. 23 of 23 cases passing.
- Scripted input for headless runs: `--press DLG:CTRL@s` presses a menu button
  by dialog and control ID once that dialog is open, `--select`, `--waitlog`,
  `--key`, `--move`, `--click`, `--wait`. `tools/dialogs.py` maps all 98 menu
  dialogs to their controls.
- `--original`: the shipping machine code under the same host, shims and
  script, to tell lift bugs from host bugs.

### Fixed
- Built with Visual Studio 2026 (MSVC 19.50 and later), every skirmish and
  campaign crashed as the map loaded (issue #2). That compiler's optimiser
  drops the sign test of a 16-bit value moved to the top of a register, so a
  -1 index got past a bounds check. The lifted C is now built with its older
  optimiser there (`/d2SSAOptimizer-`).
- `setup.sh` no longer offers pcrecomp's unmerged win32hle branch: that work
  is on pcrecomp's `main` now, and an older clone is offered a `git pull`.
- `Setup.cmd` from a folder inside the game's install copied the install
  into itself until the disk filled; that folder is now left out. A path
  with `&` in it, which the build cannot handle, is refused with a message.
- The menus had no cursor on Linux: they are Win32 dialogs that use the
  Windows cursor the game sets, and the window showed none. It now shows the
  game's own arrow (from its resources) while the mouse is not captured, as
  the Windows presenter does (#2's symptom; the Windows build had the fix
  from 2026-10-07).
- `setup.sh` on Linux stopped at "predates win32hle's DirectDraw and Bink"
  with a fresh pcrecomp: #62 is not merged yet, and it now offers the pull
  request's branch (#3). Fedora's packages are named right
  (`sdl2-compat-devel`, the `*-free-devel` ffmpeg libraries, `libgcc`,
  `libatomic` and `libavutil` for i686), its 32-bit libraries are found, and
  the check counts only 32-bit ones. `setup.sh yr` runs to a playable build
  on Fedora 44.
- `skirmish-build` sets 640x480 itself: its sidebar coordinates are
  640x480's, and a CnCNet install's 3440x1440 INI made every click miss.
  (#1, by [@cpressland](https://github.com/cpressland))
- The playtests' per-case game folder falls back to symlinks when hard links
  fail (`game/` on another drive, as a Steam library often is).
- `--record` opened at the game's first mode, and a game that starts at 4K
  was encoded at three frames a second; recordings are at most 1280 wide.
- A press on a button inside a panel of a dialog was always sent a second
  time by hand: the watcher only heard commands sent to the dialog itself.
  It now hears the button's own parent, and the fallback goes there too.
- A timer callback could run after its timer was killed (the callback waits
  for the machine, which the game gives up inside timeKillEvent); Tiberian
  Sun crashed on it under load. The host owns the multimedia timers and
  waits out callbacks in flight. DirectDraw is asked for
  `DDSCL_MULTITHREADED`.
- A scripted press could fire a button twice: when nothing changed within
  3 s of the click, the runner sent the button's BN_CLICKED by hand, and on a
  busy machine the click was only queued, so both arrived; two Start Game
  presses hung a skirmish looking for start positions for players that were
  not there. The runner now watches the dialog's thread and sends it only
  for a click that was taken and produced no command.
- A clean exit lost the last 4 KB of the log once the C runtime was linked in
  (`/MT`: ExitProcess flushes nothing); stderr is unbuffered.
- Every vehicle was invisible: the voxel rasterizers' table entries had no
  function, because MASM's alignment fillers before them read as a hot-patch
  prologue (pcrecomp #44). The playtest suite now fails a run on an
  unresolved `ICALL`, which is how 28/28 passed without them
  (docs/bringup.md 12).
- A race between the recorder writing a frame and the watchdog closing the
  recording ended some runs with 0xC0000409; the pipe is now locked.
- Exit Game hung on a spin-wait for the sound thread (pcrecomp #42), and the
  LAN game setup screen crashed on a mis-lifted `push; jmp` (pcrecomp #43).
- The recorder faulted at the mode switch and at exit, locking surfaces the
  game had released; it now holds its own reference.
- In-game recordings were sheared: frames are scaled to the recording's size.
- Two window procedures were missing from the catalog (seeded).
- Movies froze for good at a timing-dependent moment: the game pauses Bink
  while its window is not active, and a hidden window never is. Headless
  delivers every activation message as "active".
- The main menu returned at once: its dialog resource was looked up in the
  host, because a NULL module means the process exe. Resource and dialog calls
  now map NULL to the guest image.
- The menu drew no buttons: hidden windows get no `WM_PAINT`. Headless windows
  are now layered at alpha 0 instead of hidden.
- The insert-disc box: a lift bug dropped init's strcat after `call sprintf`,
  so the CD search path was empty. Fixed in pcrecomp #41.
- Headless: the intro movie was centred on the real desktop and Bink wrote
  past the primary. After `SetDisplayMode` the hidden window takes the mode's
  size, `GetSystemMetrics` reports it, and `ClientToScreen` is identity.
- `--record` held the primary's lock across the pipe write and starved the
  game's own `Lock`; it now copies the frame out first.
- 66 functions missing from the catalog, among them a static constructor,
  because their catalog entry started in the alignment padding before them.
  Fixed in pcrecomp #32.
