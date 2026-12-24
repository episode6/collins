#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""End-to-end check that a switch between sessions loses nothing typed.

A window shows one session, and selecting another puts the first away
(check_single_tab.py). Text that has a home comes back with its session; text
that has none keeps its tab open, says so once, and lets it go at the next
switch once it was sent or cleared:

- a reply and a comment on a PR page, typed, blanked, and posted;
- a note being written on the git page, cancelled, blank, or opened on a saved
  one and left as it was;
- the composer of a session with no id yet;
- the prompt of a new chat, until the CLI has taken it: the tab goes by itself
  then. When the CLI never starts the prompt is back in the tab's composer,
  and a tab that closes with it leaves it as a new chat's draft;
- a composer, whose text comes back with it open, on a session still running
  and on one resumed, until it is sent; docked, in its box.

And the keyboard on the way: a search gone to while a session opens keeps it,
and a session opened from a row's menu has it once the menu is gone.

A real App on a real `collins-service`, a stand-in `claude` (slow to start, or
failing to, when told) and a stand-in `gh` that posts nothing.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_single_tab_text.py
"""

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

E2E = tempfile.mkdtemp(prefix="collins-tabtext-")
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

for args in (["init", "-q"], ["add", "."],
             ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "first"]):
    subprocess.run(["git", *args], cwd=REPO, check=True)
with open(NOTES, "a", encoding="utf-8") as fh:
    fh.write("a second line\n")

# The stand-in: the CLI's box, everything typed into it logged, a transcript
# once a first prompt went in, and Ctrl+C to leave by. `slow` beside it holds
# its box back, `broken` ends it at once.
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
here = os.path.dirname(os.path.abspath(__file__))
if os.path.exists(os.path.join(here, "broken")):
    sys.exit(1)
tty.setraw(0)
if os.path.exists(os.path.join(here, "slow")):
    time.sleep(3)
cwd = os.getcwd()
folder = os.path.join(os.environ["COLLINS_PROJECTS_DIR"], "".join(c if c.isalnum() else "-" for c in cwd))
sid = None if "--resume" not in sys.argv else "resumed"
sys.stdout.write("\r\x1b[K\u276f\u00a0")
sys.stdout.flush()
while True:
    chunk = os.read(0, 4096)
    if not chunk or b"\x03" in chunk:
        break
    with open(os.path.join(here, "typed"), "ab") as fh:
        fh.write(chunk)
    # As the CLI does: a sent line leaves an empty box, a Backspace erases.
    os.write(1, chunk.replace(b"\x7f", b"\b \b").replace(b"\r", "\r\n\u276f\u00a0".encode()))
    if b"\r" in chunk and sid is None:
        sid = str(uuid.uuid4())
        if "--session-id" in sys.argv:
            sid = sys.argv[sys.argv.index("--session-id") + 1]
        now = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
        with open(os.path.join(folder, sid + ".jsonl"), "w") as fh:
            fh.write(json.dumps({"type": "user", "cwd": cwd, "sessionId": sid, "timestamp": now,
                                 "message": {"role": "user", "content": "a new session"}}) + "\n")
"""
# Nothing here may reach the real gh: this one answers that all is well.
with open(f"{E2E}/bin/gh", "w", encoding="utf-8") as fh:
    fh.write("#!/bin/sh\ncat >/dev/null 2>&1 </dev/stdin\necho '{}'\n")
os.chmod(f"{E2E}/bin/gh", 0o755)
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

from collins import apilink, i18n, prdetail, trust  # noqa: E402
from collins.app import App  # noqa: E402
from collins.prstatus import PullRequest  # noqa: E402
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
PR_URL = "https://github.com/octo/demo/pull/7"
THREAD = "PRRT_thread1"


def pr_detail() -> prdetail.PullRequestDetail:
    said = prdetail.PrComment(author="reviewer", created_at="2026-12-01T09:00:00Z", body="Is this right?", url="")
    thread = prdetail.PrThread(id=THREAD, path="notes.txt", line=1, is_resolved=False, is_outdated=False,
                               comments=(said,))
    return prdetail.PullRequestDetail(
        summary=PullRequest(number=7, url=PR_URL, repository="octo/demo", title="A title", state="OPEN"),
        body="What it does.", author="me", created_at="2026-12-01T09:00:00Z", base_ref="main",
        head_ref="topic", base_oid="a", head_oid="b", head_repository="", additions=1, deletions=1,
        changed_files=0, labels=(), checks=(), timeline=(thread,), files=(), threads=(thread,),
        viewer_is_author=True,
    )


