/*
 * Scripted input for headless runs (docs/testing.md).
 *
 *   --press DLG:CTRL@s   press control CTRL of menu dialog DLG, once DLG is open
 *   --select DLG:CTRL=N@s  pick item N of a list or combo box in DLG
 *   --waitlog TEXT@s     hold until the game's debug log prints a line with TEXT
 *   --move x,y@s  --click [c][s][a]+x,y@s  --key [c][s][a]+vk@s  --wait VA@s
 *   --mods [c][s][a]@s   hold these modifiers until the next --mods (--mods 0@s lets go)
 *   --resolution WxH@s   F10's game resolution, for the next battle
 *   --hd-scale N@s       F10's HD vehicles scale (2 or 3), from this thread as from the presenter's
 *   (c, s, a: held down with it: Ctrl, Shift, Alt; Ctrl+click is force-fire)
 *   --drag x1,y1,x2,y2@s   a band selection, button down at one corner, up at the other
 *   --rdrag x1,y1,x2,y2@s  the same with the right button, held 1 s at the far end:
 *                          the game's right-drag scroll
 *   --selftest-input s     the presenter's input path, fed without a window (present.c)
 *   --bind name=key        a [keys] binding, over ra2.ini's (not a step)
 *
 * Civilization III's grammar and timing (civ3 src/runtime/input.c): s is
 * seconds after the main menu opened, events run in time order on one thread,
 * and a wait moves every later event back by however long it took. Nothing
 * touches the real cursor or keyboard: input is posted window messages, and
 * GetCursorPos/GetKeyState/GetAsyncKeyState answer from the script.
 *
 * What RA2 adds is --press. Its menus are Win32 dialogs from the exe's
 * resources (tools/dialogs.py maps all 98), so a script names a button by
 * dialog and control ID instead of a pixel, and waits for the dialog to be
 * open rather than for a time. The host learns each dialog's resource ID from
 * the FindResourceA(RT_DIALOG) the game makes just before creating it.
 */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <commctrl.h>
#include <ctype.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "input.h"
#include "present.h"
#include "hdvox.h"

typedef struct { char kind; int x, y, mods; double t; char text[64]; } ev_t;
#define MAX_EV 256
static ev_t g_ev[MAX_EV];
static int g_nev;
static volatile LONG g_cx = -1, g_cy = -1;

/* ---- [keys] ---------------------------------------------------------------
 * The presenter's rebindable keys, in ra2.ini beside ra2.exe:
 *
 *   [keys]
 *   attackmove=A
 *   settings=F10
 *   mouse4=H
 *
 * A value is a letter or digit, a key name below, or a virtual-key number
 * ("0x41", "VK_0x41"); "none" or empty unbinds. A name the table does not
 * have, and a value it cannot read, are logged and ignored. --bind name=value
 * sets one for a run and wins over the file (a test cannot write ra2.ini: it
 * is the player's, beside the shared build). */
static struct { const char* name; const char* label; int def; volatile LONG vk; int forced; } k_keys[KEY_COUNT] = {
    [KEY_ATTACKMOVE] = { "attackmove", "Attack-move (Modern)", 'A' },
    [KEY_SETTINGS]   = { "settings",   "Settings menu",        VK_F10 },
    [KEY_FULLSCREEN] = { "fullscreen", "Fullscreen",           VK_F11 },
    [KEY_SCALING]    = { "scaling",    "Next scaling mode",    VK_F12 },
    [KEY_MOUSE4]     = { "mouse4",     "Mouse button 4 sends", 0 },
    [KEY_MOUSE5]     = { "mouse5",     "Mouse button 5 sends", 0 },
    [KEY_IDLEHARV]   = { "idleharv",   "Next idle harvester (Modern)", VK_OEM_PERIOD },
    [KEY_IDLEUNIT]   = { "idleunit",   "Next idle unit (Modern)",      VK_OEM_COMMA },
    [KEY_FASTER]     = { "faster",     "Game speed up (Modern)",       VK_OEM_PLUS },
    [KEY_SLOWER]     = { "slower",     "Game speed down (Modern)",     VK_OEM_MINUS },
    [KEY_PAUSE]      = { "pause",      "Pause (Modern)",               VK_PAUSE },
};
static INIT_ONCE g_keys_once = INIT_ONCE_STATIC_INIT;

static BOOL CALLBACK keys_init(PINIT_ONCE o, PVOID p, PVOID* c) {
    (void)o, (void)p, (void)c;
    for (int i = 0; i < KEY_COUNT; i++)
        if (!k_keys[i].forced) k_keys[i].vk = k_keys[i].def;
    return TRUE;
}

