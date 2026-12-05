#!/usr/bin/env python3
"""Scripted play tests: walk every menu and game mode headless, in parallel, and keep the evidence.

Civilization III's runner (civ3 tools/playtest.py) adapted to RA2. A case is
a list of host arguments; the difference is how buttons are named. RA2's
menus are dialog resources, so a case says press('SinglePlayer') and the
runner resolves the label to a dialog and control ID with tools/dialogs.py's
map, and the host presses it once that dialog is actually open. No pixel
coordinates and no fixed times for menus (docs/testing.md).

A run leaves, in work/tests/<case>/:

    run.log      everything the host printed
    run.mp4      the recording
    sheet.png    a contact sheet, one frame every --every seconds

and the summary line says how it ended: the exit code (4 = the watchdog, the
normal end of a timed run), any fault or not-lifted report, the dialogs that
opened, and the frames blitted in game. Reading the sheets is the actual test:
a pass says a case reached what it expected and ran clean, not that every
pixel was right.

    py -3 tools/playtest.py --list
    py -3 tools/playtest.py menu-skirmish
    py -3 tools/playtest.py 'menu-*' 'back-*' --jobs 4
    py -3 tools/playtest.py skirmish-start --original   # the shipping code, same script

--original runs the shipping machine code under the same host, shims and
script (src/runtime/oracle.c), into work/tests/<case>.original/: where a case
fails on the lift and passes there, the lift is wrong; where both fail, the
host is.
"""
import argparse
import collections
import contextlib
import fnmatch
import json
import os
import re
import shlex
import shutil
import subprocess
import struct
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# RA2_EXE: another build of the host to test (a clang-cl build, an A/B variant).
# RA2_TARGET=game: Red Alert 2 (game.exe, built into build-game\); the default
# is Yuri's Revenge (gamemd.exe, build\).
TARGET = os.environ.get('RA2_TARGET', 'gamemd')
GAME_EXE, GAME_INI = ('game.exe', 'RA2.INI') if TARGET == 'game' else ('gamemd.exe', 'RA2MD.INI')
# Off Windows the native host (build-linux.sh, build-macos.sh) is the default
# once it is built.
_NATIVE_DIR = 'build-macos' if sys.platform == 'darwin' else 'build-linux'
NATIVE_HOST = os.path.join(ROOT, _NATIVE_DIR + ('-game' if TARGET == 'game' else ''), 'ra2')
HOST = os.environ.get('RA2_EXE') or (NATIVE_HOST if os.name != 'nt' and os.path.exists(NATIVE_HOST)
                                     else os.path.join(ROOT, 'build-game' if TARGET == 'game' else 'build', 'ra2.exe'))
NATIVE = os.name != 'nt' and not HOST.lower().endswith('.exe')
OUT = os.path.join(ROOT, 'work', 'tests-game' if TARGET == 'game' else 'tests')
DIALOGS = os.path.join(ROOT, 'work', 'game' if TARGET == 'game' else '', 'dialogs.json')
# Off Windows the .exe is a cross build (build.sh) that runs under Wine:
# CrossOver's Steam bottle on a Mac, wine on Linux, or RA2_WINE, the launcher
# command. The native host runs as it is.
WINE = [] if os.name == 'nt' or NATIVE else shlex.split(os.environ.get('RA2_WINE') or (
    '/Applications/CrossOver.app/Contents/SharedSupport/CrossOver/bin/wine --bottle Steam'
    if sys.platform == 'darwin' else 'wine'))
# The game folder's wsock32.dll is IPXEmu, the network games' IPX; Wine would
# load its own, which has none (error 10047 creating the IPX socket).
if WINE:
    os.environ.setdefault('WINEDLLOVERRIDES', 'wsock32=n,b')
# Under Wine two network screens at once share one IPX port (error 10048),
# so those cases take turns.
IPX = threading.Lock()


def host_path(p):
    """A path as the host takes it: Wine's Z: is the Mac's (or Linux's) /."""
    return p if os.name == 'nt' or NATIVE else 'Z:' + os.path.abspath(p).replace('/', '\\')


# The menu screens, by the dialog resource the game builds them from
# (py -3 tools/dialogs.py --show 0xE2 lists one).
MAIN, SINGLE, SKIRMISH, CAMPAIGN, LOADGAME = 0xE2, 0x100, 0x102, 0x94, 0xB7
OPTIONS, LAN, MOVIES, KEYBOARD, CONFIRM, NEWLAN = 0xD5, 0xBB, 0x101, 0xA3, 0x120, 0xBC

_dialogs = None


def controls(dlg):
    """Dialog `dlg`'s controls, from tools/dialogs.py's map of the game's."""
    global _dialogs
    if _dialogs is None:
        if not os.path.exists(DIALOGS):
            subprocess.run([sys.executable, os.path.join(ROOT, 'tools', 'dialogs.py'), '--exe',
                            os.path.join(ROOT, 'game', GAME_EXE), '--out', DIALOGS], check=True)
        _dialogs = json.load(open(DIALOGS))
    return _dialogs['0x%X' % dlg]['controls']


def control(dlg, label):
    """Control ID of the button captioned GUI:<label> in dialog `dlg`."""
    for c in controls(dlg):
        if c['text'] == 'GUI:' + label:
            return c['id']
    raise KeyError('no GUI:%s in dialog 0x%X' % (label, dlg))


def combo_point(dlg, cid, item=None, at=(0, 0)):
    """Screen pixels for a combo box of dialog `dlg` (a menu at `at`, 0, 0
    for a full-screen one): its arrow, or with `item` that row of its list
    once dropped. Dialog units are win32hle's (6/4 across, 13/8 down); the
    field is 21 pixels and the game's list rows 23."""
    x, y, w, _ = next(c['rect'] for c in controls(dlg) if c['id'] == cid)
    left, top, right = at[0] + x * 6 // 4, at[1] + y * 13 // 8, at[0] + (x + w) * 6 // 4
    if item is None:
        return right - 8, top + 10
    return (left + right) // 2, top + 21 + 23 * item + 11


