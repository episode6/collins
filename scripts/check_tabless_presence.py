#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""End-to-end check that Caffeine Mode and the status icon see a session that
runs with no tab.

Both used to read the windows' tabs: a detached session let the machine sleep
in the middle of its run and was in no menu. Held here with a real App, a real
`collins-service` and a `claude` that raises and clears its progress hint when
told to:

- a detached session keeps its row in the icon's menu, once, also with two
  windows open, and the row's click opens it;
- while it works the icon counts it, its row says so and `_sessions_working`
  is True, and Caffeine Mode takes the machine for it, lets it go once it has
  stood idle, and takes it again;
- a flag and a new name reach its row, and each of these changes, and its
  end, asks for a repaint of the icon;
- a tab over its pty that is bound to no session id is not listed beside it;
- an archive stops it; opened from the shown archive and at work it is in
  neither, with a tab or without;
- with the link down nothing is working, and for a client that is not local a
  session at work counts as it does for a local one, with a tab or without;
- a session that ended is in the menu no more;
- one that has no id is a "New session" row, whose click attaches its pty;
- both kinds of row have a stop button, which ends the session with no tab;
- a second window's stop button closes the tab the first one has, and one
  whose exit keys do nothing is ended when the budget is over.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_tabless_presence.py

Run it behind the headless wrapper, or a window opens on the user's screen.
Nothing is inhibited: `App.inhibit` and `App.uninhibit` are replaced by a
recorder before the app exists. No item reaches a panel either: a throwaway
app id never registers one, so what the icon would show is read off
`App.tray_view`, and the repaints off `App.refresh_status_icon`.
"""

import json
import os
import shutil
import signal
import sys
import tempfile

E2E = tempfile.mkdtemp(prefix="collins-tabpres-")
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())

# Isolation first: every one of these is read at import time somewhere below.
os.environ["COLLINS_DEBUG_API"] = "1"  # the e2e probe (debug.*): served only with this set
os.environ["COLLINS_APP_ID"] = f"com.episode6.Collins.E2E.{RUN}"
os.environ["COLLINS_PROJECTS_DIR"] = f"{E2E}/projects"
os.environ["COLLINS_CLAUDE_CONFIG"] = f"{E2E}/claude.json"
os.environ["COLLINS_CHATS_DIR"] = f"{E2E}/chats"
os.environ["COLLINS_UPLOADS_DIR"] = f"{E2E}/uploads"
os.environ["XDG_CONFIG_HOME"] = f"{E2E}/config"
os.environ["XDG_STATE_HOME"] = f"{E2E}/state"

BIN = f"{E2E}/bin"
REPO = f"{E2E}/repo"
ASKS = f"{E2E}/asks"  # the words this script leaves for the stub
NO_ID = f"{E2E}/no-id"  # while this file is there the stub writes no transcript

for path in (f"{E2E}/projects", f"{E2E}/chats", BIN, ASKS, REPO):
    os.makedirs(path, exist_ok=True)
with open(f"{E2E}/claude.json", "w", encoding="utf-8") as fh:
    fh.write("{}")
os.makedirs(f"{E2E}/config/collins", exist_ok=True)
with open(f"{E2E}/config/collins/state.json", "w", encoding="utf-8") as fh:
    # Caffeine is armed by the check, once its recorder is in place.
    json.dump(
        {"settings": {"welcome_seen": True, "gh_welcome_dismissed": True, "title_model": "none",
                      "caffeine_on_launch": False}},
        fh,
    )

# The stub CLI: a transcript (so the session has an id and a row), the idle
# prompt (❯ + U+00A0, what takes_prompt keys on), then the words left in ASKS:
# "busy" raises the progress hint, "idle" clears it, "exit" leaves.
_SHIM = r"""#!/usr/bin/env python3
import json, os, sys, time, uuid
if "--help" in sys.argv:
    print("  --session-id <uuid>")
    sys.exit(0)

argv = sys.argv[1:]
if argv[:1] == ["agents"]:
    print("[]")
    sys.exit(0)
