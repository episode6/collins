#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""End-to-end check that a session no window shows still reaches the person.

A window is open and the session runs, but its tab was detached. Nothing of
it used to be announced: a `notify_user` message was a history row, a bell
went nowhere and a finished run was announced from tabs alone. Held here with
a real App, a real `collins-service` and a `claude` that rings, ends a turn
and calls `notify_user` through the real stdio shim when told to:

- a bell off its pty is one row and one card, with the sound, and flags
  nothing; two more right after it join the row as one and ring again once
  the service's floor between two bells is over; with *Bells from other
  sessions* off it is the row alone;
- a `notify_user` message is a card whose click opens the session on the pty
  it runs on, and reads the row; with no Collins window active it is a
  desktop notification under the session's id, whose action does the same;
- a click opens what it names: a running session is attached, an ended one
  resumed, one that went on under another id opened there, one with no id
  attached by its pty, an archived or unknown one not
  at all, and one that finds no service is answered when it is back;
- a tab detached in the turn it attached in leaves its session running;
- a finished run is announced with *Announce finished runs* on, and only then;
- with a tab open on the session, selected or not, its tab announces it and
  nothing is announced twice;
- a phone paired with the web interface is a card in Collins and a desktop
  notification away from it, one for each, which goes when its row is read; one
  paired before the window was there is announced by the launch, and never
  again after a reconnect;
