#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""End-to-end check that a session a crash took is not told to go on behind a
person who writes to it in the window (`composing`;
~/specs/collins/resume-after-crash.md §3.8): what is written in the composer
reaches no pty, so nothing but the window's own word says that somebody is there.

Six sessions at work, a real service and keeper killed, the next start with *Resume
interrupted sessions* at *Continue*, and a window with a tab on each. The message is
held back (`resumer.READY_POLLS`) until the window has done with all of them what the
session is for, and is then due at once:

1. a letter typed at the terminal, which opens the composer with it;
2. a letter typed into a composer that was docked beforehand;
3. the composer opened by its shortcut and nothing typed;
4. text pasted into a composer that the window raised by itself for a draft;
5. a composer that the window raised by itself for a draft, and nobody there;
6. a tab, and nobody there.

The first four get no message and keep what was written; the last two get it once.

**The keys are real ones** (`e2e_keys.open_keys`): the display server's, down the
road a person's take, and each is seen to reach the window before anything is made of
it. A call of `type_into_composer`, or a write from another client, would pass over
the very thing this is about.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_crash_resume_window.py
"""

import json
import os
import signal
import sys
import tempfile

E2E = tempfile.mkdtemp(prefix="collins-crashwin-")
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())
APP_ID = f"com.episode6.Collins.E2E.{RUN}"

# Isolation first: every one of these is read at import time somewhere below.
# HOME too: the service asks the login shell for its PATH, and a profile that puts
# ~/.local/bin in front would have it find the real claude there.
os.environ["HOME"] = f"{E2E}/home"
os.environ["COLLINS_DEBUG_API"] = "1"
os.environ["COLLINS_APP_ID"] = APP_ID
os.environ["COLLINS_PROJECTS_DIR"] = f"{E2E}/projects"
os.environ["COLLINS_CLAUDE_CONFIG"] = f"{E2E}/claude.json"
os.environ["COLLINS_CHATS_DIR"] = f"{E2E}/chats"
os.environ["COLLINS_UPLOADS_DIR"] = f"{E2E}/uploads"
os.environ["XDG_CONFIG_HOME"] = f"{E2E}/config"
os.environ["XDG_STATE_HOME"] = f"{E2E}/state"
os.environ["XDG_DATA_HOME"] = f"{E2E}/data"
os.environ["XDG_CACHE_HOME"] = f"{E2E}/cache"
os.environ["SHELL"] = "/bin/sh"
os.environ["CLI_LOG"] = f"{E2E}/cli.log"
os.environ["COLLINS_RESUME_SETTLE_S"] = "2"  # read beside the debug API alone, as the next two
os.environ["COLLINS_RESUME_STAGGER_S"] = "0.2"
os.environ["COLLINS_RESUME_TAKEN_S"] = "4"
os.environ.pop("COLLINS_KEEPER", None)  # a real one

WORK = f"{E2E}/dev/alpha"
SHIM = f"{E2E}/bin/claude"
STATE = f"{E2E}/config/collins/state.json"
for path in (f"{E2E}/home", f"{E2E}/projects", f"{E2E}/chats", f"{E2E}/bin", f"{E2E}/config/collins", WORK):
    os.makedirs(path, exist_ok=True)
with open(f"{E2E}/claude.json", "w", encoding="utf-8") as fh:
    fh.write("{}")
SETTINGS = {
    "title_model": "none", "welcome_seen": True, "gh_welcome_dismissed": True,
    "resume_interrupted_sessions": "continue",
}  # fmt: skip
with open(STATE, "w", encoding="utf-8") as fh:
    json.dump({"settings": SETTINGS}, fh)

# The CLI's empty box, and at a prompt (a bracketed paste and a Return) a turn that
# never ends, on the screen and in the transcript. It logs what it is typed.
_SHIM = r'''#!/usr/bin/env python3
import datetime, json, os, pathlib, re, sys, time, tty
args = sys.argv[1:]
if "--help" in args:
    print("  --session-id <uuid>")
    sys.exit(0)
if args[:1] == ["agents"]:
    print("[]")
    sys.exit(0)
tty.setraw(0)
flag = "--resume" if "--resume" in args else "--session-id"
sid = args[args.index(flag) + 1]
here = os.getcwd()
folder = pathlib.Path(os.environ["COLLINS_PROJECTS_DIR"]) / re.sub(r"[^A-Za-z0-9]", "-", here)

def say(**what):
    with open(os.environ["CLI_LOG"], "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"session": sid, "resumed": "--resume" in args, **what}) + "\n")

def line(kind, **more):
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    return json.dumps({
        "type": kind, "sessionId": sid, "cwd": here, "isSidechain": False, "timestamp": now, **more,
    }) + "\n"

say(typed="")
sys.stdout.write("\r\x1b[K\u276f\u00a0")
sys.stdout.flush()
buf = b""
while True:
    got = os.read(0, 4096)
    if not got:
        time.sleep(3600)
    say(typed=got.decode("utf-8", "replace"))
    buf += got
    if b"\x1b[201~" in buf:
        text = buf.partition(b"\x1b[200~")[2].partition(b"\x1b[201~")[0].decode("utf-8", "replace")
        buf = b""
        folder.mkdir(parents=True, exist_ok=True)
        use = {"type": "tool_use", "id": "toolu_01", "name": "Bash", "input": {"command": "make"}}
        with open(folder / (sid + ".jsonl"), "a", encoding="utf-8") as fh:
            fh.write(line("user", turnOrigin="human", message={"role": "user", "content": text}))
            fh.write(line("assistant", message={"role": "assistant", "model": "m", "content": [use]}))
        sys.stdout.write("\x1b]9;4;3;\x07\r\nworking\r\n")
        sys.stdout.flush()
'''
with open(SHIM, "w", encoding="utf-8") as fh:
    fh.write(_SHIM)
os.chmod(SHIM, 0o755)
os.environ["PATH"] = f"{E2E}/bin:{os.environ['PATH']}"

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Vte", "3.91")
import e2e_service  # noqa: E402
from e2e_keys import open_keys  # noqa: E402
from gi.repository import Gdk, GLib, GObject, Gtk  # noqa: E402

from collins.api.client import SocketLink  # noqa: E402
from collins.app import App  # noqa: E402
from collins.window import MainWindow  # noqa: E402

# A window shows one session and lets go of the others: here every tab stays open, so
# that each session has its window when its message is due.
MainWindow.SINGLE_SESSION_TAB = False

PASSED = 0
FAILED = 0


def check(label: str, ok: bool, detail: object = "") -> None:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"  ok  {label}", flush=True)
    else:
        FAILED += 1
        print(f"FAIL  {label}  {detail}", flush=True)


def until(predicate, timeout_s: float = 20) -> bool:
    return e2e_service.wait_until(predicate, timeout_s=timeout_s, step_s=0.02)


# -- what is there -----------------------------------------------------------


def on_disk() -> dict:
    with open(STATE, encoding="utf-8") as fh:
        return json.load(fh)


def rows() -> dict:
    return on_disk().get("ptys", {}).get(APP_ID, {})


def pty_of(session: str) -> int:
    """The pty the session runs on, its CLI up; 0 with none."""
    found = [int(pty) for pty, row in rows().items() if row.get("session") == session and row.get("cli")]
    return found[-1] if found else 0


def plan() -> dict | None:
    return on_disk().get("interruptions", {}).get(APP_ID)


def news() -> list[str]:
    history = on_disk().get("notifications", [])  # the newest first
    return [row["body"] for row in reversed(history) if row["kind"] == "interrupted"]


def said() -> list[dict]:
    try:
        with open(os.environ["CLI_LOG"], encoding="utf-8") as fh:
            return [json.loads(line) for line in fh]
    except OSError:
        return []


def typed_since(session: str) -> str:
    """What the CLI was typed since the session was resumed."""
    return "".join(word["typed"] for word in said() if word["session"] == session and word["resumed"])


# -- the machine ---------------------------------------------------------------


def ours(pid: int) -> int:
    """*pid*, once its command line has named this run's app id, which nobody
    else's has: what may be signalled."""
    with open(f"/proc/{pid}/cmdline", "rb") as fh:
        words = fh.read().decode("utf-8", "replace").split("\0")
    if APP_ID not in words:
        raise RuntimeError(f"pid {pid} is not this check's: {words}")
    return pid


