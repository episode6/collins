#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""End-to-end check for the session tools of a session no window shows.

A window is open and the session runs, but its tab was detached. Its tool
calls used to reach the window all the same and come back refused ("not
from a Collins session"); the service answers them itself now, as it does
with no window at all. Held here with a real App, a real `collins-service`
and a `claude` that spawns the real stdio shim (`collins.mcp_shim`), so
every reply read crossed stdio, the socket and the dispatch:

- with its tab open, `open_in_editor` opens the file in that tab;
- detached, `notify_user` leaves an unread row in the history and
  `show_image` records the attachment, `open_in_editor` says the session is
  open in no window, and none of the three is taken for a stranger's call;
- detached, `open_in_browser` still opens at the window, which needs no
  tab for it;
- detached, `show_diff` waits, and lands on the git page of the tab that
  opens on the session next.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_tabless_tools.py

Run it behind the headless wrapper, or a window opens on the user's screen.
`Gtk.UriLauncher` is replaced in this process before the first launch: no
browser opens.
"""

import base64
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile

E2E = tempfile.mkdtemp(prefix="collins-tabless-")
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
RPC = f"{E2E}/rpc"  # the request / reply files between this script and the stub
SHOT = f"{REPO}/shot.png"

for path in (f"{E2E}/projects", f"{E2E}/chats", BIN, RPC, REPO):
    os.makedirs(path, exist_ok=True)
with open(f"{E2E}/claude.json", "w", encoding="utf-8") as fh:
    fh.write("{}")
os.makedirs(f"{E2E}/config/collins", exist_ok=True)
with open(f"{E2E}/config/collins/state.json", "w", encoding="utf-8") as fh:
    json.dump(
        {"settings": {"welcome_seen": True, "gh_welcome_dismissed": True, "title_model": "none"}}, fh
    )


def git(*args: str) -> None:
    subprocess.run(
        ["git", "-C", REPO, "-c", "user.name=e2e", "-c", "user.email=e2e@example.com", *args],
        check=True,
        stdout=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
    )


git("init", "-q", "-b", "main")
with open(f"{REPO}/a.txt", "w", encoding="utf-8") as fh:
    fh.write("one\n")
git("add", "a.txt")
git("commit", "-qm", "first")
with open(f"{REPO}/a.txt", "a", encoding="utf-8") as fh:
    fh.write("two\n")
with open(SHOT, "wb") as fh:  # one pixel
    fh.write(base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
    ))

# The stub CLI: a transcript (so the session has an id and a row), the idle
# prompt (❯ + U+00A0, what takes_prompt keys on), and the relay: the `collins`
# server of its --mcp-config spawned as the CLI would, so the shim descends
# from the tab's shell, every `<n>.req` file in RPC sent to it as one
# JSON-RPC request and its reply line written back as `<n>.res`.
_SHIM = r"""#!/usr/bin/env python3
import json, os, subprocess, sys, time, uuid
if "--help" in sys.argv:
    print("  --session-id <uuid>")
    sys.exit(0)

argv = sys.argv[1:]
if argv[:1] == ["agents"]:
    print("[]")
    sys.exit(0)
RPC = "@RPC@"
cwd = os.getcwd()
folder = os.path.join(os.environ["COLLINS_PROJECTS_DIR"], "".join(c if c.isalnum() else "-" for c in cwd))
os.makedirs(folder, exist_ok=True)
sid = str(uuid.uuid4())
if "--session-id" in sys.argv:
    sid = sys.argv[sys.argv.index("--session-id") + 1]
now = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
with open(os.path.join(folder, sid + ".jsonl"), "w", encoding="utf-8") as fh:
    fh.write(json.dumps({"type": "user", "cwd": cwd, "sessionId": sid, "timestamp": now,
                         "message": {"role": "user", "content": "work with no tab"}}) + "\n")
sys.stdout.write("❯\u00a0")
sys.stdout.flush()
with open(argv[argv.index("--mcp-config") + 1], encoding="utf-8") as fh:
    server = json.load(fh)["mcpServers"]["collins"]
shim = subprocess.Popen(
    [server["command"], *server["args"]], env={**os.environ, **server["env"]},
    stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8",
)
serial = 0


def rpc(message):
    global serial
    if "id" in message:
        serial += 1
        message["id"] = serial
    shim.stdin.write(json.dumps(message) + "\n")
    shim.stdin.flush()
    return json.loads(shim.stdout.readline()) if "id" in message else None


rpc({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
    "protocolVersion": "2025-06-18", "capabilities": {},
    "clientInfo": {"name": "check_tabless_tools", "version": "0"}}})