static const struct { const char* name; int vk; } k_vk_names[] = {
    { "ESC", VK_ESCAPE }, { "ESCAPE", VK_ESCAPE }, { "SPACE", VK_SPACE }, { "TAB", VK_TAB },
    { "ENTER", VK_RETURN }, { "RETURN", VK_RETURN }, { "BACKSPACE", VK_BACK }, { "BACK", VK_BACK },
    { "INSERT", VK_INSERT }, { "DELETE", VK_DELETE }, { "HOME", VK_HOME }, { "END", VK_END },
    { "PGUP", VK_PRIOR }, { "PAGEUP", VK_PRIOR }, { "PGDN", VK_NEXT }, { "PAGEDOWN", VK_NEXT },
    { "LEFT", VK_LEFT }, { "RIGHT", VK_RIGHT }, { "UP", VK_UP }, { "DOWN", VK_DOWN },
    { "PAUSE", VK_PAUSE }, { "CAPSLOCK", VK_CAPITAL }, { "TILDE", VK_OEM_3 }, { "BACKQUOTE", VK_OEM_3 },
    { "MINUS", VK_OEM_MINUS }, { "PLUS", VK_OEM_PLUS }, { "EQUALS", VK_OEM_PLUS },
    { "COMMA", VK_OEM_COMMA }, { "PERIOD", VK_OEM_PERIOD }, { "SLASH", VK_OEM_2 },
    { "SEMICOLON", VK_OEM_1 }, { "QUOTE", VK_OEM_7 }, { "LBRACKET", VK_OEM_4 }, { "RBRACKET", VK_OEM_6 },
    { "BACKSLASH", VK_OEM_5 }, { "NUMPAD+", VK_ADD }, { "NUMPAD-", VK_SUBTRACT },
};

int input_key_from_name(const char* v) {
    char* end;
    while (*v == ' ') v++;
    if (!*v || !_stricmp(v, "none")) return 0;
    if (!v[1] && isalnum((unsigned char)v[0])) return toupper((unsigned char)v[0]);
    if (!_strnicmp(v, "VK_", 3)) v += 3;
    if ((v[0] == 'F' || v[0] == 'f') && isdigit((unsigned char)v[1])) {
        int n = atoi(v + 1);
        if (n >= 1 && n <= 24) return VK_F1 + n - 1;
    }
    if (!_strnicmp(v, "NUMPAD", 6) && isdigit((unsigned char)v[6]) && !v[7]) return VK_NUMPAD0 + v[6] - '0';
    for (size_t i = 0; i < sizeof k_vk_names / sizeof k_vk_names[0]; i++)
        if (!_stricmp(v, k_vk_names[i].name)) return k_vk_names[i].vk;
    long n = strtol(v, &end, 0);
    return *end || n <= 0 || n > 0xFE ? -1 : (int)n;
}

void input_key_to_name(int vk, char* out, int n) {
    if (!vk) _snprintf(out, n - 1, "none");
    else if ((vk >= 'A' && vk <= 'Z') || (vk >= '0' && vk <= '9')) _snprintf(out, n - 1, "%c", vk);
    else if (vk >= VK_F1 && vk <= VK_F24) _snprintf(out, n - 1, "F%d", vk - VK_F1 + 1);
    else {
        size_t i;
        for (i = 0; i < sizeof k_vk_names / sizeof k_vk_names[0] && k_vk_names[i].vk != vk; i++) {}
        if (i < sizeof k_vk_names / sizeof k_vk_names[0]) _snprintf(out, n - 1, "%s", k_vk_names[i].name);
        else _snprintf(out, n - 1, "0x%02X", vk);
    }
    out[n - 1] = 0;
}

/* name=value; forced: from --bind, which the file does not override. */
static void key_bind(const char* spec, int forced) {
    char name[32];
    const char* eq = strchr(spec, '=');
    InitOnceExecuteOnce(&g_keys_once, keys_init, NULL, NULL);
    if (!eq || eq - spec >= (int)sizeof name) { fprintf(stderr, "[keys] \"%s\": not name=key, ignored\n", spec); return; }
    memcpy(name, spec, eq - spec), name[eq - spec] = 0;
    int id;
    for (id = 0; id < KEY_COUNT && _stricmp(name, k_keys[id].name); id++) {}
    if (id == KEY_COUNT) { fprintf(stderr, "[keys] unknown key %s, ignored\n", name); return; }
    int vk = input_key_from_name(eq + 1);
    if (vk < 0) { fprintf(stderr, "[keys] %s=%s: not a key, ignored\n", name, eq + 1); return; }
    if (k_keys[id].forced && !forced) return;
    k_keys[id].forced |= forced;
    InterlockedExchange(&k_keys[id].vk, vk);
    fprintf(stderr, "[keys] %s=0x%X%s\n", k_keys[id].name, vk, forced ? " (--bind)" : "");
}

void input_keys_load(const char* ini) {
    static char sec[4096];
    InitOnceExecuteOnce(&g_keys_once, keys_init, NULL, NULL);
    DWORD n = GetPrivateProfileSectionA("keys", sec, sizeof sec, ini);
    for (const char* p = sec; p < sec + n && *p; p += strlen(p) + 1) key_bind(p, 0);
}

int input_key(int id) {
    InitOnceExecuteOnce(&g_keys_once, keys_init, NULL, NULL);
    return id >= 0 && id < KEY_COUNT ? (int)k_keys[id].vk : 0;
}
int input_key_is(int id, int vk) { return vk && input_key(id) == vk; }
const char* input_key_ini_name(int id) { return id >= 0 && id < KEY_COUNT ? k_keys[id].name : ""; }
const char* input_key_label(int id) { return id >= 0 && id < KEY_COUNT ? k_keys[id].label : ""; }
void input_key_set(int id, int vk) {
    InitOnceExecuteOnce(&g_keys_once, keys_init, NULL, NULL);
    if (id >= 0 && id < KEY_COUNT) InterlockedExchange(&k_keys[id].vk, vk);
}

