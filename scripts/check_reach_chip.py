#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""End-to-end check for the footer's Client access chip and its two boxes.

A window on a real service, with a session of a stand-in `claude`:

- **who sees the chip**: nobody on the service's own machine; a window over
  ssh (`e2e_service.drop_local`) does, unless the service lists no `reach` in
  its hello; with no `reach-exec` there its popover has no Commands box;
- **what it says**: its three label states, and a popover with two switches;
- **the switch**: every offer that leaves the window is read off the link.
  Ticked it is `exec: true` and the service's `reach` event comes back naming
  this device; unticked `exec: false`, and what was running here ends;
- **the log**: a command the service opens is a row, `running` and then its
  exit status;
- **what is lent outlives the tab** (client-reach spec D29) and nothing else:
  a session whose tab detached keeps its grant and its running command, its
  sidebar row says so with a mark and offers *Stop Client Access*, and its next
  tab finds the box ticked; a tab that closes takes the grant with it, and
  after a reconnect no box is ticked, no row marked and the service is told so
  (D3), for a session with a tab and for one without;
- **a tick on the new-chat screen** is the session's that Send starts, before
  its first prompt is typed, and goes with a lost connection;
- **Network** (`network`): out of reach on a service that cannot launch a
  session able to route (with its reason), in a session that was not launched so
  (with *Restart to enable*), and on a device with no network. In one that is on
  its way it says so and offers no restart, in the tab that launched it as in one
  that attaches meanwhile, until the service says how that ended. Ticked it is an
  offer of the networks the popover named, a list applied in Preferences is
  offered at once, and the new-chat screen's tick asks for a session able to
  route. Left on, it is lent again after a reconnect, for a session with no tab
  as well while it runs on, and once a tab opens it when it was started again;
  not after the row's stop, nor after an archive, an Undo and a resume. A box
  that is ticked can be unticked wherever it could not be ticked;
- **another client's offer** shows as "Served by" with its name;
- **Preferences**: *Client network for new sessions* takes no choice on a
  service without pasta, with the service's reason under it, and keeps the value
  it has; on one that says it can, it takes one.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_reach_chip.py
"""

import atexit
import json
import os
import shutil
import sys
import tempfile
import threading
import time

E2E = tempfile.mkdtemp(prefix="collins-reachchip-")
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())
atexit.register(shutil.rmtree, E2E, True)

os.environ["SHELL"] = "/bin/bash"
os.environ["COLLINS_DEBUG_API"] = "1"
os.environ["COLLINS_APP_ID"] = f"com.episode6.Collins.E2E.{RUN}"
os.environ["COLLINS_PROJECTS_DIR"] = f"{E2E}/projects"
os.environ["COLLINS_CLAUDE_CONFIG"] = f"{E2E}/claude.json"
os.environ["COLLINS_CHATS_DIR"] = f"{E2E}/chats"
os.environ["COLLINS_SANDBOX_ROOT"] = f"{E2E}/sbx"
os.environ["COLLINS_PTY_STATE_DIR"] = f"{E2E}/pty"
os.environ["COLLINS_UPLOADS_DIR"] = f"{E2E}/uploads"
os.environ["XDG_CONFIG_HOME"] = f"{E2E}/config"
os.environ["XDG_STATE_HOME"] = f"{E2E}/state"
os.environ["XDG_CACHE_HOME"] = f"{E2E}/cache"
os.environ.pop("COLLINS_KEEPER", None)
os.environ["COLLINS_PASTA"] = f"{E2E}/no-pasta"  # no session here is launched able to route

PROJECT = f"{E2E}/dev/alpha"
for path in (f"{E2E}/projects", f"{E2E}/chats", f"{E2E}/bin", f"{E2E}/config/collins", PROJECT):
    os.makedirs(path, exist_ok=True)
with open(f"{E2E}/claude.json", "w", encoding="utf-8") as fh:
    fh.write("{}")
with open(f"{E2E}/config/collins/state.json", "w", encoding="utf-8") as fh:
    settings = {
        "welcome_seen": True,
        "gh_welcome_dismissed": True,
        "title_model": "none",
        "reach_new_sessions": True,  # a stored choice the insensitive row must show and keep
    }
    json.dump({"settings": settings}, fh)

# The stand-in: the CLI's box and what is typed into it, a transcript so the row
# resolves, and Ctrl+C to leave by. It draws what it is sent as the CLI does: the
# service says a first prompt is in once the screen has settled after it.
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
encoded = "".join(c if c.isalnum() else "-" for c in cwd)
folder = os.path.join(os.environ["COLLINS_PROJECTS_DIR"], encoded)
os.makedirs(folder, exist_ok=True)
if "--resume" not in sys.argv:
    sid = str(uuid.uuid4())
    if "--session-id" in sys.argv:
        sid = sys.argv[sys.argv.index("--session-id") + 1]
    now = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
    with open(os.path.join(folder, sid + ".jsonl"), "w") as fh:
        fh.write(json.dumps({"type": "user", "cwd": cwd, "sessionId": sid, "timestamp": now,
                             "message": {"role": "user", "content": "a session"}}) + "\n")
tty.setraw(0)
text = ""
while True:
    sys.stdout.write("\r\x1b[K\u276f\u00a0" + text)
    sys.stdout.flush()
    chunk = os.read(0, 4096)
    if not chunk or b"\x03" in chunk:
        break
    for char in chunk.decode("utf-8", "replace"):
        if char == "\r":
            text = ""
            sys.stdout.write("\r\n")
        elif char.isprintable():
            text += char
"""
SHIM = f"{E2E}/bin/claude"
with open(SHIM, "w", encoding="utf-8") as fh:
    fh.write(_SHIM)
os.chmod(SHIM, 0o755)
os.environ["PATH"] = f"{E2E}/bin:{os.environ['PATH']}"

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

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
    time.sleep(280)
    print("timed out", file=sys.stderr)
    e2e_service._stop_all()
    os._exit(3)


threading.Thread(target=watchdog, daemon=True).start()

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Vte", "3.91")
from gi.repository import Gio, GLib, Gtk  # noqa: E402

from collins import apilink, i18n, reachchip, reachclient, reachroutes, reachstatus, trust  # noqa: E402
from collins.api import protocol  # noqa: E402
from collins.api import server as api_server  # noqa: E402
from collins.api.client import SocketLink  # noqa: E402
from collins.apilink import RequestRefused  # noqa: E402
from collins.app import App  # noqa: E402
from collins.connection import CONNECTED  # noqa: E402
from collins.prefs import PreferencesDialog  # noqa: E402
from collins.state import AppState  # noqa: E402

# This device is on no network, whichever machine runs the check.
reachroutes.detect_routes = lambda: []
i18n.init(AppState().get_setting("language"))
trust.trust_dir(PROJECT)
STUBS = {"pins_callers": True}  # commands allowed on any kernel
service = e2e_service.start_service(stubs=STUBS)
app = App()

OTHER_DEVICE = "the-laptop"
STOP = "Stop Client Access"
_naps = iter(range(1, 1000))
offers: list[dict] = []  # every `reach.offer` this window sent, in order


def wait(predicate, seconds: float = 15.0):
    """Wait, in a `yield from`, for *predicate*; its last word. One that runs
    out fails the check by its line: what it waited for never comes true, or
    the check after it is about something else."""
    line = sys._getframe(1).f_lineno
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        yield 50
    ok = bool(predicate())
    check(f"the wait at line {line} is over within {seconds:.0f} s", ok)
    return ok


def watch_offers(link) -> None:
    real = link.send_event

    def send_event(message):
        if message.get("t") == "reach.offer":
            offers.append(message)
        real(message)

    link.send_event = send_event


def last_offer(pty: int) -> dict:
    mine = [offer for offer in offers if offer["pty"] == pty]
    return mine[-1] if mine else {}


def children(widget) -> list:
    found, child = [], widget.get_first_child()
    while child is not None:
        found.append(child)
        found.extend(children(child))
        child = child.get_next_sibling()
    return found


def said(chip) -> list[str]:
    """Every line of the popover a person can read now."""
    return [w.get_text() for w in children(chip._content) if isinstance(w, Gtk.Label) and w.get_mapped()]


def nap() -> list[str]:
    """A `sleep` of a minute nothing else on the machine runs."""
    return ["sleep", f"60.{os.getpid()}{next(_naps):03}"]


def running(argv: list[str]) -> bool:
    """Whether *argv* runs (a zombie nobody reaps has ended)."""
    want = [word.encode() for word in argv]
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/cmdline", "rb") as fh:
                found = fh.read().split(b"\0")[:-1]
            with open(f"/proc/{name}/stat", encoding="utf-8", errors="replace") as fh:
                state = fh.read().rpartition(")")[2].split()[0]
        except (OSError, IndexError):
            continue
        if found == want and state != "Z":
            return True
    return False


