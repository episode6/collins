#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""End-to-end check of what a service restart does to a window's one tab.

check_service_restart.py holds that every session outlives a restart. This is
the window's side, with one session tab a window:

- a new chat's first prompt the CLI has not taken yet: through a lost
  connection the service still holds it, and types it once. A restarted
  service holds none, so it is back in the tab's composer and the tab stays;
  once the session has its ID the copy is its draft, and a switch puts the tab
  away as any other. A reconnect sends nothing by itself that
  counts as somebody using the session;
- with no keeper every session ends with the service: the one in front is
  resumed, beside a tab that stands on a question about its unsaved file, and
  nothing is opened over a new-chat screen.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_service_restart_tabs.py
"""

import json
import os
import shutil
import sys
import tempfile
import threading
import time

E2E = tempfile.mkdtemp(prefix="collins-restarttabs-")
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
os.environ.pop("COLLINS_KEEPER", None)

REPO = f"{E2E}/repo"
PROJECT = f"{E2E}/projects/" + "".join(c if c.isalnum() else "-" for c in REPO)
A = "11111111-aaaa-4aaa-8aaa-111111111111"
B = "22222222-bbbb-4bbb-8bbb-222222222222"
NOTES = f"{REPO}/notes.txt"
HOLD = f"{E2E}/hold"  # a stand-in started while this exists shows no box until it goes
SENT_LOG = f"{E2E}/sent.log"  # every prompt a stand-in was sent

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

# The stand-in: the CLI's box and what is typed into it, a log of the prompts
# it was sent, a transcript with the first, and Ctrl+C to leave by. As the real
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
stage = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
cwd = os.getcwd()
folder = os.path.join(os.environ["COLLINS_PROJECTS_DIR"], "".join(c if c.isalnum() else "-" for c in cwd))
unsaved = "--resume" not in sys.argv
text = ""
tty.setraw(0)
sys.stdout.write("\x1b[?1004h\x1b[?1003h\x1b[?1006h")
sys.stdout.flush()
while os.path.exists(os.path.join(stage, "hold")):
    time.sleep(0.05)
while True:
    sys.stdout.write("\r\x1b[K\u276f\u00a0" + text)
    sys.stdout.flush()
    chunk = os.read(0, 4096)
    if not chunk or b"\x03" in chunk:
        break
    chunk = re.sub(rb"\x1b\[(?:[IO]|<[0-9;]*[Mm]|20[01]~)", b"", chunk)
    for char in chunk.decode("utf-8", "replace"):
        if char != "\r":
            text += char
            continue
        with open(os.path.join(stage, "sent.log"), "a") as fh:
            fh.write(text + "\n")
        sys.stdout.write("\r\n")
        if unsaved:
            unsaved, sid = False, str(uuid.uuid4())
            if "--session-id" in sys.argv:
                sid = sys.argv[sys.argv.index("--session-id") + 1]
            now = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
            with open(os.path.join(folder, sid + ".jsonl"), "w") as fh:
                fh.write(json.dumps({"type": "user", "cwd": cwd, "sessionId": sid, "timestamp": now,
                                     "message": {"role": "user", "content": text}}) + "\n")
        text = ""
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
from gi.repository import GLib  # noqa: E402

from collins import apilink, i18n, trust  # noqa: E402
from collins.app import App  # noqa: E402
from collins.connection import CONNECTED  # noqa: E402
from collins.state import AppState  # noqa: E402

i18n.init(AppState().get_setting("language"))
trust.trust_dir(REPO)
service = e2e_service.start_service()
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


def tab_of(win, sid: str):
    page = win._page_for(sid)
    return page.get_child() if page is not None else None


def link_answers() -> bool:
    try:
        return app._service_link is not None and bool(app._service_link.call({"t": "service.status"}))
    except Exception:
        return False


def sent() -> list[str]:
    """Every prompt a stand-in was sent."""
    try:
        with open(SENT_LOG, encoding="utf-8") as fh:
            return fh.read().splitlines()
    except OSError:
        return []


def said(sid: str | None) -> str:
    """The prompt the transcript of *sid* was begun with, the stand-in's only
    record."""
    try:
        with open(f"{PROJECT}/{sid}.jsonl", encoding="utf-8") as fh:
            return json.loads(fh.readline())["message"]["content"]
    except (OSError, ValueError, KeyError) as exc:
        return f"({exc!r})"


def steps():
    global service
    yield from until(lambda: app.get_active_window() is not None)
    win = app.get_active_window()
    yield from until(lambda: all(app.store.get_session(sid) is not None for sid in (A, B)))

    def reconnected():
        yield from until(lambda: app._connection.state == CONNECTED and link_answers(), 30)

    def restart(**how):
        global service
        e2e_service.stop_service(service)
        yield from until(lambda: app._connection.state != CONNECTED)
        service = e2e_service.start_service(**how)
        yield from reconnected()

    def held_prompt(words: str):
        """A new chat sent *words* to a CLI that does not show its box yet."""
        with open(HOLD, "w", encoding="utf-8"):
            pass
        win._launch_new_session(REPO, win._default_provider(), None, False)
        yield from until(lambda: win.tab_view.get_selected_page().get_child().is_new_chat)
        tab = win.tab_view.get_selected_page().get_child()
        tab._new_chat.composer.emit("send-requested", words)
        yield from until(lambda: tab.pty_id is not None and tab._agent_is_running())
        check("a first prompt waits for the CLI's box", tab.prompt_owed() and words not in sent())
        return tab

    # A connection lost while the service stays up.
    tab = yield from held_prompt("wait for me")
    app._service_link._lost("dropped by the check")
    yield from until(lambda: app._connection.state != CONNECTED)
    yield from reconnected()
    yield 700
    check("through a lost connection the service still holds it",
          tab.prompt_owed() and tab.capture_composer_draft() == "", tab.capture_composer_draft())
    os.remove(HOLD)
    yield from until(lambda: not tab.prompt_owed())
    yield from until(lambda: "wait for me" in sent())
    yield 300
    check("...and types it once, with nothing left in the composer",
          sent().count("wait for me") == 1 and tab.capture_composer_draft() == "",
          (sent(), tab.capture_composer_draft()))
    # The two below, with no ID yet through the restart, share this one's folder
    # on purpose.
    yield from until(lambda: tab.session_id is not None)
    check("...and the session has its ID", tab.session_id is not None)

    # A restart of the service, with two waiting.
    other = yield from held_prompt("forgotten on the way")
    tab = yield from held_prompt("typed before the word came")
    ptys = {other: other.pty_id, tab: tab.pty_id}
    words = {other: "forgotten on the way", tab: "typed before the word came"}
    yield from restart()
    yield from until(lambda: not other.prompt_owed() and not tab.prompt_owed())
    check("a restarted service has forgotten them, and each is back in its composer",
          all(t.pty_id == ptys[t] and t.capture_composer_draft() == words[t] for t in words),
          [(t.pty_id, t.capture_composer_draft()) for t in words])
    yield from until(lambda: app.store.get_session(A) is not None)
    win.open_session(app.store.get_session(A))
    yield from until(lambda: win.tab_view.get_n_pages() == 3)
    yield 500
    check("...whose tab stays when another session is opened",
          all(win._page_for_pty(pty) is not None for pty in ptys.values()), win.open_tab_entries())
    check("a reconnect sends nothing that counts as somebody using the session",
          not any(t.session.touched or t._view.touched for t in words),
          [(t.session.touched, t._view.touched) for t in words])
    os.remove(HOLD)
    yield from until(tab.takes_prompt)
    # What the service did just before it stopped, unheard here: typed it.
    app._service_link.call({"t": "write", "pty": tab.pty_id, "text": words[tab] + "\r"})
    yield from until(lambda: tab.session_id is not None)
    yield 200
    sid = tab.session_id
    check("a session that has its ID keeps the copy, as its draft",
          sid is not None and tab.capture_composer_draft() == words[tab]
          and app.state.get_session_draft(sid) == words[tab],
          (sid, tab.capture_composer_draft(), app.state.get_session_draft(sid or "")))
    check("...the one its own CLI wrote, and the other in its folder still has none",
          said(sid) == words[tab] and other.session_id is None, (sid, said(sid), other.session_id))
    yield from until(lambda: app.store.get_session(B) is not None)
    win.open_session(app.store.get_session(B))
    yield from until(lambda: tab not in tabs(win) and tab_of(win, B) is not None)
    yield 300
    check("...and a switch puts its tab away, the session running on, the draft kept",
          tab not in tabs(win) and other in tabs(win) and ptys[tab] in app.store.agent_ptys()
          and app.state.get_session_draft(sid or "") == words[tab],
          (win.open_tab_entries(), list(app.store.agent_ptys()), app.state.get_session_draft(sid or "")))
    yield from until(other.takes_prompt)
    line = "something else\r"
    other.terminal.emit("commit", line, len(line))  # as VTE says it was typed
    yield from until(lambda: other.session_id is not None)
    yield 200
    check("one sent another prompt here keeps it",
          other.session_id is not None and "something else" in sent()
          and other.capture_composer_draft() == words[other],
          (other.session_id, sent(), other.capture_composer_draft()))
    check("...under the ID of its own transcript",
          said(other.session_id) == "something else" and other.session_id != sid,
          (other.session_id, said(other.session_id), sid))

    # -- no keeper: the sessions end with the service -----------------------------------
    for page in [win.tab_view.get_nth_page(i) for i in range(win.tab_view.get_n_pages())]:
        win.detach_page(page)
    yield from until(lambda: win.tab_view.get_n_pages() == 0)
    for pty in list(app.store.agent_ptys()):
        apilink.current().call({"t": "close", "pty": pty, "mode": "kill"})
    yield from until(lambda: not app.store.agent_ptys())
    e2e_service.stop_service(service)
    yield from until(lambda: app._connection.state != CONNECTED)
    e2e_service._stop_keepers()
    os.environ["COLLINS_KEEPER"] = "none"
    service = e2e_service.start_service()
    yield from reconnected()
    status = app._service_link.call({"t": "service.status"})
    check("the service runs with no keeper", not status.get("keeper"), status)
    yield from until(lambda: all(app.store.get_session(sid) is not None for sid in (A, B)))

    front, kept = A, B
    win.open_session(app.store.get_session(kept))
    yield from until(lambda: win._page_for(kept) is not None)
    held = win._page_for(kept).get_child()
    yield from until(held._agent_is_running)
    held.open_in_editor(NOTES)
    yield from until(lambda: held._editor.open_paths() == [NOTES])
    opened = next(iter(held._editor._open.values()))
    yield from until(opened.view.get_editable)
    opened.buffer.insert(opened.buffer.get_end_iter(), "typed\n")
    yield from until(lambda: held.editor_dirty_count() == 1)
    win.open_session(app.store.get_session(front))
    yield from until(lambda: win._page_for(front) is not None)
    shown = win._page_for(front).get_child()
    yield from until(shown._agent_is_running)
    yield 700
    check("a session in front beside one kept for its unsaved file",
          win.tab_view.get_n_pages() == 2 and win.tab_view.get_selected_page() is win._page_for(front),
          win.open_tab_entries())
    old_pty = shown.pty_id
    gone_first: list[bool] = []
    reopen = win.reopen_open_tabs

    def reopen_open_tabs(entries, active=None):
        gone_first.append(shown not in tabs(win))
        reopen(entries, active=active)

    win.reopen_open_tabs = reopen_open_tabs
    yield from restart()
    yield from until(lambda: tab_of(win, front) is not None and tab_of(win, front).pty_id is not None)
    yield 700
    check("its dead tab was gone before the reopen", gone_first == [True], gone_first)
    page = win._page_for(front)
    check("the session in front is resumed on a new pty, and selected",
          page is not None and page.get_child().pty_id not in (None, old_pty)
          and win.tab_view.get_selected_page() is page, (old_pty, win.open_tab_entries()))
    check("...beside the other, which stands on its question",
          len(tabs(win)) == 2 and held in tabs(win)
          and win.tab_view.get_page(held) in win._close_asking and win.get_visible_dialog() is not None
          and held.editor_dirty_count() == 1, (win.tab_view.get_n_pages(), win.get_visible_dialog()))

    # A new-chat screen in front at the reconnect.
    win.get_visible_dialog().force_close()
    held.editor_save()
    yield from until(lambda: held.editor_dirty_count() == 0)
    if win.tab_view.get_page(held) is not None:
        win.tab_view.close_page(win.tab_view.get_page(held))
    yield from until(lambda: win.tab_view.get_n_pages() == 1)
    win._launch_new_session(REPO, win._default_provider(), None, False)
    yield from until(lambda: win.tab_view.get_n_pages() == 1
                     and win.tab_view.get_selected_page().get_child().is_new_chat)
    screen = win.tab_view.get_selected_page().get_child()
    app.keep_open_tabs([front])  # as another window that closed leaves its tab recorded
    yield from restart()
    yield 700
    check("nothing is opened over a new-chat screen",
          len(gone_first) == 2 and win.tab_view.get_n_pages() == 1
          and win.tab_view.get_selected_page().get_child() is screen, (gone_first, win.open_tab_entries()))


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
shutil.rmtree(E2E, ignore_errors=True)
print(f"\n{PASSED} passed, {FAILED} failed")
sys.exit(1 if FAILED or not PASSED else 0)
