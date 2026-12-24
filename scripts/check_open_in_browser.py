#!/usr/bin/env python3
"""End-to-end check for the open_in_browser session tool's client half.

Runs `toolclient.ToolClient.open_in_browser` against a real App and a real
session tab, with `Gtk.UriLauncher` swapped for a recorder in this (the
client's) process, so no browser opens on the machine running the check.
The claims the GTK-free unit tests (tests/test_mcptools.py,
tests/test_service_tools.py) can't make: that the client hands the URL to
the launcher over the tab's window, answers once the launch finished, says
so when the desktop couldn't open it, answers "handed over" when a chooser
holds the launch past `mcptools.BROWSER_CONFIRM_S`, refuses a bad URL
without launching,
says there is no window when none is left to open it from,
and, once the link is no longer `local` (a window over ssh), tells the
agent the browser is on another machine and that a loopback URL went there.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \
        python3 scripts/check_open_in_browser.py
"""

import os
import shutil
import signal
import sys
import tempfile
from types import SimpleNamespace

E2E = tempfile.mkdtemp(prefix="collins-openbrowser-")
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())

# Isolation first: every one of these is read at import time somewhere below.
os.environ["COLLINS_DEBUG_API"] = "1"  # the e2e probe (debug.*): served only with this set
os.environ["COLLINS_APP_ID"] = f"com.episode6.Collins.E2E.{RUN}"
os.environ["COLLINS_PROJECTS_DIR"] = f"{E2E}/projects"
os.environ["COLLINS_CLAUDE_CONFIG"] = f"{E2E}/claude.json"
os.environ["COLLINS_CHATS_DIR"] = f"{E2E}/chats"
os.environ["XDG_CONFIG_HOME"] = f"{E2E}/config"
os.environ["XDG_STATE_HOME"] = f"{E2E}/state"

TRUSTED = f"{E2E}/dev/alpha"
SHIM = f"{E2E}/bin/claude"

for path in (f"{E2E}/projects", f"{E2E}/chats", f"{E2E}/bin", TRUSTED):
    os.makedirs(path, exist_ok=True)
with open(f"{E2E}/claude.json", "w", encoding="utf-8") as fh:
    fh.write("{}")
os.makedirs(f"{E2E}/config/collins", exist_ok=True)
with open(f"{E2E}/config/collins/state.json", "w", encoding="utf-8") as fh:
    fh.write('{"settings": {"welcome_seen": true, "gh_welcome_dismissed": true}}')

_SHIM = r"""#!/usr/bin/env python3
import sys, time
if "--help" in sys.argv:
    sys.exit(0)
sys.stdout.write("❯ ")  # the CLI's idle prompt: ❯ + no-break space
sys.stdout.flush()
while True:
    time.sleep(3600)
"""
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
from gi.repository import Gio, GLib, Gtk  # noqa: E402

from collins import apilink, i18n, mcptools, trust  # noqa: E402
from collins.app import App  # noqa: E402
from collins.state import AppState  # noqa: E402
from collins.toolclient import ToolClient  # noqa: E402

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


class FakeLauncher:
    """`Gtk.UriLauncher`'s shape, recording what it was handed and
    finishing on the main loop as the real one does; `FAIL` set makes
    `launch_finish` raise what a desktop with no handler raises."""

    launched: list = []
    FAIL = False
    HOLD = False  # a chooser the user hasn't answered: the launch never finishes

    def __init__(self, uri: str):
        self.uri = uri

    @classmethod
    def new(cls, uri: str):
        return cls(uri)

    def launch(self, parent, cancellable, callback):
        FakeLauncher.launched.append((self.uri, parent))
        if not FakeLauncher.HOLD:
            GLib.timeout_add(30, lambda: callback(self, None) and False)

    def launch_finish(self, result):
        if FakeLauncher.FAIL:
            raise GLib.Error.new_literal(Gio.io_error_quark(), "No handler for https", 0)
        return True


Gtk.UriLauncher = FakeLauncher  # this process only: the client's half under test

i18n.init(AppState().get_setting("language"))
trust.trust_dir(TRUSTED)
e2e_service.start_service()
app = App()

tries = 0
state: dict = {}


def found():
    return state["win"], state["caller"]


