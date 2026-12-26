#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""End-to-end check that a background agent (`/bg`) is asked about every time
its session is put away, and stopped only once the question was answered.

A real App and a real `collins-service` over a stand-in `claude`, whose list of
agents is a file of this script's and whose `stop` is logged. Beside
`check_archive_stops.py`, which has the sessions the service runs itself. Held
here, all of it with *Never Ask* set:

- an archive asks, naming the worktree; Cancel leaves the row and the agent;
  answered, the agent is stopped and the session archived, and a worktree the
  CLI took is told of; one with uncommitted changes is said to have them;
- an archive no window asked about (another client's) leaves the agent;
- one whose worktree another session works in is not stopped nor archived,
  found so at the question or only at the stop; beside an agent that is over
  and still listed it says that, and can be archived without the stop;
- one whose worktree a session just started with `claude -w` may be given is
  not stopped until that one is in its own;
- after a stop nobody can tell the end of, nothing starts in its worktree and it
  is not asked to stop again until a check finds it over on the list;
- a stop that fails archives nothing and says what the CLI said, and *Archive
  Only* there, or where there is no stop to be had, leaves the agent running;
- the tab attached to an agent closes with it, its unsaved files asked about
  before the stop; one in another window has its questions there, before the
  stop too, and a Cancel of either is one of the whole gesture;
- a bulk archive asks once, archives the rest and names the one that stayed; a
  project's is all or nothing, and says which were stopped before it stayed;
- a trash and a delete ask after their own confirmation, and never take the
  file of an agent that runs on;
- *Stop Them* stops an agent archived while it ran, and archives nothing.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_archive_agents.py
"""

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import uuid

E2E = tempfile.mkdtemp(prefix="collins-archiveagents-")
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())

HOME = f"{E2E}/home"  # the service's: the agents' own files are looked for there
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

ALPHA, BETA = f"{E2E}/dev/alpha", f"{E2E}/dev/beta"
LISTED = f"{E2E}/agents.json"  # what the stand-in's `agents` answers
STOPS = f"{E2E}/stops"  # a line per `stop`
WAYS = f"{E2E}/ways"  # <job>: how its `stop` goes, when not plainly
ENTERS = f"{E2E}/enters"  # the worktree a `-w` goes into, once the file is there
ASIDE = f"{E2E}/trashed"
SHIM = f"{E2E}/bin/claude"

for path in (f"{HOME}/.claude/jobs", f"{E2E}/projects", f"{E2E}/chats", f"{E2E}/bin",
             f"{E2E}/config/collins", ALPHA, BETA, WAYS, ASIDE):
    os.makedirs(path, exist_ok=True)
for path in (f"{E2E}/claude.json", f"{E2E}/usage.json"):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("{}")
with open(LISTED, "w", encoding="utf-8") as fh:
    fh.write("[]")
with open(f"{ALPHA}/notes.txt", "w", encoding="utf-8") as fh:
    fh.write("notes\n")
with open(f"{E2E}/config/collins/state.json", "w", encoding="utf-8") as fh:
    json.dump({"settings": {
        "welcome_seen": True, "gh_welcome_dismissed": True, "title_model": "none",
        "archive_on_claude_ai": False, "archive_worktree": "never", "archive_running_session": "exit",
        "background_status_poll": True,
    }}, fh)

# The stand-in. `stop` takes the job off the list, unless its file in WAYS says
# "removes" (its worktree goes too), "garbles" (and the list cannot be read
# after it) or "refuses" (it stays, with a word on
# stderr). `attach` is a session's box, which Ctrl+C or its job's end leaves. A
# `-w` is one that enters the worktree ENTERS names once there is one.
_SHIM = r"""#!/usr/bin/env python3
import json, os, select, shutil, sys, tty
argv = sys.argv[1:]

def listed():
    with open("@LISTED@") as fh:
        return json.load(fh)

if argv[:1] == ["agents"]:
    print(json.dumps(listed()))
elif argv[:1] == ["stop"]:
    with open("@STOPS@", "a") as fh:
        fh.write(" ".join(argv) + "\n")
    path = os.path.join("@WAYS@", argv[1])
    way = open(path).read() if os.path.exists(path) else ""
    if way == "refuses":
        sys.exit("error: unknown command 'stop'")
    if way == "garbles":
        with open("@LISTED@", "w") as fh:
            fh.write("[")
        sys.exit()
    jobs = listed()
    if way == "removes":
        shutil.rmtree(next(job["cwd"] for job in jobs if job["id"] == argv[1]))
    with open("@LISTED@.new", "w") as fh:
        json.dump([job for job in jobs if job["id"] != argv[1]], fh)
    os.replace("@LISTED@.new", "@LISTED@")
elif "-w" in argv:
    tty.setraw(0)
    sys.stdout.write("\r\x1b[K\u276f\u00a0")
    sys.stdout.flush()
    while True:
        if os.path.exists("@ENTERS@"):
            os.chdir(open("@ENTERS@").read())
        if select.select([0], [], [], 0.1)[0] and b"\x03" in os.read(0, 4096):
            break
elif argv[:1] == ["attach"]:
    tty.setraw(0)
    sys.stdout.write("\r\x1b[K\u276f\u00a0")
    sys.stdout.flush()
    while any(job["id"] == argv[1] for job in listed()):
        if select.select([0], [], [], 0.1)[0] and b"\x03" in os.read(0, 4096):
            break
"""
with open(SHIM, "w", encoding="utf-8") as fh:
    fh.write(_SHIM.replace("@LISTED@", LISTED).replace("@STOPS@", STOPS).replace("@WAYS@", WAYS)
             .replace("@ENTERS@", ENTERS))
os.chmod(SHIM, 0o755)
os.environ["PATH"] = f"{E2E}/bin:{os.environ['PATH']}"


def git(root: str, *args: str) -> None:
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull}
    who = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run(["git", "-C", root, *who, *args], check=True, capture_output=True, env=env)


for repository in (ALPHA, BETA):
    git(repository, "init", "-q", "-b", "main")
    git(repository, "commit", "-q", "--allow-empty", "-m", "start")


def tree(name: str, root: str = ALPHA) -> str:
    path = f"{root}/.claude/worktrees/{name}"
    if not os.path.isdir(path):
        git(root, "worktree", "add", "-q", "-b", f"worktree-{name}", path)
    return path


NAMES: dict[str, str] = {}  # session id -> its name in the sidebar


def session(name: str, cwd: str) -> str:
    """A session's transcript in *cwd*, its first prompt its name."""
    sid = str(uuid.uuid4())
    folder = f"{E2E}/projects/" + "".join(c if c.isalnum() else "-" for c in cwd)
    os.makedirs(folder, exist_ok=True)
    now = time.strftime("%Y-%m-%dT%H:%M:%S.000Z", time.gmtime())
    with open(f"{folder}/{sid}.jsonl", "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "user", "cwd": cwd, "sessionId": sid, "timestamp": now,
                             "message": {"role": "user", "content": name}}) + "\n")
    NAMES[sid] = name
    return sid