def tabs_of(win) -> list:
    return [win.tab_view.get_nth_page(i).get_child() for i in range(win.tab_view.get_n_pages())]


def page_of(win, tab):
    pages = (win.tab_view.get_nth_page(i) for i in range(win.tab_view.get_n_pages()))
    return next(page for page in pages if page.get_child() is tab)


def tick(chip, on: bool) -> None:
    """The person moves the Commands switch."""
    assert chip._box.get_active() is not on
    chip._box.emit("activate")


def tick_net(chip, on: bool) -> None:
    """The person moves the Network switch."""
    assert chip._net_box.get_active() is not on
    chip._net_box.emit("activate")


def net_box(chip) -> tuple[bool, bool, str, bool]:
    """How the Network box stands: ticked, movable, its caption, and whether
    *Restart to enable* is under it."""
    return (
        chip._net_box.get_active(),
        chip._net_box.get_sensitive(),
        chip._net_caption.get_text() if chip._net_caption.get_visible() else "",
        chip._restart.get_visible(),
    )


STARTING = "This session is still starting"


def grace(seconds: int) -> None:
    """How long the service waits, from now on, for a session's forwarder. A
    long one holds a session at `starting` however slow the machine is."""
    e2e_service.core_call("debug_patch", "collins.service.reach", "READY_GRACE_S", seconds)


def heard(chip) -> list[tuple[str, bool]]:
    """How the Network box stood after each step of the session's from here on,
    as the chip hears of it: "ready" or the event's reason, and whether a
    restart was offered. "asked" is the service's yes to a restart."""
    steps, on_event, on_restarting = [], chip.on_reach_event, chip._on_restarting

    def note(word: str) -> None:
        if not steps or steps[-1] != (word, net_box(chip)[3]):
            steps.append((word, net_box(chip)[3]))

    def on_reach_event(event) -> None:
        on_event(event)
        note("ready" if event.get("ready") else event.get("reason"))

    def asked(pty) -> None:
        on_restarting(pty)
        note("asked")

    chip.on_reach_event, chip._on_restarting = on_reach_event, asked
    return steps


def listed(win, text: str) -> None:
    """The *Networks* list, as the person applies it in Preferences."""
    row = PreferencesDialog(win.state, lambda: None)._networks_row
    row.set_text(text)
    row.emit("apply")


def left_on() -> dict:
    """What this device's own file has of the sessions it lends its network."""
    return dict(AppState().ui.service(app.state.service_id)["reach_net"])


def filed(pty: int) -> dict:
    """One of those: on that pty, over the connection to this computer."""
    return {"net": True, "pty": pty, "via": ["", "", ""]}


def event_says(chip, exec_: bool, device: str | None = None) -> bool:
    event = chip._event or {}
    return event.get("exec") is exec_ and (device is None or event.get("device") == device)


def lent(pty: int) -> bool:
    return app.reach_client.state(pty)["exec"]


def mark_of(win, sid: str):
    """The client access mark on *sid*'s sidebar row."""
    return win.sidebar._rows[sid]._lent_mark


def marked(win, sid: str) -> bool:
    """Whether *sid* has a row, which a new session gets a moment later, and
    the row its mark."""
    return sid in win.sidebar._rows and mark_of(win, sid).get_visible()


def row_menu(win, sid: str) -> dict[str, tuple]:
    """What a right-click on *sid*'s row offers: label -> (action, target)."""
    caught = []
    win.sidebar._popup_menu = lambda menu, *_a: caught.append(menu)
    try:
        win.sidebar.show_row_menu(win.sidebar._rows[sid], 0, 0)
    finally:
        del win.sidebar._popup_menu
    found = {}

    def walk(menu) -> None:
        for i in range(menu.get_n_items()):
            for link in (Gio.MENU_LINK_SECTION, Gio.MENU_LINK_SUBMENU):
                if (inner := menu.get_item_link(i, link)) is not None:
                    walk(inner)
            words = [menu.get_item_attribute_value(i, name) for name in ("label", "action", "target")]
            if words[0] is not None and words[1] is not None:
                found[words[0].unpack()] = (words[1].unpack(), words[2])

    walk(caught[0])
    return found


def tray_lines() -> list[str]:
    return [entry.label for entry in app.tray_view().menu if "access" in entry.label]


def started(win):
    """A session in the tab in front, at its box and with its id. What the
    window showed is put away, as a switch does."""
    tab = win.start_background_session(PROJECT)
    tab.feed_child_text("\x7f")  # used, or it is given no transcript
    win.tab_view.set_selected_page(page_of(win, tab))
    yield from wait(lambda: tab.pty_id and tab.takes_prompt() and tab.session_id)
    return tab


def opened(win, sid: str, pty: int):
    """The tab on running session *sid*, whose pty is *pty*."""
    win.open_session(win.store.get_session(sid))
    yield from wait(lambda: win._page_for(sid) is not None and win._page_for(sid).get_child().pty_id == pty)
    return win._page_for(sid).get_child()


def resumed(win, sid: str):
    """The tab on session *sid*, which is not running, started again."""
    win.open_session(win.store.get_session(sid))
    yield from wait(lambda: win._page_for(sid) is not None)
    tab = win._page_for(sid).get_child()
    yield from wait(lambda: tab.pty_id and tab.takes_prompt() and win.store.pty_for(sid) == tab.pty_id)
    return tab


