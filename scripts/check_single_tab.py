#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""End-to-end check that a window shows one session at a time.

A real App on a real `collins-service`, with two sessions of a stand-in
`claude`:

- opening B puts A away: one page, and A runs on in the service as a running
  row; opening A again attaches the same pty, and B goes the same way;
- a new-chat screen is the window's one tab too, and leaves a draft behind
  when a session is opened over it;
- a tab with an unsaved editor buffer stays, says so once, and goes at the
  next switch after that is over (check_single_tab_text.py has the tabs that
  hold text a person has not sent); one with a command in its terminal panel
  goes, the command running on (check_panel_survives.py has the rest of it),
  and so does one whose session is lent this computer, which keeps it;
- a reopen brings one tab back, and none over a tab that is there;
- a session started for another one opens no tab beside it;
- the open tab and the selected one are on disk right after a switch;
- sessions opened back to back, before any of their facts can land, are all
  detached and never ended;
- a tab handed to another window puts that window's tab away;
- a new session nobody used ends with the switch, though its CLI has the
  terminal report focus and pointer motion by itself. One that was used in any
  way, is still starting, or is shown by an attach runs on;
- a fork in front, which has no session id of its own, is what a reopen
  brings back, not the tab kept beside it, once something was typed into it.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_single_tab.py
"""

import gc
import json
import os
import sys
import tempfile
import threading
import time

E2E = tempfile.mkdtemp(prefix="collins-singletab-")
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())

# Isolation first: every one of these is read at import time somewhere below.
os.environ["SHELL"] = "/bin/bash"
os.environ["COLLINS_DEBUG_API"] = "1"
os.environ["COLLINS_APP_ID"] = f"com.episode6.Collins.E2E.{RUN}"
os.environ["COLLINS_PROJECTS_DIR"] = f"{E2E}/projects"
os.environ["COLLINS_CLAUDE_CONFIG"] = f"{E2E}/claude.json"
os.environ["COLLINS_CHATS_DIR"] = f"{E2E}/chats"
os.environ["COLLINS_UPLOADS_DIR"] = f"{E2E}/uploads"
os.environ["COLLINS_PTY_STATE_DIR"] = f"{E2E}/pty"
os.environ["XDG_CONFIG_HOME"] = f"{E2E}/config"
os.environ["XDG_STATE_HOME"] = f"{E2E}/state"
os.environ["XDG_CACHE_HOME"] = f"{E2E}/cache"

REPO = f"{E2E}/repo"
PROJECT = f"{E2E}/projects/" + "".join(c if c.isalnum() else "-" for c in REPO)
A = "11111111-aaaa-4aaa-8aaa-111111111111"
B = "22222222-bbbb-4bbb-8bbb-222222222222"
NOTES = f"{REPO}/notes.txt"

for path in (PROJECT, f"{E2E}/chats", f"{E2E}/bin", f"{E2E}/config/collins", REPO):
    os.makedirs(path, exist_ok=True)
with open(f"{E2E}/claude.json", "w", encoding="utf-8") as fh:
    fh.write("{}")
with open(NOTES, "w", encoding="utf-8") as fh:
    fh.write("one line\n")
with open(f"{E2E}/config/collins/state.json", "w", encoding="utf-8") as fh:
    json.dump({"settings": {"welcome_seen": True, "gh_welcome_dismissed": True, "title_model": "none"},
               "names": {A: "Session A", B: "Session B"}}, fh)
for minute, sid in enumerate((A, B)):
    with open(f"{PROJECT}/{sid}.jsonl", "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "user", "cwd": REPO, "sessionId": sid,
                             "timestamp": f"2026-12-01T10:0{minute}:00.000Z",
                             "message": {"role": "user", "content": f"session {minute}"}}) + "\n")

# The stand-in: the CLI's box and what is typed into it, a transcript once a
# session that has none is sent a prompt, and Ctrl+C to leave by. As the real
# one in fullscreen it asks for focus reports and every pointer motion.
_SHIM = r"""#!/usr/bin/env python3
import json, os, re, sys, time, tty, uuid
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
text = ""
tty.setraw(0)
while os.path.exists(os.path.join(os.path.dirname(os.path.abspath(__file__)), "slow")):
    time.sleep(0.05)