CLEAN = session("Clean", tree("clean"))
DIRTY = session("Dirty", tree("dirty"))
SHARED, SHARER = session("Shared", tree("both")), session("Sharer", tree("both"))
FAILS = session("Fails", tree("fails"))
ODD = session("Odd", ALPHA)
SHOWN, OTHERS = session("Shown", ALPHA), session("Others", ALPHA)
ONE, TWO, PLAIN = session("One", tree("one")), session("Two", ALPHA), session("Plain", ALPHA)
GONE, KEPT = session("Gone", ALPHA), session("Kept", ALPHA)
B_GOOD, B_BAD = session("Good", tree("good", BETA)), session("Bad", BETA)

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Vte", "3.91")
import e2e_service  # noqa: E402
from gi.repository import GLib  # noqa: E402

from collins import apilink, i18n, trust  # noqa: E402
from collins import window as window_mod  # noqa: E402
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
    time.sleep(200)
    print("timed out", file=sys.stderr, flush=True)
    e2e_service._stop_all()
    os._exit(3)


threading.Thread(target=watchdog, daemon=True).start()
i18n.init(AppState().get_setting("language"))
for directory in (ALPHA, BETA):
    trust.trust_dir(directory)
e2e_service.start_service({**os.environ, "HOME": HOME}, stubs={"transcripts_aside": ASIDE})
app = App()


def until(predicate, seconds: float = 10):
    for _ in range(int(seconds * 20)):
        if predicate():
            return True
        yield 50
    return bool(predicate())


def listed() -> list[dict]:
    with open(LISTED, encoding="utf-8") as fh:
        return json.load(fh)


def agents(win, *jobs: tuple[str, str, str]):
    """The CLI lists these from now on, (session, job, cwd) each, and the
    window has heard."""
    with open(f"{LISTED}.new", "w", encoding="utf-8") as fh:
        json.dump([{"sessionId": sid, "id": job, "cwd": cwd, "kind": "background", "status": "idle"}
                   for sid, job, cwd in jobs], fh)
    os.replace(f"{LISTED}.new", LISTED)
    ids = {sid for sid, _job, _cwd in jobs}

    def heard() -> bool:
        win.store.page_archived_again()  # one with no row is not told of
        known = win.store.known_sessions
        return all(bool(win.store.background_of(sid)) == (sid in ids) for sid in NAMES if sid in known)

    for _ in range(4):
        with open(f"{HOME}/.claude/jobs/moved", "a", encoding="utf-8") as fh:
            fh.write(".")  # what wakes the service's look
        if (yield from until(heard, 3)):
            return
    check("the window heard of the agents", False, jobs)