def put_away(win, elsewhere):
    """Archived or trashed, a session is stopped, and what it was lent goes
    with it, a tab open on it or not. One a person opens from the shown archive
    runs while archived, and is lent something for as long as a row or a tab
    still shows it (D33). *elsewhere* is another client's link."""
    device = app._service_link.device
    commands = app.reach_client

    def lending(tab):
        tick(tab._reach_chip, True)
        yield from wait(lambda: event_says(tab._reach_chip, True, device))
        yield from wait(lambda: marked(win, tab.session_id))
        return tab.session_id, tab.pty_id

    def remembered(tab):
        """*tab*'s session left its network too, which is written down."""
        e2e_service.core_call("debug_reach_forwarder", tab.pty_id, True)
        tab._reach_chip.popup()  # which has the networks read
        yield from wait(lambda: net_box(tab._reach_chip)[1])
        tick_net(tab._reach_chip, True)
        tab._reach_chip.popdown()
        yield from wait(lambda: tab.session_id in left_on())
        check("its network is left on as well", tab.session_id in left_on(), (left_on(), net_box(tab._reach_chip)))

    def over(pty):
        yield from wait(lambda: pty not in win.store.agent_ptys() and commands.lent() == {})
        return pty not in win.store.agent_ptys() and commands.lent() == {}

    tab = yield from started(win)
    sid, pty = yield from lending(tab)
    asleep = nap()
    e2e_service.core_call("debug_reach_open_exec", pty, asleep)
    yield from wait(lambda: running(asleep))
    other = yield from started(win)
    yield from wait(lambda: tabs_of(win) == [other])
    check("a session with no tab is lent, a command running", lent(pty) and running(asleep) and marked(win, sid))
    win.archive_session(sid)
    ended = yield from over(pty)
    check("archived, it is stopped and lent nothing", ended, (commands.lent(), win.store.agent_ptys()))
    yield from wait(lambda: sid not in win.store.row_ids())
    check("…with no row for it", sid not in win.store.row_ids())
    ended = yield from wait(lambda: not running(asleep), reachclient.REACH_KILL_S + 2)
    check("…its command ended", ended)
    yield from wait(lambda: tray_lines() == [])
    check("…and the status icon's line gone", tray_lines() == [], tray_lines())
    win._undo_archive_now()
    yield from wait(lambda: sid in win.sidebar._rows)
    yield 500
    check("Undo brings its row back, and not the access", sid in win.sidebar._rows and not marked(win, sid))
    check("…nor any record of it", commands.lent() == {} and STOP not in row_menu(win, sid), commands.lent())

    # Opened from the shown archive, it runs while archived: its tab says what
    # it is lent, then its row, until the archive is hidden again.
    win.store.set_show_archived(True)
    win.archive_session(sid)
    yield from wait(lambda: win.store.state.is_archived(sid) and win.store.row_out_of_sight(sid))
    tab = yield from resumed(win, sid)
    pty = tab.pty_id
    yield from lending(tab)
    other = yield from started(win)
    yield from wait(lambda: tabs_of(win) == [other])
    yield 500
    check("opened from the shown archive, it keeps the access with no tab", lent(pty), commands.lent())
    check("…its row the mark and the way to stop it", marked(win, sid) and STOP in row_menu(win, sid))
    win.store.set_show_archived(False)
    yield from wait(lambda: commands.lent() == {})
    check("the archive hidden again takes it back", commands.lent() == {}, commands.lent())
    check("…the session running on, for no gesture named it", pty in win.store.agent_ptys())
    win.store.set_show_archived(True)
    yield from wait(lambda: sid in win.sidebar._rows)
    tab = yield from opened(win, sid, pty)
    yield from lending(tab)
    win.store.set_show_archived(False)
    yield 500
    check("in a tab, the box stays ticked with the archive hidden", lent(pty) and tab._reach_chip._box.get_active())
    win.detach_page(page_of(win, tab))
    yield from wait(lambda: commands.lent() == {})
    check("…until the tab goes", commands.lent() == {} and tab not in tabs_of(win), commands.lent())
    win.store.set_archived(sid, False)
    yield from wait(lambda: sid in win.sidebar._rows)

    # A project archived under an open tab.
    tab = yield from opened(win, sid, pty)
    yield from lending(tab)
    win.state.set_setting("archive_running_session", "exit")
    win.activate_action("win.archive-project", GLib.Variant("s", "alpha"))
    ended = yield from over(pty)
    check("its project archived under its tab, it is stopped and lent nothing", ended, commands.lent())
    yield from wait(lambda: tab not in tabs_of(win))
    check("…and its tab gone", tab not in tabs_of(win))
    win.state.set_setting("archive_running_session", "ask")
    win.store.set_project_archived("alpha", False)
    yield from wait(lambda: sid in win.sidebar._rows)

    # Its transcript gone. (Deleted: a trash would go to the user's own.)
    listed(win, "192.168.77.0/24")
    tab = yield from resumed(win, sid)
    pty = tab.pty_id
    yield from lending(tab)
    yield from remembered(tab)
    other = yield from started(win)
    yield from wait(lambda: tabs_of(win) == [other])
    check("lent again, with no tab", lent(pty) and marked(win, sid))
    win.activate_action("win.delete-session", GLib.Variant("s", sid))
    yield from wait(lambda: win.get_visible_dialog() is not None)
    dialog = win.get_visible_dialog()
    check("a delete says it will be stopped", "will be stopped first" in dialog.get_body(), dialog.get_body())
    dialog.emit("response", "confirm")
    dialog.force_close()
    ended = yield from over(pty)
    check("deleted, it is stopped and lent nothing", ended, commands.lent())
    yield from wait(lambda: sid not in left_on())
    check("…and its network forgotten", sid not in left_on(), left_on())

    # By another client's hand: a window's delete is followed by the forget of
    # what the service kept; one that sends none is heard all the same.
    first = yield from started(win)
    sid, pty = yield from lending(first)
    yield from remembered(first)
    shown = yield from started(win)
    yield from wait(lambda: tabs_of(win) == [shown])
    yield from wait(lambda: win.state.reach_session(sid) and win.state.reach_session(shown.session_id))
    now = {"lent": lent(pty), "row": sid in win.sidebar._rows, "known": sid in win.store.known_sessions,
           "marked": marked(win, sid), "launches": win.state.reach_session(sid)}  # fmt: skip
    check("another is lent, with no tab", now["lent"] and now["marked"] and now["launches"] is True, now)
    elsewhere.call({"t": "store.delete", "session": sid})
    elsewhere.call({"t": "store.forget", "session": sid})
    ended = yield from over(pty)
    check("deleted by another client, it is stopped and lent nothing", ended, commands.lent())
    yield from wait(lambda: sid not in left_on() and win.state.reach_session(sid) is None)
    check("…and its network forgotten too", sid not in left_on() and win.state.reach_session(sid) is None, left_on())
    sid, pty = yield from lending(shown)
    yield from remembered(shown)
    elsewhere.call({"t": "store.delete", "session": sid})
    ended = yield from over(pty)
    yield from wait(lambda: shown not in tabs_of(win))
    check("deleted so under its tab, that goes too", ended and shown not in tabs_of(win), commands.lent())
    yield from wait(lambda: sid not in left_on())
    check("…its network with it, the service's record standing", sid not in left_on() and win.state.reach_session(sid) is True, left_on())
    win.state.set_setting("reach_routes", [])


def restarted(win, tab, stubs: dict):
    """The service stopped and another started under the window: the window
    reconnects by itself, its tab on the same pty (the keeper's)."""
    global service
    was = tab.session.handle
    e2e_service.stop_service(service)
    yield from wait(lambda: app._connection.state != CONNECTED)
    chip = tab._reach_chip
    check("with the link down the box takes no tick", not chip._box.get_sensitive() and not chip._box.get_active())
    check("…and the chip lends nothing", not chip._label.get_visible() and not lent(tab.pty_id))
    service = e2e_service.start_service(stubs=stubs)
    back = yield from wait(
        lambda: app._connection.state == CONNECTED and tab.session.handle not in ("", None, was), 30
    )
    check("the window is back on its session", back, (app._connection.state, tab.session.handle))


ROUTED = "Route this session's connections to {} through this device"