# Event times are seconds after the main menu first opened; --press and
# --select wait for their dialog on top of that, so they only need to come in
# the right order. One second apart is plenty.
class Script:
    def __init__(self):
        self.args, self.t, self.expect = [], 1.0, []

    def press(self, dlg, label, opens=None):
        """`label` is a GUI: caption, or a control ID for an uncaptioned one."""
        if TARGET == 'game' and dlg == SKIRMISH and label == 'StartGame':
            # Red Alert 2's skirmish starts at the fastest speed, uncapped: a few
            # hundred frames a second headless, and the AI wins in seconds. Its
            # INI setting does not hold (the dialog writes its own back), so
            # set the slider as a player would: one notch down, Yuri's
            # Revenge's GameSpeed=1.
            self.select(SKIRMISH, 1321, 5)
        cid = label if isinstance(label, int) else control(dlg, label)
        self.args += ['--press', '0x%X:%d@%g' % (dlg, cid, self.t)]
        self.t += 1
        if opens is not None:
            self.expect.append(opens)
        return self

    def select(self, dlg, ctrl, n):
        self.args += ['--select', '0x%X:%d=%d@%g' % (dlg, ctrl, n, self.t)]
        self.t += 1
        return self

    def waitlog(self, text):
        """Hold until the game's debug log prints `text` (Capture_Mouse: in game)."""
        self.args += ['--waitlog', '%s@%g' % (text, self.t)]
        self.t += 1
        return self

    def move(self, x, y, after=0):
        self.t += after
        self.args += ['--move', '%d,%d@%g' % (x, y, self.t)]
        self.t += 1
        return self

    def uclick(self, x, y, after=0):
        """A left click at screen pixel x, y as the mouse gives it: to the
        window under the point (a menu's control), not the game's window.
        Native host only."""
        self.t += after
        self.args += ['--uclick', '%d,%d@%g' % (x, y, self.t)]
        self.t += 1
        return self

    def click(self, x, y, after=0, mods=''):
        """A left click at game pixel x, y; mods 'c', 's', 'a' held with it
        (Ctrl+click is force-fire)."""
        self.t += after
        self.args += ['--click', '%s%d,%d@%g' % (mods + '+' if mods else '', x, y, self.t)]
        self.t += 1
        return self

    def drag(self, x1, y1, x2, y2, after=0):
        """A band selection from x1, y1 to x2, y2 (game pixels)."""
        self.t += after
        self.args += ['--drag', '%d,%d,%d,%d@%g' % (x1, y1, x2, y2, self.t)]
        self.t += 2
        return self

    def rdrag(self, x1, y1, x2, y2, after=0):
        """Hold the right button at x1, y1, move to x2, y2 and hold there a
        second: the game's right-drag scroll."""
        self.t += after
        self.args += ['--rdrag', '%d,%d,%d,%d@%g' % (x1, y1, x2, y2, self.t)]
        self.t += 3
        return self

    def hdscale(self, n):
        """F10's HD vehicles scale, 2 or 3 (input.c --hd-scale N@s)."""
        self.args += ['--hd-scale', '%d@%g' % (n, self.t)]
        self.t += 1
        return self

    def resolution(self, w, h):
        """F10's game resolution, for the next battle (input.c --resolution)."""
        self.args += ['--resolution', '%dx%d@%g' % (w, h, self.t)]
        self.t += 1
        return self

    def args_add(self, *args):
        self.args += list(args)
        return self

    def key(self, vk, after=0):
        self.t += after
        self.args += ['--key', '%s@%g' % (vk, self.t)]
        self.t += 1
        return self

    def _args(self, *a):
        self.args += list(a)
        return self

    def selftest_input(self, after=0):
        """The presenter's input path, fed without a window (--selftest-input)."""
        self.t += after
        self.args += ['--selftest-input', '%g' % self.t]
        self.t += 15
        return self


def S():
    return Script()


# name: (script, seconds the run lasts, what it must show)
#   expect 'dialogs': every listed dialog opened
#   expect 'ingame':  the game started (its own Capture_Mouse() log line) and
#                     the picture kept changing (5+ distinct sampled frames)
#   expect 'alive':   no human player was defeated
#   expect 'exit':    the exit code
#   expect 'ini':     RA2MD.INI values for the case's game folder, {section: {key: value}}
#   expect 'saved':   RA2MD.INI values the run must leave there, {section: {key: value}}
#   expect 'size':    the picture in game is this (w, h)
#   expect 'hd':      HD voxels on, and no 2x picture showed the units at 1x
#   expect 'timer_once': the superweapon timer, at the tactical view's bottom
#                     right, is drawn once in every full-size --shots picture
#   expect 'env':     environment variables for the host, {name: value}
#   expect 'log':     {text: n}, lines the game or host prints at least n times
#   expect 'nolog':   [text], lines it must never print
#   expect 'battle_menu': the recording's last picture is a battle menu
#                     (pause, load, save) on a screen larger than 1024x768: its
#                     art where a 1024x768 screen centred on this one puts it,
#                     and the strip along the bottom unbroken up to its cap
#   expect 'audio':   the recording has sound, and not silence (ffmpeg's
#                     volumedetect: max_volume at least -60 dB)
CASES = {}


def case(name, script, seconds=60, **expect):
    expect.setdefault('dialogs', script.expect)
    CASES[name] = (script.args, seconds, expect)


case('menu-idle', S(), 40, dialogs=[MAIN])

# Every main-menu button, and the way back from each screen it opens. Exit
# Game asks first (dialog 0x120, OK/Cancel), so an exit is two presses; a
# clean exit 0 proves the main menu came back and still works.
EXIT = lambda s: s.press(MAIN, 'ExitGame', CONFIRM).press(CONFIRM, 'OK')
for label, dlg in [('SinglePlayer', SINGLE), ('Options', OPTIONS), ('Network', LAN),
                   ('MoviesAndCredits', MOVIES), ('WWOnline', 0x10E)]:
    case('menu-' + label.lower(), S().press(MAIN, label, dlg))
case('menu-exit', EXIT(S()), 60, exit=0)
case('menu-exit-cancel', S().press(MAIN, 'ExitGame', CONFIRM).press(CONFIRM, 'Cancel', MAIN))

case('back-singleplayer', EXIT(S().press(MAIN, 'SinglePlayer', SINGLE).press(SINGLE, 'MainMenu')), 60, exit=0)
case('back-options', EXIT(S().press(MAIN, 'Options', OPTIONS).press(OPTIONS, 'MainMenu')), 60, exit=0)
case('back-movies', EXIT(S().press(MAIN, 'MoviesAndCredits', MOVIES).press(MOVIES, 'MainMenu')), 60, exit=0)
case('back-network', EXIT(S().press(MAIN, 'Network', LAN).press(LAN, 'MainMenu')), 60, exit=0)

# The LAN lobby's New Game: the host's game setup screen.
case('lan-new', S().press(MAIN, 'Network', LAN).press(LAN, 'New', NEWLAN))

# Single player's three doors.
SP = lambda: S().press(MAIN, 'SinglePlayer', SINGLE)
case('sp-skirmish', SP().press(SINGLE, 'Skirmish', SKIRMISH))
case('sp-campaign', SP().press(SINGLE, 'NewCampaign', CAMPAIGN))
case('sp-load', SP().press(SINGLE, 'LoadSavedGame', LOADGAME))

