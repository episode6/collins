#!/usr/bin/env python3
"""Headless check that the terminal widens while the CLI shows a side panel —
run on a dev machine, never by pytest.

A `claude` shim draws the CLI's fullscreen screen at whatever size its
terminal has: a conversation, the input box, and on a key the panel beside
the conversation (45% of the width, 90 columns at most, as 2.1.358 sizes the
diff's). The service reads the panel off the screen, and the tab lets the
terminal past "terminal_max_width" for as long as it is up: once, not
followed as the panel grows with it; still there under a dialog, whose screen
does not say; and given back when the panel closes.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_side_panel_width.py

Run it behind the headless wrapper, or a window opens on the user's screen.
"""

import os
import signal
import sys
import tempfile

E2E = tempfile.mkdtemp(prefix="collins-side-panel-")
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())

# Isolation first: every one of these is read at import time somewhere below.
os.environ["COLLINS_APP_ID"] = f"com.episode6.Collins.E2E.{RUN}"
os.environ["COLLINS_PROJECTS_DIR"] = f"{E2E}/projects"
os.environ["COLLINS_CLAUDE_CONFIG"] = f"{E2E}/claude.json"
os.environ["COLLINS_CHATS_DIR"] = f"{E2E}/chats"
os.environ["COLLINS_UPLOADS_DIR"] = f"{E2E}/uploads"
os.environ["XDG_CONFIG_HOME"] = f"{E2E}/config"
os.environ["XDG_STATE_HOME"] = f"{E2E}/state"
os.environ["COLLINS_DEBUG_API"] = "1"  # the e2e probe (debug.*): served only with this set

TRUSTED = f"{E2E}/dev/alpha"
SHIM = f"{E2E}/bin/claude"
MAX_WIDTH = 640  # px: "terminal_max_width", with room to spare beside it

for path in (f"{E2E}/projects", f"{E2E}/chats", f"{E2E}/bin", TRUSTED):
    os.makedirs(path, exist_ok=True)
with open(f"{E2E}/claude.json", "w", encoding="utf-8") as fh:
    fh.write("{}")

# The child under test. "p" turns the panel on and off, "d" a dialog in the
# input box's place; every size it is given is logged, a line each.
_SHIM = r'''#!/usr/bin/env python3
import os, pathlib, re, select, signal, sys, tty, uuid
if "--help" in sys.argv:
    print("  --session-id <uuid>")
    sys.exit(0)
if "agents" in sys.argv:
    print("[]")
    sys.exit(0)
cwd = os.getcwd()
proj = pathlib.Path(os.environ["COLLINS_PROJECTS_DIR"]) / re.sub(r"[^A-Za-z0-9]", "-", cwd)
proj.mkdir(parents=True, exist_ok=True)
sid = str(uuid.uuid4())
if "--session-id" in sys.argv:
    sid = sys.argv[sys.argv.index("--session-id") + 1]
(proj / (sid + ".jsonl")).write_text('{"type":"summary","cwd":"%s"}\n' % cwd)
tty.setraw(0)
panel = dialog = False
def draw():
    cols, rows = os.get_terminal_size(0)
    with open(SIZES, "a") as fh:
        fh.write("%d\n" % cols)
    left = cols - min(90, int(cols * 0.45)) if panel else None
    out = ["\x1b[2J"]
    for row in range(1, rows - 3):
        out.append("\x1b[%d;1Htalk %d" % (row, row))
        if row == 5:  # wrapped right up to the divider, as the CLI does
            out.append("\x1b[%d;1H%s" % (row, "x" * (cols if left is None else left)))
        if left is not None:
            out.append("\x1b[%d;%dH\u2502 plan" % (row, left + 1))
    if dialog:
        out.append("\x1b[%d;1H  \u276f 1. Yes" % (rows - 2))
    else:
        rule = "\u2500" * cols
        out.append("\x1b[%d;1H%s\x1b[%d;1H%s" % (rows - 3, rule, rows - 1, rule))
        out.append("\x1b[%d;1H\u276f\u00a0" % (rows - 2))
    sys.stdout.write("".join(out))
    sys.stdout.flush()
wake_r, wake_w = os.pipe()
os.set_blocking(wake_w, False)
signal.set_wakeup_fd(wake_w)
signal.signal(signal.SIGWINCH, lambda *_: None)
sys.stdout.write("\x1b[?1049h")
draw()
while True:
    ready = select.select([0, wake_r], [], [])[0]
    if wake_r in ready:
        os.read(wake_r, 1024)
    if 0 in ready:
        keys = os.read(0, 1024)
        if not keys:
            break
        panel ^= b"p" in keys
        dialog ^= b"d" in keys
    draw()
'''.replace("SIZES", repr(f"{E2E}/sizes"))
with open(SHIM, "w", encoding="utf-8") as fh:
    fh.write(_SHIM)
os.chmod(SHIM, 0o755)
os.environ["PATH"] = f"{E2E}/bin:{os.environ['PATH']}"

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Vte", "3.91")
import e2e_service  # noqa: E402
from gi.repository import GLib  # noqa: E402

from collins import i18n, trust  # noqa: E402
from collins.app import App  # noqa: E402
from collins.state import AppState  # noqa: E402

PASSED = 0
FAILED = 0


def check(label: str, ok: bool, detail: object = "") -> None:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"  ok  {label}")
    else:
        FAILED += 1
        print(f"FAIL  {label}  {detail}")