def network(win, tab):
    """The Network box, on a service that says it can launch a session able to
    route (none here is: `debug_reach_forwarder` says so for one). Leaves the
    network on for *tab*'s session, and for the one it returns, which has no
    tab."""
    link, client = app._service_link, app.reach_client
    chip, pty, sid = tab._reach_chip, tab.pty_id, tab.session_id

    def kept(**more) -> dict:
        return {sid: filed(pty), **{name: filed(on) for name, on in more.items()}}

    # -- out of reach -----------------------------------------------------------------------------
    real_detect = reachroutes.detect_routes
    listed(win, "192.168.77.0/24")
    e2e_service.core_call("debug_reach_forwarder", pty, True)
    chip.popup()
    routed = ROUTED.format("192.168.77.0/24")
    yield from wait(lambda: net_box(chip) == (False, True, routed, False))
    check("before it is ticked the box shows this device's networks", net_box(chip) == (False, True, routed, False), net_box(chip))
    reachroutes.detect_routes = lambda: []
    listed(win, "")
    chip.popdown()
    chip.popup()  # which has them read anew
    none = (False, False, "No networks found. Set them in Preferences.", False)
    yield from wait(lambda: net_box(chip) == none)
    check("with none found it cannot be ticked", net_box(chip) == none, net_box(chip))
    reachroutes.detect_routes = real_detect
    listed(win, "192.168.77.0/24")
    chip.popdown()
    chip.popup()
    yield from wait(lambda: net_box(chip)[1])
    reachstatus.set_service_reach("no")
    chip.sync()
    check("in a session that routes, what the service says of others is nothing", net_box(chip) == (False, True, routed, False), net_box(chip))
    reachstatus.set_service_reach(reachstatus.AVAILABLE)
    e2e_service.core_call("debug_reach_forwarder", pty, False)
    plain = (False, False, routed, True)
    yield from wait(lambda: net_box(chip) == plain)
    check("in a session not launched able to route, a restart is offered", net_box(chip) == plain, net_box(chip))
    check("…by a button a person can press", chip._restart.get_mapped() and chip._restart.get_sensitive())
    asked, toasts, real_send = [], [], link.send

    def refuse(message, on_reply=None, on_refused=None):
        if message["t"] != "reach.restart":
            return real_send(message, on_reply, on_refused)
        asked.append(message)
        on_refused(RequestRefused(protocol.ERROR_REFUSED, "Not on {machine}", {"machine": "this one"}))

    link.send = refuse
    win.show_toast = toasts.append
    chip._restart.emit("clicked")
    del link.send, win.show_toast
    check("which asks the service for it", asked == [{"t": "reach.restart", "pty": pty, "ready": True}], asked)
    check("…a refusal being a toast in the service's words", toasts == ["Not on this one"], toasts)
    check("…with no dialog", win.get_visible_dialog() is None)
    check("…nothing being on its way", net_box(chip) == plain, net_box(chip))
    check("…and it lends nothing", client.lent() == {} and left_on() == {}, (client.lent(), left_on()))

    # -- ticked --------------------------------------------------------------------------------------
    e2e_service.core_call("debug_reach_forwarder", pty, True)
    chip.popup()
    yield from wait(lambda: net_box(chip) == (False, True, routed, False))
    tick_net(chip, True)
    check("a tick is in effect at once", client.state(pty)["net"] and net_box(chip)[0])
    check("…naming the networks before the offer is out", net_box(chip)[2] == routed, net_box(chip))
    on = {"t": "reach.offer", "pty": pty, "net": True, "routes": ["192.168.77.0/24"], "exec": False}
    yield from wait(lambda: last_offer(pty) == on)
    check("the offer names them", last_offer(pty) == on, last_offer(pty))
    yield from wait(lambda: (chip._event or {}).get("net") is True)
    check("the service passes this device its connections", (chip._event or {}).get("routes") == ["192.168.77.0/24"], chip._event)
    check("the chip reads Client network", chip._label.get_mapped() and chip._label.get_text() == "Client network")
    classes = {css for css in ("dim-label", "accent", "warning") if chip._face.has_css_class(css)}
    check("…in the accent colour", classes == {"accent"}, classes)
    tip = "This session can reach 192.168.77.0/24 through this device"
    check("…and says what that means", chip.get_tooltip_text() == tip, chip.get_tooltip_text())
    yield from wait(lambda: marked(win, sid))
    check("its row is marked in that colour", mark_of(win, sid).has_css_class("accent") and not mark_of(win, sid).has_css_class("warning"))
    check("…and it is written down, with no word of commands", left_on() == kept(), left_on())
    yield int(reachstatus.SETTLE_S * 1000) + 200
    check("this device is not named as another", not chip._net_note.get_visible(), chip._net_note.get_text())
    event = chip._event
    chip.on_reach_event({**event, "streams": 4, "commands": 1})
    check("the connections it has open are counted", "3 connections open" in said(chip), said(chip))
    chip.on_reach_event(event)
    check("…and nothing is with none", not chip._open.get_visible())

    # -- another list, applied in Preferences ----------------------------------------------------------
    listed(win, "192.168.78.0/24, 192.168.79.0/24")
    both = ["192.168.78.0/24", "192.168.79.0/24"]
    yield from wait(lambda: last_offer(pty)["routes"] == both)
    check("a list applied in Preferences is offered with nothing else done", last_offer(pty) == {**on, "routes": both}, last_offer(pty))
    yield from wait(lambda: net_box(chip)[2] == ROUTED.format(", ".join(both)))
    check("…and the open popover names it", net_box(chip)[2] == ROUTED.format(", ".join(both)), net_box(chip))
    client.networks = lambda: ["10.9.0.0/16"]  # read since, and not offered yet
    chip.sync()
    check("…which is what is lent, not what would be", net_box(chip)[2] == ROUTED.format(", ".join(both)), net_box(chip))
    del client.networks
    chip.sync()

    # -- this device on no network, under a tick ------------------------------------------------------------
    reachroutes.detect_routes = lambda: []
    listed(win, "")
    none = (True, True, "No networks found. Set them in Preferences.", False)
    yield from wait(lambda: net_box(chip) == none)
    check("with no network left the box stays ticked, and can be unticked", net_box(chip) == none, net_box(chip))
    check("…its tooltip naming none", chip.get_tooltip_text() == "This session can reach this device's networks", chip.get_tooltip_text())
    tick_net(chip, False)
    check("…which it is, and cannot be ticked back", net_box(chip)[:2] == (False, False) and left_on() == {}, net_box(chip))
    reachroutes.detect_routes = real_detect
    listed(win, ", ".join(both))
    chip.popdown()
    chip.popup()
    yield from wait(lambda: net_box(chip)[1])
    tick_net(chip, True)
    yield from wait(lambda: last_offer(pty)["routes"] == both)

    # -- with commands ------------------------------------------------------------------------------------
    tick(chip, True)
    classes = {css for css in ("dim-label", "accent", "warning") if chip._face.has_css_class(css)}
    check("with commands too it reads Client access, in the warning colour", chip._label.get_text() == "Client access" and classes == {"warning"}, classes)
    lines = chip.get_tooltip_text().split("\n")
    check("…and says both", len(lines) == 2 and lines[0].startswith("This session can reach") and "run commands" in lines[1], lines)
    tick_net(chip, False)
    check("Network unticked leaves Commands", client.state(pty) == {"net": False, "exec": True, "routes": []}, client.state(pty))
    check("…and is forgotten at once", left_on() == {}, left_on())
    tick_net(chip, True)
    check("…and is ticked again", left_on() == kept(), left_on())
    chip.popdown()

    # -- on the new-chat screen ------------------------------------------------------------------------------
    def new_chat():
        win._start_new_session(PROJECT)
        yield from wait(lambda: win.tab_view.get_selected_page().get_child().is_new_chat)
        return win.tab_view.get_selected_page().get_child()

    reads, real_read = [], client.read_networks
    client.read_networks = lambda: (reads.append(1), real_read())[1]
    fresh = yield from new_chat()
    del client.read_networks
    check("a new-chat screen has the networks read, its popover not opened yet", reads)
    fresh_chip = fresh._reach_chip
    offered = (False, True, ROUTED.format(", ".join(both)), False)
    yield from wait(lambda: net_box(fresh_chip) == offered)
    check("the new-chat screen's box can be ticked, and is not", net_box(fresh_chip) == offered, net_box(fresh_chip))
    tick_net(fresh_chip, True)
    check("a tick there holds", net_box(fresh_chip)[0] and fresh_chip._label.get_text() == "Client network")
    check("…says when", fresh_chip.get_tooltip_text().endswith("through this device once it starts"), fresh_chip.get_tooltip_text())
    check("…and lends nothing yet", client.lent() == {pty: "exec"} and left_on() == kept(), client.lent())
    reachstatus.set_service_reach("no")
    fresh_chip.sync()
    check("a service that cannot takes the tick out", net_box(fresh_chip)[:2] == (False, False), net_box(fresh_chip))
    check("…and offers no restart", not net_box(fresh_chip)[3])
    check("…nor is one nobody can see worth anything to a Send", fresh_chip.take_ahead() == (False, False))
    reachstatus.set_service_reach(reachstatus.AVAILABLE)
    fresh_chip.sync()
    tick_net(fresh_chip, True)
    fresh_chip.set_visible(False)
    check("…nor one on a chip that is gone", fresh_chip.take_ahead() == (False, False))
    fresh_chip.set_visible(True)
    fresh_chip.sync()
    tick_net(fresh_chip, True)
    grace(60)
    spawns, real_request = [], fresh._client.request
    fresh._client.request = lambda message: (spawns.append(message), real_request(message))[1]
    fresh._new_chat.emit("send-requested", "the first prompt", False, False, "", "")
    yield from wait(lambda: fresh.pty_id is not None)
    away_pty = fresh.pty_id
    spawn = next(message for message in spawns if message["t"] == "spawn")
    check("Send asks for a session able to route", spawn.get("reach") is True, spawn)
    state = client.state(away_pty)
    check("…and lends it the network, before the prompt is typed", state["net"] and not state["exec"] and fresh.prompt_owed(), state)
    yield from wait(lambda: (fresh_chip._event or {}).get("net") is True)
    event = fresh_chip._event or {}
    check("the service says it is starting", (event.get("ready"), event.get("reason")) == (False, "starting"), event)
    starting = (True, True, STARTING, False)
    check("…and so does the box, with no restart offered", net_box(fresh_chip) == starting, net_box(fresh_chip))
    tip = f"This session can reach {', '.join(both)} through this device"
    check("…nor does the tooltip say it cannot", fresh_chip.get_tooltip_text() == tip, fresh_chip.get_tooltip_text())
    e2e_service.core_call("debug_reach_forwarder", away_pty, True)
    yield from wait(lambda: (fresh_chip._event or {}).get("ready") is True)
    there = (True, True, ROUTED.format(", ".join(both)), False)
    check("once it is there, the box says so at once", net_box(fresh_chip) == there, net_box(fresh_chip))
    yield from wait(lambda: away_pty in win.store.agent_ptys())
    grace(1)
    steps = heard(fresh_chip)
    e2e_service.core_call("debug_reach_forwarder", away_pty, False)
    yield from wait(lambda: net_box(fresh_chip)[3])
    lost = [("starting", False), ("failed", True)]
    check("…and lost under it, it may come back: a restart is offered once it has not", steps == lost, steps)
    grace(60)
    yield from wait(lambda: fresh.session_id and left_on() == kept(**{fresh.session_id: away_pty}))
    check("…written down once it has its id", left_on() == kept(**{fresh.session_id or "": away_pty}), left_on())
    yield from wait(lambda: not fresh.prompt_owed())
    check("…the tick spent", fresh_chip.take_ahead() == (False, False))
    away_sid = fresh.session_id
    plain = yield from new_chat()
    spawns, real_plain = [], plain._client.request
    plain._client.request = lambda message: (spawns.append(message), real_plain(message))[1]
    plain._new_chat.emit("send-requested", "another prompt", False, False, "", "")
    yield from wait(lambda: plain.pty_id is not None)
    spawn = next(message for message in spawns if message["t"] == "spawn")
    check("unticked, Send says nothing of it", "reach" not in spawn and not client.state(plain.pty_id)["net"], spawn)
    yield from wait(lambda: plain.session_id and not plain.prompt_owed())
    page = page_of(win, plain)
    win._confirmed_closes.add(page)
    win.tab_view.close_page(page)
    yield from wait(lambda: plain not in tabs_of(win))
    back = yield from opened(win, sid, pty)
    check("the box is ticked in the next tab", back._reach_chip._net_box.get_active())
    return away_sid, away_pty