def call(args: dict, then) -> None:
    """Run the half, and hand *then* its (ok, text) once it settled."""
    got = app.tool_client.open_in_browser(found(), args)
    if isinstance(got, mcptools.DeferredResult):
        got.watch(lambda ok, text: GLib.timeout_add(10, lambda: then((ok, text)) and False))
    else:
        GLib.timeout_add(10, lambda: then(got) and False)


def stage() -> bool:
    global tries
    tries += 1
    win = app.get_active_window()
    if win is None:
        if tries > 40:
            print("timed out waiting for the window", file=sys.stderr)
            app.quit()
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE
    state["win"] = win
    state["caller"] = win.start_background_session(TRUSTED)
    GLib.timeout_add(2000, opens)
    return GLib.SOURCE_REMOVE


def opens() -> bool:
    check("the link is local to begin with", apilink.is_local())

    def landed(got) -> None:
        check("a page opens", got == (True, "Opened in the user's browser."), got)
        check(
            "…handed to the launcher once, over the tab's window",
            FakeLauncher.launched == [("https://example.com/pr/1", state["win"])],
            FakeLauncher.launched,
        )
        refuses()

    call({"url": "https://example.com/pr/1"}, landed)
    return GLib.SOURCE_REMOVE


def refuses() -> None:
    FakeLauncher.launched.clear()
    got = app.tool_client.open_in_browser(found(), {"url": "file:///etc/passwd"})
    check("a file: URL is refused", got == (False, mcptools.browser_url_refusal("file:///etc/passwd")), got)
    check("…and nothing is launched", FakeLauncher.launched == [], FakeLauncher.launched)
    FakeLauncher.FAIL = True

    def landed(got) -> None:
        check(
            "a desktop that can't open it is the agent's to hear",
            got[0] is False and "No handler for https" in got[1],
            got,
        )
        FakeLauncher.FAIL = False
        held()

    call({"url": "https://example.com/"}, landed)


class WindowlessLink:
    """A link for a second ToolClient, over an app with no window left."""

    def __init__(self) -> None:
        self.on_tool = None
        self.sent: list[dict] = []

    def on(self, kind, handler) -> None:
        if kind == "tool":
            self.on_tool = handler

    def send_event(self, message: dict) -> None:
        self.sent.append(message)


def windowless() -> None:
    link = WindowlessLink()
    ToolClient(SimpleNamespace(get_windows=lambda: []), link)
    launched = len(FakeLauncher.launched)
    link.on_tool({"call": "c1", "name": "open_in_browser", "arguments": {"url": "https://example.com/"}})
    check(
        "with no window left the agent hears that, not that it runs outside a tab",
        [(m["ok"], m["text"]) for m in link.sent] == [(False, mcptools.BROWSER_NEEDS_CLIENT)],
        link.sent,
    )
    check("…and nothing is launched for it", len(FakeLauncher.launched) == launched)


def held() -> None:
    windowless()
    FakeLauncher.HOLD = True

    def landed(got) -> None:
        check(
            "a launch a chooser holds is answered as handed over, before the service's bound",
            got == (True, mcptools.BROWSER_HANDED_OVER),
            got,
        )
        FakeLauncher.HOLD = False
        remote()

    call({"url": "https://example.com/held"}, landed)


def remote() -> None:
    e2e_service.drop_local(apilink.current())
    check("the link is no longer local", not apilink.is_local())

    def landed(got) -> None:
        check(
            "over ssh, the reply says the browser is the user's machine's",
            got[0] is True and "not yours" in got[1] and "loopback" in got[1],
            got,
        )
        finish()

    call({"url": "http://localhost:5173/"}, landed)


def finish() -> None:
    win = state["win"]
    for i in range(win.tab_view.get_n_pages()):
        tab = win.tab_view.get_nth_page(i).get_child()
        probe = getattr(tab, "probe_call", None)
        pid = probe("child_pid") if probe is not None else None
        if pid:
            try:
                os.killpg(os.getpgid(pid), signal.SIGKILL)
            except OSError:
                pass
    app.quit()


def watchdog() -> bool:
    """A step whose answer never landed fails here, with what passed so
    far printed, rather than at the runner's silent timeout."""
    check("every step answered within 60 s", False, "a launch's answer never landed")
    finish()
    return GLib.SOURCE_REMOVE


GLib.timeout_add(250, stage)
GLib.timeout_add_seconds(60, watchdog)
app.run([])
shutil.rmtree(E2E, ignore_errors=True)
print(f"\n{PASSED} passed, {FAILED} failed")
sys.exit(1 if FAILED or not PASSED else 0)