int input_arg(int argc, char** argv, int i) {
    if (i + 1 >= argc || g_nev >= MAX_EV) return 0;
    ev_t e = { 0 };
    const char* a = argv[i + 1];
    if (!strcmp(argv[i], "--move") || !strcmp(argv[i], "--click") || !strcmp(argv[i], "--rclick")) {
        const char* plus = strchr(a, '+');
        if (plus) {
            for (const char* m = a; m < plus; m++)
                e.mods |= *m == 'c' ? 1 : *m == 's' ? 2 : *m == 'a' ? 4 : 0;
            a = plus + 1;
        }
        if (sscanf(a, "%d,%d@%lf", &e.x, &e.y, &e.t) != 3) return 0;
        e.kind = argv[i][2] == 'r' ? 'R' : argv[i][2];   /* 'm', 'c' or 'R' */
    } else if (!strcmp(argv[i], "--drag") || !strcmp(argv[i], "--rdrag")) {
        int x2, y2;
        if (sscanf(a, "%d,%d,%d,%d@%lf", &e.x, &e.y, &x2, &y2, &e.t) != 5) return 0;
        e.mods = x2 << 16 | (y2 & 0xFFFF);      /* the far corner */
        e.kind = argv[i][2];                    /* 'd' or 'r' */
    } else if (!strcmp(argv[i], "--press")) {
        if (sscanf(a, "%i:%i@%lf", &e.x, &e.y, &e.t) != 3) return 0;
        e.kind = 'p';
    } else if (!strcmp(argv[i], "--select")) {
        int n;
        if (sscanf(a, "%i:%i=%d@%lf", &e.x, &e.y, &n, &e.t) != 4) return 0;
        e.y |= n << 16;                 /* item index in the high half */
        e.kind = 's';
    } else if (!strcmp(argv[i], "--waitlog")) {
        /* Burnout 3's state signal (xboxrecomp's [PATH] lines): what the game
         * says it is doing, not how long it has taken. "Capture_Mouse" is
         * printed when a game starts. */
        const char* at = strrchr(a, '@');
        if (!at || at - a >= (int)sizeof e.text || sscanf(at + 1, "%lf", &e.t) != 1) return 0;
        memcpy(e.text, a, at - a);
        e.kind = 'l';
    } else if (!strcmp(argv[i], "--wait")) {
        /* --wait VA@s: hold the script until the dword at VA is nonzero. */
        if (sscanf(a, "%i@%lf", &e.x, &e.t) != 2) return 0;
        e.kind = 'w';
    } else if (!strcmp(argv[i], "--hd-scale") && strchr(a, '@')) {   /* --hd-scale N alone is the host's */
        if (sscanf(a, "%d@%lf", &e.x, &e.t) != 2) return 0;
        e.kind = 'v';
    } else if (!strcmp(argv[i], "--resolution")) {
        if (sscanf(a, "%dx%d@%lf", &e.x, &e.y, &e.t) != 3) return 0;
        e.kind = 'g';
    } else if (!strcmp(argv[i], "--mods")) {
        /* --mods [c][s][a]@s: hold these modifiers until the next --mods (or none: --mods 0@s). */
        const char* at = strrchr(a, '@');
        if (!at || sscanf(at + 1, "%lf", &e.t) != 1) return 0;
        for (const char* m = a; m < at; m++)
            e.y |= *m == 'c' ? 1 : *m == 's' ? 2 : *m == 'a' ? 4 : 0;
        e.kind = 'o';
    } else if (!strcmp(argv[i], "--key")) {
        const char* plus = strchr(a, '+');
        if (plus) {
            for (const char* m = a; m < plus; m++)
                e.y |= *m == 'c' ? 1 : *m == 's' ? 2 : *m == 'a' ? 4 : 0;
            a = plus + 1;
        }
        if (sscanf(a, "%i@%lf", &e.x, &e.t) != 2) return 0;
        e.kind = 'k';
    } else if (!strcmp(argv[i], "--selftest-input")) {
        if (sscanf(a, "%lf", &e.t) != 1) return 0;
        e.kind = 't';
    } else if (!strcmp(argv[i], "--bind")) {
        key_bind(a, 1);
        return 2;
    } else return 0;
    g_ev[g_nev++] = e;
    return 2;
}

/* ---- open dialogs ---------------------------------------------------------
 * A small table of (window, resource ID). The host reports each creation; a
 * poller notices when one goes away. Both print [dialog] lines, which are the
 * milestones tools/playtest.py and tools/conformance.py read. */
#define MAX_DLG 32
static struct { HWND h; int id; } g_dlg[MAX_DLG];
static CRITICAL_SECTION g_dlg_lock;
static volatile LONG g_menu_open;      /* the main menu (0xE2) has opened once */
static DWORD g_t0;

void input_dialog_created(HWND h, int id) {
    EnterCriticalSection(&g_dlg_lock);
    for (int i = 0; i < MAX_DLG; i++)
        if (!g_dlg[i].h || !IsWindow(g_dlg[i].h)) { g_dlg[i].h = h; g_dlg[i].id = id; break; }
    LeaveCriticalSection(&g_dlg_lock);
    InterlockedIncrement(&g_dialogs_opened);
    fprintf(stderr, "[dialog] open 0x%X\n", id);
    if (id == 0xE2 && !InterlockedExchange(&g_menu_open, 1)) g_t0 = GetTickCount();
}