# Options' sub-screens and the movie/credit players.
case('options-keyboard', S().press(MAIN, 'Options', OPTIONS).press(OPTIONS, 'Keyboard', KEYBOARD))
# A resolution picked from the Options screen's own list (issue #24), from
# 800x600, where Red Alert 2's panel is at 80, 59 and Yuri's Revenge's at 0,
# 0; the list's fourth row, 1152x864. Yuri's Revenge only saves it. Red Alert
# 2 switches there and then: a box to confirm (dialog 0xD9, clicked with the
# mouse at its OK), the new mode, and the same box again to keep it. The box
# was painted under the Options screen and the game looked frozen. Headless,
# the host leaves the INI alone, so the case asks for the large modes itself.
if NATIVE:
    at = (80, 59) if TARGET == 'game' else (0, 0)
    pick = (S().press(MAIN, 'Options', OPTIONS).uclick(*combo_point(OPTIONS, 1773, at=at), after=3)
            .uclick(*combo_point(OPTIONS, 1773, item=3, at=at), after=2))
    video = {'Video': {'ScreenWidth': 800, 'ScreenHeight': 600, 'AllowHiResModes': 'yes'}}
    if TARGET == 'game':
        # A wait before Main Menu, so the sheet shows the Options screen
        # redrawn once the box goes (it stayed blank: pcrecomp's uncover).
        case('options-resolution', pick.uclick(547, 400, after=2).press(0xD9, 'Ok').move(600, 450, after=5)
             .press(OPTIONS, 'MainMenu', MAIN),
             90, dialogs=[OPTIONS, 0xD9, MAIN], size=(1152, 864), ini=video)
    else:
        case('options-resolution', pick.press(OPTIONS, 'MainMenu', MAIN), 90, dialogs=[OPTIONS], ini=video)
case('movies-credits', S().press(MAIN, 'MoviesAndCredits', MOVIES).press(MOVIES, 'ViewCredits'), 90)
case('movies-sneakpeeks', S().press(MAIN, 'MoviesAndCredits', MOVIES).press(MOVIES, 'SneakPeeks'), 90)

# Into the game. A skirmish on the default map and settings; each campaign
# from the campaign screen's list (0 and 1: Allied and Soviet), at the
# default difficulty. In game the screen is blitted every frame, so the frame
# count says the game is running, and the sheet says what it shows.
# A skirmish played through by nobody: in game, H (centre on base -- headless,
# the view starts off the player's base and shows only black shroud; the
# original does the same, so it is the host's), then nothing. The idle player
# is beaten (at start 52,97 in about 4.5 minutes, on the shipping code too),
# the skirmish score screen opens, and Continue goes back to the main menu:
# the whole loop, start to menu.
INGAME = 'Capture_Mouse'
case('skirmish-start', SP().press(SINGLE, 'Skirmish', SKIRMISH).press(SKIRMISH, 'StartGame')
     .waitlog(INGAME).move(236, 240, after=2).key('0x48', after=10), 180, ingame=True)
