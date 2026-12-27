#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""End-to-end check for Network terminals: the panel shells a window opens in
its session's client network.

A real App on a real `collins-service`, as a window over ssh, with sessions of a
stand-in `claude`. No namespace is made (`check_reach_shell.py` holds the join):
the service is told of a forwarder and a holder, a `sleep` of this check's, and a
stub starts the shell where it is. What the window does is held here:

- **where one is opened**: the Client access chip's button and a panel strip's
  tab menu, while the session can route and this window lends it its network;
- **what it is**: titled *Network N*, with the chip's icon and one line
  of note; never Ctrl+J's terminal; its layout record says `reach`; a page of it
  dragged into another tab's panel goes back, with a toast;
- **its network's end**: the banner, "(ended)", *Open New*, which closes the old
  one unless a command runs in it; the terminal tools say what it is, and
  `run_in_terminal` goes there only when it is named;
- **no plain shell in its place**: a refusal, and a service that starts an
  ordinary shell instead, leave no shell; the page waits, or says so;
- **away and back**: the same shell in the same page, whatever became of the
  offer or of its network meanwhile;
- **what the service says wins**: another client's shows as one, and a saved one
  whose number an ordinary shell has is an ordinary terminal;
- **a saved one whose shell is gone** waits with its history, and starts under
  its number once it can; a service without `reach-shell` leaves it out until
  one has it, a window on the service's own machine drops it, once it has been
  told which shells there are;
- a launcher that fails says why in the page, which Enter closes.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_reach_shell_panel.py
"""

import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

E2E = tempfile.mkdtemp(prefix="collins-netshells-")
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())
HOME = f"{E2E}/home"
atexit.register(shutil.rmtree, E2E, True)  # before e2e_service is imported: its services stop first

# Isolation first: every one of these is read at import time somewhere below.
os.environ["HOME"] = HOME
os.environ["SHELL"] = "/bin/bash"
os.environ["COLLINS_DEBUG_API"] = "1"
os.environ["COLLINS_APP_ID"] = f"com.episode6.Collins.E2E.{RUN}"
os.environ["COLLINS_PROJECTS_DIR"] = f"{HOME}/.claude/projects"
os.environ["COLLINS_CLAUDE_CONFIG"] = f"{E2E}/claude.json"
os.environ["COLLINS_CHATS_DIR"] = f"{E2E}/chats"
os.environ["COLLINS_UPLOADS_DIR"] = f"{E2E}/uploads"
os.environ["COLLINS_PTY_STATE_DIR"] = f"{E2E}/pty"
os.environ["COLLINS_SANDBOX_ROOT"] = f"{E2E}/sbx"
os.environ["XDG_CONFIG_HOME"] = f"{E2E}/config"
os.environ["XDG_STATE_HOME"] = f"{E2E}/state"
os.environ["XDG_CACHE_HOME"] = f"{E2E}/cache"
os.environ["XDG_DATA_HOME"] = f"{HOME}/.local/share"
for var in ("COLLINS_KEEPER", "COLLINS_BWRAP", "TMPDIR"):
    os.environ.pop(var, None)
os.environ["COLLINS_PASTA"] = f"{E2E}/no-pasta"  # no session here is launched able to route

REPO = f"{E2E}/dev/repo"
A = "11111111-aaaa-4aaa-8aaa-111111111111"
B = "22222222-bbbb-4bbb-8bbb-222222222222"
C = "33333333-cccc-4ccc-8ccc-333333333333"
PIDS = f"{E2E}/pids"  # a file per session, holding its CLI's pid


def folder(cwd: str) -> str:
    return f"{HOME}/.claude/projects/" + "".join(c if c.isalnum() else "-" for c in cwd)


for path in (folder(REPO), f"{E2E}/chats", f"{E2E}/bin", f"{E2E}/config/collins", REPO, PIDS):
    os.makedirs(path, exist_ok=True)
with open(f"{E2E}/claude.json", "w", encoding="utf-8") as fh:
    fh.write("{}")
with open(f"{HOME}/.bashrc", "w", encoding="utf-8") as fh:
    fh.write("PS1='$ '\n")
SETTINGS = {"welcome_seen": True, "gh_welcome_dismissed": True, "title_model": "none",
            "archive_on_claude_ai": False, "archive_worktree": "never", "archive_running_session": "exit"}
with open(f"{E2E}/config/collins/state.json", "w", encoding="utf-8") as fh:
    json.dump({"settings": SETTINGS, "names": {A: "Session A", B: "Session B", C: "Session C"}}, fh)
for minute, sid in enumerate((A, B, C)):
    with open(f"{folder(REPO)}/{sid}.jsonl", "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "user", "cwd": REPO, "sessionId": sid,
                             "timestamp": f"2026-12-01T10:0{minute}:00.000Z",
                             "message": {"role": "user", "content": f"session {minute}"}}) + "\n")

# The stand-in: the CLI's box and what is typed into it, a transcript once a
# session that has none is sent a prompt, Ctrl+C to leave by, and its pid.
_SHIM = r"""#!/usr/bin/env python3
import json, os, sys, time, tty, uuid
if "--help" in sys.argv:
    print("  --session-id <uuid>")
    sys.exit(0)
if sys.argv[1:2] == ["agents"]:
    print("[]")
    sys.exit(0)
if "-p" in sys.argv or "--version" in sys.argv:
    sys.exit(0)
cwd = os.getcwd()
folder = os.path.join(os.environ["COLLINS_PROJECTS_DIR"], "".join(c if c.isalnum() else "-" for c in cwd))
unsaved = "--resume" not in sys.argv or "--fork-session" in sys.argv
sid = str(uuid.uuid4())
for flag in ("--resume", "--session-id"):
    if flag in sys.argv:
        sid = sys.argv[sys.argv.index(flag) + 1]
try:
    with open(os.path.join("@PIDS@", sid), "w") as fh:
        fh.write(str(os.getpid()))