- what became of the sessions a crash took is told the same way: with no window
  there it is a row and a run of the `notify_command` (a script of this check's),
  and the launch announces it. A session left stopped by the loop guard goes to
  the command with the window subscribed too, and nothing else does.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_tabless_notifications.py

Run it behind the headless wrapper, or a window opens on the user's screen.
The sound and the desktop notifications are recorded, never sent.
"""

import json
import os
import signal
import socket
import sys
import tempfile
import time
import uuid

E2E = tempfile.mkdtemp(prefix="collins-tabnote-")
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())

# Isolation first: every one of these is read at import time somewhere below.
os.environ["COLLINS_DEBUG_API"] = "1"  # the e2e probe (debug.*): served only with this set
os.environ["COLLINS_APP_ID"] = f"com.episode6.Collins.E2E.{RUN}"
os.environ["COLLINS_PROJECTS_DIR"] = f"{E2E}/projects"
os.environ["COLLINS_CLAUDE_CONFIG"] = f"{E2E}/claude.json"
os.environ["COLLINS_CHATS_DIR"] = f"{E2E}/chats"
os.environ["COLLINS_UPLOADS_DIR"] = f"{E2E}/uploads"
os.environ["COLLINS_WEB_DIR"] = f"{E2E}/web"
os.environ["XDG_CONFIG_HOME"] = f"{E2E}/config"
os.environ["XDG_STATE_HOME"] = f"{E2E}/state"

BIN = f"{E2E}/bin"
REPO = f"{E2E}/repo"
RPC = f"{E2E}/rpc"  # the request / reply files between this script and the stub
NO_ID = f"{E2E}/no-id"  # while this file is there the stub writes no transcript
ARCHIVED = str(uuid.uuid4())  # an old session of the repo, archived later on
MOVED = str(uuid.uuid4())  # another, which goes on as the session under test
LEFT = str(uuid.uuid4())  # a third, nobody's business until a crash takes it

for path in (f"{E2E}/projects", f"{E2E}/chats", BIN, RPC, REPO):
    os.makedirs(path, exist_ok=True)
_FOLDER = f"{E2E}/projects/" + "".join(c if c.isalnum() else "-" for c in REPO)
os.makedirs(_FOLDER)
for old in (ARCHIVED, MOVED, LEFT):
    with open(f"{_FOLDER}/{old}.jsonl", "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "user", "cwd": REPO, "sessionId": old,
                             "timestamp": "2026-12-01T09:00:00.000Z",
                             "message": {"role": "user", "content": "long done"}}) + "\n")
with open(f"{E2E}/claude.json", "w", encoding="utf-8") as fh:
    fh.write("{}")
# A phone paired while no window was there, and a message from then too.
PAIRED = {"id": "paired-before", "kind": "web", "session_id": "", "title": "Web interface",
          "project": "", "body": "A phone", "msgid": "A phone", "when": time.time() - 60, "read": False}
MISSED = {**PAIRED, "id": "missed", "kind": "message", "session_id": ARCHIVED, "title": "old"}
STATE = f"{E2E}/config/collins/state.json"
COMMAND = f"{BIN}/tell"  # the notify_command: a line for each run
RAN = f"{E2E}/ran"
with open(COMMAND, "w", encoding="utf-8") as fh:
    fh.write(f'#!/bin/sh\nprintf "%s|%s|%s\\n" "$COLLINS_NOTIFY_KIND" "$COLLINS_NOTIFY_TITLE" '
             f'"$COLLINS_NOTIFY_BODY" >> {RAN}\n')
os.chmod(COMMAND, 0o755)


def interruption(*entries: dict) -> dict:
    """A crash, found just now, as state.json keeps one that is being worked through."""
    now = time.time()
    return {os.environ["COLLINS_APP_ID"]: {
        "kind": "crash", "found": now, "down": now - 90, "last_up": now - 900,
        "entries": list(entries), "told": False,
    }}


def ran() -> list[str]:
    """The command's runs for what a crash did."""
    if not os.path.exists(RAN):
        return []
    with open(RAN, encoding="utf-8") as fh:
        return [line.rstrip("\n") for line in fh if line.startswith("interrupted|")]


os.makedirs(f"{E2E}/config/collins", exist_ok=True)
with open(STATE, "w", encoding="utf-8") as fh:
    json.dump(
        {"settings": {"welcome_seen": True, "gh_welcome_dismissed": True, "title_model": "none",
                      "notify_command": COMMAND},
         "interruptions": interruption({"session": ARCHIVED, "state": "skipped", "why": "agent"}),
         "notifications": [PAIRED, MISSED]}, fh,
    )
os.environ["COLLINS_RESUME_SETTLE_S"] = "0.2"


# The stub CLI: a transcript (so the session has an id and a row), the idle
# prompt (❯ + U+00A0, what takes_prompt keys on), and the relay: the `collins`
# server of its --mcp-config spawned as the CLI would, so the shim descends
# from the tab's shell, every `<n>.req` file in RPC sent to it as one
# JSON-RPC request and its reply line written back as `<n>.res`. A request
# with a "do" is the stub's own instead: "bell" rings, "turn" is a turn as the
# CLI draws and records one (the progress hint up, the records, the hint down).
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
sid = argv[argv.index("--resume") + 1] if "--resume" in argv else str(uuid.uuid4())
if "--session-id" in argv:
    sid = argv[argv.index("--session-id") + 1]
now = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
transcript = os.path.join(folder, sid + ".jsonl")
if os.path.exists("@NO_ID@"):  # a session whose id nobody learns
    transcript = os.devnull
with open(transcript, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"type": "user", "cwd": cwd, "sessionId": sid, "timestamp": now,
                         "message": {"role": "user", "content": "speak with no tab"}}) + "\n")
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
    "clientInfo": {"name": "check_tabless_notifications", "version": "0"}}})
rpc({"jsonrpc": "2.0", "method": "notifications/initialized"})


def turn():
    sys.stdout.write("\x1b]9;4;3;\x07")
    sys.stdout.flush()
    time.sleep(1)
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
    common = {"cwd": cwd, "sessionId": sid, "timestamp": stamp, "isSidechain": False}
    with open(transcript, "a", encoding="utf-8") as fh:
        for entry in (
            {"type": "assistant", "message": {"role": "assistant", "model": "claude-x",
                                              "content": [{"type": "text", "text": "done"}]}},
            {"type": "system", "subtype": "turn_duration", "durationMs": 1000, "isMeta": False},
        ):
            fh.write(json.dumps({**common, **entry}) + "\n")
    sys.stdout.write("\x1b]9;4;0;\x07")
    sys.stdout.flush()