# The pause menu (Esc) on a screen larger than 1024x768 (run_lift.py's
# BATTLE_MENU): the game draws the menu's art at the top left and its bottom
# strip once from the left edge, so at 1680x1050 the list hung off the art
# and the strip stopped short of its cap. 1024x768 is the size the art was
# made for, and 800x600 smaller, both unchanged; 1280x720 and 1366x768 are
# wider but no taller, centred across only.
PAUSE = 0xB5
for w, h in [(800, 600), (1024, 768), (1280, 720), (1366, 768), (1440, 900), (1600, 1200), (1680, 1050),
             (1720, 720), (1920, 1080), (2560, 1080), (2560, 1600), (3440, 1440), (3840, 2160)]:
    s = SP().press(SINGLE, 'Skirmish', SKIRMISH).press(SKIRMISH, 'StartGame').waitlog(INGAME)
    case('pause-%dx%d' % (w, h), s.move(w // 2 - 80, h // 2, after=2).key('0x1B', after=8), 150,
         ingame=True, dialogs=s.expect + [PAUSE], size=(w, h), battle_menu=True,
         ini={'Video': {'ScreenWidth': w, 'ScreenHeight': h}})
# A third player picked with the mouse, through the skirmish screen's own
# drop-down list (the third row's arrow, then its "Easy Enemy"): the list has
# to open with room for its items, and close. The native host only (--uclick),
# and Yuri's Revenge: Red Alert 2's skirmish screen shows no third row until
# its map has room for one.
if NATIVE and TARGET == 'gamemd':
    case('skirmish-dropdown', SP().press(SINGLE, 'Skirmish', SKIRMISH).uclick(*combo_point(SKIRMISH, 1294), after=3)
         .uclick(*combo_point(SKIRMISH, 1294, item=1), after=2).press(SKIRMISH, 'StartGame').waitlog(INGAME), 150,
         ingame=True, log={'Assigning Starting Points for house 2': 1},
         # a map with room for a third player: the list starts with the 2-player maps
         # (index 0 is The Alamo), whatever the player's INI saved last; 30 is Arena
         ini={'Skirmish': {'ScenIndex': 30}})
# Orders by mouse: select and deploy the MCV, band-select everything on
# screen, then Ctrl+click (force-fire) at two of the tanks. Written to put
# explosions and debris (voxel animations) under the camera; it has not yet
# (docs/voxels.md), but it keeps --drag and modifier clicks working. The voxel
# animations and debris that follow are drawn at 2x with HD voxels
# (docs/voxels.md); this case is how they are exercised.
case('skirmish-forcefire', SP().press(SINGLE, 'Skirmish', SKIRMISH).press(SKIRMISH, 'StartGame')
     .waitlog(INGAME).move(236, 240, after=2).key('0x48', after=10)
     .click(236, 213, after=2).key('0x44', after=1)
     .drag(8, 8, 464, 440, after=15).click(352, 158, after=1, mods='c').click(110, 277, after=20, mods='c'),
     180, ingame=True)
# HD vehicles (--hd-voxels) while the view scrolls by right-drag and the
# mouse hovers over the units (issues #9, #14): headless, the host makes the
# presenter's 2x pictures at its pace, and every one must show the units at
# 2x. A flicker is a picture with fewer than half the 2x unit pixels of the
# one before (hdvox.c); the case fails on any.
def scroll(script, rounds):
    for k in range(rounds):
        dx, dy = [(60, 0), (-60, 0), (0, 45), (0, -45)][k % 4]
        script = script.rdrag(236, 240, 236 + dx, 240 + dy).move(236 + 10 * (k % 5), 230, after=0)
    return script


hd_scroll = scroll(SP().press(SINGLE, 'Skirmish', SKIRMISH).press(SKIRMISH, 'StartGame')
                   .waitlog(INGAME).move(236, 240, after=2).key('0x48', after=10), 15)
hd_scroll.args += ['--hd-voxels']
case('hd-scroll', hd_scroll, 150, ingame=True, hd=True)
# The same at 3x (issue #34), at 1280x720 where 3x fits the 4096-wide frame.
hd_scroll_3x = scroll(SP().press(SINGLE, 'Skirmish', SKIRMISH).press(SKIRMISH, 'StartGame')
                      .waitlog(INGAME).move(560, 360, after=2).key('0x48', after=10), 15)
hd_scroll_3x.args += ['--hd-voxels', '--hd-scale', '3']
case('hd-scroll-3x', hd_scroll_3x, 150, ingame=True, hd=True,
     ini={'Video': {'ScreenWidth': 1280, 'ScreenHeight': 720}})
# The HD scale switched in a battle, 2x -> 3x -> 2x, from the script's thread
# as F10 does from the presenter's (issue #34: the switch freed the 2x images
# under a render), while the view scrolls. The overlay's own check
# (RA2_HDVOX_CHECK) counts opaque pixels left outside the current records: a
# unit copy from before the switch (issue #39).
s = SP().press(SINGLE, 'Skirmish', SKIRMISH).press(SKIRMISH, 'StartGame').waitlog(INGAME)
s = scroll(s.move(560, 360, after=2).key('0x48', after=10).hdscale(3), 4)
s = scroll(s.hdscale(2), 4)
s.args += ['--hd-voxels']
case('hd-rescale', s, 150, ingame=True, hdcheck=True, env={'RA2_HDVOX_CHECK': '1'},
     log={'[hdvox] scale 3x': 1, '[hdvox] scale 2x': 1},
     ini={'Video': {'ScreenWidth': 1280, 'ScreenHeight': 720}})
# Building and training: deploy the MCV; build a power plant from the
# sidebar's first icon and place it beside the construction yard; then a
# barracks (the second row's first icon, once power is up) the same way; then
# the infantry tab and a GI. Each order is checked in the game's own event log
# (PRODUCE for each of the three, PLACE for the two buildings). Sidebar
# coordinates are for 640x480 (tabs: buildings, defences, infantry, vehicles);
# a hover first, as a player's cursor would be.
# Around the construction yard, near first: the first spot no unit stands on
# builds; a click on a taken spot is refused and costs nothing.
PLACES = [(330, 250), (150, 250), (236, 320), (330, 320), (120, 170), (130, 330), (380, 180),
          (360, 360), (90, 260), (400, 280), (236, 390), (110, 400), (380, 420), (70, 150)]


def place(script):
    for x, y in PLACES:
        script = script.click(x, y, after=1)
    return script


case('skirmish-build', place(place(
    SP().press(SINGLE, 'Skirmish', SKIRMISH).press(SKIRMISH, 'StartGame')
    .waitlog(INGAME).move(236, 240, after=2).key('0x48', after=10)
    .click(236, 213, after=2).key('0x44', after=1).waitlog('Adding event DEPLOY')
    .move(523, 251, after=8).click(523, 251, after=1)                   # power plant
    .move(523, 251, after=28).click(523, 251, after=1))                  # ready: pick it up
    .move(523, 300, after=4).click(523, 300, after=1)                   # barracks
    .move(523, 300, after=31).click(523, 300, after=1))                  # ready: pick it up
    .move(573, 210, after=4).click(573, 210, after=1)                   # the infantry tab (third)
    .move(523, 251, after=2).click(523, 251, after=1),                  # a GI
    230, ingame=True, alive=True, log={'Adding event PRODUCE': 3, 'Adding event PLACE': 2},
    # The sidebar's coordinates are 640x480's, whatever the player's INI says
    # (a CnCNet install had 3440x1440, and every click missed the sidebar).
    ini={'Video': {'ScreenWidth': 640, 'ScreenHeight': 480}})

# Sidebar grid hotkeys (docs/modern-controls.md): the same start, then Alt+Q
# with the cursor on the battlefield. The first press builds the first
# cameo's item (a power plant), the second, once it is ready, picks it up as a
# click on the cameo would, and the clicks around the yard place it.
gridkeys = place(
    SP().press(SINGLE, 'Skirmish', SKIRMISH).press(SKIRMISH, 'StartGame')
    .waitlog(INGAME).move(236, 240, after=2).key('0x48', after=10)
    .click(236, 213, after=2).key('0x44', after=1).waitlog('Adding event DEPLOY')
    .move(236, 240, after=8).key('a+0x51', after=1)                     # Alt+Q: build
    .key('a+0x51', after=28))                                           # ready: Alt+Q picks it up
gridkeys.args += ['--gridkeys', 'alt']     # headless has no presenter, so no Modern controls setting
case('skirmish-gridkeys', gridkeys, 150, ingame=True,
     log={'[gridkeys] Alt+Q -> tab 0 slot 0, left click': 2, 'Adding event PRODUCE': 1, 'Adding event PLACE': 1},
     ini={'Video': {'ScreenWidth': 640, 'ScreenHeight': 480}})

# Battle info (docs/battle-info.md) on the same build order: every health bar
# shown (healthbars=always), the build percentage on the cameo being built and
# the build time in a hovered cameo's tooltip. Each feature's first use is a
# log line, and every 10 s the counts.
battle_info = place(
    SP().press(SINGLE, 'Skirmish', SKIRMISH).press(SKIRMISH, 'StartGame')
    .waitlog(INGAME).move(236, 240, after=2).key('0x48', after=10)
    .click(236, 213, after=2).key('0x44', after=1).waitlog('Adding event DEPLOY')
    .move(523, 251, after=8).click(523, 251, after=1)                   # power plant
    .move(523, 300, after=3).move(523, 251, after=25).click(523, 251, after=1))   # hover, then pick it up
battle_info.args += ['--healthbars', 'always', '--buildinfo']
case('skirmish-battleinfo', battle_info, 150, ingame=True, alive=True,
     log={'Adding event PRODUCE': 1, 'Adding event PLACE': 1,
          '[battleinfo] first health bar shown by healthbars=always': 1,
          '[battleinfo] first build percentage': 1, '[battleinfo] tooltip build time': 1,
          '[battleinfo] health bars always': 3},
     ini={'Video': {'ScreenWidth': 640, 'ScreenHeight': 480}})

case('skirmish-loop', SP().press(SINGLE, 'Skirmish', SKIRMISH).press(SKIRMISH, 'StartGame')
     .waitlog(INGAME).move(236, 240, after=2).key('0x48', after=10)
     .press(0x108, 'Continue', MAIN), 720, ingame=True)
# The campaign screen starts a campaign from its emblems: uncaptioned static
# controls, Allied on top (1770) and Soviet below (1772), with "Click the
# Allied icon to start Allied campaign" under each (tools/dialogs.py --show 0x94).
for side, emblem in [('allied', 1770), ('soviet', 1772)]:
    case('campaign-' + side, SP().press(SINGLE, 'NewCampaign', CAMPAIGN)
         .press(CAMPAIGN, emblem).waitlog(INGAME).move(236, 240, after=2).key('0x48', after=10),
         300, ingame=True, alive=True)


# Attack-move in Modern controls (docs/modern-controls.md). Deploy the MCV (an
# MCV in the selection cannot attack-move, and the game refuses the lot) and
# band-select the starting units. The map's two starts are in its top-right
# and bottom-left corners, and the game picks which is ours, so the units go
# twice: by the screen edge to the top-right corner, A and a click on open
# ground there, then the same to the bottom-left. One of the two walks crosses
# the computer player's base. The same script without A is the control.
# [hit] is the host's log of the damage the player's side deals, with the
# attacker's mission: an attack-move stays mission 2 (Move) between fights, so
# a hit with mission 2 is one on the way; a plain move never fires on the way.
# The top-right click is open ground whichever base is there: (380, 330) hit
# our own infantry when the top-right base was ours, and selected one GI.
AM_LEGS = [((639, 0), (200, 110)), ((0, 479), (120, 380))]   # (screen edge, click)


def attackmove(key):
    s = (SP().press(SINGLE, 'Skirmish', SKIRMISH).press(SKIRMISH, 'StartGame')
         .waitlog(INGAME).move(236, 240, after=2).key('0x48', after=10)
         .click(236, 213, after=2).key('0x44', after=1)
         .drag(8, 8, 464, 440, after=15))
    for k, (edge, dest) in enumerate(AM_LEGS):
        s = s.move(*edge, after=150 if k else 1).move(*dest, after=40)
        if key:
            s = s.key('0x41', after=1)
        s = s.click(*dest, after=1)
    s.args += ['--controls', 'modern']
    return s


VGA = {'Video': {'ScreenWidth': 640, 'ScreenHeight': 480}}
if TARGET == 'game':
    # Red Alert 2's skirmish map has eight starts and puts the computer player
    # at a random one: no enemy on a fixed path, so only the order is checked.
    case('skirmish-attackmove', attackmove(True), 720, ingame=True,
         log={'[modern] attack-move order': 1}, ini=VGA)
else:
    case('skirmish-attackmove', attackmove(True), 720, ingame=True,
         log={'[modern] attack-move order': 1, 'attacker mission 2 (': 1}, ini=VGA)
    case('skirmish-move', attackmove(False), 720, ingame=True,
         nolog=['[modern] attack-move order', 'attacker mission 2 ('], ini=VGA)


# The presenter's input (docs/presenter.md), headless: --selftest-input feeds
# its window procedure in a battle. The cursor lock clips and lets go (focus,
# minimise, the settings menu) and clips again; a middle-drag reaches the game
# as the right-drag scroll and the battlefield hook pans at once; a middle
# click sends nothing; mouse 4 sends the attack-move key and mouse 5 H, bound
# with --bind (ra2.ini is the player's). An unknown [keys] name is logged.
case('input-selftest', SP().press(SINGLE, 'Skirmish', SKIRMISH).press(SKIRMISH, 'StartGame')
     .waitlog(INGAME).move(236, 240, after=2).key('0x48', after=10).selftest_input(after=2)
     ._args('--controls', 'modern', '--bind', 'mouse4=A', '--bind', 'mouse5=H', '--bind', 'bogus=Q'),
     240, ingame=True, ini=VGA,
     log={'[input] cursor clip 160,0,1440,960': 4, '[input] cursor released (focus lost)': 2,
          '[input] cursor released (minimised)': 1, '[input] cursor released (settings)': 1,
          "[input] middle-drag: the game's right-drag from 320,240": 1, '[modern] middle-drag pan': 1,
          '[input] middle click: nothing sent': 1, '[input] mouse4 -> key 0x41': 1,
          '[modern] attack-move key 0x41': 1, '[input] mouse5 -> key 0x48': 1,
          '[input] key down 0x48 posted to the game': 1, '[keys] unknown key bogus': 1, '[selftest] done': 1})


def set_ini(text, section, key, value):
    """RA2MD.INI with [section] key=value set, the section added if missing."""
    lines = text.split(b'\r\n') if b'\r\n' in text else text.split(b'\n')
    want = b'[' + section.encode() + b']'
    out, in_sec, done = [], False, False
    for l in lines:
        if l.strip().startswith(b'['):
            if in_sec and not done:
                out.append(b'%s=%s' % (key.encode(), str(value).encode()))
                done = True
            in_sec = l.strip().lower() == want.lower()
        elif in_sec and l.split(b'=')[0].strip().lower() == key.lower().encode():
            if not done:
                out.append(b'%s=%s' % (key.encode(), str(value).encode()))
                done = True
            continue
        out.append(l)
    if not done:
        if not in_sec:
            out += [b'', want]
        out.append(b'%s=%s' % (key.encode(), str(value).encode()))
    return b'\r\n'.join(out)


# Hi-res and widescreen: the game's own resolution setting, the in-game
# picture at that size, in a skirmish and a campaign (docs/hires.md).
RES = [(1280, 720), (1720, 720), (1920, 1080), (2560, 1080), (2560, 1440), (2560, 1600), (3440, 1440), (3840, 1600),
       (3840, 2160)]
for w, h in RES:
    video = {'Video': {'ScreenWidth': w, 'ScreenHeight': h}}
    case('res-%dx%d' % (w, h), SP().press(SINGLE, 'Skirmish', SKIRMISH).press(SKIRMISH, 'StartGame')
         .waitlog(INGAME).move(w // 2 - 80, h // 2, after=2).key('0x48', after=10),
         180, ingame=True, size=(w, h), ini=video)
# A resolution picked from F10 in the menus (--resolution, the menu's own
# code), then the game quit from its menu: its own save of the options on exit
# must keep the new size, which the next start opens at (issue #39).
case('res-f10-saved', EXIT(S().resolution(1720, 720)), 60, exit=0,
     ini={'Video': {'ScreenWidth': 1024, 'ScreenHeight': 768}},
     saved={'Video': {'ScreenWidth': '1720', 'ScreenHeight': '720'}})
# Yuri's Revenge also opens the next battle at it, without a restart. Red
# Alert 2 sets its mode once, at start (present.c, RES_WHEN): F10 offers to
# restart it, and res-f10-saved is what that restart reads.
if TARGET != 'game':
    case('res-next-battle', SP().resolution(1720, 720).press(SINGLE, 'Skirmish', SKIRMISH)
         .press(SKIRMISH, 'StartGame').waitlog(INGAME).move(780, 360, after=2).key('0x48', after=10),
         180, ingame=True, size=(1720, 720), ini={'Video': {'ScreenWidth': 1024, 'ScreenHeight': 768}})
# UI scale 2x (docs/presenter.md): at 3440x1440 less the 168 lines the 2x
# sidebar adds, the sidebar laid out in the top half of its strip, and the
# view 32 lines shorter for the bar under it drawn 2x (1440 - 64). Headless
# there is no presenter to compose it; the case shows the layout and a
# battle that runs with it.
case('ui-scale-2x', SP().press(SINGLE, 'Skirmish', SKIRMISH).press(SKIRMISH, 'StartGame')
     .waitlog(INGAME).move(1556, 720, after=2).key('0x48', after=10),
     180, ingame=True, size=(3272, 1440), ini={'Video': {'ScreenWidth': 3272, 'ScreenHeight': 1440}},
     env={'RA2_UI_SCALE': '2'}, log={'[present] UI scale 2x: sidebar': 1, '[present] UI scale 2x: view': 1,
                                     'Set_View_Dimensions(0,0,3104,1376)': 1})
# The WASAPI sound (--audio wasapi, audio_wasapi.c): the mixer is tapped into
# the recording (before --mute's gain), so the sound the game made is in
# run.mp4. A skirmish (the music, EVA, the units) and a Bink movie (its sound
# goes through the game's DirectSound object).
case('audio-wasapi-skirmish', SP().press(SINGLE, 'Skirmish', SKIRMISH).press(SKIRMISH, 'StartGame')
     .waitlog(INGAME).move(236, 240, after=2).key('0x48', after=10).args_add('--audio', 'wasapi'),
     180, ingame=True, audio=True)
case('audio-wasapi-movie', S().press(MAIN, 'MoviesAndCredits', MOVIES).press(MOVIES, 'SneakPeeks')
     .args_add('--audio', 'wasapi'), 90, audio=True)
case('res-campaign-1920x1080', SP().press(SINGLE, 'NewCampaign', CAMPAIGN).press(CAMPAIGN, 1770)
     .waitlog(INGAME).move(880, 540, after=2).key('0x48', after=10), 300, ingame=True, alive=True,
     size=(1920, 1080), ini={'Video': {'ScreenWidth': 1920, 'ScreenHeight': 1080}})
# A view larger than the map (issue #27): the Allied first mission at 3440x1440,
# scrolled with the arrow keys. The view jumped and left the base drawn twice.
s = (SP().press(SINGLE, 'NewCampaign', CAMPAIGN).press(CAMPAIGN, 1770)
     .waitlog(INGAME).move(1640, 720, after=2).key('0x48', after=10))
for vk in ['0x25'] * 3 + ['0x27'] * 6 + ['0x26'] * 3 + ['0x28'] * 6:
    s = s.key(vk, after=1)
# Yuri's Revenge's mission has a Psychic Dominator timer, drawn again on every
# scroll, a column of copies down the left of the sidebar: timer_once. Red
# Alert 2's has no timer, and starts in the INI's mode, so its menus are full
# size too.
case('res-campaign-3440x1440', s, 300, ingame=True, alive=True, size=(3440, 1440),
     timer_once=TARGET == 'gamemd', ini={'Video': {'ScreenWidth': 3440, 'ScreenHeight': 1440}})


def farm(d, ini=None):
    """A private game folder for one case, made of hard links to game/.

    The game writes into its folder (RA2MD.INI, saves, debug files), so cases
    sharing one would clobber each other; links cost no space. RA2MD.INI is
    copied, with the intro off: four minutes of cinematic before every case
    is a waste, and the intro has its own case in tools/conformance.py.
    """
    src = os.path.join(ROOT, 'game')
    for dirpath, dirs, files in os.walk(src):
        out = os.path.join(d, os.path.relpath(dirpath, src))
        os.makedirs(out, exist_ok=True)
        for f in files:
            t = os.path.join(out, f)
            if f.upper() == GAME_INI:
                if os.path.exists(t):
                    os.remove(t)
                text = open(os.path.join(dirpath, f), 'rb').read()
                text = re.sub(rb'(?im)^Play=\w+', b'Play=no', text)
                for sec, kv in (ini or {}).items():
                    for k, v in kv.items():
                        text = set_ini(text, sec, k, v)
                open(t, 'wb').write(text)
            elif not os.path.exists(t):
                try:
                    os.link(os.path.join(dirpath, f), t)
                except OSError:                      # game/ on another drive (a Steam library): a symlink
                    os.symlink(os.path.join(dirpath, f), t)
    return d


def battle_menu(bmp):
    """Where a battle menu is drawn in one picture at the game's own size (a
    --shots or --dump-frames BMP; the recording keeps the size the game
    started at): (w, h, the art's left and top edges, the share of the bottom
    strip's widest row that is drawn between the left edge and the cap), or
    None. The art is the first lit pixels left of the sidebar (168 wide, and
    its frame) and above the strip; the cap and the sidebar take the last 240
    columns."""
    w, h = struct.unpack('<ii', open(bmp, 'rb').read(26)[18:26])
    h = abs(h)
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', bmp, '-f', 'rawvideo', '-pix_fmt', 'gray', '-'],
                         capture_output=True).stdout
    if len(raw) != w * h:
        return None
    lit = lambda x, y: raw[y * w + x] > 24
    left = next((x for x in range(w - 240) if any(lit(x, y) for y in range(0, h - 60, 2))), None)
    top = next((y for y in range(h - 60) if any(lit(x, y) for x in range(0, w - 240, 2))), None)
    strip = max(sum(lit(x, y) for x in range(w - 240)) for y in range(h - 40, h)) / (w - 240)
    return w, h, left, top, strip


def timer_copies(bmp):
    """How many times the superweapon timer is drawn in one --shots picture:
    the bands of rows, in a strip left of the sidebar, holding the timer's
    colour; None when the picture is not full size or shows no timer. The
    timer is right-aligned at the tactical view's bottom right, just above the
    bottom bar (the first full-width rows from the bottom), so its colour is
    the commonest there. Copies left behind by a scroll are the same pixels."""
    w, h = struct.unpack('<ii', open(bmp, 'rb').read(26)[18:26])
    h = abs(h)
    if (w, h) == (800, 600):
        return None
    x, cw = w - 560, 360                             # ends left of the sidebar (168 wide) and its frame
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', bmp, '-vf', 'crop=%d:%d:%d:0' % (cw, h, x),
                          '-f', 'rawvideo', '-pix_fmt', 'rgb24', '-'], capture_output=True).stdout
    if len(raw) != cw * h * 3:
        return None
    rows = [[raw[i:i + 3] for i in range(y * cw * 3, (y + 1) * cw * 3, 3)] for y in range(h)]
    black = b'\0\0\0'
    bar = next((y for y in range(h - 100, h) if sum(p != black for p in rows[y]) > 0.9 * cw), h)
    near = collections.Counter(p for r in rows[bar - 40:bar] for p in r if p != black)
    if not near:
        return None
    colour = near.most_common(1)[0][0]
    bands, last = 0, -10
    for y in range(bar):
        if sum(p == colour for p in rows[y]) >= 3:
            bands += y - last > 4                    # a gap of more than 4 rows starts a new band
            last = y
    return bands