def kill(proc) -> None:
    if proc.poll() is None:
        os.kill(ours(proc.pid), signal.SIGKILL)
        proc.wait(10)


def boot(name: str) -> SocketLink:
    os.environ["COLLINS_BOOT_ID"] = name
    e2e_service.start_service()
    link = SocketLink(e2e_service.api_server.socket_path(APP_ID), app_id=APP_ID, device="check")
    link.connect()
    return link


def hold_the_messages(link, polls: int) -> None:
    """How many looks in a row have to find a box free before its message goes:
    no number of them, or what the product asks for."""
    args = ["collins.service.resumer", "READY_POLLS", polls]
    link.call({"t": "debug.sandbox", "target": "core", "name": "debug_patch", "args": args})


def start_session(link, prompt: str) -> str:
    """A new session with a turn under way: its id."""
    message = {"t": "spawn", "kind": "agent", "cwd": WORK, "cols": 97, "rows": 31}
    pty = link.call(message)["pty"]
    ready = {"t": "debug.session.call", "pty": pty, "name": "takes_prompt"}
    until(lambda: link.call(ready)["value"])
    link.call({"t": "prompt", "pty": pty, "text": prompt, "focus": False})
    until(lambda: rows().get(str(pty), {}).get("session") and rows()[str(pty)].get("cli"))
    return rows().get(str(pty), {}).get("session") or ""