def goes(job: str, way: str) -> None:
    with open(f"{WAYS}/{job}", "w", encoding="utf-8") as fh:
        fh.write(way)


def stops() -> list[str]:
    """What was stopped since the last call."""
    if not os.path.exists(STOPS):
        return []
    with open(STOPS, encoding="utf-8") as fh:
        said = fh.read().splitlines()
    os.unlink(STOPS)
    return said


def asked_in(win):
    dialog = win.get_visible_dialog()
    return None if dialog is None else (dialog.get_heading(), dialog.get_body())


def question(win):
    """The dialog that comes up: (heading, body, its buttons), or None."""
    yield from until(lambda: asked_in(win))
    dialog = win.get_visible_dialog()
    if dialog is None:
        return None
    buttons = [dialog.get_response_label(r) for r in ("cancel", "ok", "extra", "confirm") if dialog.has_response(r)]
    return dialog.get_heading(), dialog.get_body(), buttons


def answer(win, response: str):
    dialog = win.get_visible_dialog()
    if dialog is None:
        return
    dialog.set_close_response(response)
    dialog.close()
    yield from until(lambda: win.get_visible_dialog() is not dialog, 5)
    yield 50


def here(win, *sids: str) -> bool:
    """In the list, waiting for nothing."""
    rows = [win.sidebar._rows.get(sid) for sid in sids]
    return all(row is not None and row.get_sensitive() for row in rows) and not any(
        map(win.state.is_archived, sids))


def back(win, *sids: str):
    win._undo_archive_now()
    yield from until(lambda: here(win, *sids))


def files_of(sid: str) -> int:
    return sum(f"{sid}.jsonl" in names for _folder, _dirs, names in os.walk(f"{E2E}/projects"))


def says(name: str) -> str:
    return (f"“{name}” runs as a Claude background agent (/bg). Collins does not fully support "
            "/bg agents: the CLI stops it, and may delete its worktree.")


STOP = "Stop this background agent?"
STANDS = "Background agent not stopped"
UNSURE = "Background agent may still be running"
CANNOT = ("Collins cannot stop this background agent. Stop it with the CLI first, or archive the "
          "session and leave the agent running.")
CANNOT_TAKE = "Collins cannot stop this background agent. Stop it with the CLI first."
FINISHED = ("Not stopped: a finished background agent is still listed in {path}. Remove it in the CLI's "
            "agent view, or archive the session and leave the agent running.")
REFUSED = "Claude Code did not stop the background agent: error: unknown command 'stop'"


HELD = "A background agent in this worktree is being stopped"
SETTLING = ("This background agent's stop has not settled yet; try again in a moment\n\nLook for it in the "
            "CLI's agent view, or archive the session anyway.")
ENTERING = ("Not stopped: a session of this repository is still entering its worktree; try again in a "
            "moment")


def looked_at(sid: str):
    """The service looks for *sid*'s agent itself: what lets go of a worktree
    held after a stop nobody could tell the end of, and lets it be stopped
    again."""
    events: list = []
    window_mod.jobclient.start("agent.check", {"session": sid}, events.append)
    yield from until(lambda: any(event.finished for event in events))


def refused(message: dict) -> str:
    """Why the service refuses it; "" when it does not."""
    try:
        apilink.call(message)
    except apilink.RequestRefused as said:
        return said.msgid
    return ""