sys.stdout.write("\x1b[?1004h\x1b[?1003h\x1b[?1006h")
while True:
    sys.stdout.write("\r\x1b[K\u276f\u00a0" + text)
    sys.stdout.flush()
    chunk = os.read(0, 4096)
    if not chunk or b"\x03" in chunk:
        break
    chunk = re.sub(rb"\x1b\[(?:[IO]|<[0-9;]*[Mm]|20[01]~)", b"", chunk)
    for char in chunk.decode("utf-8", "replace"):
        if char == "\x7f":
            text = text[:-1]
        elif char != "\r":
            text += char
        elif unsaved:
            unsaved, text, sid = False, "", str(uuid.uuid4())
            if "--session-id" in sys.argv:
                sid = sys.argv[sys.argv.index("--session-id") + 1]
            now = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
            with open(os.path.join(folder, sid + ".jsonl"), "w") as fh:
                fh.write(json.dumps({"type": "user", "cwd": cwd, "sessionId": sid, "timestamp": now,
                                     "message": {"role": "user", "content": "a new session"}}) + "\n")
"""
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
    time.sleep(110)
    print("timed out", file=sys.stderr)
    e2e_service._stop_all()
    os._exit(3)


threading.Thread(target=watchdog, daemon=True).start()

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Vte", "3.91")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

from collins import apilink, i18n, newchat, trust  # noqa: E402
from collins.app import App  # noqa: E402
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
e2e_service.start_service()
app = App()


def until(predicate, seconds: float = 10):
    """Step the script's generator until *predicate* holds; whether it did."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        yield 20
    return bool(predicate())


class Hunk(Gtk.Box):
    """Widgets in cycles, as nearly all are: one whose handler is its own
    method, and a gesture whose handler is its owner's. Each notes the thread
    it is finalized on."""

    def __init__(self, finalized: list) -> None:
        super().__init__()
        self.connect("notify", self._on_event)
        self.drag = Gtk.GestureDrag()
        self.drag.connect("drag-begin", self._on_event)
        for one in (self, self.drag):
            one.weak_ref(lambda: finalized.append(threading.current_thread().name))

    def _on_event(self, *_args) -> None:
        pass


def churn() -> None:
    """Cyclic garbage enough for the interpreter to collect hundreds of times."""
    for _ in range(600 * (gc.get_threshold()[0] or 700)):
        loop = []
        loop.append(loop)


def tabs(win) -> list:
    return [win.tab_view.get_nth_page(i).get_child() for i in range(win.tab_view.get_n_pages())]


def shown(win) -> list:
    """The session ids of the window's tabs."""
    return [tab.session_id for tab in tabs(win)]


def tab_of(win, sid: str):
    page = win._page_for(sid)
    return page.get_child() if page is not None else None


def runs(pty: int | None) -> bool:
    """Whether the service still runs *pty*'s CLI, asked of the service."""
    if pty not in app.store.agent_ptys():
        return False
    try:
        return bool(apilink.current().call({"t": "pty.info", "pty": pty}).get("running_command"))
    except apilink.RequestRefused:
        return False  # gone there, and the word of it still on its way here


def runs_in_shell(pty: int) -> bool:
    """Whether a command runs on panel shell *pty*, asked of the service."""
    try:
        return bool(apilink.current().call({"t": "pty.info", "pty": pty}).get("running_command"))
    except apilink.RequestRefused:
        return False


def on_disk() -> AppState:
    """What a relaunch would read now."""
    return AppState()