def cleanup(win) -> None:
    """Take the shim's process group out before quitting; its sleep would
    otherwise be reaped only by its pty closing."""
    for i in range(win.tab_view.get_n_pages()):
        tab = win.tab_view.get_nth_page(i).get_child()
        pid = tab.probe_call("child_pid") if hasattr(tab, "probe_call") else None
        if pid:
            try:
                os.killpg(os.getpgid(pid), signal.SIGKILL)
            except OSError:
                pass


def sizes() -> list[int]:
    with open(f"{E2E}/sizes", encoding="utf-8") as fh:
        return [int(line) for line in fh]


def panel_of(tab):
    return tab.session.side_panel


def run():
    """The check, as a generator: each yield is a condition to wait for."""
    yield lambda: app.get_active_window() is not None
    win = app.get_active_window()
    win.set_default_size(1880, 900)
    tab = win.start_background_session(TRUSTED)
    tab.feed_child_text("\x7f")
    yield lambda: tab.session_id and tab.takes_prompt()
    yield lambda: tab.terminal.get_width() > MAX_WIDTH - 40
    yield 800
    terminal, dock = tab.terminal, tab._dock
    before = terminal.get_column_count()
    check("the terminal starts at its maximum width", tab._width_clamp.get_maximum_size() == MAX_WIDTH)
    check("no panel, nothing reported", panel_of(tab) is None, panel_of(tab))
    keep = dock._terminal_keep()

    drawn = len(sizes())
    tab.feed_child_text("p")
    yield lambda: terminal.get_column_count() > before
    yield 1500
    wide = terminal.get_column_count()
    panel = panel_of(tab)
    check("the service reports the panel at the size it has now", bool(panel) and panel["of"] == wide, panel)
    left = wide - panel["columns"] if panel else 0
    check("the conversation has its old width back", abs(left - before) <= 2, (before, left, wide))
    grids = sorted(set(sizes()[drawn:]))
    check("in one step", grids == [before, wide], grids)
    check("the dock counts the room as taken", dock._terminal_keep() > keep, dock._terminal_keep())

    tab.feed_child_text("d")
    yield 1200
    check("a dialog in the box's place moves nothing", terminal.get_column_count() == wide)

    # Opened again under the dialog, whose screen does not say.
    session_id = tab.session_id
    win.detach_page(win.tab_view.get_page(tab))
    yield lambda: win.tab_view.get_n_pages() == 0
    win.open_session(win.store.get_item(session_id).session)
    yield lambda: win.tab_view.get_n_pages() == 1
    tab = win.tab_view.get_nth_page(0).get_child()
    terminal, dock = tab.terminal, tab._dock
    yield lambda: abs(terminal.get_column_count() - wide) <= 2
    check("a tab opened under the dialog has the room too", True)
    yield 800
    wide = terminal.get_column_count()
    tab.feed_child_text("d")
    yield 800
    check("and the dialog's going moves nothing", terminal.get_column_count() == wide)

    clamp = tab._width_clamp.get_maximum_size
    at_first = clamp()
    app.state.set_setting("terminal_max_width", MAX_WIDTH - 100)
    win._apply_settings_to_tabs()
    yield lambda: MAX_WIDTH - 100 < clamp() < at_first
    check("another maximum is worked out anew under the panel", True)
    app.state.set_setting("terminal_max_width", MAX_WIDTH)
    win._apply_settings_to_tabs()
    yield lambda: abs(clamp() - at_first) <= 3 * terminal.get_char_width()
    char, extra = terminal.get_char_width(), clamp() - MAX_WIDTH
    terminal.set_font_scale(1.5)
    yield lambda: terminal.get_char_width() > char and clamp() - MAX_WIDTH != extra
    check("and so is a zoom", (clamp() - MAX_WIDTH) % terminal.get_char_width() == 0, clamp())
    terminal.set_font_scale(1.0)
    yield 800

    tab.feed_child_text("p")
    yield lambda: terminal.get_column_count() == before
    check("the panel gone, the terminal is back at its maximum", True)
    check("and the dock's room with it", dock._terminal_keep() == keep, dock._terminal_keep())


def drive(steps, waiting=None, deadline=0) -> bool:
    global FAILED
    now = GLib.get_monotonic_time() // 1000
    try:
        if callable(waiting) and not waiting():
            if now < deadline:
                GLib.timeout_add(50, drive, steps, waiting, deadline)
                return GLib.SOURCE_REMOVE
            raise TimeoutError(f"gave up waiting at line {steps.gi_frame.f_lineno}")
        step = next(steps)
        if callable(step):
            GLib.timeout_add(50, drive, steps, step, now + 15_000)
        else:
            GLib.timeout_add(step, drive, steps)
        return GLib.SOURCE_REMOVE
    except StopIteration:
        pass
    except Exception as exc:
        FAILED += 1
        print(f"FAIL  {type(exc).__name__}: {exc}")
    win = app.get_active_window()
    if win is not None:
        cleanup(win)
    app.quit()
    return GLib.SOURCE_REMOVE


seed = AppState()
i18n.init(seed.get_setting("language"))
seed.update_settings({
    "gh_welcome_dismissed": True, "welcome_seen": True, "title_model": "none",
    "terminal_max_width": MAX_WIDTH,
})
trust.trust_dir(TRUSTED)
e2e_service.start_service()
app = App()
GLib.timeout_add(250, drive, run())
app.run([])
e2e_service.clear_scratch(E2E)
print(f"\n{PASSED} passed, {FAILED} failed")
sys.exit(1 if FAILED or not PASSED else 0)