def network_after(win, tab, away: tuple[str, int], sent: int):
    """After a reconnect, with the network left on by `network` for *tab*'s
    session and for *away*, which no tab shows."""
    client, chip, pty, sid = app.reach_client, tab._reach_chip, tab.pty_id, tab.session_id
    away_sid, away_pty = away
    yield from wait(lambda: client.lent() == {pty: "net", away_pty: "net"})
    check("the network is lent again, to the one with no tab too, and no commands", client.lent() == {pty: "net", away_pty: "net"}, client.lent())
    yield from wait(lambda: {offer["pty"] for offer in offers[sent:]} == {pty, away_pty})
    said_so = {(offer["pty"], offer["net"], tuple(offer["routes"]), offer["exec"]) for offer in offers[sent:]}
    routes = ("192.168.78.0/24", "192.168.79.0/24")
    check("…by the offers alone", said_so == {(pty, True, routes, False), (away_pty, True, routes, False)}, said_so)
    check("…its box ticked", chip._net_box.get_active() and chip._label.get_text() == "Client network", net_box(chip))
    yield from wait(lambda: marked(win, away_sid))
    check("…the row of the other marked", marked(win, away_sid) and mark_of(win, away_sid).has_css_class("accent"))

    # This service was started over a session it did not launch able to route.
    chip.popup()
    unused = (True, True, "Not in effect until this session is restarted", True)
    yield from wait(lambda: net_box(chip) == unused)
    check("in a session that cannot use it, that is said beside the tick", net_box(chip) == unused, net_box(chip))
    tip = "Network is on for this session, which was not launched able to use it"
    check("…and in the tooltip", chip.get_tooltip_text() == tip, chip.get_tooltip_text())
    reachstatus.set_service_reach("no")
    chip.sync()
    cannot = (True, True, "The service's machine cannot do this: no", False)
    check("…or that it never will be there", net_box(chip) == cannot, net_box(chip))
    tick_net(chip, False)
    check("it can be unticked, and not ticked back", net_box(chip) == (False, False, cannot[2], False), net_box(chip))
    reachstatus.set_service_reach(reachstatus.AVAILABLE)
    chip.sync()
    check("…there or with a restart offered", net_box(chip)[:2] == (False, False) and net_box(chip)[3], net_box(chip))
    yield from wait(lambda: last_offer(pty)["net"] is False)
    check("…the offer says so", last_offer(pty) == {"t": "reach.offer", "pty": pty, "net": False, "routes": [], "exec": False}, last_offer(pty))
    check("…and it is forgotten", set(left_on()) == {away_sid}, left_on())
    e2e_service.core_call("debug_reach_forwarder", pty, True)
    yield from wait(lambda: net_box(chip)[1])
    tick_net(chip, True)
    chip.popdown()
    yield from wait(lambda: marked(win, sid) and sid in left_on())
    action, target = row_menu(win, sid).get(STOP, ("", None))
    win.activate_action(action, target)
    check("the row's stop forgets it too", set(left_on()) == {away_sid} and not client.state(pty)["net"], left_on())

    # Ended and started again by another client: nothing here shows it.
    other = SocketLink(api_server.socket_path(os.environ["COLLINS_APP_ID"]), device=OTHER_DEVICE)
    other.connect()
    theirs = other.pty_client(lambda *_a: None, lambda *_a: None)
    theirs.request({"t": "close", "pty": away_pty, "mode": "kill"})
    yield from wait(lambda: away_pty not in win.store.agent_ptys())
    sent = len(offers)
    size = {"cols": 80, "rows": 24}
    grace(60)
    new_pty = theirs.request({"t": "spawn", "kind": "agent", "cwd": PROJECT, "session": away_sid, **size})["pty"]
    yield from wait(lambda: win.store.pty_for(away_sid) == new_pty)
    yield 500
    check("started again elsewhere, it is lent nothing by itself", offers[sent:] == [] and client.lent() == {}, (offers[sent:], client.lent()))
    check("…and is not forgotten", left_on() == {away_sid: filed(away_pty)}, left_on())
    away = yield from opened(win, away_sid, new_pty)
    check("opened here, it is lent the network", client.lent() == {new_pty: "net"} and away._reach_chip._net_box.get_active(), client.lent())
    yield from wait(lambda: net_box(away._reach_chip) == (True, True, STARTING, False))
    check("…which it is still starting to be able to use, launched by another", net_box(away._reach_chip) == (True, True, STARTING, False), net_box(away._reach_chip))
    yield from wait(lambda: left_on() == {away_sid: filed(new_pty)})
    check("…and written down where it runs now", left_on() == {away_sid: filed(new_pty)}, left_on())
    away_pty = new_pty
    back = yield from opened(win, sid, pty)
    yield from wait(lambda: tabs_of(win) == [back])
    check("…with its tab gone too", client.lent() == {new_pty: "net"} and tabs_of(win) == [back], client.lent())

    # Archived, brought back and resumed: nobody ticked that.
    win.state.set_setting("archive_running_session", "exit")
    win.archive_session(away_sid)
    # The CLI leaves the table first, and what is lent goes with its shell.
    yield from wait(lambda: away_pty not in win.store.agent_ptys() and left_on() == {} == client.lent())
    check("archived, it is ended and forgotten", client.lent() == {} and left_on() == {}, (client.lent(), left_on()))
    yield from wait(lambda: away_sid not in win.store.row_ids())
    win._undo_archive_now()
    yield from wait(lambda: away_sid in win.sidebar._rows)
    again = yield from resumed(win, away_sid)
    yield 500
    check("undone and resumed, it is lent nothing", client.lent() == {} and left_on() == {}, (client.lent(), left_on()))
    check("…its box unticked", not again._reach_chip._net_box.get_active())

    # It launches able to route, and its forwarder comes, goes and stays away.
    again_pty, again_chip = again.pty_id, again._reach_chip
    starting = (False, False, STARTING, False)
    check("…and said to be starting", net_box(again_chip) == starting, net_box(again_chip))
    e2e_service.core_call("debug_reach_forwarder", again_pty, True)
    grace(1)
    e2e_service.core_call("debug_reach_forwarder", again_pty, False)
    yield from wait(lambda: net_box(again_chip)[3])
    check("…until it did not come up: a restart is offered", (again_chip._event or {}).get("reason") == "failed", again_chip._event)
    steps = heard(again_chip)
    again_chip._restart.emit("clicked")
    yield from wait(lambda: steps[-1:] == [("failed", True)] and ("starting", False) in steps)
    # `off` between them is the old CLI seen to have gone.
    after = [("asked", False), ("starting", False), ("failed", True)]
    told = [step for step in steps if step != ("off", False)]
    check("restarted, no other is offered until the service says that this one failed", told == after, steps)
    grace(60)
    yield from wait(lambda: again.probe("restart_ticks") is None and again.takes_prompt())

    # One the service takes and says nothing more of, as of a CLI that never
    # leaves. The chip hears what a check makes up here, never the service.
    link, failed = apilink.current(), dict(again_chip._event)
    real_send, patience = link.send, reachstatus.RESTART_WAIT_S

    def yes_alone(message, on_reply=None, *rest, **how):
        if message["t"] != "reach.restart":
            return real_send(message, on_reply, *rest, **how)
        return on_reply({})

    link.send, reachstatus.RESTART_WAIT_S = yes_alone, 60.0
    again_chip._restart.emit("clicked")
    hidden = [net_box(again_chip)[3]]
    again_chip.on_reach_event({**failed, "commands": 1})
    hidden.append(net_box(again_chip)[3])
    again_chip.on_reach_event({**failed, "reason": "off"})
    hidden.append(net_box(again_chip)[3])
    check("no word on the old agent brings the button back", hidden == [False] * 3, hidden)
    again_chip.on_reach_event({**failed, "reason": "starting"})
    check("…starting says so", net_box(again_chip) == starting, net_box(again_chip))
    again_chip.on_reach_event(failed)
    check("…and failed offers it again", net_box(again_chip)[3], net_box(again_chip))
    reachstatus.RESTART_WAIT_S = 0.5
    again_chip._restart.emit("clicked")
    check("a restart nothing more is heard of hides it", not net_box(again_chip)[3], net_box(again_chip))
    yield from wait(lambda: net_box(again_chip)[3])
    check("…for a while", net_box(again_chip)[3], net_box(again_chip))
    link.send, reachstatus.RESTART_WAIT_S = real_send, patience

    # Archived by another client's hand, with no tab here.
    e2e_service.core_call("debug_reach_forwarder", again_pty, True)
    yield from wait(lambda: net_box(again._reach_chip)[1])
    tick_net(again._reach_chip, True)
    yield from wait(lambda: left_on() == {away_sid: filed(again_pty)})
    back = yield from opened(win, sid, pty)
    yield from wait(lambda: tabs_of(win) == [back])
    check("ticked again, it is left on", left_on() == {away_sid: filed(again_pty)} and tabs_of(win) == [back], left_on())
    theirs.request({"t": "store.archive", "sessions": [away_sid], "archived": True})
    yield from wait(lambda: again_pty not in win.store.agent_ptys() and left_on() == {} == client.lent())
    check("archived by another client, it is forgotten here", left_on() == {} and client.lent() == {}, (left_on(), client.lent()))
    other.shutdown()
    return back