static HWND find_dialog(int id) {
    HWND h = NULL;
    EnterCriticalSection(&g_dlg_lock);
    for (int i = 0; i < MAX_DLG && !h; i++)
        if (g_dlg[i].id == id && g_dlg[i].h && IsWindow(g_dlg[i].h)) h = g_dlg[i].h;
    LeaveCriticalSection(&g_dlg_lock);
    return h;
}

static DWORD WINAPI dialog_poller(LPVOID unused) {
    (void)unused;
    for (;;) {
        Sleep(100);
        EnterCriticalSection(&g_dlg_lock);
        for (int i = 0; i < MAX_DLG; i++)
            if (g_dlg[i].h && !IsWindow(g_dlg[i].h)) {
                fprintf(stderr, "[dialog] closed 0x%X\n", g_dlg[i].id);
                g_dlg[i].h = NULL;
            }
        LeaveCriticalSection(&g_dlg_lock);
    }
}

/* ---- the game's debug log (host.c, ra2_hook_004068E0) ------------------- */
static const char* volatile g_want_log;     /* what --waitlog waits for */
static volatile LONG g_saw_log;

/* The last lines, with when they came, so a wait also sees a line printed
 * since the previous step began: an order's own echo ("Adding event DEPLOY")
 * lands while the key that gave it is still held, before the wait starts. */
#define RING 64
static struct { DWORD t; char s[160]; } g_ring[RING];
static volatile LONG g_ring_n;
static volatile DWORD g_step_t0;               /* when the previous step began */

int input_wants_log(void) { return g_want_log != NULL || g_nev > 0; }

void input_log_line(const char* line) {
    const char* w = g_want_log;
    LONG k = InterlockedIncrement(&g_ring_n) - 1;
    g_ring[k % RING].t = GetTickCount();
    strncpy(g_ring[k % RING].s, line, sizeof g_ring[0].s - 1);
    g_ring[k % RING].s[sizeof g_ring[0].s - 1] = 0;
    if (w && strstr(line, w)) InterlockedExchange(&g_saw_log, 1);
}

static int seen_since(const char* text, DWORD since) {
    LONG n = g_ring_n;
    for (LONG k = n - 1; k >= 0 && k >= n - RING; k--)
        if ((LONG)(g_ring[k % RING].t - since) >= 0 && strstr(g_ring[k % RING].s, text)) return 1;
    return 0;
}

/* ---- what the game reads --------------------------------------------------- */
/* A display mode change keeps the cursor on the screen, as Windows does. The
 * menus are 800x600 and a game 640x480: a cursor left on a menu button at
 * x=720 was past the right edge in game, and the game's edge scrolling ran the
 * view to the black margin of the map and kept it there (docs/testing.md). */
static volatile LONG g_mode_w = 800, g_mode_h = 600;
void input_mode(int* w, int* h) { *w = g_mode_w, *h = g_mode_h; }

void input_mode_changed(int w, int h) {
    InterlockedExchange(&g_mode_w, w);
    InterlockedExchange(&g_mode_h, h);
    if (g_cx >= w) InterlockedExchange(&g_cx, w - 1);
    if (g_cy >= h) InterlockedExchange(&g_cy, h - 1);
}

BOOL input_cursor(POINT* p) {
    if (g_cx < 0) return FALSE;
    p->x = g_cx;            /* client = screen for the game (host.c, ClientToScreen) */
    p->y = g_cy;
    return TRUE;
}

/* Live input: the presenter (present.c) feeds the cursor, mapped into game
 * coordinates, and keys are posted to the game's windows. Posted keys do not
 * move the game thread's key state, so GetKeyState answers from the physical
 * keyboard, which is the presenter's (same process, same desktop). */
static int g_live;
static volatile LONG g_live_buttons;      /* MK_LBUTTON | MK_RBUTTON | MK_MBUTTON */
static volatile LONG g_live_right_as_left;
static volatile LONG g_live_swap_left_right;
static volatile LONG g_selftest_live;      /* a scripted run's buttons include the presenter's */
void input_live(int on) { g_live = on; }
void input_selftest_live(int on) { InterlockedExchange(&g_selftest_live, on); }
/* The mouse buttons as the presenter's window saw them: the game's controls
 * read VK_LBUTTON as well as the messages, and a click the presenter got
 * (from a mouse, a pen, a touch screen or a test driver) has to agree. */
void input_live_buttons(int mk) {
    InterlockedExchange(&g_live_buttons, mk);
    if (!(mk & (MK_LBUTTON | MK_RBUTTON))) InterlockedExchange(&g_live_swap_left_right, 0);
}
int input_live_button_state(void) { return (int)InterlockedCompareExchange(&g_live_buttons, 0, 0); }
void input_live_map_right_to_left(int on) { InterlockedExchange(&g_live_right_as_left, on != 0); }
void input_live_swap_left_right(int on) { InterlockedExchange(&g_live_swap_left_right, on != 0); }
void input_live_cursor(int x, int y) {
    InterlockedExchange(&g_cx, x);
    InterlockedExchange(&g_cy, y);
}