def run(name, args, seconds, expect, every, original=False):
    d = os.path.join(OUT, name + ('.original' if original else ''))
    if os.path.isdir(os.path.join(d, 'game')):
        shutil.rmtree(os.path.join(d, 'game'))      # a fresh folder: no saves left over
    os.makedirs(d, exist_ok=True)
    game = farm(os.path.join(d, 'game'), expect.get('ini'))
    mp4, log = os.path.join(d, 'run.mp4'), os.path.join(d, 'run.log')
    cmd = WINE + [HOST, '--headless', '--run', '--mute', '--debuglog', '--watchdog', str(seconds),
                  '--record', host_path(mp4), '--exe', host_path(os.path.join(game, GAME_EXE)),
                  '--game', host_path(game)] + args
    if expect.get('timer_once'):
        for f in os.listdir(d):
            if f.startswith('shot_'):
                os.remove(os.path.join(d, f))
        cmd += ['--shots', host_path(d)]
    if expect.get('battle_menu'):                   # pictures at the game's own size, every 3 s
        for f in os.listdir(d):
            if f.endswith('.bmp'):
                os.remove(os.path.join(d, f))
        cmd += ['--dump-frames' if NATIVE else '--shots', host_path(d)]
    cmd += os.environ.get('RA2_HOST_ARGS', '').replace('{case}', d).split()  # extra host flags; {case} is the case's folder
    if original:
        cmd.append('--original')
    lan = WINE and ('network' in name or 'lan' in name)
    with open(log, 'w', errors='replace') as f, (IPX if lan else contextlib.nullcontext()):
        try:
            code = subprocess.run(cmd, cwd=ROOT, stdout=f, stderr=subprocess.STDOUT,
                                  env=dict(os.environ, **expect.get('env', {})),   # a case's own variables
                                  timeout=seconds + 300).returncode
        except subprocess.TimeoutExpired:
            code = 'timeout'
    text = open(log, errors='replace').read()
    if os.path.exists(mp4):
        subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', mp4, '-vf',
                        'fps=1/%g,scale=320:-1,tile=4x4' % max(every, seconds / 16.0), '-frames:v', '1',
                        os.path.join(d, 'sheet.png')], cwd=ROOT)
    lines = text.splitlines()
    # An unresolved ICALL returns 0 and the game carries on: the voxel
    # rasterizer was one, and every vehicle was invisible (docs/voxels.md).
    bad = [l for l in lines if l.startswith(('===', '[not-lifted]', 'ITAIL', 'ICALL', '[messagebox]'))]
    bad += [l for l in lines if l.startswith('[input]') and ('never opened' in l or 'no such control' in l)]
    opened = []
    for m in re.finditer(r'\[dialog\] open 0x([0-9A-F]+)', text):
        if not opened or opened[-1] != m.group(1):
            opened.append(m.group(1))
    distinct = len(set(re.findall(r'\[record\] frame \d+ (?:at \S+ )?checksum ([0-9A-F]{8})', text)))
    ingame = '[game] Capture_Mouse()' in text
    modes = re.findall(r'\[(?:headless|ddraw)\] SetDisplayMode\((\d+)x(\d+)x\d+\)', text)
    defeated = re.search(r'\[game\] MPlayer_Defeated\(\) - Player <human player> has been defeated', text)
    seen = ['dialogs ' + ' '.join(opened)] if opened else []
    if ingame:
        seen.append('in game, %d distinct frames' % distinct)
    if defeated:
        seen.append('human defeated')
    for dlg in expect.get('dialogs', []):
        if '%X' % dlg not in opened:
            bad.append('dialog 0x%X never opened' % dlg)
    if expect.get('ingame') and not (ingame and distinct >= 5):
        bad.append('never in game' if not ingame else 'picture stopped (%d frames)' % distinct)
    if 'size' in expect and (not modes or tuple(map(int, modes[-1])) != tuple(expect['size'])):
        bad.append('in game at %s, wanted %dx%d' % ('x'.join(modes[-1]) if modes else 'no mode', *expect['size']))
    if modes and ingame:
        seen.append('%sx%s' % modes[-1])
    if expect.get('alive') and defeated:
        bad.append('the human player was defeated')
    # hd: the units at 2x in every picture, and most of their pixels (a 2x
    # layer that never matched would count no flicker at all)
    if expect.get('hd'):
        hd = re.findall(r'\[hdvox\] .*?units (\d+) of (\d+),.*?(\d+) pictures, (\d+) with the units at 1x', text)
        if not hd or int(hd[-1][2]) < 100:
            bad.append('no HD pictures counted')
        else:
            shown, offered, pictures, dips = map(int, hd[-1])
            seen.append('HD: %d pictures, %d at 1x, %.1f%% of unit pixels at 2x'
                        % (pictures, dips, 100.0 * shown / max(offered, 1)))
            if dips:
                bad.append('%d pictures with the units at 1x' % dips)
            if shown < 0.9 * offered or not offered:
                bad.append('units at 2x in only %d of %d pixels' % (shown, offered))
    # timer_once: read the full-size shots (the recording is scaled into
    # 800x600, too coarse to tell copies apart), keep the last as a PNG, and
    # delete the rest: 20 MB each.
    if expect.get('timer_once'):
        shots = sorted(f for f in os.listdir(d) if f.startswith('shot_') and f.endswith('.bmp'))
        counts = [(f, timer_copies(os.path.join(d, f))) for f in shots]
        counts = [(f, n) for f, n in counts if n is not None]
        if counts:
            subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', os.path.join(d, counts[-1][0]),
                            os.path.join(d, 'last-full.png')], cwd=ROOT)
        for f in shots:
            os.remove(os.path.join(d, f))
        worst = max(counts, key=lambda c: c[1]) if counts else None
        if not worst:
            bad.append('no full-size shot showed the timer')
        else:
            seen.append('timer once in %d shots' % sum(n == 1 for _, n in counts) if worst[1] == 1
                        else 'timer x%d in %s' % (worst[1], worst[0]))
            if worst[1] > 1:
                bad.append('the timer drawn %d times (%s)' % (worst[1], worst[0]))
    # battle_menu: the art centred as on a 1024x768 screen, the strip unbroken
    if expect.get('battle_menu'):
        pics = sorted(f for f in os.listdir(d) if f.endswith('.bmp'))
        m = battle_menu(os.path.join(d, pics[-1])) if pics else None
        if pics:
            subprocess.run(['ffmpeg', '-v', 'error', '-y', '-i', os.path.join(d, pics[-1]),
                            os.path.join(d, 'last-full.png')], cwd=ROOT)
        for f in pics:
            os.remove(os.path.join(d, f))
        if not m or m[2] is None or m[3] is None:
            bad.append('no battle menu in the last picture')
        else:
            w, h, left, top, strip = m
            seen.append('menu art at %d,%d, strip %.0f%%' % (left, top, strip * 100))
            want = (max(0, (w - 1024) // 2), max(0, (h - 768) // 2))
            if abs(left - want[0]) > 3 or abs(top - want[1]) > 3:
                bad.append('menu art at %d,%d, wanted %d,%d' % (left, top, *want))
            if strip < 0.95:
                bad.append('the bottom strip drawn across %.0f%% of its width' % (strip * 100))
    # hdcheck: the overlay (RA2_HDVOX_CHECK) ran and left nothing outside the records
    if expect.get('hdcheck'):
        ov = re.findall(r'\[hdvox\] overlay \d+x\d+ at \dx: (\d+) calls, (\d+) pixels outside', text)
        if not ov or int(ov[-1][0]) < 100:
            bad.append('the overlay check never ran')
        else:
            seen.append('overlay: %s calls, %s pixels outside the records' % ov[-1])
            if int(ov[-1][1]):
                bad.append('%s overlay pixels outside the records (unit copies)' % ov[-1][1])
    if expect.get('audio'):
        vd = subprocess.run(['ffmpeg', '-hide_banner', '-nostats', '-i', mp4, '-vn', '-af', 'volumedetect', '-f', 'null',
                             '-'], cwd=ROOT, capture_output=True, text=True, errors='replace').stderr \
            if os.path.exists(mp4) else ''
        peak = re.search(r'max_volume: (-?[\d.]+|-inf) dB', vd)
        mean = re.search(r'mean_volume: (-?[\d.]+|-inf) dB', vd)
        if not peak:
            bad.append('no sound in the recording')
        else:
            seen.append('sound peak %s dB, mean %s dB' % (peak.group(1), mean.group(1) if mean else '?'))
            if peak.group(1) == '-inf' or float(peak.group(1)) < -60:
                bad.append('the recording is silent (peak %s dB)' % peak.group(1))
    # log: {text: at least n}, lines the game's own debug log must print
    # ("Adding event PRODUCE" for each order to build or train).
    for text, n in expect.get('log', {}).items():
        got = sum(text in l for l in lines)
        if got < n:
            bad.append('"%s" %d times, wanted %d' % (text, got, n))
        elif n:
            seen.append('%s x%d' % (text.split()[-1].lower(), got))
    for sec, kv in expect.get('saved', {}).items():
        p = os.path.join(game, GAME_INI)
        body = open(p, errors='replace').read() if os.path.exists(p) else ''
        m = re.search(r'(?ims)^\[%s\]\s*$(.*?)(?=^\[|\Z)' % re.escape(sec), body)
        for k, v in kv.items():
            got = re.search(r'(?im)^%s\s*=\s*(.*?)\s*$' % re.escape(k), m.group(1)) if m else None
            got = got and got.group(1)
            if got != v:
                bad.append('%s [%s] %s=%s, wanted %s' % (GAME_INI, sec, k, got, v))
            else:
                seen.append('saved %s=%s' % (k, v))
    # nolog: lines the run must not print (a control case: [hit] in a plain move)
    for text in expect.get('nolog', []):
        got = sum(text in l for l in lines)
        if got:
            bad.append('"%s" %d times, wanted none' % (text, got))
    if 'exit' in expect and code != expect['exit']:
        bad.append('expected exit %d' % expect['exit'])
    elif 'exit' not in expect and code not in (0, 4):
        bad.append('exit %s' % code)
    return name, code, bad, seen


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('cases', nargs='*', help='case names or globs (default: all)')
    ap.add_argument('--list', action='store_true')
    ap.add_argument('--jobs', type=int, default=3)
    ap.add_argument('--every', type=float, default=5, help='contact-sheet spacing, seconds')
    ap.add_argument('--original', action='store_true', help='run the shipping code instead (oracle.c)')
    a = ap.parse_args()
    if a.list:
        for n, (args, s, e) in CASES.items():
            print('%-20s %4ds  %s' % (n, s, ' '.join(args)))
        return 0
    if not (os.path.exists(HOST) and os.path.isdir(os.path.join(ROOT, 'game'))):
        print('playtest: skipped -- needs game/ (your copy) and build/ra2.exe (README)')
        return 0
    names = [n for n in CASES if not a.cases or any(fnmatch.fnmatch(n, p) for p in a.cases)]
    failed = 0
    os.makedirs(OUT, exist_ok=True)
    summary = open(os.path.join(OUT, 'summary%s.txt' % ('.original' if a.original else '')), 'w')
    with ThreadPoolExecutor(a.jobs) as ex:
        for name, code, bad, seen in ex.map(lambda n: run(n, *CASES[n], a.every, a.original), names):
            name += '.original' if a.original else ''
            line = '%s %-20s exit %-7s %s%s' % ('FAIL' if bad else 'pass', name, code, '; '.join(seen) or '-',
                                                ('  !! ' + ' | '.join(bad[:3])) if bad else '')
            print(line, flush=True)
            summary.write(line + '\n')
            summary.flush()
            failed += bool(bad)
    print('%d of %d failed' % (failed, len(names)))
    summary.write('%d of %d failed\n' % (failed, len(names)))
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