def one_agent(win, toasts):
    path = tree("clean")
    goes("clean1", "removes")
    yield from agents(win, (CLEAN, "clean1", path))
    win.archive_session(CLEAN)
    said = yield from question(win)
    check("with Never Ask an agent is asked about all the same", said == (
        STOP, f"{says('Clean')}\n\n{path} may be deleted. Its branch stays.", ["Cancel", "Stop and Archive"]), said)
    check("...Cancel the default", win.get_visible_dialog().get_default_response() == "cancel")
    yield from answer(win, "cancel")
    yield 300
    check("cancelled, the row stays and nothing was stopped", here(win, CLEAN) and stops() == [])
    win.archive_session(CLEAN)
    yield from question(win)
    yield from answer(win, "confirm")
    yield from until(lambda: win.state.is_archived(CLEAN))
    check("answered, that one job is stopped and the session archived",
          win.state.is_archived(CLEAN) and stops() == ["stop clean1"] and listed() == [])
    check("...with the CLI's own hand on the worktree told",
          toasts == ["The CLI removed worktree clean; its branch stays"], toasts)
    check("...and the archive's toast", win._undo_toast.get_title() == "Stopped and archived “Clean”",
          win._undo_toast.get_title())
    toasts.clear()

    path = tree("dirty")
    with open(f"{path}/new.txt", "w", encoding="utf-8") as fh:
        fh.write("not committed\n")
    yield from agents(win, (DIRTY, "dirty1", path))
    win.archive_session(DIRTY)
    said = yield from question(win)
    check("uncommitted changes in its worktree are said to be lost", said and said[1] == (
        f"{says('Dirty')}\n\n{path} has uncommitted changes. They are lost if the CLI deletes the worktree."), said)
    yield from answer(win, "cancel")
    apilink.call({"t": "store.archive", "sessions": [DIRTY], "archived": True})
    yield from until(lambda: win.state.is_archived(DIRTY))
    yield 300
    check("an archive nobody was asked about leaves the agent",
          win.state.is_archived(DIRTY) and stops() == [] and len(listed()) == 1 and not asked_in(win))