/* Mouse messages posted to game windows, until the game's thread takes them
 * (host.c's Wine hook asks): everything else it gets is the real mouse. */
#define NPOSTED 64
static struct { HWND h; UINT m; LPARAM l; } g_posted[NPOSTED];
static int g_nposted;
static CRITICAL_SECTION g_posted_lock;
static INIT_ONCE g_posted_once = INIT_ONCE_STATIC_INIT;

static BOOL CALLBACK posted_init(PINIT_ONCE o, PVOID p, PVOID* c) {
    (void)o, (void)p, (void)c;
    InitializeCriticalSection(&g_posted_lock);
    return TRUE;
}

void input_post_mouse(HWND h, UINT m, WPARAM w, LPARAM l) {
    InitOnceExecuteOnce(&g_posted_once, posted_init, NULL, NULL);
    EnterCriticalSection(&g_posted_lock);
    if (g_nposted == NPOSTED) memmove(g_posted, g_posted + 1, sizeof g_posted - sizeof g_posted[0]), g_nposted--;
    g_posted[g_nposted].h = h, g_posted[g_nposted].m = m, g_posted[g_nposted++].l = l;
    LeaveCriticalSection(&g_posted_lock);
    PostMessageA(h, m, w, l);
}

/* The same question without taking the note: a PeekMessage that leaves the
 * message in the queue. */
int input_posted_mouse_peek(HWND h, UINT m, LPARAM l) {
    int found = 0;
    InitOnceExecuteOnce(&g_posted_once, posted_init, NULL, NULL);
    EnterCriticalSection(&g_posted_lock);
    for (int i = 0; i < g_nposted && !found; i++)
        found = g_posted[i].h == h && g_posted[i].m == m && g_posted[i].l == l;
    LeaveCriticalSection(&g_posted_lock);
    return found;
}

int input_posted_mouse(HWND h, UINT m, LPARAM l) {
    int found = 0;
    InitOnceExecuteOnce(&g_posted_once, posted_init, NULL, NULL);
    EnterCriticalSection(&g_posted_lock);
    for (int i = 0; i < g_nposted; i++)
        if (g_posted[i].h == h && g_posted[i].m == m && g_posted[i].l == l) {
            memmove(g_posted + i, g_posted + i + 1, (g_nposted - i - 1) * sizeof g_posted[0]);
            g_nposted--, found = 1;
            break;
        }
    LeaveCriticalSection(&g_posted_lock);
    return found;
}

static volatile LONG g_mods, g_lb_reads;
SHORT input_key_state(int vk, SHORT real) {
    if (!g_nev && g_live) {
        int mk = vk == VK_LBUTTON ? MK_LBUTTON : vk == VK_RBUTTON ? MK_RBUTTON : vk == VK_MBUTTON ? MK_MBUTTON : 0;
        if (mk) {
            LONG held = g_live_buttons, buttons = held;
            if (InterlockedCompareExchange(&g_live_swap_left_right, 0, 0)) {
                buttons &= ~(MK_LBUTTON | MK_RBUTTON);
                if (held & MK_LBUTTON) buttons |= MK_RBUTTON;
                if (held & MK_RBUTTON) buttons |= MK_LBUTTON;
            }
            if (InterlockedCompareExchange(&g_live_right_as_left, 0, 0) && (held & MK_RBUTTON))
                buttons |= MK_LBUTTON;       /* retain RButton so native drag-scroll remains active */
            return (buttons & mk) ? (SHORT)0x8000 : 0;
        }
        return (SHORT)((GetAsyncKeyState(vk) & 0x8000) | (real & 1));
    }
    if (!g_nev) return real;
    if (vk == VK_LBUTTON) InterlockedIncrement(&g_lb_reads);
    LONG mods = g_mods;
    /* --selftest-input feeds the presenter's window procedure: the buttons
     * it forwards (a middle-drag's right button) are held as a script's. */
    if (g_selftest_live) {
        LONG mk = g_live_buttons;
        mods |= (mk & MK_LBUTTON ? 8 : 0) | (mk & MK_RBUTTON ? 16 : 0);
    }
    int bit = vk == VK_CONTROL || vk == VK_LCONTROL || vk == VK_RCONTROL ? 1
            : vk == VK_SHIFT || vk == VK_LSHIFT || vk == VK_RSHIFT ? 2
            : vk == VK_MENU || vk == VK_LMENU || vk == VK_RMENU ? 4
            : vk == VK_LBUTTON ? 8 : vk == VK_RBUTTON ? 16 : 0;
    /* A scripted run answers every key from the script: the console's (or the
     * RDP phone's) real keyboard never leaks into a test. */
    return (bit && (mods & bit)) ? (SHORT)0x8000 : 0;
}

/* Wait until the game has read the left button twice more, up to 1 s. */
static void lb_seen(void) {
    LONG r0 = g_lb_reads;
    for (int i = 0; i < 40 && g_lb_reads - r0 < 2; i++) Sleep(25);
}

/* Held until the game has seen it down, then up (civ3: a fixed hold was
 * missed when several runs at once stretched a frame past it). */