def steps():
    yield from wait(lambda: app.get_active_window() is not None)
    win = app.get_active_window()
    link = app._service_link
    watch_offers(link)
    device = link.device

    # -- who sees it -------------------------------------------------------------
    tab = yield from started(win)
    chip, pty = tab._reach_chip, tab.pty_id
    check("a session started", bool(tab.session_id), pty)
    check("the service lists both caps", apilink.has("reach") and apilink.has("reach-exec"), link.families)
    check("a window on the service's machine has no chip", not chip.get_visible())
    check("…and offers nothing", offers == [], offers)
    e2e_service.drop_local(link)
    link.prove_local = lambda: False  # nor does any reconnect, as over ssh
    win.apply_families()
    check("a window over ssh has it", chip.get_visible() and chip.get_mapped())
    check("…after the Sandboxed chip", chip.get_prev_sibling() is tab._sandbox_chip)

    # -- nothing lent -------------------------------------------------------------
    check("it is an icon alone", not chip._label.get_visible())
    check("…and dim", chip._face.has_css_class("dim-label") and not chip._face.has_css_class("warning"))
    theme = Gtk.IconTheme.get_for_display(chip.get_display())
    check("…whose icon is there", theme.has_icon(reachchip.ICON))
    chip.get_popover().set_autohide(False)
    chip.popup()
    yield from wait(lambda: chip._box.get_mapped())
    kinds = (Gtk.CheckButton, Gtk.Switch, Gtk.Button)
    switches = [w for w in children(chip._content) if isinstance(w, kinds) and w.get_mapped()]
    check("its popover holds the Network box and the Commands box", switches == [chip._net_box, chip._box], switches)
    named = [w.get_label() for w in switches]
    check("…so named", named == ["Network", "Commands"], named)
    lines = said(chip)
    cannot = (False, False, "The service's machine cannot do this: pasta is not installed", False)
    check("Network is out of reach there, with the service's reason", net_box(chip) == cannot, net_box(chip))
    check("…says whose account it is", any(line.endswith(f"as {reachchip.user_name()}") for line in lines), lines)
    check("…names nobody serving", not any("Served by" in line for line in lines), lines)
    check("the box is there to be ticked, and is not", chip._box.get_sensitive() and not chip._box.get_active())

    # -- ticked -------------------------------------------------------------------
    tick(chip, True)
    check("a tick is in effect at once", lent(pty) and chip._box.get_active())
    check("…with no dialog", win.get_visible_dialog() is None, win.get_visible_dialog())
    on = {"t": "reach.offer", "pty": pty, "net": False, "routes": [], "exec": True}
    yield from wait(lambda: last_offer(pty) == on)
    check("the offer says exec", last_offer(pty) == on, offers)
    yield from wait(lambda: event_says(chip, True, device))
    check("the service says this device serves", event_says(chip, True, device), chip._event)
    check("the chip reads Client access", chip._label.get_mapped() and chip._label.get_text() == "Client access")
    check("…in the warning colour", chip._face.has_css_class("warning") and not chip._face.has_css_class("dim-label"))
    tip = chip.get_tooltip_text()
    check("…and its tooltip says what that means", tip == "This session can run commands on this device", tip)
    yield int(reachstatus.SETTLE_S * 1000) + 200
    check("this device is not named as another", chip._note.get_text() == "", chip._note.get_text())

    # -- the log --------------------------------------------------------------------
    handle = e2e_service.core_call("debug_reach_open_exec", pty, ["sh", "-c", "read line; exit 7"])
    row = "sh -c read line; exit 7"
    yield from wait(lambda: said(chip)[-2:] == [row, "running"])
    check("a command shows as it runs", said(chip)[-2:] == [row, "running"], said(chip))
    e2e_service.core_call("debug_reach_write", handle, b"go\n".hex())
    yield from wait(lambda: said(chip)[-2:] == [row, "7"])
    check("…and then its exit status", said(chip)[-2:] == [row, "7"], said(chip))

    # -- unticked, under a running command -------------------------------------------
    asleep = nap()
    e2e_service.core_call("debug_reach_open_exec", pty, asleep)
    yield from wait(lambda: running(asleep))
    check("another is running here", running(asleep))
    tick(chip, False)
    off = {**on, "exec": False}
    check("unticking is in effect at once", not lent(pty) and not chip._box.get_active())
    yield from wait(lambda: last_offer(pty) == off)
    check("the offer says no exec", last_offer(pty) == off, offers)
    yield from wait(lambda: event_says(chip, False))
    check("…and the service nobody", event_says(chip, False, ""), chip._event)
    ended = yield from wait(lambda: not running(asleep), reachclient.REACH_KILL_S + 2)
    check("the command ended", ended)
    yield from wait(lambda: said(chip)[-1] == "129")
    check("…and the row says how, with no event to tell of it", said(chip)[-1] == "129", said(chip))
    check("the chip is dim again", chip._face.has_css_class("dim-label") and not chip._label.get_visible())

    # -- another client -------------------------------------------------------------------
    other = SocketLink(api_server.socket_path(os.environ["COLLINS_APP_ID"]), device=OTHER_DEVICE)
    other.connect()
    other.open_reach()
    theirs = other.pty_client(lambda *_a: None, lambda *_a: None)
    theirs.request({"t": "attach", "pty": pty, "cols": 80, "rows": 24})
    theirs.send_event({"t": "reach.offer", "pty": pty, "net": False, "routes": [], "exec": True})
    yield from wait(lambda: f"Served by {OTHER_DEVICE}" in said(chip))
    check("another client's offer is said, by its name", f"Served by {OTHER_DEVICE}" in said(chip), said(chip))
    check("…and ticks nothing here", not chip._box.get_active() and not lent(pty) and not chip._label.get_visible())
    theirs.request({"t": "detach", "pty": pty})
    yield 1000
    check("…still, with its tab gone", f"Served by {OTHER_DEVICE}" in said(chip), said(chip))
    other.send_event({"t": "reach.offer", "pty": pty, "net": False, "routes": [], "exec": False})
    yield from wait(lambda: not chip._note.get_visible())
    check("…until it is taken back", not chip._note.get_visible(), said(chip))

    # -- what is lent outlives the tab ------------------------------------------------------
    chip.popdown()
    sid = tab.session_id
    check("a session lent nothing has no mark on its row", not marked(win, sid))
    check("…nor a word in its menu", STOP not in row_menu(win, sid), row_menu(win, sid))
    check("…nor in the status icon's", tray_lines() == [], tray_lines())
    tick(chip, True)
    yield from wait(lambda: event_says(chip, True, device))
    asleep = nap()
    e2e_service.core_call("debug_reach_open_exec", pty, asleep)
    yield from wait(lambda: running(asleep))
    check("a command is running for a tab about to detach", running(asleep) and lent(pty))
    sent = len(offers)
    win.detach_page(page_of(win, tab))
    yield from wait(lambda: tab not in tabs_of(win))
    check("the tab detached, its session running on", pty in win.store.agent_ptys(), win.store.agent_ptys())
    yield int(reachclient.REACH_KILL_S * 1000) + 500
    check("what it was lent stands", lent(pty) and offers[sent:] == [], offers[sent:])
    check("…and its command runs on", running(asleep))
    mark = mark_of(win, sid)
    check("its row has the mark", mark.get_visible() and mark.get_icon_name() == reachchip.ICON)
    check("…in the chip's colour", mark.has_css_class("warning") and not mark.has_css_class("accent"))
    tip = win.sidebar.lent_tooltip(sid)
    check("…saying what the chip says", tip == "This session can run commands on this device", tip)
    check("…and the status icon's menu counts it", tray_lines() == ["Client access: 1 session"], tray_lines())

    tab = yield from opened(win, sid, pty)
    chip = tab._reach_chip
    check("opened again, it is the same pty", tab.pty_id == pty, (tab.pty_id, pty))
    check("…its box ticked still", chip.get_visible() and chip._box.get_active() and lent(pty))
    check("…with nothing said to the service", offers[sent:] == [], offers[sent:])
    action, target = row_menu(win, sid).get(STOP, ("", None))
    check("its row's menu offers to stop it", action == "win.stop-client-access", row_menu(win, sid))
    win.activate_action(action, target)
    check("which takes it all back at once", not lent(pty))
    yield from wait(lambda: last_offer(pty) == off)
    check("…tells the service", last_offer(pty) == off, last_offer(pty))
    ended = yield from wait(lambda: not running(asleep), reachclient.REACH_KILL_S + 2)
    check("…ends the command", ended)
    yield from wait(lambda: not chip._box.get_active() and not marked(win, sid))
    check("…unticks the open tab's box", not chip._box.get_active() and not chip._label.get_visible())
    check("…and clears the row", not marked(win, sid) and STOP not in row_menu(win, sid))
    check("…and the status icon's menu", tray_lines() == [], tray_lines())

    closing = yield from started(win)
    check("the first session was put away for it", tabs_of(win) == [closing], tabs_of(win))
    doomed = closing.pty_id
    closing._reach_chip.popup()  # left open as its tab goes
    yield from wait(lambda: closing._reach_chip.get_popover().get_mapped())
    check("an open popover keeps its facts fresh", closing._reach_chip._ticker != 0)
    tick(closing._reach_chip, True)
    yield from wait(lambda: event_says(closing._reach_chip, True, device))
    asleep = nap()
    e2e_service.core_call("debug_reach_open_exec", doomed, asleep)
    yield from wait(lambda: running(asleep))
    check("a command is running for a tab about to close", running(asleep) and lent(doomed))
    page = page_of(win, closing)
    win._confirmed_closes.add(page)  # the dialog's yes
    win.tab_view.close_page(page)
    yield from wait(lambda: closing not in tabs_of(win))
    check("a tab closed with its popover open leaves no clock running", closing._reach_chip._ticker == 0)
    check("a closed tab leaves nothing lent", not lent(doomed) and doomed not in app.reach_client._records)
    ended = yield from wait(lambda: not running(asleep), reachclient.REACH_KILL_S + 2)
    check("…and its command ended", ended)

    # -- a session put away ----------------------------------------------------------------
    yield from put_away(win, other)
    check("the project's archive ended its other session too", pty not in win.store.agent_ptys())

    # -- a session that ends in its tab -----------------------------------------------------
    ending = yield from started(win)
    ended_chip, ended_pty = ending._reach_chip, ending.pty_id
    ended_chip.popup()
    theirs = other.pty_client(lambda *_a: None, lambda *_a: None)
    theirs.request({"t": "attach", "pty": ended_pty, "cols": 80, "rows": 24})
    theirs.send_event({"t": "reach.offer", "pty": ended_pty, "net": False, "routes": [], "exec": True})
    yield from wait(lambda: f"Served by {OTHER_DEVICE}" in said(ended_chip))
    check("another client serves a session about to end", f"Served by {OTHER_DEVICE}" in said(ended_chip), said(ended_chip))
    ending.panel_has_running_command = lambda: True  # what keeps the tab: the close asks first
    theirs.request({"t": "close", "pty": ended_pty, "mode": "kill"})
    yield from wait(lambda: ending.pty_id is None)
    check("its pty is gone, its tab is not", ending.pty_id is None and ending in tabs_of(win))
    check("…and nobody is said to serve it", ended_chip._event is None and not ended_chip._note.get_visible(), said(ended_chip))
    check("…with nothing left to tick", not ended_chip._box.get_sensitive() and not ended_chip._box.get_active())
    ended_chip.popdown()
    yield from wait(lambda: win.get_visible_dialog() is not None)
    win.get_visible_dialog().force_close()
    page = page_of(win, ending)
    win._confirmed_closes.add(page)
    win.tab_view.close_page(page)
    yield from wait(lambda: ending not in tabs_of(win))
    other.shutdown()

    # -- ticked on the new-chat screen, for the session Send starts ------------------------------
    win._start_new_session(PROJECT)
    yield from wait(lambda: win.tab_view.get_selected_page().get_child().is_new_chat)
    fresh = win.tab_view.get_selected_page().get_child()
    fresh_chip = fresh._reach_chip
    check("the new-chat screen has the chip", fresh.is_new_chat and fresh_chip.get_visible())
    check("…its box there to be ticked, and not", fresh_chip._box.get_sensitive() and not fresh_chip._box.get_active())
    sent = len(offers)
    tick(fresh_chip, True)
    check("a tick there holds", fresh_chip._box.get_active() and fresh_chip._label.get_visible())
    check("…and offers nothing yet", offers[sent:] == [] and fresh.pty_id is None, offers[sent:])
    win.reach_link_lost()
    check("a lost connection takes it back", not fresh_chip._box.get_active() and not fresh_chip._label.get_visible())
    tick(fresh_chip, True)
    tick(fresh_chip, False)
    check("…and so does the person", not fresh_chip._box.get_active())
    tick(fresh_chip, True)
    fresh._new_chat.emit("send-requested", "the first prompt", False, False, "", "")
    yield from wait(lambda: fresh.pty_id is not None)
    fresh_pty = fresh.pty_id
    check("Send lends it to the session", lent(fresh_pty) and fresh_chip._box.get_active())
    check("…before the prompt is typed", fresh.prompt_owed())
    yield from wait(lambda: event_says(fresh_chip, True, device))
    check("…and the service says this device serves", event_says(fresh_chip, True, device), fresh_chip._event)
    mine = [offer["exec"] for offer in offers[sent:] if offer["pty"] == fresh_pty]
    check("…on the one offer sent", mine == [True], mine)
    check("the tick is spent", fresh_chip.take_ahead() == (False, False))
    tick(fresh_chip, False)
    check("it unticks as any does", not lent(fresh_pty) and not fresh_chip._box.get_active())
    yield from wait(lambda: not fresh.prompt_owed())
    page = page_of(win, fresh)
    win._confirmed_closes.add(page)
    win.tab_view.close_page(page)
    yield from wait(lambda: fresh not in tabs_of(win))

    # -- Preferences -------------------------------------------------------------------------
    word = link.call({"t": "service.status"})["reach"]
    dialog = PreferencesDialog(win.state, lambda: None)
    first, second = dialog._reach_new_row, dialog._reach_exec_row
    check("Client network for new sessions takes no choice", not first.get_sensitive())
    check("…for the service's own reason", first.get_subtitle() == word == "pasta is not installed", (first.get_subtitle(), word))
    check("…and shows the value it has", first.get_active() is True)
    check("Commands on clients does", second.get_sensitive() and second.get_active() is True)
    reachstatus.set_service_reach(reachstatus.AVAILABLE)
    check("a service that can takes one, in an open dialog", first.get_sensitive() and first.get_subtitle() != word)
    reachstatus.set_service_reach(word)
    check("…and back", not first.get_sensitive() and first.get_subtitle() == word)
    e2e_service.settle()
    check("nothing of that wrote the setting", AppState().get_setting("reach_new_sessions") is True)

    # This device's networks: the box is held to what an offer may name, and
    # written to this device's own file.
    row, detect = dialog._networks_row, dialog._networks_detect
    stored = lambda: AppState().get_setting("reach_routes")  # noqa: E731
    check("Networks starts empty: detected", row.get_text() == "" and stored() == [], (row.get_text(), stored()))
    row.set_text("192.168.1.0/24,10.8.0.0/16")
    check("typing keeps nothing", stored() == [], stored())
    row.emit("apply")
    check("applying does", stored() == ["192.168.1.0/24", "10.8.0.0/16"], stored())
    row.set_text(" 192.168.1.0/24 ,10.0.0.0/8")
    row.emit("apply")
    check("…cleaned", stored() == ["192.168.1.0/24", "10.0.0.0/8"], stored())
    check("…and the box keeps what was typed", row.get_text() == " 192.168.1.0/24 ,10.0.0.0/8", row.get_text())
    row.set_text("192.168.1.0/24, 127.0.0.0/8")
    row.emit("apply")
    check("a list with one bad entry is not taken", stored() == ["192.168.1.0/24", "10.0.0.0/8"], stored())
    check("…and the box says so", row.has_css_class("error"))
    row.set_text("")
    check("…until it is typed in again", not row.has_css_class("error"))
    row.emit("apply")
    check("an empty box is the detection again", stored() == [], stored())
    dialog.present(win)
    yield from wait(row.get_mapped)
    apply = next(
        one for one in children(row)
        if isinstance(one, Gtk.Button) and one.get_icon_name() == "adw-entry-apply-symbolic"
    )  # fmt: skip
    looks, app.reach_client.routes_changed = [], lambda: looks.append(stored())
    real_detect, off_main = reachroutes.detect_routes, []
    try:
        for found, label in ((None, "Read failed"), ([], "None found"), (["192.168.7.0/24"], "Detect")):
            reachroutes.detect_routes = lambda found=found: (
                off_main.append(threading.current_thread() is not threading.main_thread()), found
            )[1]
            detect.emit("clicked")
            check("Detect waits for its answer", not detect.get_sensitive())
            yield from wait(lambda: detect.get_sensitive())
            check(f"Detect found {found}: the box has it", row.get_text() == ", ".join(found or []), row.get_text())
            check("…and the button says which it was", detect.get_label() == i18n._(label), detect.get_label())
            check("…and nothing is kept", stored() == [] and looks == [], (stored(), looks))
            yield 200
            check("…which the box offers to do", apply.get_mapped() is bool(found))
        apply.emit("clicked")
        check("applying keeps it", stored() == ["192.168.7.0/24"] and row.get_text() == "192.168.7.0/24", stored())
        check("…and what is lent follows", looks == [["192.168.7.0/24"]], looks)
        yield 200
        check("…with nothing left to apply", not apply.get_mapped())
        row.grab_focus()
        row.set_text(" 192.168.1.0/24 ,10.0.0.0/8")
        yield from wait(apply.get_mapped)
        apply.emit("clicked")
        yield 200
        check(
            "…nor after a list that was kept in other words than typed",
            stored() == ["192.168.1.0/24", "10.0.0.0/8"] and not apply.get_mapped(),
            (stored(), apply.get_mapped()),
        )
    finally:
        reachroutes.detect_routes = real_detect
        del app.reach_client.routes_changed
    check("the detection runs off the main loop", off_main == [True] * 3, off_main)
    dialog.force_close()
    yield from wait(lambda: win.get_visible_dialog() is None)
    win.state.set_setting("reach_routes", [])

    # -- a reconnect (D3) -------------------------------------------------------------------------
    tab = yield from resumed(win, sid)
    pty, off = tab.pty_id, {**off, "pty": tab.pty_id}
    chip = tab._reach_chip
    yield from wait(lambda: chip._box.get_mapped() or chip._box.get_sensitive())
    tick(chip, True)
    yield from wait(lambda: event_says(chip, True, device))
    check("ticked before the service goes", lent(pty) and event_says(chip, True, device), chip._event)
    away = yield from started(win)
    away_sid, away_pty = away.session_id, away.pty_id
    tick(away._reach_chip, True)
    tab = yield from opened(win, sid, pty)
    chip = tab._reach_chip
    yield from wait(lambda: marked(win, away_sid) and away not in tabs_of(win))
    both = app.reach_client.lent() == {pty: "exec", away_pty: "exec"} and tabs_of(win) == [tab]
    check("…and so is a session with no tab", both and chip._box.get_active(), app.reach_client.lent())
    check("…both counted", tray_lines() == ["Client access: 2 sessions"], tray_lines())
    sent = len(offers)
    yield from restarted(win, tab, {**STUBS, "reach_probe": reachstatus.AVAILABLE})
    check("still a window over ssh", not apilink.is_local() and chip.get_visible())
    yield from wait(lambda: offers[sent:] and event_says(chip, False))
    check("after the reconnect the box is unticked", not chip._box.get_active() and not lent(pty))
    check("…and can be ticked", chip._box.get_sensitive())
    check("…the one offer sent saying no exec", offers[sent:] == [off], offers[sent:])
    check("the one with no tab is lent nothing either", app.reach_client.lent() == {}, app.reach_client.lent())
    yield from wait(lambda: not marked(win, away_sid))
    rows = [marked(win, one) for one in (sid, away_sid)]
    check("…with no row marked and no word on the status icon", rows == [False, False] and tray_lines() == [], rows)
    check("…running on all the same", away_pty in win.store.agent_ptys(), win.store.agent_ptys())
    check("…and the service serving nobody", event_says(chip, False, ""), chip._event)

    # This service says it can launch a session able to route.
    first = PreferencesDialog(win.state, lambda: None)._reach_new_row
    can = first.get_sensitive() and first.get_active() is True and "pasta" not in first.get_subtitle()
    check("Client network for new sessions takes a choice there", can, first.get_subtitle())
    first.set_active(False)
    yield from wait(lambda: AppState().get_setting("reach_new_sessions") is False)
    check("…and keeps it", AppState().get_setting("reach_new_sessions") is False)

    # -- ticked again, over a reach channel that is slow to open and does not ------------------------
    chip.popup()
    asked, failed = threading.Event(), threading.Event()

    def slow_to_fail(*_a) -> bool:
        asked.set()
        failed.wait(30)
        return False

    link.open_reach = slow_to_fail
    tick(chip, True)
    yield from wait(asked.is_set)
    yield int(reachstatus.SETTLE_S * 1000) * 2 + 500
    check("a tick whose channel is still opening is not called into question", not chip._note.get_visible(), said(chip))
    failed.set()
    yield from wait(lambda: chip._note.get_visible())
    check("…one whose channel did not open is", "Not in effect" in chip._note.get_text(), said(chip))
    check("…and the box stays ticked (D23)", chip._box.get_active() and lent(pty))
    del link.open_reach
    yield from wait(lambda: event_says(chip, True, device))
    check("…until the next try opens it", event_says(chip, True, device) and not chip._note.get_visible(), said(chip))

    # -- the network -----------------------------------------------------------------------------------
    tick(chip, False)
    chip.popdown()
    away_net = yield from network(win, tab)
    tab = win._page_for(sid).get_child()
    chip = tab._reach_chip
    chip.popup()
    yield from wait(lambda: event_says(chip, True, None))

    # -- a service without commands, and one without the family --------------------------------------
    win.state.set_setting("reach_exec", False)
    yield from wait(lambda: AppState().get_setting("reach_exec") is False)
    yield from wait(lambda: event_says(chip, False) and chip._note.get_visible())
    check("the service's switch off is said beside the tick", "Not in effect" in chip._note.get_text(), chip._note.get_text())
    sent = len(offers)
    yield from restarted(win, tab, {**STUBS, "reach_probe": reachstatus.AVAILABLE})
    check("the hello has no reach-exec", apilink.has("reach") and not apilink.has("reach-exec"), link.families)
    chip.popup()
    yield from wait(chip._net_box.get_mapped)
    check("…so the chip's popover has the Network box alone", chip.get_visible() and not chip._commands.get_mapped(), said(chip))
    check("…with no word of commands", not any("ommands" in line for line in said(chip)), said(chip))
    chip.popdown()
    tab = yield from network_after(win, tab, away_net, sent)
    chip = tab._reach_chip
    win.state.set_setting("reach_exec", True)
    yield from wait(lambda: AppState().get_setting("reach_exec") is True)
    sent = len(offers)
    yield from restarted(win, tab, {**STUBS, "caps_drop": [protocol.CAP_REACH]})
    check("the hello has no reach", not apilink.has("reach"), link.families)
    check("…so there is no chip", not chip.get_visible())
    e2e_service.settle(300)
    refused = [call for call in e2e_service.stub_calls() if call["stub"] == "refused"]
    check("…and nothing of the family was sent", offers[sent:] == [] and refused == [], (offers[sent:], refused))
    app.quit()


generator = steps()


def advance() -> bool:
    try:
        delay = next(generator)
    except StopIteration:
        return GLib.SOURCE_REMOVE
    except Exception as exc:  # noqa: BLE001 - reported, and the app ended, never left running
        import traceback

        traceback.print_exc()
        check("the check ran to its end", False, exc)
        app.quit()
        return GLib.SOURCE_REMOVE
    GLib.timeout_add(delay, advance)
    return GLib.SOURCE_REMOVE


GLib.timeout_add(250, advance)
app.run([])
print(f"\n{PASSED} passed, {FAILED} failed")
sys.exit(1 if FAILED else 0)