def not_stopped(win):
    path = tree("both")
    yield from agents(win, (SHARED, "both1", path), (SHARER, "both2", f"{path}/src"))
    win.archive_session(SHARED)
    said = yield from question(win)
    check("an agent beside another session in its worktree is not stopped", said == (
        STANDS, f"Not stopped: another session is working in {path}.", ["Close"]), said)
    yield from answer(win, "ok")
    check("...nor archived", here(win, SHARED) and stops() == [])
    yield from agents(win, (SHARED, "both1", path))
    win.archive_session(SHARED)
    said = yield from question(win)
    check("...and is asked about once it is alone", said and said[0] == STOP, said)
    with open(LISTED, "w", encoding="utf-8") as fh:  # the other one comes while the question is up
        json.dump([{"sessionId": sid, "id": job, "cwd": path, "kind": "background"}
                   for sid, job in ((SHARED, "both1"), (SHARER, "both2"))], fh)
    yield from answer(win, "confirm")
    said = yield from question(win)
    check("one that came after the question is seen right before the stop", said == (
        STANDS, f"Not stopped: another session is working in {path}.", ["Close"]), said)
    yield from answer(win, "ok")
    check("...and nothing was stopped or archived", here(win, SHARED) and stops() == [])
    with open(LISTED, "w", encoding="utf-8") as fh:
        json.dump([{"sessionId": sid, "id": job, "cwd": path, "kind": "background", **over}
                   for sid, job, over in ((SHARED, "both1", {}), (SHARER, "both2", {"state": "done"}))], fh)
    win.activate_action("win.trash-session", GLib.Variant("s", SHARED))
    yield from question(win)
    yield from answer(win, "confirm")
    said = yield from question(win)
    check("beside an agent that has finished it says so", said == (
        STANDS, FINISHED.format(path=path), ["Close"]) and files_of(SHARED) == 1, said)
    yield from answer(win, "ok")
    win.archive_session(SHARED)
    said = yield from question(win)
    check("...an archive offering to leave the agent, as it says", said == (
        STANDS, FINISHED.format(path=path), ["Cancel", "Archive Only"]), said)
    yield from answer(win, "confirm")
    yield from until(lambda: win.state.is_archived(SHARED))
    check("...which stops nothing", win.state.is_archived(SHARED) and stops() == [] and len(listed()) == 2)
    yield from back(win, SHARED)

    path = tree("fails")
    goes("fails1", "refuses")
    yield from agents(win, (FAILS, "fails1", path))
    win.archive_session(FAILS)
    yield from question(win)
    yield from answer(win, "confirm")
    said = yield from question(win)
    check("a stop that fails says what the CLI said",
          said == (STANDS, f"{CANNOT}\n\n{REFUSED}", ["Cancel", "Archive Only"]), said)
    check("...with nothing archived", here(win, FAILS) and stops() == ["stop fails1"])
    yield from answer(win, "cancel")
    yield 300
    check("...nor by a Cancel there", here(win, FAILS))

    goes("fails2", "garbles")
    yield from agents(win, (FAILS, "fails2", path))
    win.archive_session(FAILS)
    yield from question(win)
    yield from answer(win, "confirm")
    said = yield from question(win)
    check("nor is a stop nobody can tell the end of said to leave the agent running", said == (
        UNSURE, "Collins could not tell whether the background agent stopped\n\nLook for it in the CLI's "
        "agent view, or archive the session anyway.", ["Cancel", "Archive Only"]), said)
    yield from answer(win, "cancel")
    check("...with nothing archived", here(win, FAILS) and stops() == ["stop fails2"])
    spawn = {"t": "spawn", "kind": "agent", "cwd": path, "cols": 80, "rows": 24}
    check("...and nothing starts in its worktree, which may go yet", refused(spawn) == HELD, refused(spawn))
    yield from agents(win, (FAILS, "fails2", path))
    win.archive_session(FAILS)
    yield from question(win)
    yield from answer(win, "confirm")
    said = yield from question(win)
    check("...nor is it asked to stop again meanwhile", said == (UNSURE, SETTLING, ["Cancel", "Archive Only"])
          and stops() == [], said)
    yield from answer(win, "cancel")
    yield from agents(win)
    check("...nor is the worktree let go by the poller's reading alone", refused(spawn) == HELD, refused(spawn))
    yield from looked_at(FAILS)
    pty = apilink.call(spawn).get("pty")
    check("...until a check of it finds the agent over", pty is not None)
    win._stop_pty(pty)
    # The service is asked: the window may not have heard of the pty yet, and its
    # shell, at work in the agent's worktree until it is gone, takes its time.
    gone = yield from until(lambda: not e2e_service.core_call("shares_directory", FAILS, path))
    check("...and that one is gone again", gone)

    # A `claude -w` typed a moment ago may be handed the worktree the agent leaves.
    yield from agents(win, (FAILS, "fails4", path))
    entering = win.start_background_session(ALPHA, worktree=True, is_git=True)
    yield from until(entering.takes_prompt)
    win.archive_session(FAILS)
    asked = yield from question(win)
    yield from answer(win, "confirm")
    said = yield from question(win)
    check("an agent is not stopped while a session here is on its way into a worktree",
          asked and asked[0] == STOP and said == (STANDS, ENTERING, ["Close"]), (asked, said))
    yield from answer(win, "ok")
    check("...nor archived", here(win, FAILS) and stops() == [])
    with open(ENTERS, "w", encoding="utf-8") as fh:
        fh.write(tree("elsewhere"))
    yield 500
    win.archive_session(FAILS)
    yield from question(win)
    yield from answer(win, "confirm")
    yield from until(lambda: win.state.is_archived(FAILS))
    check("...and is once that one is in its own", win.state.is_archived(FAILS) and stops() == ["stop fails4"])
    yield from back(win, FAILS)
    win._stop_pty(entering.pty_id)
    yield from until(lambda: not win.store.pty_running(entering.pty_id))

    # A refusal that is not the look at the worktree: here, a connection gone.
    yield from agents(win, (FAILS, "fails3", path))
    asks, gone = window_mod.jobclient.start, "Not connected to the service"

    def cut(kind, args, on_event):
        if kind != "agent.stop":
            return asks(kind, args, on_event)
        on_event(window_mod.jobclient.JobEvent("", kind, "refused", gone))

    window_mod.jobclient.start = cut
    win.archive_session(FAILS)
    yield from question(win)
    yield from answer(win, "confirm")
    said = yield from question(win)
    window_mod.jobclient.start = asks
    check("a refusal of another kind is said in its own words",
          said == (STANDS, f"{CANNOT}\n\n{gone}", ["Cancel", "Archive Only"]), said)
    yield from answer(win, "cancel")
    check("...with nothing stopped or archived", here(win, FAILS) and stops() == [])

    yield from agents(win, (ODD, "-rf", ALPHA))
    win.archive_session(ODD)
    said = yield from question(win)
    check("with no stop to be had it says so at once",
          said and said[0] == STANDS and said[1].startswith(CANNOT) and said[2] == ["Cancel", "Archive Only"], said)
    yield from answer(win, "confirm")
    yield from until(lambda: win.state.is_archived(ODD))
    check("Archive Only archives and leaves the agent running",
          win.state.is_archived(ODD) and stops() == [] and len(listed()) == 1)
    yield from back(win, ODD)


def shown_in(window, sid: str):
    """The session's tab in *window*, with an unsaved file."""
    window.open_session(window.store.get_session(sid))
    yield from until(lambda: window.store.pty_for(sid) is not None and window._page_for(sid) is not None)
    tab = window._page_for(sid).get_child()
    yield from until(tab.takes_prompt)
    tab.open_in_editor(f"{ALPHA}/notes.txt")
    yield from until(tab._editor.open_paths)
    opened = next(iter(tab._editor._open.values()))
    yield from until(opened.view.get_editable)
    opened.buffer.insert(opened.buffer.get_end_iter(), "typed\n")
    yield from until(tab.editor_dirty_count)
    return tab