# -- the window ------------------------------------------------------------------

DRAFT = "a draft from before"
PASTED = "pasted"


class Keyboard:
    """Real keys, each seen to arrive at the window."""

    def __init__(self, win) -> None:
        self.win, self.keys, self.seen = win, open_keys(win), []
        watch = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        watch.connect("key-pressed", lambda _c, keyval, *_: bool(self.seen.append(keyval)))
        win.add_controller(watch)

    def press(self, keyval: int, ctrl: bool = False) -> bool:
        self.keys.focus()
        until(self.win.is_active, 5)
        self.seen.clear()
        self.keys.press(keyval, ctrl)
        return until(lambda: keyval in self.seen, 5)


def show(win, session: str):
    """The session's tab, in front and with its CLI's box drawn."""
    win.open_session(win.store.get_session(session))
    tab = win.tab_view.get_selected_page().get_child()
    until(lambda: tab.session.pty and tab.session.takes_prompt)
    e2e_service.settle()
    return tab


def text_in(tab) -> str:
    return tab._composer.peek_text() if tab._composer is not None else ""


def the_window(win, sessions: dict[str, str], link) -> None:
    keyboard = Keyboard(win)
    check("there are real keys on this display", keyboard.keys is not None)
    if keyboard.keys is None:
        return
    try:
        the_gestures(win, sessions, link, keyboard)
    finally:
        keyboard.keys.close()