cwd = os.getcwd()
folder = os.path.join(os.environ["COLLINS_PROJECTS_DIR"], "".join(c if c.isalnum() else "-" for c in cwd))
os.makedirs(folder, exist_ok=True)
sid = argv[argv.index("--resume") + 1] if "--resume" in argv else str(uuid.uuid4())
if "--session-id" in argv:
    sid = argv[argv.index("--session-id") + 1]
now = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
transcript = os.path.join(folder, sid + ".jsonl")
if os.path.exists("@NO_ID@"):  # a thread whose first prompt was never sent
    transcript = os.devnull
with open(transcript, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"type": "user", "cwd": cwd, "sessionId": sid, "timestamp": now,
                         "message": {"role": "user", "content": "work with no tab"}}) + "\n")
sys.stdout.write("❯\u00a0")
sys.stdout.flush()
while True:
    for word in ("busy", "idle", "exit"):
        path = os.path.join("@ASKS@", word)
        if not os.path.exists(path):
            continue
        os.unlink(path)
        if word == "exit":
            sys.exit(0)
        sys.stdout.write("\x1b]9;4;3;\x07" if word == "busy" else "\x1b]9;4;0;\x07")
        sys.stdout.flush()
    time.sleep(0.05)
"""
with open(f"{BIN}/claude", "w", encoding="utf-8") as fh:
    fh.write(_SHIM.replace("@ASKS@", ASKS).replace("@NO_ID@", NO_ID))
os.chmod(f"{BIN}/claude", 0o755)
os.environ["PATH"] = f"{BIN}:{os.environ['PATH']}"

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Vte", "3.91")
import e2e_service  # noqa: E402
from gi.repository import GLib, Gtk  # noqa: E402

from collins import apilink, connection, i18n, traymodel, trust  # noqa: E402
from collins.api import protocol  # noqa: E402
from collins.api.protocol import RequestRefused  # noqa: E402
from collins.app import App  # noqa: E402
from collins.caffeine import WHILE_ACTIVE  # noqa: E402
from collins.state import AppState  # noqa: E402

PASSED = 0
FAILED = 0
DEADLINE_S = 100  # run_e2e's per-check budget is 120 s
STEP_MS = 100


def check(label: str, ok: bool, detail: object = "") -> None:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"  ok  {label}", flush=True)
    else:
        FAILED += 1
        print(f"FAIL  {label}  {detail!r}", flush=True)


HELD: list[int] = []  # the inhibitors taken and not let go: recorded, never asked of the desktop
TAKEN: list[int] = []


def inhibit(_app, _window, _flags, _reason) -> int:
    TAKEN.append(len(TAKEN) + 1)
    HELD.append(TAKEN[-1])
    return TAKEN[-1]


App.inhibit = inhibit
App.uninhibit = lambda _app, cookie: HELD.remove(cookie)

i18n.init(AppState().get_setting("language"))
trust.trust_dir(REPO)
e2e_service.start_service()
app = App()


def until(predicate, seconds: float = 10):
    """Step the script's generator until *predicate* holds; whether it did."""
    for _ in range(int(seconds * 1000 / STEP_MS)):
        if predicate():
            return True
        yield STEP_MS
    return bool(predicate())


def say(word: str) -> None:
    with open(os.path.join(ASKS, word), "w", encoding="utf-8"):
        pass


def sidebar_row(win, matches):
    """The sidebar's first row *matches* holds for, or None."""
    index = 0
    while (row := win.sidebar.list.get_row_at_index(index)) is not None:
        if matches(row):
            return row
        index += 1
    return None


def placeholder_button(win, key):
    """The trailing button of the placeholder row *key*, or None."""
    row = sidebar_row(win, lambda r: getattr(r, "placeholder_id", None) == key)
    if row is None:
        return None
    stack = [row]
    while stack:
        widget = stack.pop()
        if isinstance(widget, Gtk.Button):
            return widget
        child = widget.get_first_child()
        while child is not None:
            stack.append(child)
            child = child.get_next_sibling()
    return None


