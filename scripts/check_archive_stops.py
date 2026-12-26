#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""End-to-end check that putting a session away stops it.

A real App and a real `collins-service`, over sessions of a stand-in `claude`
that leaves on Ctrl+C. Held here (the row's timing is
`check_archive_running.py`'s):

- an idle session with no tab is archived with no question, its process ends
  and the toast says it was stopped; Undo brings the row back and no process;
- one that works is asked about, in a dialog that offers no detach;
- unsaved files and a command in the terminal panel are asked about with
  *Never Ask* too, and a Cancel archives nothing and ends nothing;
- a bulk archive and a project's say how many they stop, *Never Ask* leaves
  the question out, and a session of another project runs on; one with no id
  yet goes with its project;
- a trash ends the session first, then takes the file, which stays gone when
  the CLI had to be forced and writes as it dies; one that may be the file of
  a session nobody can name is refused, and says so, and an answer lost with
  the connection is told as that;
- a fork is a session of its own from its first prompt: its tab is filed under
  the id it was launched with, its row's archive ends it and leaves its origin
  running, and its origin's leaves it; before the prompt it is a running "New
  session" row, which its stop button ends. A CLI that takes no id at a fork
  leaves it one nobody can name;
- another window's tab of the session asks there, its Cancel cancels the
  archive here, and it closes when the session is stopped;
- a session archived by an earlier version while it ran is left running, told
  of once, and ended by the notification's *Stop Them*, which archives nothing:
  one only its project hides is back in the list with its project;
- one session picked in select mode takes its row's own road.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_archive_stops.py
"""

import atexit
import json
import os
import shutil
import sys
import tempfile
import threading
import time

E2E = tempfile.mkdtemp(prefix="collins-archivestop-")
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())
atexit.register(shutil.rmtree, E2E, True)

os.environ["SHELL"] = "/bin/bash"
os.environ["COLLINS_DEBUG_API"] = "1"
os.environ["COLLINS_APP_ID"] = f"com.episode6.Collins.E2E.{RUN}"
os.environ["COLLINS_PROJECTS_DIR"] = f"{E2E}/projects"
os.environ["COLLINS_CLAUDE_CONFIG"] = f"{E2E}/claude.json"
os.environ["COLLINS_CHATS_DIR"] = f"{E2E}/chats"
os.environ["COLLINS_PTY_STATE_DIR"] = f"{E2E}/pty"
os.environ["COLLINS_UPLOADS_DIR"] = f"{E2E}/uploads"
os.environ["XDG_CONFIG_HOME"] = f"{E2E}/config"
os.environ["XDG_STATE_HOME"] = f"{E2E}/state"
os.environ["XDG_CACHE_HOME"] = f"{E2E}/cache"
os.environ["COLLINS_USAGE_FIXTURE"] = f"{E2E}/usage.json"  # no word to Anthropic
os.environ.pop("COLLINS_KEEPER", None)

ALPHA, BETA, GAMMA, DELTA = (f"{E2E}/dev/{name}" for name in ("alpha", "beta", "gamma", "delta"))
ASKS = f"{E2E}/asks"  # what this script leaves for the stub, a file per session and word
NO_ID = f"{E2E}/no-id"  # while it is there the stub writes no transcript
OLD = f"{E2E}/old"  # while it is there the stub knows no --session-id
ASIDE = f"{E2E}/trashed"
STATE = f"{E2E}/config/collins/state.json"
SHIM = f"{E2E}/bin/claude"
NOTES = f"{ALPHA}/notes.txt"

for path in (f"{E2E}/projects", f"{E2E}/chats", f"{E2E}/bin", f"{E2E}/config/collins",
             ALPHA, BETA, GAMMA, DELTA, ASKS, ASIDE):
    os.makedirs(path, exist_ok=True)
with open(NOTES, "w", encoding="utf-8") as fh:
    fh.write("notes\n")
for path in (f"{E2E}/claude.json", f"{E2E}/usage.json"):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("{}")
with open(STATE, "w", encoding="utf-8") as fh:
    json.dump({"settings": {
        "welcome_seen": True, "gh_welcome_dismissed": True, "title_model": "none",
        "archive_on_claude_ai": False, "archive_worktree": "never",
    }}, fh)

# The stand-in: a transcript, the CLI's box, its progress hint while
# <sid>.busy is there, and Ctrl+C to leave by. With <sid>.stubborn it does not
# leave by that, takes two seconds over a SIGHUP, and writes its transcript as
# its last act. A fork given its id copies its origin's at its first input.
_SHIM = r"""#!/usr/bin/env python3
import json, os, select, signal, sys, time, tty, uuid
argv = sys.argv[1:]
if "--help" in argv:
    print("" if os.path.exists("@OLD@") else "  --session-id <uuid>")
    sys.exit(0)
if argv[:1] == ["agents"]:
    print("[]")
    sys.exit(0)
if "-p" in argv or "--version" in argv:
    sys.exit(0)
cwd = os.getcwd()
folder = os.path.join(os.environ["COLLINS_PROJECTS_DIR"], "".join(c if c.isalnum() else "-" for c in cwd))
os.makedirs(folder, exist_ok=True)
forks = "--fork-session" in argv
flags = ("--session-id",) if forks else ("--resume", "--session-id")
named = [argv[argv.index(flag) + 1] for flag in flags if flag in argv]
sid = named[0] if named else str(uuid.uuid4())
transcript = os.devnull if os.path.exists("@NO_ID@") else os.path.join(folder, sid + ".jsonl")

def write(text):
    now = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
    with open(transcript, "a") as fh:
        fh.write(json.dumps({"type": "user", "cwd": cwd, "sessionId": sid, "timestamp": now,
                             "message": {"role": "user", "content": text}}) + "\n")

def asked(word):
    return os.path.exists(os.path.join("@ASKS@", sid + "." + word))

def hung_up(*_args):
    if asked("stubborn"):
        time.sleep(2)
        write("last words")
        open(os.path.join("@ASKS@", sid + ".died"), "w").close()
    os._exit(0)

def copied(origin):
    with open(os.path.join(folder, origin + ".jsonl")) as fh:
        said = fh.read().replace(origin, sid)
    with open(transcript, "a") as fh:
        fh.write(said)

signal.signal(signal.SIGHUP, hung_up)
owed = argv[argv.index("--resume") + 1] if forks and named else ""
if not owed:
    write("a session")
tty.setraw(0)
sys.stdout.write("\r\x1b[K\u276f\u00a0")
sys.stdout.flush()
working = False
while True:
    if working != asked("busy"):
        working = not working
        sys.stdout.write("\x1b]9;4;3;\x07" if working else "\x1b]9;4;0;\x07")
        sys.stdout.flush()
    if select.select([0], [], [], 0.1)[0]:
        try:
            chunk = os.read(0, 4096)
        except OSError:
            break
        if not chunk or (b"\x03" in chunk and not asked("stubborn")):
            break
        if owed and b"\r" in chunk:
            copied(owed)
            owed = ""
if asked("stubborn"):
    hung_up()
"""
with open(SHIM, "w", encoding="utf-8") as fh:
    fh.write(_SHIM.replace("@ASKS@", ASKS).replace("@NO_ID@", NO_ID).replace("@OLD@", OLD))
os.chmod(SHIM, 0o755)
os.environ["PATH"] = f"{E2E}/bin:{os.environ['PATH']}"

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Vte", "3.91")
import e2e_service  # noqa: E402
from gi.repository import GLib  # noqa: E402

from collins import apilink, i18n, notifycenter, trust  # noqa: E402
from collins.app import App  # noqa: E402
from collins.state import AppState  # noqa: E402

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
    print("timed out", file=sys.stderr, flush=True)
    os._exit(3)


threading.Thread(target=watchdog, daemon=True).start()
i18n.init(AppState().get_setting("language"))
for directory in (ALPHA, BETA, GAMMA, DELTA):
    trust.trust_dir(directory)
service = e2e_service.start_service(stubs={"transcripts_aside": ASIDE})
app = App()


def until(predicate, seconds: float = 10):
    for _ in range(int(seconds * 20)):
        if predicate():
            return True
        yield 50
    return bool(predicate())


def ask(sid: str, word: str, on: bool = True) -> None:
    path = os.path.join(ASKS, f"{sid}.{word}")
    if on:
        open(path, "w").close()
    elif os.path.exists(path):
        os.unlink(path)


def cli_is_old(old: bool) -> None:
    """Whether the stub takes `--session-id`. The service asks a CLI that has
    changed on the disk again."""
    if old:
        open(OLD, "w").close()
    else:
        os.unlink(OLD)
    os.utime(SHIM)


def asked_in(window):
    """The question up in *window*: (heading, body), or None."""
    dialog = window.get_visible_dialog()
    return None if dialog is None else (dialog.get_heading(), dialog.get_body())


def answer(window, response: str):
    dialog = window.get_visible_dialog()
    dialog.set_close_response(response)
    dialog.close()
    yield from until(lambda: window.get_visible_dialog() is not dialog, 5)
    yield 100


def toast(win) -> str:
    return win._undo_toast.get_title() if win._undo_toast is not None else ""


def running(win, *ptys: int) -> list[int]:
    return [pty for pty in ptys if win.store.pty_running(pty)]


def in_list(win, sid: str) -> bool:
    row = win.sidebar._rows.get(sid)
    return row is not None and row.get_sensitive() and not row.has_css_class("archiving")


def started(win, directory: str, name: str):
    """A session of *directory* called *name*, in the tab in front: its id and
    its pty."""
    tab = win.start_background_session(directory)
    tab.feed_child_text("\x7f")  # used, or it is given no transcript
    page = next(p for p in pages(win) if p.get_child() is tab)
    win.tab_view.set_selected_page(page)
    yield from until(
        lambda: tab.session_id and tab.takes_prompt() and in_list(win, tab.session_id)
        and win.store.pty_for(tab.session_id) == tab.pty_id
    )
    win.store.rename(tab.session_id, name)
    return tab.session_id, tab.pty_id


def pages(win) -> list:
    return [win.tab_view.get_nth_page(i) for i in range(win.tab_view.get_n_pages())]


def put_aside(win, sid: str):
    """Its tab closed, the session left running."""
    win.detach_page(win._page_for(sid))
    yield from until(lambda: win._page_for(sid) is None)


def working(win, sid: str, pty: int):
    """Put to work: a first Return, since a fresh session's progress hint is
    no turn before one, then the hint."""
    apilink.current().send_input(pty, b"\r")
    yield 300
    ask(sid, "busy")
    yield from until(lambda: win.store.is_busy(sid))
    yield 300


def undo(win, *sids: str):
    win._undo_archive_now()
    yield from until(lambda: all(in_list(win, sid) for sid in sids))


def resumed(win, sid: str):
    win.open_session(win.store.get_session(sid))
    yield from until(lambda: win.store.pty_for(sid) is not None and win._page_for(sid) is not None)
    yield from until(lambda: win._page_for(sid).get_child().takes_prompt())
    return win.store.pty_for(sid)


def dirty(tab, path: str):
    """An unsaved edit in *tab*'s editor."""
    tab.open_in_editor(path)
    yield from until(lambda: tab._editor.open_paths() == [path])
    opened = next(iter(tab._editor._open.values()))
    yield from until(opened.view.get_editable)
    opened.buffer.insert(opened.buffer.get_end_iter(), "typed\n")
    yield from until(lambda: tab.editor_dirty_count() == 1)


def one_session(win):
    a, pty_a = yield from started(win, ALPHA, "Session A")
    b, pty_b = yield from started(win, ALPHA, "Session B")
    yield from until(lambda: win._page_for(a) is None)
    check("A runs with no tab while the window shows B",
          running(win, pty_a, pty_b) == [pty_a, pty_b] and win._page_for(a) is None)
    win.archive_session(a)
    yield from until(lambda: win.state.is_archived(a))
    check("idle, A is archived with no question", win.state.is_archived(a) and asked_in(win) is None)
    check("...its process ended, and B's did not", running(win, pty_a, pty_b) == [pty_b])
    check("...and the toast says so", toast(win) == "Stopped and archived “Session A”", toast(win))
    yield from undo(win, a)
    check("Undo brings the row back, and no process", in_list(win, a) and win.store.pty_for(a) is None)

    # In a tab, at work.
    pty_a = yield from resumed(win, a)
    tab = win._page_for(a).get_child()
    yield from working(win, a, pty_a)
    win.archive_session(a)
    yield from until(lambda: asked_in(win))
    said = asked_in(win)
    check("working in its tab, it is asked about",
          said == ("Stop and archive this session?",
                   "“Session A” is working right now. The agent is asked to exit cleanly first."), said)
    check("...with no way to detach, Stop and Archive the default",
          said and not win.get_visible_dialog().has_response("extra")
          and win.get_visible_dialog().get_default_response() == "confirm")
    yield from answer(win, "cancel")
    yield 300
    check("cancelled, it runs on in its tab",
          running(win, pty_a) and win._page_for(a) is not None and in_list(win, a))

    # What is asked about whatever the setting says.
    win.state.set_setting("archive_running_session", "exit")
    yield from dirty(tab, NOTES)
    win.archive_session(a)
    yield from until(lambda: asked_in(win))
    check("with Never Ask, its unsaved file is asked about",
          asked_in(win) and asked_in(win)[0] == "Save Changes?", asked_in(win))
    yield from answer(win, "cancel")
    yield 500
    check("...and Cancel archives nothing and ends nothing",
          running(win, pty_a) and in_list(win, a) and not win.state.is_archived(a)
          and tab.editor_dirty_count() == 1)
    yield from bulk_with_unsaved(win, a, b, pty_a, pty_b, tab)
    tab.editor_save()
    yield from until(lambda: tab.editor_dirty_count() == 0)
    shell = tab.open_panel_shell()
    yield from until(lambda: shell._view.pty is not None)
    shell.run_command("sleep 1000")
    yield from until(tab.panel_has_running_command)
    win.archive_session(a)
    yield from until(lambda: asked_in(win))
    said = asked_in(win)
    check("...and a command in its panel",
          said == ("Stop and archive this session?",
                   "A command is still running in a terminal panel and will be terminated."), said)
    yield from answer(win, "confirm")
    yield from until(lambda: win.state.is_archived(a))
    check("answered, it is archived and stopped", win.state.is_archived(a) and not running(win, pty_a))
    ask(a, "busy", False)
    yield from undo(win, a)
    win.state.set_setting("archive_running_session", "ask")
    return a, b, pty_b


def bulk_with_unsaved(win, a, b, pty_a, pty_b, tab):
    items = [win.store.get_item(sid) for sid in (a, b)]
    win._on_sidebar_archive_many(win.sidebar, items)
    yield from until(lambda: asked_in(win))
    check("a bulk archive asks about the file too, and with Never Ask nothing before it",
          asked_in(win) and asked_in(win)[0] == "Save Changes?", asked_in(win))
    yield from answer(win, "cancel")
    yield 500
    check("...whose Cancel leaves every one of them running",
          running(win, pty_a, pty_b) == [pty_a, pty_b] and in_list(win, a) and in_list(win, b))


def several(win, a, b, pty_b):
    c, pty_c = yield from started(win, BETA, "Session C")
    yield from working(win, c, pty_c)
    d, pty_d = yield from started(win, BETA, "Session D")
    yield from until(lambda: win._page_for(c) is None)
    items = [win.store.get_item(sid) for sid in (a, b, c)]
    win._on_sidebar_archive_many(win.sidebar, items)
    yield from until(lambda: asked_in(win))
    said = asked_in(win)
    check("a bulk archive says how many it stops",
          said == ("Archive 3 sessions?",
                   "Running sessions that will be stopped: 2. Working right now: 1."), said)
    yield from answer(win, "cancel")
    yield 300
    check("cancelled, all are there", running(win, pty_b, pty_c) == [pty_b, pty_c] and in_list(win, c))
    win._on_sidebar_archive_many(win.sidebar, items)
    yield from until(lambda: asked_in(win))
    yield from answer(win, "confirm")
    yield 300
    check("confirmed, every row goes at once", not any(sid in win.store.row_ids() for sid in (a, b, c)))
    check("...and the toast counts", toast(win) == "Archived 3 sessions, stopped 2", toast(win))
    yield from until(lambda: not running(win, pty_b, pty_c))
    check("...their processes end, and D's does not", running(win, pty_b, pty_c, pty_d) == [pty_d])
    ask(c, "busy", False)
    yield from undo(win, a, b, c)
    win._on_sidebar_archive_many(win.sidebar, [win.store.get_item(a), win.store.get_item(b)])
    yield 300
    check("with nothing running nothing is asked",
          asked_in(win) is None and toast(win) == "Archived 2 sessions", (asked_in(win), toast(win)))
    yield from undo(win, a, b)

    # One picked in select mode is archived as its row's button does it.
    pty_b = yield from resumed(win, b)
    yield from put_aside(win, b)
    ask(b, "stubborn")  # slow to go, so that the grey row is there to see
    win._on_sidebar_archive_many(win.sidebar, [win.store.get_item(b)])
    yield 300
    row = win.sidebar._rows.get(b)
    check("one idle session picked alone is not asked about, and its row waits, greyed out",
          asked_in(win) is None and row is not None and not row.get_sensitive()
          and not win.state.is_archived(b), asked_in(win))
    yield from until(lambda: win.state.is_archived(b), 25)
    check("...it is archived once it has ended, and named", not running(win, pty_b)
          and toast(win) == "Stopped and archived “Session B”", toast(win))
    ask(b, "stubborn", False)
    yield from undo(win, b)

    # A project's: C and D of beta, one with no id yet, and gamma's own.
    pty_c = yield from resumed(win, c)
    open(NO_ID, "w").close()
    tab = win.start_background_session(BETA)
    tab.feed_child_text("\x7f")
    yield from until(lambda: tab.pty_id is not None and tab.pty_id in win.store.agent_ptys())
    nameless = tab.pty_id
    yield 500
    os.unlink(NO_ID)
    e, pty_e = yield from started(win, GAMMA, "Session E")
    all_of = [pty_c, pty_d, nameless]
    check("three run in beta and one in gamma", running(win, *all_of, pty_e) == [*all_of, pty_e],
          win.store.agent_ptys())
    toasts = []
    win.show_toast = toasts.append
    win.activate_action("win.archive-project", GLib.Variant("s", "beta"))
    yield from until(lambda: asked_in(win))
    said = asked_in(win)
    check("a project's archive says how many it stops",
          said == ("Archive project “beta”?",
                   "Running sessions that will be stopped: 3. Working right now: 0."), said)
    yield from answer(win, "confirm")
    yield from until(lambda: not running(win, *all_of))
    check("...and ends them all, and not another project's", running(win, *all_of, pty_e) == [pty_e])
    check("...saying so", toasts == ["Archived 3 sessions, stopped 3"], toasts)
    del win.show_toast
    win.activate_action("win.archive-project", GLib.Variant("s", "beta"))
    yield from until(lambda: in_list(win, c))
    check("a project comes back with no question", in_list(win, c) and asked_in(win) is None)

    win.state.set_setting("archive_running_session", "exit")
    pty_c = yield from resumed(win, c)
    pty_d = yield from resumed(win, d)
    win.activate_action("win.archive-project", GLib.Variant("s", "beta"))
    yield 300
    quiet = asked_in(win) is None
    yield from until(lambda: not running(win, pty_c, pty_d))
    check("with Never Ask a project's running two are stopped with no question",
          quiet and not running(win, pty_c, pty_d) and win.state.is_project_archived("beta"))
    win.activate_action("win.archive-project", GLib.Variant("s", "beta"))
    yield from until(lambda: in_list(win, c))
    win.state.set_setting("archive_running_session", "ask")
    return c, d, e, pty_e


def files_of(sid: str) -> list[str]:
    found = []
    for folder, _dirs, names in os.walk(f"{E2E}/projects"):
        found += [os.path.join(folder, name) for name in names if name == f"{sid}.jsonl"]
    return found


def trashed(win, d, e, pty_e):
    ask(e, "stubborn")
    win.activate_action("win.trash-session", GLib.Variant("s", e))
    yield from until(lambda: asked_in(win))
    said = asked_in(win)
    check("a trash says the session will be stopped",
          said and said[1].endswith("The session is running and will be stopped first."), said)
    yield from answer(win, "confirm")
    yield 500
    row = win.sidebar._rows.get(e)
    check("...the row waits, greyed out, and the file with it",
          row is not None and not row.get_sensitive() and len(files_of(e)) == 1)
    yield from until(lambda: e not in win.store.row_ids(), 25)
    died = os.path.exists(f"{ASKS}/{e}.died")
    check("a session that had to be forced is trashed once it is dead", died and not running(win, pty_e), died)
    yield 1500
    check("...and nothing writes the file again",
          files_of(e) == [] and os.path.exists(f"{ASIDE}/{e}.jsonl"), files_of(e))

    # Refused while a session nobody can name may be writing it: with a CLI
    # that takes no id at a fork the id is the CLI's own, so its row is known
    # and what runs it is not.
    cli_is_old(True)
    f, _pty_f = yield from started(win, GAMMA, "Session F")
    known = set(win.store.row_ids())
    win.open_session(win.store.get_session(f), fork=True)
    yield from until(lambda: set(win.store.row_ids()) - known and win.store.unresolved_ptys())
    (forked,), (fork_pty,) = set(win.store.row_ids()) - known, win.store.unresolved_ptys()
    win.activate_action("win.trash-session", GLib.Variant("s", forked))
    yield from until(lambda: asked_in(win))
    yield from answer(win, "confirm")
    yield from until(lambda: asked_in(win), 20)
    said = asked_in(win)
    check("a file a nameless session may be writing is not taken, and it is said why",
          said and said[0] == "Could not trash transcript"
          and said[1].startswith("A session with no known ID is running in this project"), said)
    yield from answer(win, "ok")
    check("...the file and the row stand", len(files_of(forked)) == 1 and in_list(win, forked), files_of(forked))
    check("...and the nameless one runs on", running(win, fork_pty) == [fork_pty])
    cli_is_old(False)
    win._stop_pty(fork_pty)
    yield from until(lambda: not running(win, fork_pty), 15)
    yield 1500
    win.activate_action("win.trash-session", GLib.Variant("s", forked))
    yield from until(lambda: asked_in(win))
    yield from answer(win, "confirm")
    yield from until(lambda: forked not in win.store.row_ids(), 20)
    check("with that one stopped the file goes", files_of(forked) == [], files_of(forked))

    # The connection goes between the ask and the answer.
    g, _pty_g = yield from started(win, GAMMA, "Session G")
    ask(g, "stubborn")
    win.activate_action("win.trash-session", GLib.Variant("s", g))
    yield from until(lambda: asked_in(win))
    yield from answer(win, "confirm")
    yield 500
    waiting = len(files_of(g)) == 1
    app._service_link._lost("dropped by the check")
    yield from until(lambda: asked_in(win))
    said = asked_in(win)
    check("an answer the connection took with it is not told as a refusal",
          waiting and said and said[0] == "The service did not answer", (waiting, said))
    yield from answer(win, "ok")
    yield from until(lambda: app._connection.state == "connected" and g not in win.store.row_ids(), 30)
    check("...the service had gone on, and the list says so once it is back",
          files_of(g) == [] and not in_list(win, g), files_of(g))

    # F is now all there is in gamma.
    pty_f = yield from resumed(win, f)
    toasts = []
    win.show_toast = toasts.append
    win.activate_action("win.archive-project", GLib.Variant("s", "gamma"))
    yield from until(lambda: asked_in(win))
    said = asked_in(win)
    yield from answer(win, "confirm")
    yield from until(lambda: toasts and not running(win, pty_f))
    check("a project of one is a project's archive, its toast naming the session",
          said and said[0] == "Archive project “gamma”?" and win.state.is_project_archived("gamma")
          and toasts == ["Stopped and archived “Session F”"], (said, toasts))
    del win.show_toast
    win.activate_action("win.archive-project", GLib.Variant("s", "gamma"))


def forked(win, origin: str):
    """A fork of *origin* in the tab in front, its box up."""
    win.open_session(win.store.get_session(origin), fork=True)
    page = win.tab_view.get_selected_page()
    tab = page.get_child()
    yield from until(lambda: tab.takes_prompt() and running(win, tab.pty_id))
    return page, tab


def a_fork(win):
    o, pty_o = yield from started(win, DELTA, "Session O")
    before = open(files_of(o)[0], encoding="utf-8").read()
    page, tab = yield from forked(win, o)
    pty = tab.pty_id
    command = tab.probe("initial_command") or ""
    minted = tab.probe("minted_id")
    check("a fork is launched with an id of its own",
          bool(minted) and f"--resume {o} --fork-session --session-id {minted}" in command, command)
    check("...which is no session's before its first prompt",
          tab.session_id is None and page.get_title() == "Session O (fork)" and win._page_for(minted) is None
          and pty in win.store.unresolved_ptys(), (tab.session_id, page.get_title()))
    win.archive_session(o)
    yield from until(lambda: win.state.is_archived(o) and not running(win, pty_o))
    yield 500
    check("its origin's archive ends its origin alone", running(win, pty, pty_o) == [pty])
    yield from undo(win, o)

    tab.feed_child_text("go\r")
    yield from until(lambda: tab.session_id and in_list(win, minted) and "(fork)" not in page.get_title())
    check("prompted, its tab is that session's", tab.session_id == minted and win._page_for(minted) is page
          and not tab.fork, tab.session_id)
    check("...and says so no more that it is a fork", "(fork)" not in page.get_title(), page.get_title())
    lit = [sid for sid, row in win.sidebar._rows.items() if row.has_css_class("active-tab")]
    check("...its row the one in front", lit == [minted], lit)
    check("...and its origin's transcript as it was", open(files_of(o)[0], encoding="utf-8").read() == before)

    pty_o = yield from resumed(win, o)
    yield from until(lambda: win._page_for(minted) is None)
    check("both run, the origin in front", running(win, pty, pty_o) == [pty, pty_o])
    win.archive_session(minted)
    yield from until(lambda: win.state.is_archived(minted) and not running(win, pty))
    yield 500
    check("the fork's row archived, the fork ends and its origin does not",
          win.state.is_archived(minted) and running(win, pty, pty_o) == [pty_o] and in_list(win, o))

    # Never prompted: a running "New session" row.
    page, tab = yield from forked(win, o)
    pty = tab.pty_id
    win.detach_page(page)
    yield from until(lambda: tab.get_root() is None and f"pty:{pty}" in win.sidebar._placeholder_rows)
    check("a fork nobody prompted is a running row with no tab",
          running(win, pty) == [pty] and f"pty:{pty}" in win.sidebar._placeholder_rows,
          list(win.sidebar._placeholder_rows))
    win._on_sidebar_close_placeholder(win.sidebar, f"pty:{pty}")
    yield from until(lambda: not running(win, pty), 15)
    check("...whose stop button ends it, and nothing else", running(win, pty, pty_o) == [pty_o])
    win._stop_pty(pty_o)
    yield from until(lambda: not running(win, pty_o), 15)


def another_window(win, a):
    other = app.open_new_window()
    yield 500
    pty = yield from resumed(other, a)
    tab = other._page_for(a).get_child()
    yield from dirty(tab, NOTES)
    win.archive_session(a)
    yield from until(lambda: asked_in(other))
    check("a tab in another window asks about its file there",
          asked_in(other) and asked_in(other)[0] == "Save Changes?" and asked_in(win) is None,
          (asked_in(other), asked_in(win)))
    row = win.sidebar._rows.get(a)
    check("...the row here waiting", row is not None and not row.get_sensitive())
    yield from answer(other, "cancel")
    yield 500
    check("...and Cancel there cancels the archive here",
          in_list(win, a) and in_list(other, a) and running(win, pty) and not win.state.is_archived(a)
          and not win._stopping_archives)
    win.archive_session(a)
    yield from until(lambda: asked_in(other))
    yield from answer(other, "discard")
    # The row here goes when the CLI has left; the tab there closes when its
    # shell has too, which is a moment later and has no bound against the
    # row's slide.
    yield from until(
        lambda: win.state.is_archived(a) and other._page_for(a) is None and not running(win, pty), 15
    )
    check("answered, its tab closes there and it is archived here",
          win.state.is_archived(a) and other._page_for(a) is None and not running(win, pty),
          (win.state.is_archived(a), other._page_for(a) is None, running(win, pty)))
    yield from undo(win, a)
    other.close()
    yield from until(lambda: other not in app.get_windows(), 5)


def rows_told() -> list:
    kind = notifycenter.KIND_ARCHIVED_RUNNING
    return [row for row in app.notification_center.rows() if row.kind == kind]


def an_earlier_version(win, a, b, c):
    """Sessions archived while they ran and left so, as an earlier version did,
    one by itself and one with its project: written into the state file while
    no service runs, with no word of it."""
    global service
    pty = yield from resumed(win, a)
    yield from put_aside(win, a)
    pty_c = yield from resumed(win, c)
    yield from put_aside(win, c)
    pty_b = yield from resumed(win, b)
    check("nothing was told until now", rows_told() == [], rows_told())
    e2e_service.stop_service(service)
    yield from until(lambda: app._connection.state != "connected")
    with open(STATE, encoding="utf-8") as fh:
        state = json.load(fh)
    check("the first start had looked", state.pop("archived_running_notified", None) == {"ptys": True, "agents": True})
    state["archived"] = sorted({*state.get("archived", []), a})
    state["archived_projects"] = ["beta"]
    with open(STATE, "w", encoding="utf-8") as fh:
        json.dump(state, fh)
    service = e2e_service.start_service()
    yield from until(lambda: app._connection.state == "connected", 30)
    yield from until(rows_told, 40)
    told = rows_told()
    check("a service started over it says so", len(told) == 1 and told[0].body in (
        "Archived sessions still running: 2 (Session A, Session C)",
        "Archived sessions still running: 2 (Session C, Session A)"), told)
    check("...and ends nothing",
          running(win, pty, pty_b, pty_c) == [pty, pty_b, pty_c], win.store.agent_ptys())
    win._open_notification(told[0])
    yield from until(lambda: asked_in(win))
    said = asked_in(win)
    check("its click names them", said and said[0] == "Archived sessions still running"
          and sorted(said[1].splitlines()) == ["Session A", "Session C"], said)
    toasts = []
    win.show_toast = toasts.append
    yield from answer(win, "confirm")
    yield from until(lambda: toasts, 20)
    check("Stop Them ends them, and no other", running(win, pty, pty_b, pty_c) == [pty_b])
    check("...and says so", toasts == ["Stopped 2 archived sessions"], toasts)
    del win.show_toast
    check("...and archives nothing: C is hidden by its project alone",
          win.state.is_archived(a) and not win.state.is_archived(c)
          and win.state.is_project_archived("beta"))
    win.activate_action("win.stop-archived-running", None)
    yield from until(lambda: rows_told() == [])
    check("asked again there is none, and the row goes", rows_told() == [] and asked_in(win) is None)
    e2e_service.stop_service(service)
    yield from until(lambda: app._connection.state != "connected")
    service = e2e_service.start_service()
    yield from until(lambda: app._connection.state == "connected", 30)
    yield 4000
    check("a second start says nothing", rows_told() == [], rows_told())
    win.activate_action("win.archive-project", GLib.Variant("s", "beta"))
    yield from until(lambda: in_list(win, c))
    check("the project restored, C is in the list again", in_list(win, c) and not in_list(win, a))


def steps():
    yield from until(lambda: app.get_active_window() is not None)
    win = app.get_active_window()
    a, b, pty_b = yield from one_session(win)
    c, d, e, pty_e = yield from several(win, a, b, pty_b)
    yield from trashed(win, d, e, pty_e)
    yield from a_fork(win)
    yield from another_window(win, a)
    yield from an_earlier_version(win, a, b, c)


gen = steps()


def tick() -> bool:
    try:
        delay = next(gen)
    except StopIteration:
        app.quit()
        return GLib.SOURCE_REMOVE
    except Exception as exc:  # a step that raised must fail the check, not hang it
        import traceback

        traceback.print_exc()
        check("no step raised", False, exc)
        app.quit()
        return GLib.SOURCE_REMOVE
    GLib.timeout_add(delay, tick)
    return GLib.SOURCE_REMOVE


GLib.timeout_add(250, tick)
app.run([])
print(f"\n{PASSED} passed, {FAILED} failed")
sys.exit(1 if FAILED or not PASSED else 0)