static void click(HWND h, LPARAM lp) {
    InterlockedOr(&g_mods, 8);
    input_post_mouse(h, WM_LBUTTONDOWN, MK_LBUTTON, lp);
    Sleep(250);
    lb_seen();
    input_post_mouse(h, WM_LBUTTONUP, 0, lp);
    InterlockedAnd(&g_mods, ~8);
    lb_seen();
}

/* The same with the right button. Modern controls hand a right click to the
 * game as a left one (present.c), so the left button reads held too. */
static void rclick(HWND h, LPARAM lp) {
    InterlockedOr(&g_mods, 8 | 16);
    input_post_mouse(h, WM_RBUTTONDOWN, MK_RBUTTON, lp);
    Sleep(250);
    lb_seen();
    input_post_mouse(h, WM_RBUTTONUP, 0, lp);
    InterlockedAnd(&g_mods, ~(8 | 16));
    lb_seen();
}

/* Press a dialog control: point the cursor at it and click it, the way a
 * player does. If the dialog is still open and nothing new opened 3 s later,
 * send the BN_CLICKED a button sends its parent. Returns the method used, or
 * NULL if the dialog never opened. */
/* press()'s view of the dialog's thread (in-process thread hooks): the
 * button-up it takes off its queue, and the BN_CLICKED the button sends. */
static HWND g_watch_btn, g_watch_dlg;
static int g_watch_ctrl;
static volatile LONG g_watch_up, g_watch_cmd;

static LRESULT CALLBACK watch_getmsg(int code, WPARAM wp, LPARAM lp) {
    const MSG* m = (const MSG*)lp;
    if (code >= 0 && wp == PM_REMOVE && m->message == WM_LBUTTONUP && m->hwnd == g_watch_btn)
        InterlockedIncrement(&g_watch_up);
    return CallNextHookEx(NULL, code, wp, lp);
}

static LRESULT CALLBACK watch_callwnd(int code, WPARAM wp, LPARAM lp) {
    const CWPSTRUCT* m = (const CWPSTRUCT*)lp;
    /* to whichever window is the button's parent: a control inside a panel
     * of the dialog tells the panel, not the dialog */
    if (code >= 0 && m->message == WM_COMMAND && (HWND)m->lParam == g_watch_btn &&
        LOWORD(m->wParam) == g_watch_ctrl && HIWORD(m->wParam) == BN_CLICKED)
        InterlockedIncrement(&g_watch_cmd);
    return CallNextHookEx(NULL, code, wp, lp);
}

static const char* press(int dlg, int ctrl, LONG* shift) {
    DWORD w0 = GetTickCount();
    HWND d;
    while (!(d = find_dialog(dlg)) && GetTickCount() - w0 < 600000) Sleep(100);
    *shift += (LONG)(GetTickCount() - w0);
    if (!d) return NULL;
    Sleep(1500);                        /* the menus slide their buttons in */
    HWND c = GetDlgItem(d, ctrl);
    if (!c) return "no such control";
    RECT r;
    GetWindowRect(c, &r);
    POINT mid = { (r.left + r.right) / 2, (r.top + r.bottom) / 2 }, local = mid;
    MapWindowPoints(NULL, g_input_hwnd, &mid, 1);          /* game client */
    /* A static control answers WM_NCHITTEST with HTTRANSPARENT, so a real
     * click on it lands on the dialog underneath: the campaign screen's
     * emblems are statics, and the dialog procedure reads the click there. */
    char cls[16] = "";
    GetClassNameA(c, cls, sizeof cls);
    if (!_stricmp(cls, "Static")) c = d;
    ScreenToClient(c, &local);
    InterlockedExchange(&g_cx, mid.x);
    InterlockedExchange(&g_cy, mid.y);
    input_post_mouse(c, WM_MOUSEMOVE, 0, MAKELPARAM(local.x, local.y));
    Sleep(200);
    LONG opens = g_dialogs_opened;
    /* Watch the dialog's thread: when it takes the click's button-up off its
     * queue, and whether the button then sends its BN_CLICKED. Only a click
     * that was handled and sent nothing gets the BN_CLICKED by hand. A fixed
     * wait sent it to clicks that were merely queued behind a busy game, and
     * the button fired twice: two Start Game presses hung a skirmish while it
     * looked for start positions for players that were not there. */
    DWORD tid = GetWindowThreadProcessId(d, NULL);
    g_watch_btn = c, g_watch_dlg = d, g_watch_ctrl = ctrl;
    LONG up0 = g_watch_up, cmd0 = g_watch_cmd;
    HHOOK hg = SetWindowsHookExA(WH_GETMESSAGE, watch_getmsg, NULL, tid);
    HHOOK hc = SetWindowsHookExA(WH_CALLWNDPROC, watch_callwnd, NULL, tid);
    click(c, MAKELPARAM(local.x, local.y));
    const char* how = NULL;
    DWORD t_up = 0;
    for (DWORD t0 = GetTickCount(); !how; Sleep(100)) {
        if (!t_up && g_watch_up != up0) t_up = GetTickCount();
        if (!IsWindow(d) || g_dialogs_opened != opens || g_watch_cmd != cmd0) how = "click";
        else if (!t_up && GetTickCount() - t0 > 120000) how = "click, never taken";
        else if (t_up && GetTickCount() - t_up > 2000) {
            PostMessageA(GetParent(c), WM_COMMAND, MAKEWPARAM(ctrl, BN_CLICKED), (LPARAM)c);
            how = "BN_CLICKED";
        }
    }
    UnhookWindowsHookEx(hg);
    UnhookWindowsHookEx(hc);
    return how;
}