def script():
    yield from until(lambda: app.get_active_window() is not None)
    win = app.get_active_window()
    repaints: list = []  # what the icon would show, each time it is told to look again

    def repaint() -> bool:
        repaints.append(app.tray_view())
        return GLib.SOURCE_REMOVE

    # Deferred as the app's own is (a window being built asks for one), at a
    # priority Xvfb's frame clock cannot starve.
    app.refresh_status_icon = lambda: GLib.idle_add(repaint, priority=GLib.PRIORITY_DEFAULT)

    def rows():
        """The menu's session rows: (id, label, marker)."""
        return [(e.target, e.label, e.marker) for e in app.tray_view().menu
                if e.action == traymodel.ACTION_FOCUS]

    def repainted(what) -> bool:
        """Whether some repaint was asked for with *what* true of the view."""
        return any(what(view) for view in repaints)

    check("with no session the icon says none is running",
          app.tray_view().tooltip.endswith("no sessions running") and not app._sessions_working(),
          app.tray_view().tooltip)
    tab = win.start_background_session(REPO)
    tab.feed_child_text("\x7f")  # used, or it is given no transcript
    yield from until(lambda: tab.session_id and tab.takes_prompt(), 20)
    sid, pty = tab.session_id, tab.pty_id
    check("the session came up", bool(sid) and pty is not None, (sid, pty))
    yield from until(lambda: app.store.get_item(sid) is not None and app.store.pty_running(pty))
    item = app.store.get_item(sid)
    # A first submit: until one, a fresh spawn's progress hint is no turn.
    apilink.current().send_input(pty, b"\r")
    yield from until(lambda: not tab.probe_call("activity.startup_held_for", tab.session.handle), 5)
    # The Return starts the pole by itself: one whole turn puts it down.
    say("busy")
    yield from until(lambda: not os.path.exists(f"{ASKS}/busy"))
    yield 500
    say("idle")
    yield from until(lambda: not item.busy)

    # -- the row, with a tab and without --
    check("with a tab the session is one row", [r[0] for r in rows()] == [sid], rows())
    page = win._pages.pop(sid)  # as a sandboxed fork's tab: open, and bound to no session id
    check("a tab over its pty that is bound to no id is not listed as a session with none",
          item.running and rows() == [], (item.running, rows()))
    win._pages[sid] = page
    win.detach_page(win._page_for(sid))
    yield from until(lambda: win._page_for(sid) is None)
    yield 300
    check("detached, it runs on", app.store.pty_for(sid) == pty and item.running)
    view = app.tray_view()
    check("...and is one row still", [r[0] for r in rows()] == [sid] and view.sessions == 1, (rows(), view))
    check("...which keeps the icon active", view.status == traymodel.STATUS_ACTIVE, view.status)
    other = app.open_new_window()
    yield 300
    per_window = [len(w.tray_sessions()) for w in (win, other)]
    check("with a second window it is one row, from one of them",
          [r[0] for r in rows()] == [sid] and sorted(per_window) == [0, 1], (rows(), per_window))
    other.close()
    yield from until(lambda: other not in app.get_windows(), 5)
    check("...and still one when that window is gone", [r[0] for r in rows()] == [sid], rows())

    # -- at work --
    check("idle, nothing is working", not app._sessions_working() and not item.busy)
    repaints.clear()
    say("busy")
    yield from until(lambda: item.busy)
    check("at work, a session with no tab is working for Caffeine Mode", app._sessions_working())
    check("...though no window has a tab that is", not win.has_working_session())
    check("...and the sidebar header's pole runs", win.sidebar._working_pole.has_css_class("working"))
    view = app.tray_view()
    check("...and for the icon, which pours the pole",
          (view.working, view.artwork) == (1, traymodel.ARTWORK_WORKING), view)
    check("...and its row says so", [r[2] for r in rows()] == [traymodel.MARKER_WORKING], rows())
    yield from until(lambda: repainted(lambda v: v.working == 1), 5)
    check("...and the icon was told", repainted(lambda v: v.working == 1), len(repaints))

    # -- Caffeine Mode, on Until idle --
    app.set_caffeine_enabled(True, duration=WHILE_ACTIVE)
    check("Caffeine Mode holds the machine with no countdown",
          len(HELD) == 1 and app.caffeine_remaining is None, (HELD, app.caffeine_remaining))
    yield 2500  # two of its ticks and more
    check("...for as long as the session works", len(HELD) == 1 and app.caffeine_remaining is None,
          (HELD, app.caffeine_remaining))
    repaints.clear()
    say("idle")
    yield from until(lambda: not item.busy)
    check("its turn over, nothing is working", not app._sessions_working() and app.tray_view().working == 0)
    check("...and the sidebar header's pole is still", not win.sidebar._working_pole.has_css_class("working"))
    yield from until(lambda: repainted(lambda v: v.working == 0), 5)
    check("...and the icon was told", repainted(lambda v: v.working == 0), len(repaints))
    yield from until(lambda: app.caffeine_remaining is not None, 5)
    check("...and the grace counts down, the machine still held",
          len(HELD) == 1 and app.caffeine_remaining is not None, (HELD, app.caffeine_remaining))
    app._caffeine_deadline = GLib.get_monotonic_time()  # the grace, over
    yield from until(lambda: app.caffeine_dozing, 5)
    check("the grace over, the machine is let go", app.caffeine_dozing and HELD == [], HELD)
    say("busy")
    yield from until(lambda: item.busy)
    yield from until(lambda: HELD, 5)
    check("back at work, it is held again", len(HELD) == 1 and not app.caffeine_dozing, HELD)
    say("idle")
    yield from until(lambda: not item.busy)
    app.set_caffeine_enabled(False)
    check("turned off, nothing is held", HELD == [], HELD)

    # -- a flag and a name --
    app.store.set_unread(sid, False)
    yield 300
    repaints.clear()
    app.store.set_unread(sid, True)
    check("a flag marks its row", [r[2] for r in rows()] == [traymodel.MARKER_UNREAD], rows())
    yield from until(lambda: repainted(lambda v: v.unread == 1), 5)
    check("...and the icon was told", repainted(lambda v: v.unread == 1), len(repaints))
    app.store.set_unread(sid, False)
    yield 300
    repaints.clear()
    app.store.rename(sid, "The long haul")

    def renamed(view) -> bool:
        return any("The long haul" in entry.label for entry in view.menu)

    yield from until(lambda: repainted(renamed), 5)
    check("a new name is on its row, and the icon was told",
          renamed(app.tray_view()) and repainted(renamed), (rows(), len(repaints)))

    # -- the row's click --
    app.activate_action("focus-session", GLib.Variant("s", rows()[0][0]))
    yield from until(lambda: win._page_for(sid) is not None, 5)
    page = win._page_for(sid)
    check("its row's click opens it, on the same pty",
          page is not None and page.get_child().pty_id == pty)
    check("...and it is one row again", [r[0] for r in rows()] == [sid], rows())

    # -- archived, and at work: opened from the shown archive, since an
    #    archive ends what runs --
    say("idle")
    app.store.set_show_archived(True)
    app.store.set_archived(sid, True)
    yield from until(lambda: app.store.pty_for(sid) is None and win._page_for(sid) is None, 20)
    check("archived, it is stopped", app.store.pty_for(sid) is None and win._page_for(sid) is None)
    win.open_session(app.store.get_session(sid))
    yield from until(lambda: win._page_for(sid) is not None and win._page_for(sid).get_child().takes_prompt(), 15)
    pty = win._page_for(sid).get_child().pty_id
    say("busy")
    yield from until(lambda: app.store.get_item(sid).busy)
    yield 500
    check("opened from the archive and at work, it still works there",
          win._page_for(sid) is not None and sid in win._busy_sessions(),
          (win._page_for(sid), win._busy_sessions()))
    check("...and is not in the menu, nor holds the machine",
          rows() == [] and not app._sessions_working() and not win.has_working_session(), rows())
    win.detach_page(win._page_for(sid))
    yield from until(lambda: win._page_for(sid) is None)
    yield 500
    archived = app.store.get_item(sid)
    check("...with no tab it has a row, runs and works",
          archived is not None and archived.running and archived.busy, archived)
    check("...and is still in neither",
          rows() == [] and app.tray_view().sessions == 0 and not app._sessions_working(), rows())
    app.store.set_archived(sid, False)
    yield from until(lambda: rows() and app._sessions_working(), 5)
    check("...and is back in both when it is restored",
          [r[0] for r in rows()] == [sid] and app._sessions_working(), rows())

    # -- the link down --
    up = app._connection.state
    app._connection.state = connection.LOST
    lost = app._sessions_working()
    app._connection.state = up
    check("with the link down its last word holds nothing",
          up == connection.CONNECTED and app.store.get_item(sid).busy and not lost, (up, lost))
    check("...and it counts again once the link is back", app._sessions_working())

    # -- a client that is not local --
    e2e_service.drop_local(app._service_link)
    check("not local, a session at work with no tab holds this machine too",
          not app.local and win._page_for(sid) is None
          and app.store.get_item(sid).busy and app._sessions_working())
    app.activate_action("focus-session", GLib.Variant("s", sid))
    yield from until(lambda: win._page_for(sid) is not None, 5)
    yield from until(lambda: app._sessions_working(), 5)
    check("...and so does one in a tab", win._page_for(sid) is not None and app._sessions_working())
    app._connection.state = connection.LOST
    lost = app._sessions_working()
    app._connection.state = up
    check("...but not with the link down", not lost)
    apilink.current().call({"t": "debug.local", "local": True})
    app._service_link.local = True

    app.store.set_show_archived(False)
    say("idle")
    yield from until(lambda: not app.store.get_item(sid).busy)
    item = app.store.get_item(sid)

    # -- its end --
    win.detach_page(win._page_for(sid))
    yield from until(lambda: win._page_for(sid) is None)
    yield 300
    repaints.clear()
    app.store.emit("running-changed", sid)  # alone: a real end moves more than this
    yield from until(lambda: repaints, 5)
    check("a session's coming or going is itself a reason to look again", len(repaints) >= 1, len(repaints))
    repaints.clear()
    row = sidebar_row(win, lambda r: getattr(r, "item", None) is item)
    check("its row offers the stop button with no tab open", row._stop_btn.get_visible())
    row._stop_btn.emit("clicked")
    yield from until(lambda: not item.running, 20)
    check("...which ends the session", not item.running and not app.store.pty_running(pty))
    check("...and is gone with it", not row._stop_btn.get_visible())
    check("a session that ended is in the menu no more",
          rows() == [] and app.tray_view().sessions == 0, rows())
    yield from until(lambda: repainted(lambda v: v.sessions == 0), 5)
    check("...and the icon was told", repainted(lambda v: v.sessions == 0), len(repaints))

    # -- a thread with no id, its prompt never sent --
    with open(NO_ID, "w", encoding="utf-8"):
        pass
    tab = win.start_background_session(REPO)
    yield from until(lambda: tab.takes_prompt() and app.store.pty_running(tab.pty_id), 20)
    pty, key = tab.pty_id, f"pty:{tab.pty_id}"
    view = app.tray_view()
    check("a thread with no id is counted by its tab, and has no row",
          tab.session_id is None and rows() == [] and view.sessions == 1, (tab.session_id, rows(), view))
    win.detach_page(win._page_for_pty(pty))
    yield from until(lambda: win._page_for_pty(pty) is None)
    yield 300
    view = app.tray_view()
    check("detached, it is a New session row of its project, and keeps the icon active",
          rows() == [(key, "repo — New session", "")] and view.sessions == 1
          and view.status == traymodel.STATUS_ACTIVE, (rows(), view))
    app.activate_action("focus-session", GLib.Variant("s", key))
    yield from until(lambda: win._page_for_pty(pty) is not None, 5)
    check("...whose click attaches that pty", win._page_for_pty(pty) is not None)
    check("...and it has no row again", rows() == [] and app.tray_view().sessions == 1, rows())
    win.detach_page(win._page_for_pty(pty))
    yield from until(lambda: win._page_for_pty(pty) is None)
    yield 300
    repaints.clear()
    stop = placeholder_button(win, key)
    check("its row has a stop button too",
          stop is not None and stop.get_icon_name() == "media-playback-stop-symbolic", stop)
    # This one is refused its graceful exit, as an agent with no exit keys is.
    link = apilink.current()
    send, modes = link.send, []

    def refuse_exit(message, on_reply=None, on_refused=None) -> None:
        if message.get("t") == "close":
            modes.append(message["mode"])
            if message["mode"] == "exit":
                on_refused(RequestRefused(protocol.ERROR_REFUSED, "no exit keys"))
                return
        send(message, on_reply, on_refused)

    link.send = refuse_exit
    if stop is not None:
        stop.emit("clicked")
    link.send = send
    check("...which forces the end of one that refuses to exit", modes == ["exit", "kill"], modes)
    yield from until(lambda: not app.store.pty_running(pty), 20)
    yield from until(lambda: repainted(lambda v: v.sessions == 0), 5)
    check("ended, it is gone, and the icon was told",
          rows() == [] and repainted(lambda v: v.sessions == 0), (rows(), len(repaints)))

    # -- stopped from a second window --
    os.unlink(NO_ID)
    tab = win.start_background_session(REPO)
    tab.feed_child_text("\x7f")
    yield from until(lambda: tab.session_id and tab.takes_prompt(), 20)
    sid, pty = tab.session_id, tab.pty_id
    yield from until(lambda: app.store.pty_for(sid) == pty)
    other = app.open_new_window()
    yield 300
    asked: list = []  # the first window's Save Changes? gate, which the close must pass
    ask = win._ask_save_editors
    win._ask_save_editors = lambda tabs, *rest: (asked.append(tabs), ask(tabs, *rest))
    other.activate_action("win.stop-session", GLib.Variant("s", sid))
    yield from until(lambda: win._page_for(sid) is None and not app.store.pty_running(pty), 20)
    check("stopped from a second window, it ends through the first one's tab",
          asked == [[tab]] and win._page_for(sid) is None and not app.store.pty_running(pty), asked)
    win._ask_save_editors = ask

    # -- an exit that does nothing --
    tab = win.start_background_session(REPO)
    tab.feed_child_text("\x7f")
    yield from until(lambda: tab.session_id and tab.takes_prompt(), 20)
    sid, pty = tab.session_id, tab.pty_id
    yield from until(lambda: app.store.pty_for(sid) == pty)
    win.detach_page(win._page_for(sid))
    yield from until(lambda: win._page_for(sid) is None)
    yield 300
    modes.clear()

    def lose_exit(message, on_reply=None, on_refused=None) -> None:
        if message.get("t") == "close":
            modes.append(message["mode"])
            if message["mode"] == "exit":
                return
        send(message, on_reply, on_refused)

    link.send = lose_exit
    win.activate_action("win.stop-session", GLib.Variant("s", sid))
    other.activate_action("win.stop-session", GLib.Variant("s", sid))
    check("two windows' clicks ask it to exit once", modes == ["exit"], modes)
    yield from until(lambda: not app.store.pty_running(pty), 15)
    link.send = send
    check("...and it is forced when the budget is over",
          modes == ["exit", "kill"] and not app.store.pty_running(pty), modes)