except OSError:
    pass  # in a box
text = ""
tty.setraw(0)
while True:
    sys.stdout.write("\r\x1b[K\u276f\u00a0" + text)
    sys.stdout.flush()
    chunk = os.read(0, 4096)
    if not chunk or b"\x03" in chunk:
        break
    for char in chunk.decode("utf-8", "replace").replace("\x1b[200~", "").replace("\x1b[201~", ""):
        if char == "\x7f":
            text = text[:-1]
        elif char != "\r":
            text += char
        elif unsaved:
            unsaved, text = False, ""
            os.makedirs(folder, exist_ok=True)
            now = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
            with open(os.path.join(folder, sid + ".jsonl"), "w") as fh:
                fh.write(json.dumps({"type": "user", "cwd": cwd, "sessionId": sid, "timestamp": now,
                                     "message": {"role": "user", "content": "a new session"}}) + "\n")
        else:
            text = ""
""".replace("@PIDS@", PIDS)
with open(f"{E2E}/bin/claude", "w", encoding="utf-8") as fh:
    fh.write(_SHIM)
os.chmod(f"{E2E}/bin/claude", 0o755)
os.environ["PATH"] = f"{E2E}/bin:{os.environ['PATH']}"

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import e2e_service  # noqa: E402

PASSED = 0
FAILED = 0


def check(label: str, ok: object, detail: object = "") -> None:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"  ok  {label}", flush=True)
    else:
        FAILED += 1
        print(f"FAIL  {label}  {detail!r}", flush=True)


def watchdog() -> None:
    time.sleep(170)
    print("timed out", file=sys.stderr)
    e2e_service._stop_all()
    shutil.rmtree(E2E, ignore_errors=True)
    os._exit(3)


threading.Thread(target=watchdog, daemon=True).start()

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Vte", "3.91")
from gi.repository import GLib, Gtk, Vte  # noqa: E402

from collins import apilink, i18n, paneldnd, reachchip, reachroutes, trust  # noqa: E402
from collins.api import protocol  # noqa: E402
from collins.api import server as api_server  # noqa: E402
from collins.api.client import SocketLink  # noqa: E402
from collins.app import App  # noqa: E402
from collins.connection import CONNECTED  # noqa: E402
from collins.state import AppState  # noqa: E402
from collins.window import MainWindow  # noqa: E402

TOASTS: list[str] = []
_show_toast = MainWindow.show_toast


def show_toast(win, text: str) -> None:
    TOASTS.append(text)
    _show_toast(win, text)


MainWindow.show_toast = show_toast

i18n.init(AppState().get_setting("language"))
trust.trust_dir(REPO)
# This device is on no network, whichever machine runs the check: the one it
# lends is a documentation network, written in the device's own setting.
reachroutes.detect_routes = lambda: []
LENT = "192.0.2.0/24"
AppState().set_setting("reach_routes", [LENT])
STUBS = {"pins_callers": True, "reach_join_plain": True}
service = e2e_service.start_service(stubs=STUBS)
app = App()


def until(predicate, seconds: float = 10):
    """Step the script's generator until *predicate* holds; whether it did."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        yield 20
    return bool(predicate())


def tabs(win) -> list:
    return [win.tab_view.get_nth_page(i).get_child() for i in range(win.tab_view.get_n_pages())]


def shown(win) -> list:
    """The session ids of the window's tabs."""
    return [tab.session_id for tab in tabs(win)]


def tab_of(win, sid: str):
    page = win._page_for(sid)
    return page.get_child() if page is not None else None


def call(message: dict) -> dict:
    return apilink.current().call(message)


def alive(pty: int | None) -> bool:
    """Whether the service has *pty*, asked of the service."""
    try:
        call({"t": "pty.info", "pty": pty})
    except apilink.RequestRefused:
        return False
    return True


def runs(pty: int | None) -> bool:
    try:
        return pty is not None and bool(call({"t": "pty.info", "pty": pty}).get("running_command"))
    except apilink.RequestRefused:
        return False


def listed(sid: str) -> list[tuple[int, int]]:
    """The session's shells as the service has them: each pty and ordinal."""
    return [(row["pty"], row["ordinal"]) for row in call({"t": "panel.list", "session": sid})["shells"]]


def on_screen(shell) -> str:
    """What the page's own terminal holds, scrollback included."""
    terminal = shell.terminal
    rows = int(terminal.get_vadjustment().get_upper())
    return terminal.get_text_range_format(Vte.Format.TEXT, 0, 0, rows, terminal.get_column_count())[0] or ""


def place(tab, shell) -> tuple:
    """Where a shell's page is: its strip and its position there, by number,
    and whether it is the one in front."""
    strips = tab._dock.strips()
    strip = tab._dock._strip_of(shell)
    return strips.index(strip), strip.pages().index(shell), strip.selected_page_widget() is shell