while True:
    for name in sorted(os.listdir(RPC)):
        if not name.endswith(".req"):
            continue
        path = os.path.join(RPC, name)
        with open(path, encoding="utf-8") as fh:
            request = json.load(fh)
        os.unlink(path)
        what = request.pop("do", None)
        if what == "bell":
            sys.stdout.write("\x07")
            sys.stdout.flush()
        elif what == "turn":
            turn()
        elif what == "exit":
            sys.exit(0)
        reply = {} if what else rpc({"jsonrpc": "2.0", "id": 0, **request})
        tmp = os.path.join(RPC, name[:-4] + ".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(reply, fh)
        os.replace(tmp, os.path.join(RPC, name[:-4] + ".res"))
    time.sleep(0.05)
"""
with open(f"{BIN}/claude", "w", encoding="utf-8") as fh:
    fh.write(_SHIM.replace("@RPC@", RPC).replace("@NO_ID@", NO_ID))
os.chmod(f"{BIN}/claude", 0o755)
os.environ["PATH"] = f"{BIN}:{os.environ['PATH']}"

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Vte", "3.91")
import e2e_service  # noqa: E402
import web_client  # noqa: E402
from gi.repository import GLib, Gtk  # noqa: E402

from collins import apilink, i18n, notifycenter, notifysound, trust  # noqa: E402
from collins.app import App  # noqa: E402
from collins.state import AppState  # noqa: E402
from collins.window import MainWindow  # noqa: E402

PASSED = 0
FAILED = 0
DEADLINE_S = 100  # run_e2e's per-check budget is 120 s
CALL_DEADLINE_S = 20  # a call's reply: the shim gives the app 15 s
STEP_MS = 100
FLOOR_S = 8  # a wait over the service's floor between two bells of a pty (core.BELL_FLOOR_S, 5 s)


def check(label: str, ok: bool, detail: object = "") -> None:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"  ok  {label}", flush=True)
    else:
        FAILED += 1
        print(f"FAIL  {label}  {detail!r}", flush=True)


PLAYED: list = []  # the sound, recorded instead of played
notifysound.play = lambda value, **_kw: PLAYED.append(value) or notifysound.PLAYED

i18n.init(AppState().get_setting("language"))
trust.trust_dir(REPO)
service = e2e_service.start_service()
e2e_service.wait_until(ran, timeout_s=20)
TOLD_ALONE = ran()  # before any window was there
app = App()
serial = 0


class Ask:
    """One request handed to the stub; *result* is a tool call's (ok, text)
    once it answered."""

    def __init__(self, request: dict) -> None:
        global serial
        serial += 1
        self._reply = os.path.join(RPC, f"{serial:04d}.res")
        tmp = os.path.join(RPC, f"{serial:04d}.tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(request, fh)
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


def ask(request: dict):
    one = Ask(request)
    yield from until(one.done)
    return one.result


def notify(message: str):
    return ask({"method": "tools/call", "params": {"name": "notify_user", "arguments": {"message": message}}})


def script():
    announced: list = []  # what windows were told the service posted
    real_announce = MainWindow.announce_posted

    def announce(window, row):
        announced.append(row.id)
        return real_announce(window, row)

    MainWindow.announce_posted = announce
    yield from until(lambda: app.get_active_window() is not None)
    win = app.get_active_window()
    center, cards = app.notification_center, win.notify_cards
    sent: list = []  # (key, the notification), recorded instead of sent
    app.send_notification = lambda key, note: sent.append((key, note))
    win.is_active = lambda: True  # the focus is the check's to declare
    left_out = "Not resumed automatically (1): long done"
    check("with no window there, what became of an interrupted session goes to the notify command, once",
          TOLD_ALONE == [f"interrupted|Collins|{left_out}"], TOLD_ALONE)
    yield from until(lambda: len(announced) == 2, 5)
    yield 300
    crashed = [r for r in center.rows() if r.kind == notifycenter.KIND_INTERRUPTED]
    check("...and is one unread row, of no session",
          [(r.body, r.title, r.session_id, r.read) for r in crashed] == [(left_out, "Collins", "", False)],
          crashed)
    check("the launch announces it and a phone paired before, and nothing else",
          sorted(announced) == sorted([PAIRED["id"], *(r.id for r in crashed)]), announced)
    tab = win.start_background_session(REPO)
    tab.feed_child_text("\x7f")  # used, or it is given no transcript
    yield from until(lambda: tab.session_id and tab.takes_prompt())
    sid, pty = tab.session_id, tab.pty_id
    check("the session came up", bool(sid) and pty is not None, (sid, pty))
    yield from until(lambda: app.store.get_item(sid) is not None and app.store.pty_running(pty))
    item = app.store.get_item(sid)
    # A first submit: until one, a fresh spawn's progress hint is no turn.
    apilink.current().send_input(pty, b"\r")
    yield from until(lambda: not tab.probe_call("activity.startup_held_for", tab.session.handle), 5)
    shown: list = []  # every card put up, whatever took it down since
    real_show = cards.show

    def show(row, *, page=None):
        shown.append((row, page))
        return real_show(row, page=page)

    cards.show = show

    def quiet() -> None:
        shown.clear()
        PLAYED.clear()
        sent.clear()

    def rows(kind):
        return [r for r in center.rows() if r.kind == kind and r.session_id == sid]

    def detach():
        win.detach_page(win._page_for(sid))
        yield from until(lambda: win._page_for(sid) is None)
        yield 500
        quiet()

    def opened():
        """The session's tab is open again, on the pty it runs on."""
        page = win._page_for(sid)
        return page is not None and page.get_child().pty_id == pty

    yield from detach()
    check("the tab is closed, the window open and the session runs on",
          win._page_for(sid) is None and app.store.pty_for(sid) == pty)

    # -- a detach in the same turn as the attach --
    win.open_session(item.session)
    kept = win.detach_page(win._page_for(sid))
    yield 1500
    check("a tab detached before it knew what its session does leaves it running",
          kept is True and win._page_for(sid) is None and app.store.pty_running(pty)
          and app.store.pty_for(sid) == pty, (kept, app.store.agent_ptys()))
    quiet()

    # -- a bell --
    yield from ask({"do": "bell"})
    yield from until(lambda: shown, 5)
    bells = rows(notifycenter.KIND_BELL)
    check("a bell with no tab is one unread row", len(bells) == 1 and not bells[0].read, bells)
    check("...and one card holding that row", [r for r, _p in shown] == bells, shown)
    check("...named for the session", bells and bells[0].title == item.display_name, bells)
    check("...with the sound and no desktop notification", len(PLAYED) == 1 and sent == [], (PLAYED, sent))
    check("...and the session's row is not flagged", not item.unread)
    yield from ask({"do": "bell"})
    yield from ask({"do": "bell"})
    yield 300
    check("two more right after it wait", [r.count for r in rows(notifycenter.KIND_BELL)] == [1]
          and len(shown) == 1, (rows(notifycenter.KIND_BELL), shown))
    yield from until(lambda: len(shown) == 2, FLOOR_S)
    check("...and join the row as one bell", [r.count for r in rows(notifycenter.KIND_BELL)] == [2])
    check("...and rings again, on a card of its own",
          [r for r, _p in shown] == bells * 2 and len(PLAYED) == 2, (shown, PLAYED))
    center.mark_session_read(sid)
    win.state.set_setting("bell_notifications", False)
    quiet()
    yield from ask({"do": "bell"})
    yield from until(lambda: len(rows(notifycenter.KIND_BELL)) == 2, FLOOR_S)
    yield 500
    check("with bells from other sessions off a bell is a row and nothing more",
          len(rows(notifycenter.KIND_BELL)) == 2 and (shown, PLAYED, sent) == ([], [], []),
          (shown, PLAYED, sent))
    win.state.set_setting("bell_notifications", True)
    center.mark_session_read(sid)
    quiet()

    # -- a message, in Collins --
    got = yield from notify("the build is done")
    yield from until(lambda: shown, 5)
    messages = rows(notifycenter.KIND_MESSAGE)
    check("notify_user succeeds", got[0] is True, got)
    check("its message is one card, with the sound",
          [r for r, _p in shown] == messages and len(messages) == 1 and len(PLAYED) == 1, (shown, PLAYED))
    check("...and no desktop notification", sent == [], sent)
    yield from until(lambda: item.unread, 5)
    check("...and the session's row is flagged", item.unread)
    card = cards.card_for(messages[0].id)
    card.activate()
    yield from until(opened, 5)
    check("a click on the card opens the session's tab, on the same pty", opened())
    yield from until(lambda: messages[0].read and not item.unread, 5)
    check("...which reads the message and takes the flag off", messages[0].read and not item.unread,
          (messages[0].read, item.unread))

    # -- a message, away from Collins --
    yield from detach()
    win.is_active = lambda: False
    yield from notify("still waiting")
    yield from until(lambda: sent, 5)
    check("with no window active the message is one desktop notification, under the session's id",
          [key for key, _n in sent] == [sid] and shown == [], (sent, shown))
    check("...with the sound", len(PLAYED) == 1, PLAYED)
    app.activate_action("focus-session", GLib.Variant("s", sid))  # what a click on it does
    yield from until(opened, 5)
    check("...whose action opens the session's tab, on the same pty", opened())
    win.is_active = lambda: True

    # -- a finished run --
    yield from detach()
    check("nothing of the session is flagged before it finishes a run",
          not item.unread and not center.is_green(sid), (item.unread, center.is_green(sid)))
    yield from ask({"do": "turn"})
    yield from until(lambda: center.is_green(sid), 10)
    yield 500
    check("a finished run is its row and nothing more by default",
          center.is_green(sid) and (shown, PLAYED, sent) == ([], [], []), (shown, PLAYED, sent))
    app.store.set_unread(sid, False)
    win.state.set_setting("announce_finished_runs", True)
    yield 300
    quiet()
    yield from ask({"do": "turn"})
    yield from until(lambda: shown, 10)
    yield 500
    green = center.get(notifycenter.green_id(sid))
    check("with finished runs announced it is one card, with the sound",
          green is not None and [r for r, _p in shown] == [green] and len(PLAYED) == 1 and sent == [],
          (shown, PLAYED, sent))
    check("...named for the session", green is not None and green.title == item.display_name, green)
    if green is not None:
        cards.card_for(green.id).activate()
    yield from until(lambda: opened() and not center.is_green(sid), 5)
    check("...whose click opens the session's tab and takes the row down",
          opened() and not center.is_green(sid), (opened(), center.is_green(sid)))

    # -- with a tab, the tab's own path and nothing beside it --
    mine = win._page_for(sid)
    if mine is None:
        check("the session has a tab for the last part", False)
        return
    # Holds what an open tab announces while another is in front, as a kept one
    # does: two tabs stay open for this part, and the window's rule is back after.
    yield 300  # the click above has the rule's pass still to run
    type(win).SINGLE_SESSION_TAB = False
    other = win.tab_view.append(Gtk.Label(label="another tab"))
    for where, selected in (("another tab selected", other), ("the session's tab selected", mine)):
        win.tab_view.set_selected_page(selected)
        away = selected is other
        yield 300
        center.clear()
        quiet()
        yield from ask({"do": "bell"})
        yield from until(lambda: rows(notifycenter.KIND_BELL), 5 if away else 1)
        yield from notify(f"with {where}")
        yield from until(lambda: rows(notifycenter.KIND_MESSAGE), 5)
        yield 500
        posted = (len(rows(notifycenter.KIND_BELL)), len(rows(notifycenter.KIND_MESSAGE)))
        check(f"with {where}, the bell and the message are posted once each",
              posted == ((1, 1) if away else (0, 1)), posted)
        kinds = [r.kind for r, _p in shown if r.kind != notifycenter.KIND_FINISHED]
        check("...and announced once each, from the tab" if away else "...and neither is announced",
              kinds == ([notifycenter.KIND_BELL, notifycenter.KIND_MESSAGE] if away else [])
              and all(page is mine for _r, page in shown), shown)
        win.tab_view.set_selected_page(mine)
        win._clear_unread(mine)
        win.tab_view.set_selected_page(selected)
        yield 300
        quiet()
        yield from ask({"do": "turn"})
        yield from until(lambda: shown, 10 if away else 2)
        yield 500
        check(f"with {where}, a finished run is announced {'once' if away else 'by nobody'}",
              [(r.kind, p) for r, p in shown] == ([(notifycenter.KIND_FINISHED, mine)] if away else []),
              shown)
    type(win).SINGLE_SESSION_TAB = True

    # -- a click for a session that went on under another id --
    yield from detach()
    app.state.forward_session(MOVED, sid)
    yield from until(lambda: app.store.forward_state(app.store.get_session(MOVED)) == "moved", 5)
    went = app.focus_session_id(MOVED)
    yield from until(opened, 5)
    check("a click for a session that went on under another id opens that one, and says so",
          went is True and opened(), (went, app.store.forward_state(app.store.get_session(MOVED))))

    # -- a click that finds no service, answered once there is one --
    global service
    yield from detach()
    e2e_service.stop_service(service)
    yield from until(lambda: app._connection.state != "connected", 10)
    went = app.focus_session_id(sid)
    yield 300
    check("a click with no service to ask opens nothing yet", went is False and win._page_for(sid) is None)
    service = e2e_service.start_service()
    yield from until(opened, 20)
    check("...and opens the session once the service is back, on the same pty", opened())

    # -- a session that has ended, and ids that open nothing --
    yield from detach()
    Ask({"do": "exit"})
    yield from until(lambda: app.store.pty_for(sid) is None, 60)
    check("the session's CLI ended and its pty went", app.store.pty_for(sid) is None, app.store.agent_ptys())
    pages = win.tab_view.get_n_pages()
    app.store.set_archived(ARCHIVED, True)
    yield 300
    for label, session in (("an archived session", ARCHIVED), ("a session nothing knows", str(uuid.uuid4()))):
        went = app.focus_session_id(session)
        yield 300
        check(f"a click for {label} opens nothing", went is False and win.tab_view.get_n_pages() == pages,
              (went, win.tab_view.get_n_pages()))
    went = app.focus_session_id(sid)
    page = win._page_for(sid)
    resumed = page.get_child().pty_id if page is not None else None
    check("a click for the ended session resumes it in a tab",
          went is True and resumed not in (None, pty), (went, resumed))
    yield from until(lambda: app.store.pty_for(sid) == resumed and app.store.pty_running(resumed), 10)
    Ask({"do": "exit"})
    yield from until(lambda: page.get_child().cli_exited(), 15)

    # -- a session with no id: its pty names its row --
    with open(NO_ID, "w", encoding="utf-8"):
        pass
    tab = win.start_background_session(REPO)
    yield from until(lambda: tab.takes_prompt() and app.store.pty_running(tab.pty_id))
    nameless = tab.pty_id
    key = f"pty:{nameless}"
    check("a session came up that has no id", tab.session_id is None and nameless is not None, tab.session_id)
    win.detach_page(win._page_for_pty(nameless))
    yield from until(lambda: win._page_for_pty(nameless) is None)
    yield 300
    quiet()
    yield from ask({"do": "bell"})
    yield from until(lambda: shown, 5)
    check("its bell is a card under its pty's name",
          [(r.kind, r.session_id) for r, _p in shown] == [(notifycenter.KIND_BELL, key)], shown)
    app.activate_action("focus-session", GLib.Variant("s", key))
    yield from until(lambda: win._page_for_pty(nameless) is not None, 5)
    check("...whose click attaches that pty", win._page_for_pty(nameless) is not None)
    check("...and reads its row", all(r.read for r in center.rows() if r.session_id == key), center.rows())

    # -- a phone is paired: news of no session --
    link = apilink.current()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    for setting, value in (("web_bind", "127.0.0.1"), ("web_port", port),
                           ("web_allowed_sources", "127.0.0.1"), ("web_enabled", True)):  # fmt: skip
        app.state.set_setting(setting, value)
    yield from until(lambda: link.call({"t": "web.status"})["listening"], 15)

    def pair(name):
        phone = web_client.Phone(port, f"{E2E}/web/ca.pem")  # a new one: a paired one never pairs again
        code = link.call({"t": "web.pair"})["code"]
        return phone.post("/pair", {"code": code, "name": name}, page=f"/pair?code={code}")[0]

    quiet()
    paired = pair("Pixel <b>")
    yield from until(lambda: shown, 5)
    check("a phone paired is one card, of no session",
          paired == 303 and [(r.kind, r.session_id, r.title, page) for r, page in shown]
          == [(notifycenter.KIND_WEB, "", "Web interface", None)], (paired, shown))  # fmt: skip
    line = "A device was paired with the web interface from 127.0.0.1: "
    check("...with the phone's name, the sound and no desktop notification",
          shown and shown[0][0].body == f"{line}Pixel <b>" and len(PLAYED) == 1 and sent == [], (shown, sent))
    pages = win.tab_view.get_n_pages()
    center.mark_read(shown[0][0].id)
    quiet()
    win.is_active = lambda: False
    withdrawn: list = []
    app.withdraw_notification = withdrawn.append
    pair("one")
    pair("two")
    yield from until(lambda: len(sent) == 2, 5)
    ids = [r.id for r in reversed(center.rows()) if r.kind == notifycenter.KIND_WEB][1:]
    check("with no window active, a desktop notification for each, neither in the other's place",
          [key for key, _note in sent] == ids and len(set(ids)) == 2 and shown == [], (sent, ids, shown))
    went = app.focus_session_id("")
    center.mark_read(ids[0])
    yield 300
    check("...whose click opens no tab, and which goes when its row is read",
          went is False and withdrawn == ids[:1] and win.tab_view.get_n_pages() == pages, (went, withdrawn))
    win.is_active = lambda: True
    before = len(announced)
    e2e_service.stop_service(service)
    yield from until(lambda: app._connection.state != "connected", 10)
    service = e2e_service.start_service()
    yield from until(lambda: app._connection.state == "connected" and center.get(ids[1]) is not None, 20)
    yield 300
    check("a reconnect tells of the one still unread no second time",
          center.get(ids[1]) is not None and not center.get(ids[1]).read and announced[before:] == [],
          (center.rows(), announced))

    # -- a crash that took a session resumed a moment ago --
    e2e_service.stop_service(service)
    yield from until(lambda: app._connection.state != "connected", 10)
    with open(STATE, encoding="utf-8") as fh:
        state = json.load(fh)
    state["interruptions"] = interruption(
        {"session": MOVED, "state": "pending"}, {"session": LEFT, "state": "failed", "why": "refused"},
        {"session": ARCHIVED, "state": "failed", "why": "refused"},  # archived since: in no row
    )
    state["auto_resumed"] = {MOVED: time.time() - 600}
    with open(STATE, "w", encoding="utf-8") as fh:
        json.dump(state, fh)
    os.environ["COLLINS_RESUME_SETTLE_S"] = "4"  # the window is back before anything is told
    before, ran_before = len(announced), len(ran())
    service = e2e_service.start_service()
    yield from until(lambda: app._connection.state == "connected", 20)
    check("the window is there before anything is told", len(ran()) == ran_before and announced[before:] == [],
          (ran(), announced[before:]))
    yield from until(lambda: len(ran()) > ran_before and len(announced) == before + 2, 15)
    yield 500
    held = "Sessions stopped again soon after an automatic resume, and left stopped (1): long done"
    check("with it there, the command runs for the session left stopped alone",
          ran()[ran_before:] == [f"interrupted|Collins|{held}"], ran())
    news = [center.get(row_id) for row_id in announced[before:]]
    check("...and the window announces both of its rows", sorted(r.body for r in news if r) == sorted([held, left_out]),
          news)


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
e2e_service.clear_scratch(E2E)
print(f"\n{PASSED} passed, {FAILED} failed")
sys.exit(1 if FAILED or not PASSED else 0)