/* Pick item N of a list or combo box: set the selection and send the parent
 * the notification a click on the item sends (LBN_SELCHANGE / CBN_SELCHANGE),
 * so the dialog procedure reacts as it would to the player. */
static const char* select_item(int dlg, int ctrl, int n, LONG* shift) {
    DWORD w0 = GetTickCount();
    HWND d;
    char cls[32] = "";
    while (!(d = find_dialog(dlg)) && GetTickCount() - w0 < 600000) Sleep(100);
    *shift += (LONG)(GetTickCount() - w0);
    if (!d) return NULL;
    Sleep(1500);
    HWND c = GetDlgItem(d, ctrl);
    if (!c) return "no such control";
    GetClassNameA(c, cls, sizeof cls);
    if (!_stricmp(cls, TRACKBAR_CLASSA)) {     /* a slider: N is its position */
        SendMessageA(c, TBM_SETPOS, TRUE, n);
        PostMessageA(GetParent(c), (GetWindowLongA(c, GWL_STYLE) & TBS_VERT) ? WM_VSCROLL : WM_HSCROLL,
                     MAKEWPARAM(TB_ENDTRACK, 0), (LPARAM)c);
        return "slider";
    }
    int combo = !_stricmp(cls, "ComboBox");
    SendMessageA(c, combo ? CB_SETCURSEL : LB_SETCURSEL, n, 0);
    PostMessageA(d, WM_COMMAND, MAKEWPARAM(ctrl, combo ? CBN_SELCHANGE : LBN_SELCHANGE), (LPARAM)c);
    return combo ? "combo" : "list";
}

static int cmp_ev(const void* a, const void* b) {
    double d = ((const ev_t*)a)->t - ((const ev_t*)b)->t;
    return d < 0 ? -1 : d > 0;
}