def in_a_tab(win):
    yield from agents(win, (SHOWN, "shown1", ALPHA))
    yield from shown_in(win, SHOWN)
    pty = win.store.pty_for(SHOWN)
    win.archive_session(SHOWN)
    said = yield from question(win)
    check("one with a tab attached to it is asked about", said and said[:2] == (STOP, says("Shown")), said)
    yield from answer(win, "confirm")
    said = yield from question(win)
    check("...and its unsaved file, before the stop", said and said[0] == "Save Changes?" and stops() == [], said)
    yield from answer(win, "cancel")
    yield 300
    check("...whose Cancel leaves the agent", here(win, SHOWN) and stops() == [] and win.store.pty_running(pty))
    win.archive_session(SHOWN)
    yield from question(win)
    yield from answer(win, "confirm")
    yield from question(win)
    yield from answer(win, "discard")
    yield from until(lambda: win.state.is_archived(SHOWN))
    check("answered, it is archived with nothing asked twice, its tab and its pty gone",
          win.state.is_archived(SHOWN) and stops() == ["stop shown1"] and win._page_for(SHOWN) is None
          and not win.store.pty_running(pty) and not asked_in(win), asked_in(win))


def in_another_window(win):
    other = app.open_new_window()
    yield 500
    yield from agents(win, (OTHERS, "others1", ALPHA))
    tab = yield from shown_in(other, OTHERS)
    pty = win.store.pty_for(OTHERS)
    shell = tab.open_panel_shell()
    yield from until(lambda: shell._view.pty is not None)
    shell.run_command("sleep 1000")
    yield from until(tab.panel_has_running_command)

    for cancels in ("Save Changes?", STOP):
        win.archive_session(OTHERS)
        said = yield from question(win)
        yield from answer(win, "confirm")
        file = yield from question(other)
        check("a tab in another window: its unsaved file is asked about there, before the stop",
              said and said[:2] == (STOP, says("Others")) and file and file[0] == "Save Changes?"
              and stops() == [] and asked_in(win) is None, (said, file))
        win.archive_session(OTHERS)
        yield 300
        check("...and a second gesture meanwhile asks nothing", asked_in(win) is None)
        if cancels == STOP:
            yield from answer(other, "discard")
            panel = yield from question(other)
            check("...then the command in its panel", panel == (
                STOP, "A command is still running in a terminal panel and will be terminated.",
                ["Cancel", "Stop and Archive"]) and stops() == [], panel)
        yield from answer(other, "cancel")
        yield 300
        check(f"...and Cancel at “{cancels}” leaves all as it was", here(win, OTHERS) and stops() == []
              and len(listed()) == 1 and win.store.pty_running(pty) and other._page_for(OTHERS) is not None
              and not asked_in(win) and not asked_in(other))
    win.archive_session(OTHERS)
    yield from question(win)
    yield from answer(win, "confirm")
    yield from question(other)
    yield from answer(other, "discard")
    yield from question(other)
    yield from answer(other, "confirm")
    yield from until(lambda: win.state.is_archived(OTHERS) and other._page_for(OTHERS) is None)
    yield 300
    check("answered, the agent is stopped, the tab there gone, and nothing is asked twice",
          win.state.is_archived(OTHERS) and stops() == ["stop others1"] and other._page_for(OTHERS) is None
          and not win.store.pty_running(pty) and not asked_in(win) and not asked_in(other),
          (asked_in(win), asked_in(other)))
    yield from back(win, OTHERS)

    # Several, and a trash: the same questions, there.
    yield from agents(win, (OTHERS, "others2", ALPHA))
    yield from shown_in(other, OTHERS)
    items = [win.store.get_item(sid) for sid in (OTHERS, PLAIN)]
    for gesture in (win._on_sidebar_archive_many, win._on_sidebar_trash_many):
        gesture(win.sidebar, items)
        yield from question(win)
        yield from answer(win, "confirm")
        said = yield from question(other)
        check("a gesture on several asks there too, before the stop",
              said and said[0] == "Save Changes?" and stops() == [], said)
        gesture(win.sidebar, items)
        yield 500
        check("...and the same gesture meanwhile asks nothing", asked_in(win) is None, asked_in(win))
        yield from answer(other, "cancel")
        yield 300
        check("...and Cancel there cancels it", here(win, OTHERS, PLAIN) and stops() == [] and files_of(PLAIN) == 1)
    win._on_sidebar_archive_many(win.sidebar, items)
    yield from question(win)
    yield from answer(win, "confirm")
    yield from question(other)
    yield from answer(other, "discard")
    yield from until(lambda: win.state.is_archived(OTHERS) and other._page_for(OTHERS) is None)
    yield 300
    check("answered, all of them are archived", stops() == ["stop others2"] and win.state.is_archived(PLAIN)
          and win.state.is_archived(OTHERS) and other._page_for(OTHERS) is None and not asked_in(other))
    yield from back(win, OTHERS, PLAIN)

    # Archived with its agent running, by somebody else: Stop Them.
    yield from agents(win, (OTHERS, "others3", ALPHA))
    yield from shown_in(other, OTHERS)
    win.state.set_archived(OTHERS, True)
    yield from until(lambda: win.state.is_archived(OTHERS))
    for reply in ("cancel", "discard"):
        win.activate_action("win.stop-archived-running", None)
        yield from question(win)
        yield from answer(win, "confirm")
        said = yield from question(other)
        check("Stop Them asks about a file open there before the stop",
              said and said[0] == "Save Changes?" and stops() == [] and len(listed()) == 1, said)
        yield from answer(other, reply)
        yield 300
    yield from until(lambda: listed() == [] and other._page_for(OTHERS) is None)
    yield 300
    check("...and then stops it, asking nothing twice", stops() == ["stop others3"]
          and other._page_for(OTHERS) is None and not asked_in(other) and not asked_in(win))
    other.close()
    yield from until(lambda: other not in app.get_windows(), 5)
    win.state.set_archived(OTHERS, False)
    yield from until(lambda: here(win, OTHERS))