def steps():
    yield from until(lambda: app.get_active_window() is not None)
    win = app.get_active_window()
    store = app.store
    yield from until(lambda: store.get_session(A) is not None and store.get_session(B) is not None)

    def go(sid: str, until_alone: bool = True):
        win.open_session(store.get_session(sid))
        yield from until(lambda: tab_of(win, sid) is not None and tab_of(win, sid).pty_id is not None)
        if until_alone:
            yield from until(lambda: shown(win) == [sid])
        yield from until(lambda: runs(tab_of(win, sid).pty_id))

    # -- a switch, and back --
    yield from go(A)
    pty_a = tab_of(win, A).pty_id
    check("A opens in the window's one tab", shown(win) == [A] and runs(pty_a), shown(win))
    # Widgets in a cycle are freed by the collector alone, and it runs on the
    # main thread whichever thread allocates what makes it due (gcmain). The
    # main loop waits out the worker here, so nothing else could have run it.
    finalized: list = []
    collected: list = []

    def note(phase, _info) -> None:
        if phase == "start":
            collected.append(threading.current_thread().name)

    for _ in range(20):
        Hunk(finalized)
    gc.callbacks.append(note)
    worker = threading.Thread(target=churn, name="worker")
    worker.start()
    worker.join()
    gc.callbacks.remove(note)
    check("a worker thread's allocations start no collection", collected == [], sorted(set(collected)))
    check("...and finalize no widget", finalized == [], sorted(set(finalized)))
    yield from until(lambda: len(finalized) == 40, 30)
    check("...the main loop does", len(finalized) == 40 and set(finalized) == {threading.main_thread().name},
          (len(finalized), sorted(set(finalized))))
    yield from go(B)
    pty_b = tab_of(win, B).pty_id
    check("opening B leaves one tab, B's, selected",
          shown(win) == [B] and win.tab_view.get_selected_page() is win._page_for(B), shown(win))
    check("A runs on in the service", runs(pty_a), store.agent_ptys())
    yield 400
    check("the record names B alone, and as the active one",
          (on_disk().get_open_tabs(), on_disk().get_setting("last_active_session")) == ([B], B),
          (on_disk().get_open_tabs(), on_disk().get_setting("last_active_session")))
    yield from until(lambda: store.get_item(A).running)
    check("...as a running row", store.get_item(A).running and store.pty_for(A) == pty_a)
    yield from go(A)
    check("opening A again attaches the pty it had", tab_of(win, A).pty_id == pty_a,
          (tab_of(win, A).pty_id, pty_a))
    check("...with no second spawn, and B running on",
          sorted(store.agent_ptys()) == sorted([pty_a, pty_b]) and runs(pty_b), store.agent_ptys())
    check("nothing was said", TOASTS == [] and win.get_visible_dialog() is None, TOASTS)

    # -- what A was flagged with outlives the switch, and coming back reads it --
    store.set_unread(A, True)
    yield from until(lambda: store.get_item(A).unread)
    yield from go(B)
    yield 400
    check("a session put away unread stays flagged", store.get_item(A).unread and runs(pty_a))
    yield from go(A)
    yield from until(lambda: not store.get_item(A).unread)
    check("...until it is opened again", not store.get_item(A).unread)

    # -- a new-chat screen --
    win._launch_new_session(REPO, win._default_provider(), None, False)
    yield from until(lambda: win.tab_view.get_n_pages() == 1 and tabs(win)[0].is_new_chat)
    check("a new chat puts the session away", len(tabs(win)) == 1 and tabs(win)[0].is_new_chat and runs(pty_a),
          shown(win))
    draft_id = win._placeholder_pages[win.tab_view.get_selected_page()]
    tabs(win)[0]._new_chat.set_text("half a first prompt")
    yield from go(B)
    check("opening a session puts the screen away", shown(win) == [B], shown(win))
    draft = win.state.get_new_chat_draft(draft_id) or {}
    check("...its text kept as a draft with a row",
          newchat.is_draft_id(draft_id) and draft.get("text") == "half a first prompt"
          and draft_id in win.sidebar.row_order(), (draft, win.sidebar.row_order()))

    # -- a command in the terminal panel --
    yield from go(A)
    tab = tab_of(win, A)
    shell = tab.open_panel_shell()
    yield from until(lambda: shell._view.pty is not None)
    shell.run_command("sleep 1000")
    yield from until(tab.panel_has_running_command)
    left = shell.pty_id
    yield from go(B)
    check("a tab with a command in its panel goes too, with nothing said", shown(win) == [B] and TOASTS == [],
          (shown(win), TOASTS))
    check("...its command running on", runs_in_shell(left), left)
    yield from go(A)
    tab = tab_of(win, A)
    shell = tab.panel_shells()[0]
    shell._write(b"\x03")
    yield from until(lambda: not tab.panel_has_running_command())

    # -- an unsaved editor buffer --
    tab.open_in_editor(NOTES)
    yield from until(lambda: tab._editor.open_paths() == [NOTES])
    opened = next(iter(tab._editor._open.values()))
    yield from until(opened.view.get_editable)
    opened.buffer.insert(opened.buffer.get_end_iter(), "typed\n")
    yield from until(lambda: tab.editor_dirty_count() == 1)
    TOASTS.clear()
    yield from go(B, until_alone=False)
    yield from until(lambda: TOASTS)
    check("a tab with an unsaved file stays beside B", sorted(shown(win)) == [A, B], shown(win))
    unsaved_said = "“Session A” stays open: its editor has unsaved changes"
    check("...and says so", TOASTS == [unsaved_said], TOASTS)
    win._make_room()
    check("...once", TOASTS == [unsaved_said], TOASTS)
    yield 400
    check("with two tabs the record says which is selected",
          (sorted(on_disk().get_open_tabs()), on_disk().get_setting("last_active_session")) == ([A, B], B),
          (on_disk().get_open_tabs(), on_disk().get_setting("last_active_session")))
    yield from go(A)
    check("selecting the kept tab puts B away", shown(win) == [A] and tab_of(win, A) is tab, shown(win))
    tab.editor_save()
    yield from until(lambda: tab.editor_dirty_count() == 0)
    TOASTS.clear()
    yield from go(B)
    check("saved, it goes at the next switch", shown(win) == [B] and TOASTS == [] and runs(pty_a), shown(win))

    # -- this computer lent to the session --
    e2e_service.drop_local(app._service_link)
    win.apply_families()
    win.state.set_setting("reach_routes", ["192.168.77.0/24"])  # and not this machine's own
    for kind, how in (("exec", {"exec_": True}), ("net", {"net": True})):  # each of the chip's boxes
        yield from go(A)
        check("a session lent nothing", app.reach_client.lent() == {})
        app.reach_client.set_session(pty_a, A, **how)
        TOASTS.clear()
        yield from go(B)
        check(f"a tab whose session is lent this computer ({kind}) goes too",
              shown(win) == [B] and TOASTS == [] and runs(pty_a), (shown(win), TOASTS))
        check("...and the session keeps it", app.reach_client.lent() == {pty_a: kind}, app.reach_client.lent())
        app.reach_client.set_session(pty_a, A, net=False, exec_=False)
    apilink.current().call({"t": "debug.local", "local": True})
    app._service_link.local = True

    # -- a session another one started --
    count = win.tab_view.get_n_pages()
    app.tool_client._on_pty_show({"t": "pty.show", "pty": pty_a, "cwd": REPO,
                                   "handle": tab_of(win, B).session.handle})
    yield 300
    check("a session started for this one opens no tab", win.tab_view.get_n_pages() == count == 1, shown(win))

    # -- back to back --
    for sid in (A, B, A, B, A):
        win.open_session(store.get_session(sid))
        while GLib.MainContext.default().iteration(False):
            pass
    yield from until(lambda: shown(win) == [A])
    yield 500
    check("sessions opened back to back end in one tab", shown(win) == [A], shown(win))
    check("...and none of them ended", runs(pty_a) and runs(pty_b), store.agent_ptys())

    # -- a reopen --
    win.reopen_open_tabs([A, B], active=B)
    yield 300
    check("a reopen adds nothing over a tab that is there", shown(win) == [A], shown(win))
    win.detach_page(win._page_for(A))
    yield from until(lambda: win.tab_view.get_n_pages() == 0)
    win.reopen_open_tabs([A, B], active=B)
    yield from until(lambda: shown(win) == [B])
    yield 300
    check("over an empty window it brings back the active one alone", shown(win) == [B], shown(win))

    # -- another window --
    other = app.open_new_window()
    other.open_session(store.get_session(A))
    yield from until(lambda: shown(other) == [A] and runs(pty_a))
    check("each window has its own tab", shown(win) == [B] and shown(other) == [A], (shown(win), shown(other)))
    win.hand_over_page(win._page_for(B), other)
    yield from until(lambda: shown(other) == [B])
    check("a tab handed to a window puts that window's away",
          shown(other) == [B] and shown(win) == [] and runs(pty_a) and runs(pty_b), (shown(win), shown(other)))

    # -- a new session nobody used --
    def new_session(ready: bool = True):
        """A new chat's *Empty Session*; its tab, at its empty box unless
        *ready* is off."""
        win._launch_new_session(REPO, win._default_provider(), None, False)
        yield from until(lambda: win.tab_view.get_selected_page().get_child().is_new_chat)
        tab = win.tab_view.get_selected_page().get_child()
        tab._new_chat.composer.emit("send-requested", "")
        yield from until(lambda: tab.pty_id is not None)
        if ready:
            # What is typed before the first redraw is through goes nowhere
            # (`ptyclient`'s guard), so it is no use of the session.
            yield from until(lambda: tab.unstarted_thread() and not tab._view.guarded)
        return tab

    def after_a_switch(tab, ends: bool = False):
        """A is opened over *tab*; whether its session runs on, and whether
        the sidebar has a row for it: a "New session" one, or the session's
        own once a prompt gave it an id. *ends*: one that is ending is waited
        for, the service having to say so."""
        pty = tab.pty_id
        yield from go(A)

        def now() -> tuple[bool, bool]:
            rows = win.sidebar.row_order()
            sid = (store.agent_ptys().get(pty) or {}).get("session")
            return pty in store.agent_ptys() and runs(pty), f"pty:{pty}" in rows or (bool(sid) and sid in rows)

        if ends:
            yield from until(lambda: now() == gone)
        else:
            yield 300
            # The row of a session that just got its id follows the id by a
            # scan, a second or so in which it has none.
            yield from until(lambda: now() == runs_on)
        return now()

    gone, runs_on = (False, False), (True, True)

    win.present()
    yield from go(A)
    tab = yield from new_session()
    sent: list[bytes] = []
    send_input = tab._client.send_input
    tab._client.send_input = lambda pty, data: (sent.append(data), send_input(pty, data))[1]
    tab.grab_terminal_focus()
    yield from until(lambda: b"\x1b[I" in sent, 3)
    tab.terminal.emit("commit", "\x1b[<35;10;5M", 11)  # what VTE says of a pointer that moves over it
    yield 100
    win.sidebar.child_focus(0)
    yield from until(lambda: b"\x1b[O" in sent, 3)
    check("the terminal reported a motion and its focus going, by itself",
          b"\x1b[<35;10;5M" in sent and b"\x1b[O" in sent, sent)
    check("...which is nobody using the session", tab.untouched(), (tab.unstarted_thread(), tab._view.touched))
    # Past the tab: a call through it would count as somebody using the session.
    ask = {"t": "debug.session.call", "pty": tab.pty_id, "name": "pty.had_input"}
    check("...nor anything sent to it, as the service counts",
          app._service_link.call(ask).get("value") is False)
    TOASTS.clear()
    ran = yield from after_a_switch(tab, ends=True)
    check("a switch ends a new session nobody used", ran == gone and shown(win) == [A] and TOASTS == [],
          (ran, shown(win), TOASTS))

    tab = win.start_background_session(REPO)
    win.tab_view.set_selected_page(win.tab_view.get_page(tab))
    yield from until(tab.unstarted_thread)
    ran = yield from after_a_switch(tab, ends=True)
    check("...one started with no new-chat screen too", ran == gone, ran)

    def types(tab, text: str) -> None:
        tab.terminal.emit("commit", text, len(text))  # as VTE says a key

    def deletes_it_again(tab) -> None:
        types(tab, "x")
        types(tab, "\x7f")

    def drops_a_file(tab) -> None:
        tab._on_drop(None, Gdk.FileList.new_from_array([Gio.File.new_for_path(NOTES)]), 0, 0)

    def drops_one_still_uploading(tab) -> None:
        # A remote window's, before the service has the file.
        from collins import remoteuploads
        local, upload = remoteuploads.is_local, remoteuploads.upload_files
        remoteuploads.is_local, remoteuploads.upload_files = lambda: False, lambda *_a, **_k: None
        try:
            drops_a_file(tab)
        finally:
            remoteuploads.is_local, remoteuploads.upload_files = local, upload

    def opens_the_composer(tab):
        tab.open_composer()
        yield from until(tab.composer_open)
        tab.close_composer()
        yield from until(lambda: not tab.composer_open())

    def answers_a_phone(tab):
        # A prompt by Claude Code's Remote Control passes no terminal: the
        # turn's progress reports are all there is of it, and here it is over
        # before the switch, so the row's busy mark is not what keeps it.
        with open(f"/proc/{tab.session.child_pid()}/fd/1", "wb", buffering=0) as screen:
            screen.write(b"\x1b]9;4;3;\x1b\\")
            yield from until(lambda: not tab.unstarted_thread())  # it stands: no blip
            screen.write(b"\x1b]9;4;0;\x1b\\")

    kept: list[int] = []
    for what, use in (
        ("a key typed into it", lambda tab: types(tab, "x")),
        ("a key typed and deleted again", deletes_it_again),
        ("a paste", lambda tab: types(tab, "\x1b[200~some words\x1b[201~")),
        ("a click in it", lambda tab: types(tab, "\x1b[<0;10;5M")),
        ("a file dropped on it", drops_a_file),
        ("a file dropped on it, still on its way", drops_one_still_uploading),
        ("a model picked from its menu", lambda tab: tab.switch_model("opus")),
        ("an effort picked from its menu", lambda tab: tab.switch_effort("high")),
        ("its composer opened and closed", opens_the_composer),
        ("a turn nobody here asked for", answers_a_phone),
        ("another device taking its size", lambda tab: tab._view.on_event(
            {"t": "pty", "pty": tab.pty_id, "active": False, "cols": 80, "rows": 24, "sized_for": "another"})),
    ):
        tab = yield from new_session()
        used = use(tab)
        if used is not None and hasattr(used, "send"):
            yield from used
        pty = tab.pty_id
        ran = yield from after_a_switch(tab)
        check(f"with {what} it runs on", ran == runs_on, ran)
        kept.append(pty)

    with open(f"{E2E}/bin/slow", "w"):  # a stand-in shows no box while this exists
        pass
    tab = yield from new_session(ready=False)
    yield from until(tab._agent_is_running)
    kept.append(tab.pty_id)
    ran = yield from after_a_switch(tab)
    os.remove(f"{E2E}/bin/slow")
    check("one whose CLI is still starting runs on", ran == runs_on, ran)

    tab = yield from new_session()
    pty = tab.pty_id
    kept.append(pty)
    win.detach_page(win.tab_view.get_page(tab))
    yield from until(lambda: win.tab_view.get_n_pages() == 0)
    tab = win.open_running_pty(pty)
    yield from until(tab.unstarted_thread)
    ran = yield from after_a_switch(tab)
    check("one detached and shown again runs on", ran == runs_on, ran)
    win.detach_page(win._page_for(A))
    yield from until(lambda: win.tab_view.get_n_pages() == 0)
    win.open_running_pty(pty, background=True, cwd=REPO)  # `pty.show`, in a window that shows none
    yield from until(lambda: win._page_for_pty(pty) is not None)
    tab = win._page_for_pty(pty).get_child()
    yield from until(tab.unstarted_thread)
    ran = yield from after_a_switch(tab)
    check("one another session started, shown here, runs on", ran == runs_on, ran)

    for used in (True, False):
        tab = yield from new_session()
        pty = tab.pty_id
        if used:
            types(tab, "x")
            kept.append(pty)
        win.hand_over_page(win.tab_view.get_page(tab), other)
        yield from until(lambda: tabs(other) == [tab])
        yield 200
        other.open_session(store.get_session(B))
        yield from until(lambda: shown(other) == [B])
        if used:
            yield 300
        else:
            yield from until(lambda: pty not in store.agent_ptys())
        check(f"moved to another window it {'runs on if it was used' if used else 'ends if nobody used it'}",
              (pty in store.agent_ptys()) == used, store.agent_ptys())
    check("none of those left running has ended since", all(map(runs, kept)), (kept, store.agent_ptys()))
    for pty in kept:
        apilink.current().call({"t": "close", "pty": pty, "mode": "kill"})
    yield from until(lambda: not set(kept) & set(store.agent_ptys()))

    # -- a fork in front of a kept tab --
    other.detach_page(other._page_for(B))
    yield from until(lambda: other.tab_view.get_n_pages() == 0)
    other.close()  # one window left, whose tabs the record is about
    yield from go(A)
    tab_of(win, A).open_in_editor(NOTES)
    yield from until(lambda: tab_of(win, A)._editor.open_paths() == [NOTES])
    opened = next(iter(tab_of(win, A)._editor._open.values()))
    yield from until(opened.view.get_editable)
    opened.buffer.insert(opened.buffer.get_end_iter(), "typed\n")
    yield from until(lambda: tab_of(win, A).editor_dirty_count() == 1)
    with open(f"{E2E}/bin/slow", "w"):  # its box comes long after its page, as the real CLI's does
        pass
    win.open_session(store.get_session(A), fork=True)
    fork = win.tab_view.get_selected_page().get_child()
    pty = fork.pty_id
    entry = f"pty:{pty}"
    yield from until(lambda: runs(pty) and fork.has_running_command())
    yield from until(lambda: sorted(on_disk().get_open_tabs()) == [A, entry])
    check("a fork that is coming up is recorded",
          sorted(on_disk().get_open_tabs()) == [A, entry], on_disk().get_open_tabs())
    os.remove(f"{E2E}/bin/slow")
    yield from until(fork.takes_prompt)
    yield from until(lambda: sorted(on_disk().get_open_tabs()) == [A])
    check("a fork nothing was typed into is no more kept than any new session",
          sorted(on_disk().get_open_tabs()) == [A], on_disk().get_open_tabs())
    fork.feed_child_text("half a prompt")
    yield from until(lambda: not fork.unstarted_thread())
    yield from until(lambda: sorted(on_disk().get_open_tabs()) == [A, entry])
    check("a fork in front beside a kept tab is recorded as the active one",
          (sorted(on_disk().get_open_tabs()), on_disk().get_setting("last_active_session")) == ([A, entry], entry),
          (on_disk().get_open_tabs(), on_disk().get_setting("last_active_session")))
    tab_of(win, A).editor_save()  # or the detach asks about the file
    yield from until(lambda: tab_of(win, A).editor_dirty_count() == 0)
    win.detach_page(win.tab_view.get_page(fork))
    win.detach_page(win._page_for(A))
    yield from until(lambda: win.tab_view.get_n_pages() == 0)
    win.reopen_open_tabs([A, entry], active=entry)
    yield 500
    check("...and is the one a reopen brings back", [tab.pty_id for tab in tabs(win)] == [pty], shown(win))
    win.detach_page(win._page_for_pty(pty))
    yield from until(lambda: win.tab_view.get_n_pages() == 0)
    win.state.set_setting("restore_last_session", True)
    win.state.set_setting("last_active_session", entry)
    win.restore_last_session()
    yield 500
    check("...by the reopen-last-session setting too", [tab.pty_id for tab in tabs(win)] == [pty], shown(win))
    win.detach_page(win._page_for_pty(pty))
    apilink.current().call({"t": "close", "pty": pty, "mode": "kill"})
    yield from until(lambda: pty not in store.agent_ptys() and win.tab_view.get_n_pages() == 0)
    win.restore_last_session()
    yield 300
    check("...which opens nothing for one that has ended", win.tab_view.get_n_pages() == 0, shown(win))


gen = steps()


def step() -> bool:
    try:
        delay = next(gen)
    except StopIteration:
        finish()
        return GLib.SOURCE_REMOVE
    except Exception as exc:
        import traceback

        traceback.print_exc()
        check("the script ran to its end", False, exc)
        finish()
        return GLib.SOURCE_REMOVE
    GLib.timeout_add(delay, step)
    return GLib.SOURCE_REMOVE


def finish() -> None:
    e2e_service.settle()
    for pty in list(app.store.agent_ptys()):
        apilink.current().call({"t": "close", "pty": pty, "mode": "kill"})
    app.quit()


GLib.timeout_add(250, step)
app.run([])
e2e_service.clear_scratch(E2E)
print(f"\n{PASSED} passed, {FAILED} failed")
sys.exit(1 if FAILED or not PASSED else 0)