rpc({"jsonrpc": "2.0", "method": "notifications/initialized"})
while True:
    for name in sorted(os.listdir(RPC)):
        if not name.endswith(".req"):
            continue
        path = os.path.join(RPC, name)
        with open(path, encoding="utf-8") as fh:
            request = json.load(fh)
        os.unlink(path)
        reply = rpc({"jsonrpc": "2.0", "id": 0, **request})
        tmp = os.path.join(RPC, name[:-4] + ".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(reply, fh)
        os.replace(tmp, os.path.join(RPC, name[:-4] + ".res"))
    time.sleep(0.05)
"""
with open(f"{BIN}/claude", "w", encoding="utf-8") as fh:
    fh.write(_SHIM.replace("@RPC@", RPC))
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

from collins import i18n, mcptools, notifycenter, trust  # noqa: E402
from collins.app import App  # noqa: E402
from collins.state import AppState  # noqa: E402

PASSED = 0
FAILED = 0
DEADLINE_S = 100  # run_e2e's per-check budget is 120 s
CALL_DEADLINE_S = 20  # a call's reply: the shim gives the app 15 s
STEP_MS = 100
MESSAGE = "the build is done"
URL = "https://example.com/pr/1"


def check(label: str, ok: bool, detail: object = "") -> None:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"  ok  {label}", flush=True)
    else:
        FAILED += 1
        print(f"FAIL  {label}  {detail!r}", flush=True)


class FakeLauncher:
    """`Gtk.UriLauncher`'s shape, recording what it was handed."""

    launched: list = []

    def __init__(self, uri: str):
        self.uri = uri

    @classmethod
    def new(cls, uri: str):
        return cls(uri)

    def launch(self, parent, _cancellable, callback):
        FakeLauncher.launched.append((self.uri, parent))
        GLib.timeout_add(30, lambda: callback(self, None) and False)

    def launch_finish(self, _result):
        return True


Gtk.UriLauncher = FakeLauncher  # this process only: the client's half under test

i18n.init(AppState().get_setting("language"))
trust.trust_dir(REPO)
e2e_service.start_service()
app = App()
serial = 0


class Call:
    """One tools/call handed to the stub; *result* is its (ok, text) once
    the shim's answer is back."""

    def __init__(self, tool: str, args: dict) -> None:
        global serial
        serial += 1
        self._reply = os.path.join(RPC, f"{serial:04d}.res")
        tmp = os.path.join(RPC, f"{serial:04d}.tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"method": "tools/call", "params": {"name": tool, "arguments": args}}, fh)
        os.replace(tmp, os.path.join(RPC, f"{serial:04d}.req"))
        self.result: tuple[bool, str] = (False, "<no reply from the shim>")

    def done(self) -> bool:
        if not os.path.exists(self._reply):
            return False
        with open(self._reply, encoding="utf-8") as fh:
            result = json.load(fh).get("result") or {}
        content = result.get("content") or [{}]
        self.result = (not result.get("isError"), str(content[0].get("text", "")))
        return True


def until(predicate, seconds: float = CALL_DEADLINE_S):
    """Step the script's generator until *predicate* holds; whether it did."""
    for _ in range(int(seconds * 1000 / STEP_MS)):
        if predicate():
            return True
        yield STEP_MS
    return bool(predicate())


def call(tool: str, args: dict):
    one = Call(tool, args)
    yield from until(one.done)
    return one.result


def script():
    yield from until(lambda: app.get_active_window() is not None)
    win = app.get_active_window()
    tab = win.start_background_session(REPO)
    tab.feed_child_text("\x7f")  # used, or it is given no transcript
    yield from until(lambda: tab.session_id and tab.takes_prompt())
    sid, pty = tab.session_id, tab.pty_id
    check("the session came up", bool(sid) and pty is not None, (sid, pty))
    yield from until(lambda: app.store.get_item(sid) is not None and app.store.pty_running(pty))

    # -- with its tab open --
    got = yield from call("open_in_editor", {"path": "a.txt"})
    check("with its tab open, a file opens in it", got[0] is True, got)

    # -- the tab detached, the window still open --
    win.detach_page(win._page_for(sid))
    gone = yield from until(lambda: win._page_for(sid) is None)
    check("the tab is closed and the window open", gone and app.get_active_window() is win)
    yield 500
    check("the session runs on", app.store.pty_running(pty) and app.store.pty_for(sid) == pty)

    strangers = []
    got = yield from call("notify_user", {"message": MESSAGE})
    strangers.append(got[1])
    check("notify_user succeeds and says where the message is", got[0] is True and "history" in got[1], got)

    def row():
        return next(
            (r for r in app.notification_center.rows()
             if r.kind == notifycenter.KIND_MESSAGE and r.session_id == sid and r.body == MESSAGE),
            None,
        )

    yield from until(lambda: row() is not None, 5)
    check("…an unread row of the session's in the history", row() is not None and not row().read, row())
    item = app.store.get_item(sid)
    yield from until(lambda: item.unread, 5)
    check("…and the session's row is flagged", item.unread)

    got = yield from call("show_image", {"path": "shot.png", "caption": "after"})
    strangers.append(got[1])
    check("show_image succeeds and says it is recorded", got[0] is True and "recorded" in got[1], got)

    def recorded():
        return [r for r in AppState().get_session_attachments(sid) if r.get("key") == SHOT]

    yield from until(recorded, 5)
    check("…the attachment is on the session's record", len(recorded()) == 1, recorded())

    got = yield from call("open_in_editor", {"path": "a.txt"})
    strangers.append(got[1])
    check(
        "open_in_editor says the session is open in no window",
        got[0] is False and "isn't open in a Collins window" in got[1],
        got,
    )
    check(
        "none of them was taken for a stranger's call",
        all(mcptools.NOT_FROM_TAB_ERROR not in text for text in strangers),
        strangers,
    )
    got = yield from call("open_in_browser", {"url": URL})
    check("open_in_browser opens at the window", got[0] is True, got)
    check("…over it, once", FakeLauncher.launched == [(URL, win)], FakeLauncher.launched)
    check("no tab was opened for any of it", win._page_for(sid) is None)

    # -- a show_diff asked for meanwhile lands in the next tab --
    one = Call("show_diff", {"what": "unstaged", "file": "a.txt"})
    yield from until(lambda: AppState().get_pending_diffs().get(sid) is not None, 5)
    check("show_diff waits for a tab", AppState().get_pending_diffs().get(sid) is not None and not one.done())
    row_widget = win.sidebar._rows.get(sid)
    win.sidebar._on_row_activated(win.sidebar.list, row_widget)
    yield from until(lambda: win._page_for(sid) is not None, 5)
    page = win._page_for(sid)
    again = page.get_child() if page is not None else None
    check("the session's row opens a tab on the same pty", again is not None and again.pty_id == pty)
    yield from until(one.done)
    check("…and the diff lands in it", one.result[0] is True and "a.txt" in one.result[1], one.result)
    git_page = again.git_page if again is not None else None
    check(
        "…on its git page",
        git_page is not None and git_page.shows("unstaged"),
        git_page and git_page.breadcrumb_text(),
    )
    left = AppState().get_pending_diffs()
    check("…and nothing is left waiting", left == {}, left)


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