def several(win):
    one, both = tree("one"), tree("both")
    everyone = (ONE, TWO, SHARED, PLAIN)
    yield from agents(win, (ONE, "one1", one), (TWO, "two1", ALPHA), (SHARED, "both1", both), (SHARER, "both2", both))
    with open(f"{one}/new.txt", "w", encoding="utf-8") as fh:
        fh.write("not committed\n")
    items = [win.store.get_item(sid) for sid in everyone]
    win._on_sidebar_archive_many(win.sidebar, items)
    said = yield from question(win)
    check("a bulk archive asks once, of those that can be stopped", said == (
        "Archive 4 sessions?",
        "Background agents (/bg) among them: 2. Collins does not fully support /bg agents: the CLI stops "
        "each, and may delete its worktree.\n\nWorktrees with uncommitted changes: 1.",
        ["Cancel", "Stop and Archive"]), said)
    check("...with none stopped before", stops() == [])
    yield from answer(win, "cancel")
    yield 300
    check("...and none by a Cancel", here(win, *everyone) and stops() == [])
    win._on_sidebar_archive_many(win.sidebar, items)
    yield from question(win)
    yield from answer(win, "confirm")
    said = yield from question(win)
    check("answered, the one that stays is named, with why", said and said[:2] == (
        "Some sessions were not archived", f"Shared: Not stopped: another session is working in {both}."), said)
    yield from answer(win, "ok")
    check("...and the rest are stopped and archived", stops() == ["stop one1", "stop two1"] and here(win, SHARED)
          and all(map(win.state.is_archived, (ONE, TWO, PLAIN))))

    good = tree("good", BETA)
    in_order = [item.session_id for item in win.store.row_items() if item.session_id in (B_GOOD, B_BAD)]
    places = {B_GOOD: ("good1", good), B_BAD: ("bad1", BETA)}
    first, last = in_order
    goes(places[last][0], "garbles")
    yield from agents(win, *((sid, *place) for sid, place in places.items()))
    archive = GLib.Variant("s", "beta")
    win.activate_action("win.archive-project", archive)
    said = yield from question(win)
    check("a project's archive asks about its agents", said and said[0] == "Archive project “beta”?"
          and said[1].startswith("Background agents (/bg) among them: 2."), said)
    yield from answer(win, "confirm")
    said = yield from question(win)
    check("one that would not stop keeps the project in the list: what was stopped, what was not and why",
          said and said[:2] == (UNSURE, f"Background agents that were stopped: 1.\n{NAMES[first]}\n\n"
                                f"{NAMES[last]}: Collins could not tell whether the background agent "
                                "stopped\n\nThe project was not archived.")
          and not win.state.is_project_archived("beta") and here(win, B_GOOD, B_BAD), said)
    yield from answer(win, "ok")
    check("...in that order", stops() == [f"stop {places[sid][0]}" for sid in in_order])
    goes(places[last][0], "")
    yield from agents(win)
    yield from looked_at(last)  # over by now, or it is not asked to stop again
    yield from agents(win, (last, *places[last]))
    win.activate_action("win.archive-project", archive)
    yield from question(win)
    yield from answer(win, "confirm")
    yield from until(lambda: win.state.is_project_archived("beta"))
    check("with every agent stopped it is archived",
          win.state.is_project_archived("beta") and stops() == [f"stop {places[last][0]}"] and not asked_in(win))