def history(sid: str, ordinal: int) -> str:
    suffix = f".{ordinal}" if ordinal else ""
    try:
        with open(f"{E2E}/state/collins/panel_history/{sid}{suffix}.txt", encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return ""


def saved_ordinals(win, sid: str) -> list[int]:
    """The ordinals the saved layout's shell pages carry."""
    found = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("kind") == "shell":
                found.append(node["hist"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(win.state.get_panel_layout(sid))
    return sorted(found)


def lines(path: str) -> int:
    try:
        with open(path, "rb") as fh:
            return fh.read().count(b"\n")
    except OSError:
        return 0


SPAWNS: list[dict] = []  # every shell this window asked for, as it asked


def watch(link) -> None:
    """Hear each spawn of a shell on its way out; `PLAINLY` makes the service
    one that lists `reach-shell` and knows nothing of `reach`."""
    real = link.call

    def ask(message, *args, **kwargs):
        if message.get("t") == "spawn" and message.get("kind") == "shell":
            SPAWNS.append(message)
            if UNREADABLE:
                raise ValueError("no such reply")
            if PLAINLY:
                message = {key: value for key, value in message.items() if key != "reach"}
        return real(message, *args, **kwargs)

    link.call = ask


PLAINLY: list[bool] = []
UNREADABLE: list[bool] = []  # the service's answer to a spawn makes no sense
HOLDERS: list[subprocess.Popen] = []


def hold(tab) -> subprocess.Popen:
    """Another process for the holder of the namespace *tab*'s agent is in."""
    holder = subprocess.Popen(["sleep", "300"])
    HOLDERS.append(holder)
    e2e_service.core_call("debug_reach_holder", tab.pty_id, holder.pid)
    return holder


def ends(holder: subprocess.Popen) -> None:
    holder.kill()
    holder.wait()


atexit.register(lambda: [ends(holder) for holder in HOLDERS if holder.poll() is None])


def ready(tab, on: bool = True) -> None:
    e2e_service.core_call("debug_reach_forwarder", tab.pty_id, on)


def focus(win):
    """What has the keyboard; a button by its words, for a failure's line."""
    found = win.get_focus()
    if isinstance(found, Gtk.Button):
        return f"the button {found.get_label() or found.get_tooltip_text() or found.get_icon_name()}"
    tab = win.tab_view.get_selected_page().get_child()
    names = {tab.terminal: "the agent", **{page.terminal: page.page_title() for page in tab._dock.terminal_pages()}}
    return names.get(found, found)


def tick(tab, on: bool = True):
    """The person moves the Network box."""
    chip = tab._reach_chip
    chip.popup()  # which has the networks read
    yield from until(chip._net_box.get_sensitive)
    if chip._net_box.get_active() is not on:
        chip._net_box.emit("activate")
    chip.popdown()


def titles(tab) -> list[str]:
    """The panel's shells, as their tabs name them."""
    found = []
    for shell in tab.panel_shells():
        strip = tab._dock._strip_of(shell)
        found.append(strip.tab_view.get_page(shell).get_title() if strip is not None else shell.page_title())
    return found


def locals_of(tab) -> list:
    """The terminals of this device in the tab's panel."""
    return [page for page in tab._dock.terminal_pages() if page.page_kind == "local"]


def stat_of(pid: int) -> list[str]:
    """*pid*'s state, parent and what follows; empty with no such process."""
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8") as fh:
            return fh.read().rsplit(")", 1)[1].split()
    except OSError:
        return []


def process_gone(pid: int) -> bool:
    return stat_of(pid)[:1] in ([], ["Z"])


def banner(shell) -> tuple[str, str | None] | None:
    """What stands over a Network terminal: the words and the button."""
    shown = shell._frame.network_banner
    return (shown.get_title(), shown.get_button_label() or None) if shown.get_revealed() else None


def menu(strip, page) -> list[str]:
    """The kinds of shell *strip*'s tab menu offers on *page*."""
    strip._on_setup_menu(strip.tab_view, page)
    section = strip._kinds_section
    return [section.get_item_attribute_value(i, "label").get_string() for i in range(section.get_n_items())]


def pages(win, sid: str) -> list[dict]:
    """The shell pages of the session's saved layout."""
    found = []

    def walk(node):
        if isinstance(node, dict):
            if node.get("kind") == "shell":
                found.append(node)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(win.state.get_panel_layout(sid))
    return found


LOCAL = "New local terminal"
NOTE = f"joining the session's client network: {LENT}"
WAITING = ("Waiting for this session's client network", None)
OVER = "This terminal's network ended with the agent it was opened beside"
PLAIN = "This service started a plain shell — it was closed"
NOT_READY = "This session is not on a client's network — the shell was not started"


def steps():
    global service
    yield from until(lambda: app.get_active_window() is not None)
    win = app.get_active_window()
    win.present()
    store = app.store
    yield from until(lambda: all(store.get_session(sid) is not None for sid in (A, B, C)))
    link = app._service_link
    watch(link)

    def go(sid: str, alone: bool = True):
        win.open_session(store.get_session(sid))
        yield from until(lambda: tab_of(win, sid) is not None and tab_of(win, sid).pty_id is not None)
        if alone:
            yield from until(lambda: shown(win) == [sid])
        yield from until(lambda: runs(tab_of(win, sid).pty_id))
        yield 400  # past the beat after which a page opens unbidden
        return tab_of(win, sid)

    def up(shell):
        yield from until(lambda: shell.pty_id is not None and "$" in on_screen(shell))

    def opened(tab):
        """The chip's button, pressed; the page it opens."""
        before = tab.panel_shells()
        tab._reach_chip.popup()
        yield from until(tab._reach_chip._shell.get_sensitive)
        tab._reach_chip._shell.emit("clicked")
        yield from until(lambda: len(tab.panel_shells()) > len(before))
        new = [shell for shell in tab.panel_shells() if shell not in before]
        return new[0] if new else None

    # -- where one is opened --
    tab = yield from go(A)
    chip = tab._reach_chip
    check("a window on the service's own machine has no chip, and no way in",
          not chip.get_visible() and not tab._shell_offer())
    e2e_service.drop_local(link)
    link.prove_local = lambda: False  # nor does any reconnect, as over ssh
    win.apply_families()
    chip.popup()
    yield from until(chip._shell.get_mapped)
    check("before the session can route, the chip's button is of no use",
          chip._shell.get_mapped() and not chip._shell.get_sensitive() and not tab._shell_offer())
    chip.popdown()
    plain = tab.open_panel_shell()
    yield from up(plain)
    strip = tab._dock._strip_of(plain)
    page = strip.tab_view.get_page(plain)
    check("...and a strip's menu has the local one alone", menu(strip, page) == [LOCAL], menu(strip, page))

    # -- a terminal of this device: nothing lent, and nothing of the session's --
    SPAWNS.clear()
    TOASTS.clear()
    chip.popup()
    yield from until(chip._local.get_mapped)
    check("the chip offers a local terminal with neither box ticked", chip._local.get_sensitive()
          and not chip._net_box.get_active() and not chip._box.get_active())
    chip._local.emit("clicked")
    yield from until(lambda: locals_of(tab) and locals_of(tab)[0]._child_pid)
    mine = locals_of(tab)[0]
    shell_pid = mine._child_pid
    yield from until(lambda: focus(win) == mine.page_title())
    check("...and opens it, with the keyboard", mine.page_title() == "Local 1" and focus(win) == "Local 1", focus(win))
    check("...in this device's home folder",
          os.readlink(f"/proc/{shell_pid}/cwd") == os.path.realpath(GLib.get_home_dir()))
    check("...a child of the window's, not asked of the service",
          stat_of(shell_pid)[1] == str(os.getpid()) and SPAWNS == [], SPAWNS)
    check("the session's terminal tools and its saved layout do not have it",
          mine not in tab.panel_shells() and "local" not in json.dumps(tab.capture_panel_layout()),
          tab.capture_panel_layout())
    strip = tab._dock._strip_of(mine)
    strip._on_setup_menu(strip.tab_view, strip.tab_view.get_page(mine))
    strip.activate_action("strip.new-local-terminal")
    yield from until(lambda: len(locals_of(tab)) == 2 and locals_of(tab)[1]._child_pid)
    second = locals_of(tab)[1]
    second_pid = second._child_pid
    check("a strip's menu opens another", second.page_title() == "Local 2", second.page_title())
    yield 300  # its startup files read
    second.terminal.feed_child(b"exit\n")
    yield from until(lambda: locals_of(tab) == [mine])
    check("exit closes its tab", locals_of(tab) == [mine] and process_gone(second_pid))
    yield from until(lambda: not tab.panel_has_running_command())
    check("at its prompt it is not busy", not tab.panel_has_running_command() and tab.keeps_panel_commands())
    mine.terminal.feed_child(b"sleep 98761\n")
    yield from until(tab.panel_has_running_command)
    check("a command in it is the panel's, and ends with the tab",
          tab.panel_has_running_command() and tab.keeps_shells() and not tab.keeps_panel_commands())
    command = mine._foreground()
    yield from go(B, alone=False)
    yield from until(lambda: TOASTS)
    check("so another session does not put the tab away", sorted(shown(win)) == sorted([A, B])
          and any("a command is running in its terminal panel" in said for said in TOASTS), (shown(win), TOASTS))
    check("...and it runs on", tab_of(win, A) is tab and not process_gone(command))
    kept = win.tab_view.get_page(tab)
    win._detached_pages.add(kept)
    win.tab_view.close_page(kept)
    yield from until(lambda: process_gone(shell_pid) and process_gone(command))
    check("a tab that goes ends it, the command too", process_gone(shell_pid) and process_gone(command))
    win._launch_new_session(REPO, win._default_provider(), None, False)
    yield from until(lambda: win.tab_view.get_selected_page().get_child().is_new_chat)
    screen = win.tab_view.get_selected_page().get_child()
    screen.open_local_terminal()
    yield from until(lambda: locals_of(screen) and locals_of(screen)[0]._child_pid)
    beside = locals_of(screen)[0]._child_pid
    check("one beside a new-chat screen makes it no draft", not screen.new_chat_worthy())
    yield 1200  # past the save a dock change asks for
    tab = yield from go(A)
    chip = tab._reach_chip
    yield from until(lambda: len(tab.panel_shells()) == 1)
    yield from until(lambda: process_gone(beside))
    check("...so none is left when the screen goes, nor the shell",
          process_gone(beside) and win.state.get_new_chat_drafts() == {}, win.state.get_new_chat_drafts())
    check("...and the next tab has the session's shell and not that one",
          locals_of(tab) == [] and len(tab.panel_shells()) == 1, titles(tab))
    TOASTS.clear()
    plain = tab.panel_shells()[0]
    yield from up(plain)
    strip = tab._dock._strip_of(plain)
    page = strip.tab_view.get_page(plain)
    ready(tab)
    holder = hold(tab)
    yield from until(lambda: (chip._event or {}).get("ready") is True)
    check("...nor able to, with no network lent it", not tab._shell_offer() and menu(strip, page) == [LOCAL], chip._event)
    yield from tick(tab)
    yield from until(tab._shell_offer)
    check("lent one, it offers both", tab._shell_offer() and menu(strip, page) == ["New network terminal", LOCAL],
          menu(strip, page))
    tab._dock.close_page(plain)
    yield from until(lambda: listed(A) == [])
    SPAWNS.clear()
    net = yield from opened(tab)
    yield from up(net)

    # -- what it is --
    number = net.number
    title = f"Network {number}"
    check("the button opens one, so titled", titles(tab) == [title] and net.network, titles(tab))
    check("...with the chip's icon", net.page_icon() == reachchip.ICON, net.page_icon())
    check("...asked for in the session's network", [s.get("reach") for s in SPAWNS] == [True], SPAWNS)
    # (Painted once the shell runs, so its prompt can be there first.)
    yield from until(lambda: NOTE in on_screen(net))
    check("...with the note, once", on_screen(net).count(NOTE) == 1, on_screen(net))
    yield from until(lambda: focus(win) == net.page_title())
    check("...and the popover gone, the keyboard in it",
          not chip.get_popover().get_mapped() and focus(win) == net.page_title(), focus(win))
    check("...and nothing over it", banner(net) is None, banner(net))
    tab.toggle_panel("bottom")
    yield from until(lambda: len(tab.panel_shells()) == 2)
    plain = next(s for s in tab.panel_shells() if s is not net)
    yield from up(plain)
    check("Ctrl+J opens an ordinary one", tab._dock.panel_terminal is plain and not plain.network
          and "reach" not in SPAWNS[-1], (titles(tab), SPAWNS[-1]))
    layout = tab.capture_panel_layout()
    saved = json.dumps(layout)
    check("the layout says which is which",
          saved.count('"reach": true') == 1 and tab.panel_shells() and net.page_state()["reach"] is True
          and "reach" not in plain.page_state(), saved)
    strip = tab._dock._strip_of(plain)
    strip._on_setup_menu(strip.tab_view, strip.tab_view.get_page(plain))
    strip.activate_action("strip.new-network-shell")
    yield from until(lambda: len(tab.panel_shells()) == 3)
    third = tab.panel_shells()[-1]
    yield from up(third)
    check("the strip's item opens another", third.network and SPAWNS[-1].get("reach") is True, titles(tab))
    tab._dock.close_page(third)
    yield from until(lambda: len(listed(A)) == 2)

    # -- into another session's panel --
    MainWindow.SINGLE_SESSION_TAB = False
    other_tab = yield from go(B, alone=False)
    theirs = other_tab.open_panel_shell()
    yield from up(theirs)
    TOASTS.clear()
    away, home = other_tab._dock._strip_of(theirs), tab._dock._strip_of(net)
    for moved, told in ((net, ["A network terminal stays with its session"]), (plain, [])):
        home = tab._dock._strip_of(moved)
        if len(home.pages()) == 1:  # the strip has to be there to go back to
            filler = tab._dock.open_shell_page()
            yield from up(filler)
        home.tab_view.transfer_page(home.tab_view.get_page(moved), away.tab_view, 0)
        yield from until(lambda moved=moved: tab._dock._strip_of(moved) is not None, 3)
        check(f"{moved.page_title()} goes back from another session's panel, {'with' if told else 'without'} a word",
              tab._dock._strip_of(moved) is not None and moved not in away.pages() and TOASTS == told,
              (titles(tab), TOASTS))
        TOASTS.clear()
    MainWindow.SINGLE_SESSION_TAB = True
    for shell in list(other_tab.panel_shells()):
        other_tab._dock.close_page(shell)
    tab = yield from go(A)
    for shell in tab.panel_shells():
        if shell not in (net, plain):
            tab._dock.close_page(shell)
    yield from until(lambda: len(listed(A)) == 2)

    # -- its network's end --
    ends(holder)
    yield from until(lambda: net.network_ended, 6)
    check("its network over, it says so", f"{title} (ended)" in titles(tab) and banner(net) == (OVER, "Open New"),
          (titles(tab), banner(net)))
    check("...and runs on", alive(net.pty_id))
    # What the agent's terminal tools make of it.
    tools, here = app.tool_client, (win, tab)
    order = [shell.number for shell in tab.panel_shells()]
    check("(the ended one is the first the tools see)", order == [net.number, plain.number], order)
    got = tools.run_in_terminal(here, {"command": "echo PI''CKED"})
    yield from until(lambda: "PICKED" in on_screen(plain) and not plain.has_running_command())
    check("run_in_terminal passes over it for an ordinary one",
          got == (True, f"Running in Terminal {plain.number}.") and "PICKED" not in on_screen(net), got)
    ok, text = tools.read_terminal(here, {})
    check("read_terminal names both kinds", ok and f"── Ended network terminal {net.number} (idle) ──" in text
          and f"── Terminal {plain.number} (idle) ──" in text, text)
    plain.run_command(f"sleep 86470.{os.getpid()}")
    yield from until(plain.has_running_command)
    got = tools.run_in_terminal(here, {"command": "true"})
    extra = next((s for s in tab.panel_shells() if s not in (net, plain)), None)
    check("...and with no other idle, it opens one", extra is not None and not extra.network
          and got == (True, f"Running in new Terminal {extra.number}."), (got, titles(tab)))
    yield from up(extra)
    got = tools.run_in_terminal(here, {"command": "echo NA''MED", "terminal": net.number})
    yield from until(lambda: "NAMED" in on_screen(net) and not net.has_running_command())
    check("...named by its number, it is typed into", "NAMED" in on_screen(net)
          and got == (True, f"Running in Ended network terminal {net.number}."), got)
    plain._write(b"\x03")
    yield from until(lambda: not plain.has_running_command() and not extra.has_running_command())
    tab._dock.close_page(extra)
    yield from until(lambda: len(listed(A)) == 2)
    ready(tab, False)
    yield from until(lambda: banner(net) == (OVER, None))
    check("...with no Open New while none can be opened", banner(net) == (OVER, None), banner(net))
    ready(tab)
    holder = hold(tab)
    yield from until(lambda: banner(net) == (OVER, "Open New"))
    elsewhere = f"{E2E}/dev/elsewhere"
    os.makedirs(elsewhere, exist_ok=True)
    net.run_command(f"cd {elsewhere}; echo THE''RE")
    yield from until(lambda: "THERE" in on_screen(net) and not net.has_running_command())
    old, old_pty = net, net.pty_id
    old._frame.network_banner.emit("button-clicked")
    yield from until(lambda: old not in tab.panel_shells() and not alive(old_pty))
    net = only(s for s in tab.panel_shells() if s.network)
    yield from up(net)
    check("Open New opens another in its place and closes the idle one",
          not alive(old_pty) and not net.network_ended and len(tab.panel_shells()) == 2, titles(tab))
    yield from until(lambda: focus(win) == net.page_title())
    check("...where the old one was, with the keyboard",
          net.started_cwd == elsewhere and focus(win) == net.page_title(), (net.started_cwd, focus(win)))
    net.run_command(f"sleep 86471.{os.getpid()}")
    yield from until(net.has_running_command)
    ends(holder)
    yield from until(lambda: net.network_ended, 6)
    holder = hold(tab)
    busy = net
    busy._frame.network_banner.emit("button-clicked")
    yield from until(lambda: len(tab.panel_shells()) == 3)
    yield 400
    check("...and keeps one that runs a command, asking nothing", busy in tab.panel_shells() and runs(busy.pty_id)
          and win.get_visible_dialog() is None, titles(tab))
    net = only(s for s in tab.panel_shells() if s.network and s is not busy)
    yield from up(net)
    busy._write(b"\x03")
    yield from until(lambda: not runs(busy.pty_id))
    tab._dock.close_page(busy)
    yield from until(lambda: len(listed(A)) == 2)

    # -- no plain shell in its place --
    ends(holder)
    yield from until(lambda: net.network_ended, 6)
    before = listed(A)
    refused = yield from opened(tab)
    yield from until(lambda: banner(refused) == WAITING and NOT_READY in on_screen(refused).replace("\n", ""))
    ordinal = refused.hist
    check("refused, the page says why", NOT_READY in on_screen(refused).replace("\n", ""), on_screen(refused))
    check("...and waits, a Network terminal still", banner(refused) == WAITING and refused.network, banner(refused))
    check("...with no shell, plain or other", refused.pty_id is None and listed(A) == before, (listed(A), before))
    refused.retry_reach()
    yield 200
    check("asked again it is the same page, with the same number",
          (refused.hist, refused.pty_id, listed(A)) == (ordinal, None, before), (refused.hist, listed(A)))
    count = len(SPAWNS)
    chip.on_reach_event(dict(chip._event))
    tab._sync_network_shells()
    yield 200
    check("a word that changes nothing asks for nothing", len(SPAWNS) == count, SPAWNS[count:])
    holder = hold(tab)
    # Shown again: behind another tab of its strip, then in front.
    strip = tab._dock._strip_of(refused)
    beside = next((p for p in strip.pages() if p is not refused), None)
    if beside is None:
        tab._reach_chip.popup()  # nothing beside it: who serves moves instead
        ready(tab, False)
        yield 300
        ready(tab)
    else:
        strip.select_widget(beside)
        yield 200
        strip.select_widget(refused)
    yield from until(lambda: refused.pty_id is not None)
    check("shown again once there is a network, it starts",
          refused.pty_id is not None and refused.hist == ordinal and banner(refused) is None
          and (refused.pty_id, ordinal) in listed(A), (refused.pty_id, refused.hist, listed(A), banner(refused)))
    yield from until(lambda: NOTE in on_screen(refused))
    check("...the refusal gone from it", NOT_READY not in on_screen(refused), on_screen(refused))
    tab._dock.close_page(refused)
    yield from until(lambda: listed(A) == before)
    PLAINLY.append(True)
    tricked = yield from opened(tab)
    yield from until(lambda: PLAIN in on_screen(tricked).replace("\n", ""))
    PLAINLY.clear()
    yield from until(lambda: listed(A) == before)
    check("a plain shell started in its place is closed, and the page says so",
          PLAIN in on_screen(tricked).replace("\n", "") and listed(A) == before and tricked.pty_id is None,
          (on_screen(tricked), listed(A), tricked.pty_id))
    check("...binding nothing to Ctrl+J, and asked for no second time",
          tab._dock.panel_terminal is plain and banner(tricked) is None and not tricked._waiting)
    count = len(SPAWNS)
    ready(tab, False)
    yield 200
    ready(tab)
    yield from until(tab._shell_offer)
    yield 200
    check("...whatever moves", len(SPAWNS) == count, SPAWNS[count:])
    tab._dock.close_page(tricked)
    UNREADABLE.append(True)
    dead = yield from opened(tab)
    UNREADABLE.clear()
    plain.run_command(f"sleep 86474.{os.getpid()}")
    net.run_command(f"sleep 86475.{os.getpid()}")
    yield from until(lambda: plain.has_running_command() and net.has_running_command())
    got = tools.run_in_terminal(here, {"command": "true"})
    extra = next((s for s in tab.panel_shells() if s not in (net, plain, dead)), None)
    check("a Network terminal no shell came to is not started for the agent's next command",
          dead.network and dead.spawn_refused and dead.pty_id is None and extra is not None and not extra.network
          and got == (True, f"Running in new Terminal {extra.number}."), (got, titles(tab), dead.pty_id))
    for shell in (plain, net):
        shell._write(b"\x03")
    yield from until(lambda: not any(s.has_running_command() for s in (plain, net, extra)))
    for page in (dead, extra):
        tab._dock.close_page(page)
    yield from until(lambda: listed(A) == before)
    old = net
    old._frame.network_banner.emit("button-clicked")
    yield from until(lambda: old not in tab.panel_shells())
    net = only(s for s in tab.panel_shells() if s.network)
    yield from up(net)

    # -- a launcher that fails --
    fails = "collins: could not join the session's client network"
    e2e_service.update_stubs(reach_join_plain=["/bin/bash", "-c", f"sleep 0.5; echo \"{fails}\"; read; exit 69"])
    failed = yield from opened(tab)
    yield from until(lambda: fails in on_screen(failed).replace("\n", ""))
    e2e_service.update_stubs(reach_join_plain=True)
    text = on_screen(failed)
    check("a launcher that fails says why under the note, in a Network terminal",
          failed.network and NOTE in text and fails in text and text.index(NOTE) < text.index(fails), text)
    left = failed.pty_id
    failed._write(b"\r")
    yield from until(lambda: failed not in tab.panel_shells())
    check("...which Enter closes", failed not in tab.panel_shells() and not alive(left), titles(tab))
    check("...leaving nothing in the layout", json.dumps(tab.capture_panel_layout()).count('"reach": true') == 1)

    # -- away and back --
    net.run_command(f"echo MA''RK; sleep 86472.{os.getpid()}")
    yield from until(lambda: runs(net.pty_id) and "MARK" in on_screen(net))
    pty, was = net.pty_id, place(tab, net)
    TOASTS.clear()
    yield from go(B)
    check("the tab goes with a command in it, with nothing said", shown(win) == [B] and TOASTS == [] and runs(pty),
          (shown(win), TOASTS))
    count = len(SPAWNS)

    def returned(what: str, over: bool = False, count: int = count):
        tab = yield from go(A)
        net = next((s for s in tab.panel_shells() if s.pty_id == pty), None)
        yield from until(lambda: net is not None and "MARK" in on_screen(net))
        words = f"Network {net.number if net is not None else 0}" + (" (ended)" if over else "")
        check(f"back, {what}: the same shell in the same page", net is not None and place(tab, net) == was
              and words in titles(tab), (titles(tab), listed(A)))
        text = on_screen(net)
        check("...its note there once, and no history painted",
              text.count(NOTE) == 1 and "restored panel history" not in text, text)
        check("...with nothing asked for", len(SPAWNS) == count, SPAWNS[count:])
        return tab, net

    tab, net = yield from returned("the network as it was")
    check("...and nothing over it, the keyboard with the agent",
          banner(net) is None and focus(win) == "the agent", (banner(net), focus(win)))
    yield from tick(tab, False)
    yield from go(B)
    e2e_service.core_call("debug_reach_forwarder", store.pty_for(A), False)
    tab, net = yield from returned("the network taken back")
    check("...and nothing over it, since it is in the network yet", banner(net) is None and not tab._shell_offer(),
          banner(net))
    yield from go(B)
    ends(holder)
    yield 2600  # the service looks every 2 s
    tab, net = yield from returned("the network over", over=True)
    check("...the banner over it, with no way to another", banner(net) == (OVER, None), banner(net))
    ready(tab)
    holder = hold(tab)
    yield from tick(tab)
    yield from until(lambda: banner(net) == (OVER, "Open New"))
    check("...until there is one", banner(net) == (OVER, "Open New"), banner(net))

    # -- what the service says of a shell --
    for shell in tab.panel_shells():
        shell._write(b"\x03")
        yield from until(lambda shell=shell: not shell.has_running_command())
        tab._dock.close_page(shell)
    yield from until(lambda: listed(A) == [])
    handle = tab.session.handle
    yield from go(B)
    other = SocketLink(api_server.socket_path(os.environ["COLLINS_APP_ID"]),
                       app_id=os.environ["COLLINS_APP_ID"], device="another")
    other.connect()
    theirs = other.pty_client(lambda *_a: None, lambda *_a: None)
    size = {"cols": 90, "rows": 20}
    spawned = theirs.request({"t": "spawn", "kind": "shell", "cwd": REPO, "handle": handle,
                               "reach": True, **size})
    check("another client opens a Network terminal in A", spawned.get("reach") == "joined", spawned)
    tab = yield from go(A)
    yield from until(lambda: tab.panel_shells())
    net = tab.panel_shells()[0]
    check("it is one here too, without the keyboard",
          net.pty_id == spawned["pty"] and net.network and titles(tab) == [net.page_title()]
          and net.page_title().startswith("Network ") and focus(win) == "the agent",
          (titles(tab), focus(win)))
    check("...and not Ctrl+J's", tab._dock.panel_terminal is None, tab._dock.panel_terminal)
    yield from go(B)
    check("...saved as one", [p.get("reach") for p in pages(win, A)] == [True], pages(win, A))
    theirs.request({"t": "close", "pty": spawned["pty"], "mode": "kill"})
    yield from until(lambda: listed(A) == [])
    ordinary = theirs.request({"t": "spawn", "kind": "shell", "cwd": REPO, "history": A,
                               "ordinal": spawned["ordinal"], **size})
    check("an ordinary shell has its number now", ordinary["ordinal"] == spawned["ordinal"], ordinary)
    tab = yield from go(A)
    yield from until(lambda: tab.panel_shells() and tab.panel_shells()[0].pty_id is not None)
    shell = tab.panel_shells()[0]
    check("a saved one whose number an ordinary shell has is an ordinary terminal",
          len(tab.panel_shells()) == 1 and shell.pty_id == ordinary["pty"] and not shell.network
          and shell.page_title().startswith("Terminal ") and shell.page_icon() is None, titles(tab))
    # The attach has the last word, over what the page was built as.
    yield from go(B)
    joined = theirs.request({"t": "spawn", "kind": "shell", "cwd": REPO, "handle": handle, "reach": True, **size})
    find = type(tab).find_live_shells

    def told_wrong(tab):
        find(tab)
        for entry in tab._live_shells:
            entry.update(reach=None if entry.get("reach") else "joined")

    type(tab).find_live_shells = told_wrong
    tab = yield from go(A)
    type(tab).find_live_shells = find
    yield from until(lambda: len(tab.panel_shells()) == 2 and all(s.pty_id for s in tab.panel_shells()))
    kinds = {s.pty_id: (s.network, s.page_title().split()[0], "reach" in s.page_state()) for s in tab.panel_shells()}
    check("built as the other kind, each is what the service says it is",
          kinds == {ordinary["pty"]: (False, "Terminal", False), joined["pty"]: (True, "Network", True)}, kinds)
    check("...and so are their tabs", sorted(titles(tab)) == sorted(s.page_title() for s in tab.panel_shells()),
          titles(tab))
    for shell in tab.panel_shells():
        tab._dock.close_page(shell)
    yield from until(lambda: listed(A) == [])

    # -- saved, its shell gone --
    net = yield from opened(tab)
    yield from up(net)
    net.run_command("echo KE''PT")
    yield from until(lambda: "KEPT" in on_screen(net))
    pty, ordinal = net.pty_id, net.hist
    yield from go(B)
    win._stop_session(A)
    yield from until(lambda: store.pty_for(A) is None and not alive(pty))
    check("stopped from its row, the session takes it along", store.pty_for(A) is None and not alive(pty), listed(A))
    count = len(SPAWNS)
    tab = yield from go(A)
    yield from until(lambda: tab.panel_shells())
    net = tab.panel_shells()[0]
    yield from until(lambda: banner(net) == WAITING)
    check("opened again, it waits for the network, with its history",
          net.network and banner(net) == WAITING and on_screen(net).count("KEPT") >= 1 and net.pty_id is None
          and listed(A) == [], (banner(net), on_screen(net), listed(A)))
    check("...and asks for no shell", len(SPAWNS) == count, SPAWNS[count:])
    kept = on_screen(net).count("KEPT")
    yield from go(B)
    check("put away as it waits, it keeps its place and its history",
          [(p["hist"], p.get("reach")) for p in pages(win, A)] == [(ordinal, True)]
          and history(A, ordinal).count("KEPT") == kept, (pages(win, A), history(A, ordinal)))
    tab = yield from go(A)
    net = tab.panel_shells()[0]
    ready(tab)
    holder = hold(tab)
    yield from tick(tab)
    yield from until(lambda: net.pty_id is not None and NOTE in on_screen(net))
    check("with a network it starts by itself, under its number",
          net.network and listed(A) == [(net.pty_id, ordinal)] and banner(net) is None, (listed(A), banner(net)))
    check("...its history painted once", on_screen(net).count("KEPT") == kept
          and on_screen(net).count("restored panel history") == 1, on_screen(net))

    # -- a service that starts none --
    def restarted(stubs, dropped: bool):
        global service
        e2e_service.stop_service(service)
        yield from until(lambda: app._connection.state != CONNECTED)
        service = e2e_service.start_service(stubs=stubs)
        up = yield from until(lambda: app._connection.state == CONNECTED
                              and apilink.has(protocol.CAP_REACH_SHELL) is not dropped, 30)
        check("the service is back" + (", and starts no such shell" if dropped else ""), up)
        yield 300

    pty = net.pty_id
    gone = tab._dock.open_shell_page(reach=True)
    yield from up(gone)
    gone_hist = gone.hist
    yield from go(B)
    record = win.state.get_panel_layout(A)
    check("two are saved", [p.get("reach") for p in pages(win, A)] == [True, True], record)
    call({"t": "close", "pty": gone_pty(A, gone_hist), "mode": "kill"})
    yield from until(lambda: listed(A) == [(pty, ordinal)])
    other.close()
    yield from restarted({**STUBS, "caps_drop": [protocol.CAP_REACH_SHELL]}, dropped=True)
    tab = yield from go(A)
    chip = tab._reach_chip
    net = next((s for s in tab.panel_shells() if s.pty_id == pty), None)
    check("there, the one that runs is shown for what it is, and the other left out",
          net is not None and net.network and len(tab.panel_shells()) == 1, titles(tab))
    ready(tab)
    chip.popup()
    yield 200
    strip = tab._dock._strip_of(net)
    check("...with no way to another", not chip._shell.get_visible()
          and menu(strip, strip.tab_view.get_page(net)) == [LOCAL], menu(strip, strip.tab_view.get_page(net)))
    chip.popdown()
    ends(holder)
    yield from until(lambda: net.network_ended, 6)
    check("...nor over it once its network ends", banner(net) == (OVER, None), banner(net))
    yield from go(B)
    check("...the record as it was", win.state.get_panel_layout(A) == record, win.state.get_panel_layout(A))
    yield from restarted(STUBS, dropped=False)
    tab = yield from go(A)
    yield from until(lambda: len(tab.panel_shells()) == 2)
    waits = next((s for s in tab.panel_shells() if s.pty_id is None), None)
    check("a service that starts one has it back, waiting",
          waits is not None and waits.network and waits.hist == gone_hist and len(tab.panel_shells()) == 2, titles(tab))

    # -- on the service's own machine --
    yield from go(B)
    link = app._service_link
    link.call({"t": "debug.local", "local": True})
    link.local = True
    win.apply_families()
    # A list the service would not give says nothing of the one that runs.
    asked, call_through = [], link.call

    def unlisted(message, *args, **kwargs):
        if message.get("t") == "panel.list":
            asked.append(message)
            raise protocol.RequestRefused("failed", "no list today")
        return call_through(message, *args, **kwargs)

    link.call = unlisted
    tab = yield from go(A)
    link.call = call_through
    check("a window there that could not read the list has both, waiting", len(asked) == 1
          and [(s.network, s.pty_id) for s in tab.panel_shells()] == [(True, None)] * 2, (asked, titles(tab)))
    yield from go(B)
    check("...and drops neither from the layout", sorted(p["hist"] for p in pages(win, A)) == sorted([ordinal, gone_hist])
          and listed(A) == [(pty, ordinal)], (pages(win, A), listed(A)))
    tab = yield from go(A)
    net = tab.panel_shells()[0] if tab.panel_shells() else None
    check("a window there shows the one that runs, and drops the other",
          [s.pty_id for s in tab.panel_shells()] == [pty] and net.network and banner(net) == (OVER, None),
          (titles(tab), net and banner(net)))
    check("...with no chip and no way to another", not tab._reach_chip.get_visible() and not tab._shell_offer())
    yield from go(B)
    check("...for good", [p["hist"] for p in pages(win, A)] == [ordinal], pages(win, A))


def only(found):
    """The one there is, else None: a `next` in the steps' generator would end it."""
    return next(iter(found), None)


def gone_pty(sid: str, ordinal: int) -> int:
    return next(pty for pty, hist in listed(sid) if hist == ordinal)


gen = steps()


def step() -> bool:
    try:
        delay = next(gen)
    except StopIteration:
        app.quit()
        return GLib.SOURCE_REMOVE
    except Exception as exc:
        import traceback

        traceback.print_exc()
        check("the script ran to its end", False, exc)
        app.quit()
        return GLib.SOURCE_REMOVE
    GLib.timeout_add(delay, step)
    return GLib.SOURCE_REMOVE


GLib.timeout_add(250, step)
app.run([])
print(f"\n{PASSED} passed, {FAILED} failed")
sys.exit(1 if FAILED or not PASSED else 0)