SCRIPT = script()


def step() -> bool:
    try:
        delay = next(SCRIPT)
    except StopIteration:
        finish()
        return GLib.SOURCE_REMOVE
    except Exception as error:  # a callback's exception would leave the loop running
        check("the script ran to its end", False, error)
        finish()
        return GLib.SOURCE_REMOVE
    GLib.timeout_add(delay, step)
    return GLib.SOURCE_REMOVE


def finish() -> None:
    for win in app.get_windows():
        view = getattr(win, "tab_view", None)
        for i in range(view.get_n_pages() if view is not None else 0):
            probe = getattr(view.get_nth_page(i).get_child(), "probe_call", None)
            pid = probe("child_pid") if probe is not None else None
            if pid:
                try:
                    os.killpg(os.getpgid(pid), signal.SIGKILL)
                except OSError:
                    pass
    app.quit()


def watchdog() -> bool:
    check(f"every step answered within {DEADLINE_S} s", False)
    finish()
    return GLib.SOURCE_REMOVE


GLib.timeout_add(250, step)
GLib.timeout_add_seconds(DEADLINE_S, watchdog)
app.run([])
shutil.rmtree(E2E, ignore_errors=True)
print(f"\n{PASSED} passed, {FAILED} failed")
sys.exit(1 if FAILED or not PASSED else 0)