def removed(win):
    yield from agents(win, (GONE, "gone1", ALPHA), (KEPT, "kept1", ALPHA))
    trash, delete = "win.trash-session", "win.delete-session"
    win.activate_action(trash, GLib.Variant("s", GONE))
    said = yield from question(win)
    check("a trash has its own confirmation first", said and said[0] == "Move transcript to trash?", said)
    yield from answer(win, "confirm")
    said = yield from question(win)
    check("...then asks about the agent", said == (STOP, says("Gone"), ["Cancel", "Stop and Move to Trash"]), said)
    yield from answer(win, "cancel")
    yield 300
    check("...whose Cancel takes nothing", files_of(GONE) == 1 and here(win, GONE) and stops() == [])
    win.activate_action(trash, GLib.Variant("s", GONE))
    yield from question(win)
    yield from answer(win, "confirm")
    yield from question(win)
    yield from answer(win, "confirm")
    yield from until(lambda: GONE not in win.store.row_ids())
    check("answered, the agent is stopped and the file goes",
          files_of(GONE) == 0 and os.path.exists(f"{ASIDE}/{GONE}.jsonl") and stops() == ["stop gone1"])

    goes("kept1", "refuses")
    win.activate_action(delete, GLib.Variant("s", KEPT))
    yield from question(win)
    yield from answer(win, "confirm")
    said = yield from question(win)
    check("a delete asks too", said and said[2] == ["Cancel", "Stop and Delete"], said)
    yield from answer(win, "confirm")
    said = yield from question(win)
    check("the file of an agent that was not stopped is never taken",
          said == (STANDS, f"{CANNOT_TAKE}\n\n{REFUSED}", ["Close"]) and files_of(KEPT) == 1, said)
    yield from answer(win, "ok")
    stops()
    yield from agents(win, (KEPT, "kept1", ALPHA), (SHARER, "sharer2", ALPHA))
    items = [win.store.get_item(sid) for sid in (KEPT, SHARER)]
    win._on_sidebar_trash_many(win.sidebar, items)
    said = yield from question(win)
    check("a trash of several asks about their agents in its confirmation",
          said and "Background agents (/bg) among them: 2." in said[1], said)
    yield from answer(win, "confirm")
    said = yield from question(win)
    check("...takes the rest, and names the one that stayed", said and said[:2] == (
        "Some transcripts could not be trashed", f"Kept: {REFUSED}")
        and files_of(KEPT) == 1 and files_of(SHARER) == 0, said)
    yield from answer(win, "ok")
    check("...both stops tried", stops() == ["stop kept1", "stop sharer2"])


def stop_them(win, toasts):
    path = tree("dirty")
    yield from agents(win, (DIRTY, "dirty1", path))
    win.activate_action("win.stop-archived-running", None)
    said = yield from question(win)
    check("archived sessions that run on: an agent among them is asked about there", said == (
        "Archived sessions still running",
        "Dirty\n\nBackground agents (/bg) among them: 1. Collins does not fully support /bg agents: the CLI "
        "stops each, and may delete its worktree.\n\nWorktrees with uncommitted changes: 1.",
        ["Close", "Stop Them"]), said)
    yield from answer(win, "cancel")
    yield 300
    check("...and left by a Close", stops() == [] and len(listed()) == 1)
    toasts.clear()
    win.activate_action("win.stop-archived-running", None)
    yield from question(win)
    yield from answer(win, "confirm")
    yield from until(lambda: toasts)
    check("Stop Them stops it", stops() == ["stop dirty1"] and toasts == ["Stopped 1 archived session"], toasts)
    yield from agents(win, (DIRTY, "-odd", path))
    win.activate_action("win.stop-archived-running", None)
    said = yield from question(win)
    check("one that cannot be stopped is named, with Close alone", said and said[1].startswith("Dirty: ")
          and said[2] == ["Close"], said)
    yield from answer(win, "ok")


def steps():
    yield from until(lambda: app.get_active_window() is not None)
    win = app.get_active_window()
    for project in ("alpha", "beta"):
        win.state.set_group_expanded(f"proj:{project}", True)
    yield from until(lambda: set(NAMES) <= set(win.store.row_ids()), 20)
    win.store.refresh(force_rebuild=True)
    for sid, name in NAMES.items():
        win.store.rename(sid, name)
    yield from until(lambda: here(win, *NAMES))
    check("every session is in the list", here(win, *NAMES), win.sidebar._rows.keys())
    toasts = []
    win.show_toast = toasts.append
    yield from one_agent(win, toasts)
    yield from not_stopped(win)
    yield from in_a_tab(win)
    yield from in_another_window(win)
    yield from several(win)
    yield from removed(win)
    yield from stop_them(win, toasts)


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
e2e_service.clear_scratch(E2E)
print(f"\n{PASSED} passed, {FAILED} failed")
sys.exit(1 if FAILED or not PASSED else 0)