e2e_service.start_service(stubs={"pr_detail": prdetail.detail_record(pr_detail())})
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


def inside(widget):
    """*widget* and every widget in it."""
    yield widget
    child = widget.get_first_child()
    while child is not None:
        yield from inside(child)
        child = child.get_next_sibling()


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


def typed() -> str:
    """Everything the stand-ins were typed."""
    try:
        with open(f"{E2E}/bin/typed", encoding="utf-8", newline="") as fh:
            return fh.read()
    except OSError:
        return ""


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

    unsent = "“{}” stays open: it has text you have not sent"

    def stays(tab, title: str, what: str):
        """B is opened, and *tab* stays beside it with one toast."""
        TOASTS.clear()
        yield from go(B, until_alone=False)
        yield from until(lambda: TOASTS)
        yield 200
        check(f"{what} keeps the tab", len(tabs(win)) == 2 and tab in tabs(win), shown(win))
        check("...and it says so, once", TOASTS == [unsent.format(title)], TOASTS)

    def goes(what: str):
        """B is opened, and is the only tab."""
        TOASTS.clear()
        yield from go(B)
        check(f"{what} keeps nothing", shown(win) == [B] and TOASTS == [], (shown(win), TOASTS))

    def back(tab):
        win.tab_view.set_selected_page(win.tab_view.get_page(tab))
        yield from until(lambda: tabs(win) == [tab])

    # -- a PR page --
    yield from go(A)
    tab = tab_of(win, A)
    pty_a = tab.pty_id
    tab.open_pr_page_url(PR_URL)
    yield from until(lambda: tab._find_pr_page(PR_URL) is not None and tab._find_pr_page(PR_URL)._thread_cards)
    page = tab._find_pr_page(PR_URL)
    reply = page._thread_cards[0][1]._text.get_buffer()
    reply.set_text("a reply nobody posted")
    yield from stays(tab, "Session A", "a thread reply")
    yield from back(tab)
    check("...the reply still in its box",
          page._thread_cards[0][1]._text.get_buffer().get_property("text") == "a reply nobody posted")
    reply = page._thread_cards[0][1]._text.get_buffer()
    reply.set_text("  \n ")
    comment = page._composer._text.get_buffer()
    comment.set_text("a comment nobody posted")
    yield from stays(tab, "Session A", "a comment")
    yield from back(tab)
    page._composer._comment_btn.emit("clicked")
    yield from until(lambda: comment.get_property("text") == "")
    check("the comment is posted", comment.get_property("text") == "")
    yield from goes("a posted comment and a blank reply")
    check("the session ran on through it all", runs(pty_a), store.agent_ptys())

    # -- a note on the git page --
    yield from go(A)
    tab = tab_of(win, A)
    tab.open_git_page("unstaged")
    yield from until(lambda: tab._git_page is not None and tab._git_page.diff_view.add_note_at_cursor())
    view = tab._git_page.diff_view
    view.set_note_editor_text("half a note")
    yield from stays(tab, "Session A", "a note being written")
    yield from back(tab)
    check("...the note still in its editor", view.editing() and view.unsaved_note())
    view.cancel_note()
    yield from goes("a cancelled note")
    yield from go(A)
    tab = tab_of(win, A)
    yield from until(lambda: tab._git_page is not None and tab._git_page.diff_view.add_note_at_cursor())
    view = tab._git_page.diff_view
    view.set_note_editor_text(" ")
    yield from goes("an empty note editor")
    yield from go(A)
    tab = tab_of(win, A)
    yield from until(lambda: tab._git_page is not None and tab._git_page.diff_view.add_note_at_cursor())
    view = tab._git_page.diff_view
    view.set_note_editor_text("a whole note\nand why")
    view.commit_note()
    check("a saved note opens in its editor", view.edit_first_note() and view.editing() and len(view.notes()) == 1)
    yield from goes("a saved note opened and left as it was")

    # -- a floating composer, of a session with an id --
    def saved():
        return AppState().get_session_draft(A)

    yield from go(A)
    tab = tab_of(win, A)
    yield from until(tab.takes_prompt)
    yield 300
    check("a session with no draft opens no composer", not tab.composer_open())
    tab.open_composer()
    yield from until(tab.composer_open)
    tab._composer.set_text("half a prompt")
    yield from goes("a floating composer")
    yield from until(lambda: saved() == "half a prompt")
    yield from go(A)
    tab = tab_of(win, A)
    yield from until(tab.composer_open)
    check("it is open again, with its text",
          tab.composer_open() and tab._composer.peek_text() == "half a prompt",
          tab._composer and tab._composer.peek_text())
    yield from until(lambda: win.get_focus() is tab._composer._view)
    yield 200
    check("...and with the keyboard", win.get_focus() is tab._composer._view, win.get_focus())
    check("...the service keeping its copy", saved() == "half a prompt", saved())
    tab.close_composer()
    yield from until(lambda: saved() == "" and "half a prompt" in typed())
    check("closed, it goes back to the CLI's box and the copy goes",
          saved() == "" and "half a prompt" in typed(), saved())
    yield from go(B)
    yield from go(A)
    tab = tab_of(win, A)
    yield from until(tab._agent_is_running)
    yield 500
    check("...and the composer stays down on the next return", not tab.composer_open())

    # The session ends with a draft unsent, and is resumed on a slow CLI.
    pty = tab.pty_id
    yield from go(B)
    later = "a prompt for later"
    win.state.set_session_draft(A, later)
    win.state.flush_drafts(A)
    apilink.current().call({"t": "close", "pty": pty, "mode": "kill"})
    yield from until(lambda: pty not in store.agent_ptys())
    with open(f"{E2E}/bin/slow", "w", encoding="utf-8"):
        pass
    # A machine slow to draw: nothing at an idle's priority runs until the
    # user has gone to the search.
    drawing = [True]
    GLib.idle_add(lambda: drawing[0], priority=GLib.PRIORITY_DEFAULT_IDLE - 1)
    try:
        win.open_session(store.get_session(A))
        yield from until(lambda: tab_of(win, A) is not None and tab_of(win, A)._agent_is_running())
        tab = tab_of(win, A)
        pty_a = tab.pty_id
        check("a resumed session's waits for the CLI's box", not tab.composer_open() and not tab.takes_prompt())
        win.sidebar.search_btn.set_active(True)
        win.sidebar.search_entry.grab_focus()
        held = win.get_focus()
    finally:
        drawing[0] = False
    yield 200
    check("...and the search keeps the keyboard it was given", win.get_focus() is held, win.get_focus())
    os.remove(f"{E2E}/bin/slow")
    yield from until(tab.composer_open)
    yield 300
    check("...then opens, with its text",
          tab.composer_open() and tab._composer.peek_text() == later)
    check("...and leaves the keyboard where the user put it", win.get_focus() is held, win.get_focus())
    tab._on_composer_send(None, tab._composer.peek_text())
    yield from until(lambda: later in typed() and saved() == "")
    check("sent, the draft is spent", later in typed() and saved() == "", saved())
    yield from go(B)
    yield from go(A)
    tab = tab_of(win, A)
    yield from until(tab._agent_is_running)
    yield 500
    check("...and the composer stays down", not tab.composer_open())

    # Opened from a row's menu, which has the keyboard until it closes.
    win.sidebar.search_entry.grab_focus()
    win.sidebar.show_row_menu(win.sidebar._rows[B], 40, 10)
    yield from until(lambda: win.sidebar._row_menu is not None and win.sidebar._row_menu[0].get_mapped())
    menu = win.sidebar._row_menu[0]
    yield from until(lambda: win.get_focus() is not None and win.get_focus().is_ancestor(menu))
    menu_open = next(w for w in inside(menu)
                     if type(w).__name__ == "GtkModelButton" and w.get_property("text") == i18n._("Open"))
    menu_open.activate()
    yield from until(lambda: tab_of(win, B) is not None and tab_of(win, B)._agent_is_running())
    yield 500
    check("a session opened from a row's menu has the keyboard",
          not menu.get_mapped() and win.get_focus() is tab_of(win, B).terminal, win.get_focus())

    # Another client shows the session too, and sends the draft from there.
    for text, up in ((later, False), (later + ", and more", True)):
        yield from go(B)
        win.state.set_session_draft(A, later)
        win.state.flush_drafts(A)
        yield from until(lambda: saved() == later)
        yield from go(A)
        tab = tab_of(win, A)
        yield from until(tab.composer_open)
        tab._composer.set_text(text)
        apilink.current().call({"t": "state.set", "key": "session_drafts", "entry": A, "value": None})
        yield from until(lambda: tab._filed_draft == "")
        yield 100
        check("written in since, a draft spent elsewhere keeps its text" if up
              else "a draft spent elsewhere leaves the composer here",
              tab.composer_open() is up and tab._composer.peek_text() == (text if up else ""),
              (tab.composer_open(), tab._composer.peek_text()))
    tab._composer.set_text("")
    yield from go(B)
    check("...and an emptied one saves nothing", saved() == "", saved())

    # -- a docked composer, of a session with an id --
    yield from go(A)
    tab = tab_of(win, A)
    yield from until(tab._agent_is_running)
    tab.open_composer()
    yield from until(tab.composer_open)
    tab.dock_composer()
    tab._composer.set_text("half a prompt, docked")
    for turn in ("", " a second time"):
        yield from goes("a docked composer")
        yield from go(A)
        tab = tab_of(win, A)
        yield from until(lambda: tab._composer is not None and tab._composer.peek_text())
        check(f"its text is back in the docked box{turn}",
              tab._composer_page is not None and tab._composer.peek_text() == "half a prompt, docked"
              and tab._composer_stash == "", (tab._composer and tab._composer.peek_text(), tab._composer_stash))
    tab._composer.set_text("")
    yield from go(B)
    yield from go(A)
    tab = tab_of(win, A)
    yield from until(lambda: tab._composer_page is not None)
    check("a box that was emptied comes back empty", tab._composer.peek_text() == "" and tab._composer_stash == "")

    # -- a session with no id yet --
    def new_chat(prompt: str, win=win):
        """A new chat's screen, sent with *prompt*; its tab."""
        win._launch_new_session(REPO, win._default_provider(), None, False)
        yield from until(lambda: win.tab_view.get_selected_page().get_child().is_new_chat)
        tab = win.tab_view.get_selected_page().get_child()
        tab._new_chat.composer.emit("send-requested", prompt)
        yield from until(lambda: tab.pty_id is not None)
        return tab

    tab = yield from new_chat("")
    check("an Empty Session waits for no prompt", not tab.prompt_owed())
    pty = tab.pty_id
    yield from until(tab._agent_is_running)
    tab.open_composer()
    yield from until(tab.composer_open)
    tab._composer.set_text("words with no session to go to")
    yield from stays(tab, "repo", "a composer of a session with no id")
    yield from back(tab)
    tab._composer.set_text("")
    yield from goes("an emptied one")
    check("...and its session runs on", runs(pty), store.agent_ptys())

    # -- a new chat's prompt, on its way --
    with open(f"{E2E}/bin/slow", "w"):
        pass
    tab = yield from new_chat("the first prompt")
    pty = tab.pty_id
    TOASTS.clear()
    win.open_session(store.get_session(B))
    yield 1000
    check("a new chat stays while its prompt is not typed, and nothing is said",
          len(tabs(win)) == 2 and tab.prompt_owed() and "first prompt" not in typed() and TOASTS == [],
          (shown(win), typed(), TOASTS))
    yield from until(lambda: shown(win) == [B], 20)
    check("...and goes by itself once it is", shown(win) == [B] and TOASTS == [], (shown(win), TOASTS))
    yield from until(lambda: "the first prompt\r" in typed())
    check("the prompt went in once, and its session runs",
          typed().count("the first prompt\r") == typed().count("first prompt") == 1 and runs(pty), typed())
    os.remove(f"{E2E}/bin/slow")

    # -- and one whose CLI never starts --
    with open(f"{E2E}/bin/broken", "w"):
        pass
    tab = yield from new_chat("a prompt with no taker")
    TOASTS.clear()
    win.open_session(store.get_session(B))
    yield from until(lambda: TOASTS, 30)
    check("a CLI that never starts hands the prompt back to the tab, which stays",
          tab in tabs(win) and tab.capture_composer_draft() == "a prompt with no taker" and not tab.prompt_owed(),
          (shown(win), tab.capture_composer_draft()))
    check("...and says so, once", TOASTS == [unsent.format("repo")], TOASTS)
    os.remove(f"{E2E}/bin/broken")
    drafts = set(win.state.get_new_chat_drafts())

    def new_draft() -> tuple:
        found = {k: v for k, v in win.state.get_new_chat_drafts().items() if k not in drafts}
        return next(iter(found.items())) if len(found) == 1 else (None, found)

    TOASTS.clear()
    win.tab_view.close_page(win.tab_view.get_page(tab))
    yield from until(lambda: tab not in tabs(win))
    draft_id, draft = new_draft()
    kept_words = "Your unsent prompt was kept as a draft"
    check("closed by hand, its prompt is kept as a draft",
          draft_id is not None and draft.get("text") == "a prompt with no taker" and draft.get("cwd") == REPO
          and TOASTS == [kept_words], (draft, TOASTS))
    drafts.add(draft_id)

    # -- and one whose shell ends first --
    with open(f"{E2E}/bin/slow", "w"):
        pass
    tab = yield from new_chat("a prompt cut off")
    TOASTS.clear()
    child = apilink.current().call({"t": "pty.info", "pty": tab.pty_id})["child_pid"]
    check("...which is still waited for", tab.prompt_owed())
    os.kill(child, signal.SIGKILL)
    yield from until(lambda: tab not in tabs(win))
    yield 300
    draft_id, draft = new_draft()
    check("a shell that ends with the prompt untyped leaves it as a draft",
          draft_id is not None and draft.get("text") == "a prompt cut off" and draft.get("cwd") == REPO
          and draft_id in win.sidebar.row_order() and TOASTS == [kept_words], (draft, TOASTS))
    win._open_new_chat_draft(draft_id)
    yield from until(lambda: tabs(win) and win.tab_view.get_selected_page().get_child().is_new_chat)
    tab = win.tab_view.get_selected_page().get_child()
    check("...whose row opens it on a new-chat screen", tab.is_new_chat and tab.new_chat_text() == "a prompt cut off")
    os.remove(f"{E2E}/bin/slow")
    yield from go(B)
    check("the sessions switched away from all run", runs(pty_a) and runs(pty), store.agent_ptys())

    # -- a window that goes, or hides --
    def composed(window, text: str):
        """A session with no id in *window*, *text* in its composer; its tab."""
        tab = yield from new_chat("", window)
        yield from until(lambda: tab.unstarted_thread() and not tab._view.guarded)
        tab.open_composer()
        yield from until(tab.composer_open)
        # The open lifts what the CLI's box holds, and proves it empty after:
        # nothing is typed there meanwhile.
        yield from until(lambda: tab.probe("cut_seq") and not tab.probe("cut_settling")
                         and tab.probe("cut_pending") is None)
        tab._composer.set_text(text)
        return tab

    drafts |= set(win.state.get_new_chat_drafts())
    other = app.open_new_window()
    tab = yield from composed(other, "words left at a quit")
    pty = tab.pty_id
    tab.terminal.emit("commit", "x", 1)  # something in its own box: no unstarted thread, which a quit ends
    yield from until(lambda: not tab.unstarted_thread())
    TOASTS.clear()
    other.request_quit(detach=True)
    yield from until(lambda: other not in app.get_windows())
    yield 500
    draft_id, draft = new_draft()
    check("a quit that detaches keeps the text, as one draft",
          draft_id is not None and draft.get("text") == "words left at a quit" and draft.get("cwd") == REPO
          and TOASTS == [kept_words], (draft, TOASTS))
    check("...and the session runs on", runs(pty), store.agent_ptys())
    drafts.add(draft_id)

    other = app.open_new_window()
    tab = yield from composed(other, "words before a hide")
    TOASTS.clear()
    other._hide_window()
    yield 300
    check("a hide makes no draft and says nothing",
          not other.get_visible() and new_draft()[1] == {} and TOASTS == []
          and tab.capture_composer_draft() == "words before a hide", (new_draft(), TOASTS))
    other.present()
    yield from until(other.get_visible)
    tab._composer.set_text("words after a hide")
    other._hide_window()
    yield 300
    other.request_quit()
    yield from until(lambda: other not in app.get_windows())
    yield 500
    draft_id, draft = new_draft()
    check("a quit from there keeps what it says now, as one draft",
          draft_id is not None and draft.get("text") == "words after a hide" and TOASTS == [kept_words],
          (draft, TOASTS))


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