def the_gestures(win, sessions: dict[str, str], link, keyboard: Keyboard) -> None:
    letter = Gdk.KEY_h
    check("every session is back", until(lambda: all(map(pty_of, sessions.values()))), rows())

    tab = show(win, sessions["typed"])
    tab.terminal.grab_focus()
    until(lambda: win.get_focus() is tab.terminal, 5)
    check("the keyboard is in the terminal, its composer closed", not tab.composer_open(), win.get_focus())
    check("a letter reaches the window", keyboard.press(letter), keyboard.seen)
    check("it opens the composer", until(tab.composer_open, 5))
    check("...and is in it", until(lambda: text_in(tab) == "h", 5), text_in(tab))
    typed = tab

    tab = show(win, sessions["docked"])
    tab.dock_composer()
    tab._composer.focus_view()
    until(lambda: tab.composer_focused(), 5)
    e2e_service.settle(300)
    check("a docked composer has the keyboard", tab.composer_focused(), win.get_focus())
    check("...and says nothing of anybody", tab.probe("host.composing") is False)
    check("a letter reaches the window", keyboard.press(letter), keyboard.seen)
    check("...and is in it", until(lambda: text_in(tab) == "h", 5), text_in(tab))
    docked = tab

    tab = show(win, sessions["opened"])
    tab.terminal.grab_focus()
    until(lambda: win.get_focus() is tab.terminal, 5)
    check("the shortcut reaches the window", keyboard.press(Gdk.KEY_period, ctrl=True), keyboard.seen)
    check("it opens the composer", until(tab.composer_open, 5))
    check("...with nothing in it", text_in(tab) == "", text_in(tab))

    tab = show(win, sessions["pasted"])
    check("a waiting draft raises the composer", until(tab.composer_open, 10))
    check("...with itself in it", until(lambda: text_in(tab) == DRAFT, 5), text_in(tab))
    until(lambda: tab.composer_focused(), 5)
    e2e_service.settle(300)
    check("...and says nothing of anybody", tab.probe("host.composing") is False)
    clipboard = win.get_clipboard()

    def claimed() -> bool:  # the compositor drops a claim made before its window has the focus
        value = GObject.Value(str, PASTED)
        clipboard.set_content(Gdk.ContentProvider.new_for_value(value))
        e2e_service.settle(50)
        return clipboard.is_local()

    keyboard.keys.focus()
    check("there is something to paste", until(claimed, 10))
    check("Ctrl+V reaches the window", keyboard.press(Gdk.KEY_v, ctrl=True), keyboard.seen)
    check("the paste is in it", until(lambda: text_in(tab) == DRAFT + PASTED, 5), text_in(tab))
    pasted = tab

    tab = show(win, sessions["draft"])
    check("another draft raises its composer", until(tab.composer_open, 10))
    check("...with itself in it", until(lambda: text_in(tab) == DRAFT, 5), text_in(tab))

    show(win, sessions["shown"])
    e2e_service.settle(500)

    written = {
        name: link.call({"t": "debug.session.get", "pty": pty_of(session), "name": "host.composing"})["value"]
        for name, session in sessions.items()
    }
    check(
        "the service knows of the four that somebody writes to",
        [name for name, flag in written.items() if flag] == ["typed", "docked", "opened", "pasted"],
        written,
    )
    check("no message has gone out yet", not any("[Collins]" in word["typed"] for word in said()), said())

    # -- the messages
    whys: dict[str, tuple] = {}

    def worked_through() -> bool:
        left = plan()
        for entry in (left or {}).get("entries", ()):
            whys[entry["session"]] = (entry.get("message"), entry.get("message_why"))
        return left is None

    hold_the_messages(link, 4)
    check("the plan is worked through", until(worked_through, 30), plan())
    e2e_service.settle(500)
    for name in ("typed", "docked", "opened", "pasted"):
        got = typed_since(sessions[name])
        check(f"{name}: no message", "[Collins]" not in got, repr(got))
        check(f"{name}: since somebody was there", whys.get(sessions[name]) == ("unsent", "somebody"), whys)
    for name in ("draft", "shown"):
        got = typed_since(sessions[name])
        check(f"{name}: the message, once", got.count("[Collins]") == 1 and got.endswith("\r"), repr(got))
    left = {"typed": text_in(typed), "docked": text_in(docked), "pasted": text_in(pasted)}
    kept = {"typed": "h", "docked": "h", "pasted": DRAFT + PASTED}
    check("what was written is where it was", left == kept, left)
    check(
        "the person is told who was asked, and who was not",
        [body.partition(":")[0] for body in news()][-2:]
        == ["Asked to go on where they left off (2)", "Resumed, but not asked to go on (4)"],
        news(),
    )


def out_of_time(*_args) -> None:
    raise TimeoutError("the check ran out of time")


signal.signal(signal.SIGALRM, out_of_time)
signal.alarm(110)

link = None
try:
    link = boot("boot-1")
    check("the service's claude is the shim", link.call({"t": "service.status"}).get("cli") == SHIM)
    names = ("typed", "docked", "opened", "pasted", "draft", "shown")
    sessions = {name: start_session(link, f"build {name}") for name in names}
    check("six sessions are at work", all(sessions.values()) and len(set(sessions.values())) == 6, rows())
    for name in ("pasted", "draft"):
        entry = {"t": "state.set", "key": "session_drafts", "entry": sessions[name], "value": DRAFT}
        link.call(entry)
    until(lambda: len(on_disk().get("session_drafts", {})) == 2)
    link.shutdown()
    kill(e2e_service._services[-1])
    kill(e2e_service._keepers[-1])

    link = boot("boot-2")
    hold_the_messages(link, 1_000_000)
    found = plan() or {"entries": []}
    check("the plan has them all", len(found["entries"]) == 6 and found["kind"] == "crash", found)

    app = App()

    def begin() -> bool:
        win = app.get_active_window()
        if win is None or not win.get_mapped():
            return GLib.SOURCE_CONTINUE
        try:
            until(lambda: all(map(win.store.get_session, sessions.values())))
            the_window(win, sessions, link)
        except Exception as exc:
            import traceback

            traceback.print_exc()
            check("the script ran to its end", False, exc)
        for pty in list(rows()):
            link.call({"t": "close", "pty": int(pty), "mode": "kill"})
        app.quit()
        return GLib.SOURCE_REMOVE

    GLib.timeout_add(100, begin)
    app.run([])
finally:
    signal.alarm(0)
    if link is not None:
        link.shutdown()
    e2e_service.clear_scratch(E2E)

print(f"\n{PASSED} passed, {FAILED} failed")
sys.exit(1 if FAILED or not PASSED else 0)