static DWORD WINAPI script(LPVOID unused) {
    (void)unused;
    while (!g_menu_open) Sleep(50);
    LONG shift = 0;                     /* ms the script runs late: waits */
    for (int i = 0; i < g_nev; i++) {
        ev_t* e = &g_ev[i];
        LONG wait = (LONG)(e->t * 1000) + shift - (LONG)(GetTickCount() - g_t0);
        if (wait > 0) Sleep(wait);
        DWORD prev_step = g_step_t0;
        g_step_t0 = GetTickCount();
        HWND h = g_input_hwnd;
        if (e->kind == 'p') {
            const char* how = press(e->x, e->y, &shift);
            fprintf(stderr, "[input] %.1fs press 0x%X:%d -> %s\n", e->t, e->x, e->y,
                    how ? how : "dialog never opened");
            continue;
        }
        if (e->kind == 's') {
            const char* how = select_item(e->x, e->y & 0xFFFF, e->y >> 16, &shift);
            fprintf(stderr, "[input] %.1fs select 0x%X:%d=%d -> %s\n", e->t, e->x, e->y & 0xFFFF,
                    e->y >> 16, how ? how : "dialog never opened");
            continue;
        }
        if (e->kind == 'l') {
            DWORD w0 = GetTickCount();
            InterlockedExchange(&g_saw_log, seen_since(e->text, prev_step));
            g_want_log = e->text;
            while (!g_saw_log && GetTickCount() - w0 < 600000) Sleep(50);
            g_want_log = NULL;
            shift += (LONG)(GetTickCount() - w0);
            fprintf(stderr, "[input] %.1fs waited %.1fs for log \"%s\"%s\n", e->t,
                    (GetTickCount() - w0) / 1000.0, e->text, g_saw_log ? "" : " -- never printed");
            continue;
        }
        if (e->kind == 'o') {
            static const int mvk[] = { VK_CONTROL, VK_SHIFT, VK_MENU };
            LONG was = InterlockedExchange(&g_mods, e->y);
            fprintf(stderr, "[input] %.1fs modifiers held: 0x%X\n", e->t, e->y);
            for (int m = 0; m < 3; m++) {
                if ((e->y & 1 << m) && !(was & 1 << m)) PostMessageA(h, WM_KEYDOWN, mvk[m], 1);
                if (!(e->y & 1 << m) && (was & 1 << m)) PostMessageA(h, WM_KEYUP, mvk[m], 0xC0000001);
            }
            continue;
        }
        if (e->kind == 'w') {
            DWORD w0 = GetTickCount();
            while (!*(volatile uint32_t*)(uintptr_t)e->x && GetTickCount() - w0 < 300000) Sleep(100);
            shift += (LONG)(GetTickCount() - w0);
            fprintf(stderr, "[input] %.1fs waited %.1fs for [0x%X] = %u\n", e->t,
                    (GetTickCount() - w0) / 1000.0, e->x, *(volatile uint32_t*)(uintptr_t)e->x);
            continue;
        }
        if (e->kind == 'v') {
            fprintf(stderr, "[input] %.1fs HD scale %d\n", e->t, e->x);
            ra2_vox_set_scale(e->x);
            continue;
        }
        if (e->kind == 'g') {
            fprintf(stderr, "[input] %.1fs resolution %dx%d\n", e->t, e->x, e->y);
            present_set_game_resolution(e->x, e->y);
            continue;
        }
        if (e->kind == 't') {
            fprintf(stderr, "[input] %.1fs selftest\n", e->t);
            present_selftest_input();
            continue;
        }
        if (e->kind == 'k') {
            static const int mvk[] = { VK_CONTROL, VK_SHIFT, VK_MENU };
            fprintf(stderr, "[input] %.1fs key %s%s%s0x%X\n", e->t, e->y & 1 ? "Ctrl-" : "",
                    e->y & 2 ? "Shift-" : "", e->y & 4 ? "Alt-" : "", e->x);
            /* the presenter's keys in Modern controls (attack-move) */
            if (!e->y && ra2_modern_key(e->x, 0)) continue;
            for (int m = 0; m < 3; m++)
                if (e->y & 1 << m) PostMessageA(h, WM_KEYDOWN, mvk[m], 1);
            InterlockedExchange(&g_mods, e->y);
            PostMessageA(h, WM_KEYDOWN, e->x, 1);
            Sleep(150);
            PostMessageA(h, WM_KEYUP, e->x, 0xC0000001);
            Sleep(500);         /* ponytail: the handler reads the modifiers when it runs; a busy frame longer than this would miss them */
            InterlockedExchange(&g_mods, 0);
            for (int m = 0; m < 3; m++)
                if (e->y & 1 << m) PostMessageA(h, WM_KEYUP, mvk[m], 0xC0000001);
            continue;
        }
        if (e->kind == 'd' || e->kind == 'r') {
            int x2 = e->mods >> 16, y2 = (int16_t)(e->mods & 0xFFFF), right = e->kind == 'r';
            UINT down = right ? WM_RBUTTONDOWN : WM_LBUTTONDOWN, up = right ? WM_RBUTTONUP : WM_LBUTTONUP;
            WPARAM mk = right ? MK_RBUTTON : MK_LBUTTON;
            LONG bit = right ? 16 : 8;
            fprintf(stderr, "[input] %.1fs %sdrag %d,%d to %d,%d\n", e->t, right ? "right " : "", e->x, e->y, x2, y2);
            InterlockedExchange(&g_cx, e->x);
            InterlockedExchange(&g_cy, e->y);
            input_post_mouse(h, WM_MOUSEMOVE, 0, MAKELPARAM(e->x, e->y));
            Sleep(100);
            InterlockedOr(&g_mods, bit);
            input_post_mouse(h, down, mk, MAKELPARAM(e->x, e->y));
            lb_seen();
            for (int k = 1; k <= 10; k++) {         /* across, a step a frame or so */
                int x = e->x + (x2 - e->x) * k / 10, y = e->y + (y2 - e->y) * k / 10;
                InterlockedExchange(&g_cx, x);
                InterlockedExchange(&g_cy, y);
                input_post_mouse(h, WM_MOUSEMOVE, mk, MAKELPARAM(x, y));
                Sleep(60);
            }
            if (right) Sleep(1000);                 /* the view scrolls while it is held */
            lb_seen();
            input_post_mouse(h, up, 0, MAKELPARAM(x2, y2));
            InterlockedAnd(&g_mods, ~bit);
            lb_seen();
            continue;
        }
        LPARAM lp = MAKELPARAM(e->x, e->y);
        fprintf(stderr, "[input] %.1fs %s %s%d,%d\n", e->t, e->kind == 'c' ? "click" : e->kind == 'R' ? "right click" : "move",
                e->mods & 1 ? "Ctrl-" : e->mods & 2 ? "Shift-" : e->mods & 4 ? "Alt-" : "", e->x, e->y);
        InterlockedExchange(&g_cx, e->x);
        InterlockedExchange(&g_cy, e->y);
        input_post_mouse(h, WM_MOUSEMOVE, 0, lp);
        if (e->kind == 'c' || e->kind == 'R') {
            static const int mvk[] = { VK_CONTROL, VK_SHIFT, VK_MENU };
            for (int m = 0; m < 3; m++)
                if (e->mods & 1 << m) PostMessageA(h, WM_KEYDOWN, mvk[m], 1);
            InterlockedOr(&g_mods, e->mods);
            Sleep(100);
            if (e->kind == 'R') rclick(h, lp);
            else click(h, lp);
            InterlockedAnd(&g_mods, ~e->mods);
            for (int m = 0; m < 3; m++)
                if (e->mods & 1 << m) PostMessageA(h, WM_KEYUP, mvk[m], 0xC0000001);
        }
    }
    fprintf(stderr, "[input] script done\n");
    return 0;
}

HWND g_input_hwnd;
volatile LONG g_dialogs_opened;

void input_start(void) {
    InitializeCriticalSection(&g_dlg_lock);
    CloseHandle(CreateThread(NULL, 0, dialog_poller, NULL, 0, NULL));
    if (!g_nev) return;
    qsort(g_ev, g_nev, sizeof *g_ev, cmp_ev);
    CloseHandle(CreateThread(NULL, 0, script, NULL, 0, NULL));
}

int input_scripted(void) { return g_nev > 0; }
