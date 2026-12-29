#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""End-to-end check for the sessions a crash took (`collins/crashresume.py`,
`collins/service/resumer.py`; ~/specs/collins/resume-after-crash.md), with no
window at all: a scratch service and its keeper, both killed for real, and the
machine's restart played by another ``COLLINS_BOOT_ID``.

1. a session is started and given a prompt, and its row says which session it is
   and that its CLI runs;
2. the service and then the keeper are killed (SIGKILL): the CLI goes with them;
3. the next boot resumes it by itself: on a new pty, one CLI, nothing typed;
4. all of it killed again: it was resumed a moment ago, so it stays stopped;
5. the service alone killed: the keeper has the session, and the next service
   takes it over;
6. the service and the keeper stopped in order, no reboot: nothing comes back;
7. with *Resume interrupted sessions* off, a crash starts nothing.

After 3, 4 and 7 the notification history has the one row that says so.

`claude` is a shim that draws the CLI's empty box and, at its first prompt,
writes a transcript whose turn never ends. It says of itself which process it is
and what it was started with, which is what "one CLI" is counted by. What a plan's
entries come to otherwise is `tests/test_resumer.py`'s.

    python3 scripts/check_crash_resume.py
"""

import json
import os
import signal
import sys
import tempfile
import time

E2E = tempfile.mkdtemp(prefix="collins-crash-")
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())
APP_ID = f"com.episode6.Collins.E2E.{RUN}"

# Isolation first: every one of these is read at import time somewhere below.
# HOME too: the service asks the login shell for its PATH, and a profile that puts
# ~/.local/bin in front would have it find the real claude there.
os.environ["HOME"] = f"{E2E}/home"
os.environ["COLLINS_DEBUG_API"] = "1"
os.environ["COLLINS_APP_ID"] = APP_ID
os.environ["COLLINS_PROJECTS_DIR"] = f"{E2E}/projects"
os.environ["COLLINS_CLAUDE_CONFIG"] = f"{E2E}/claude.json"
os.environ["COLLINS_CHATS_DIR"] = f"{E2E}/chats"
os.environ["COLLINS_UPLOADS_DIR"] = f"{E2E}/uploads"
os.environ["XDG_CONFIG_HOME"] = f"{E2E}/config"
os.environ["XDG_STATE_HOME"] = f"{E2E}/state"
os.environ["XDG_DATA_HOME"] = f"{E2E}/data"
os.environ["XDG_CACHE_HOME"] = f"{E2E}/cache"
os.environ["SHELL"] = "/bin/sh"
os.environ["CLI_LOG"] = f"{E2E}/cli.log"
# The waits of a start that has sessions to bring back, for a machine that has
# just booted: short here (read beside the debug API alone).
os.environ["COLLINS_RESUME_SETTLE_S"] = "0.5"
os.environ["COLLINS_RESUME_STAGGER_S"] = "0.5"
os.environ.pop("COLLINS_KEEPER", None)  # a real one

WORK = f"{E2E}/dev/alpha"
SHIM = f"{E2E}/bin/claude"
STATE = f"{E2E}/config/collins/state.json"
for path in (f"{E2E}/home", f"{E2E}/projects", f"{E2E}/chats", f"{E2E}/bin", f"{E2E}/config/collins", WORK):
    os.makedirs(path, exist_ok=True)
with open(f"{E2E}/claude.json", "w", encoding="utf-8") as fh:
    fh.write("{}")
with open(STATE, "w", encoding="utf-8") as fh:
    json.dump({"settings": {"title_model": "none", "welcome_seen": True, "gh_welcome_dismissed": True}}, fh)

_SHIM = r'''#!/usr/bin/env python3
import json, os, pathlib, re, sys, time, tty
args = sys.argv[1:]
if "--help" in args:
    print("  --session-id <uuid>")
    sys.exit(0)
if args[:1] == ["agents"]:
    print("[]")
    sys.exit(0)

def say(what):
    with open(os.environ["CLI_LOG"], "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"pid": os.getpid(), "args": args, **what}) + "\n")

tty.setraw(0)
say({"said": "up"})
flag = "--resume" if "--resume" in args else "--session-id"
sid = args[args.index(flag) + 1]
here = os.getcwd()
folder = pathlib.Path(os.environ["COLLINS_PROJECTS_DIR"]) / re.sub(r"[^A-Za-z0-9]", "-", here)

def line(kind, second, **more):
    return json.dumps({
        "type": kind, "sessionId": sid, "cwd": here, "isSidechain": False,
        "timestamp": "2027-01-02T10:00:%02d.000Z" % second, **more,
    }) + "\n"

# The empty box: the glyph and a no-break space, at the start of a row.
sys.stdout.write("\r\x1b[K\u276f\u00a0")
sys.stdout.flush()
buf = b""
while True:
    got = os.read(0, 4096)
    if not got:
        time.sleep(3600)
    say({"said": "typed", "what": got.decode("utf-8", "replace")})
    buf += got
    if b"\x1b[201~" in buf:
        buf = b""
        # A turn that never ends: the prompt and a command that runs on.
        folder.mkdir(parents=True, exist_ok=True)
        use = {"type": "tool_use", "id": "toolu_01", "name": "Bash", "input": {"command": "make"}}
        with open(folder / (sid + ".jsonl"), "a", encoding="utf-8") as fh:
            fh.write(line("user", 1, turnOrigin="human", message={"role": "user", "content": "build it"}))
            fh.write(line("assistant", 2, message={"role": "assistant", "model": "m", "content": [use]}))
        sys.stdout.write("\r\nworking\r\n")
        sys.stdout.flush()
'''
with open(SHIM, "w", encoding="utf-8") as fh:
    fh.write(_SHIM)
os.chmod(SHIM, 0o755)
os.environ["PATH"] = f"{E2E}/bin:{os.environ['PATH']}"

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

import e2e_service  # noqa: E402

from collins.api.client import SocketLink  # noqa: E402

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


def until(predicate, timeout_s: float = 20) -> bool:
    return e2e_service.wait_until(predicate, timeout_s=timeout_s, step_s=0.05)


# -- what is there -----------------------------------------------------------


def on_disk() -> dict:
    with open(STATE, encoding="utf-8") as fh:
        return json.load(fh)


def rows() -> dict:
    return on_disk().get("ptys", {}).get(APP_ID, {})


def row_of(session: str) -> tuple[str, dict]:
    """The pty the session runs on, its CLI up, as the pty table has it."""
    for pty, row in rows().items():
        if row.get("session") == session and row.get("cli"):
            return pty, row
    return "", {}


def plan() -> dict | None:
    return on_disk().get("interruptions", {}).get(APP_ID)


def news() -> list[tuple]:
    """The rows on what a crash did, the oldest first."""
    history = on_disk().get("notifications", [])  # the newest first
    kept = [row for row in reversed(history) if row["kind"] == "interrupted"]
    return [(row["title"], row["session_id"], row["body"], row["read"]) for row in kept]


def told(what: str = "up") -> list[dict]:
    """What the shims said of themselves, in order."""
    try:
        with open(os.environ["CLI_LOG"], encoding="utf-8") as fh:
            return [said for said in map(json.loads, fh) if said["said"] == what]
    except OSError:
        return []


def alive(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as fh:
            return fh.read().rpartition(")")[2].split()[0] != "Z"
    except OSError:
        return False


def clis(session: str) -> list[dict]:
    """The shims that run on the session now."""
    return [said for said in told() if session in said["args"] and alive(said["pid"])]


# -- the machine ---------------------------------------------------------------

link = None


def boot(name: str, its_keeper: bool = False) -> None:
    """A service on the machine's boot *name*, and a keeper, the one that is
    still there if there is one. The harness starts it, as this check's child;
    with *its_keeper* the service does, as in life: a keeper that already
    answers and is not the last run's is what `killed` is told by."""
    global link
    os.environ["COLLINS_BOOT_ID"] = name
    env = dict(os.environ)
    if its_keeper:
        os.environ["COLLINS_KEEPER"] = "none"  # read by the harness, for its own; not the service's
    try:
        e2e_service.start_service(env)
    finally:
        os.environ.pop("COLLINS_KEEPER", None)
    link = SocketLink(e2e_service.api_server.socket_path(APP_ID), app_id=APP_ID, device="check")
    link.connect()


def drop_link() -> None:
    global link
    going, link = link, None
    if going is not None:
        going.shutdown()


def ours(pid: int) -> int:
    """*pid*, once its command line has named this run's app id, which nobody
    else's has: what may be signalled."""
    with open(f"/proc/{pid}/cmdline", "rb") as fh:
        words = fh.read().decode("utf-8", "replace").split("\0")
    if APP_ID not in words:
        raise RuntimeError(f"pid {pid} is not this check's: {words}")
    return pid


def kill(proc) -> None:
    """SIGKILL a child of this check's that it has not reaped yet."""
    if proc.poll() is None:
        os.kill(ours(proc.pid), signal.SIGKILL)
        proc.wait(10)


def crash() -> None:
    """The service, then the keeper, with no warning; the CLIs hang up."""
    drop_link()
    kill(e2e_service._services[-1])
    kill(e2e_service._keepers[-1])
    until(lambda: not any(alive(said["pid"]) for said in told()))


def start_session() -> str:
    """A new session with a turn under way: its id, once its row has it."""
    known = {row.get("session") for row in rows().values()}
    message = {"t": "spawn", "kind": "agent", "cwd": WORK, "cols": 97, "rows": 31}
    pty = link.call(message)["pty"]
    ready = {"t": "debug.session.call", "pty": pty, "name": "takes_prompt"}
    until(lambda: link.call(ready)["value"])
    link.call({"t": "prompt", "pty": pty, "text": "build it", "focus": False})
    until(lambda: rows().get(str(pty), {}).get("session") and rows()[str(pty)].get("cli"))
    session = rows().get(str(pty), {}).get("session") or ""
    return session if session not in known else ""


def settled() -> bool:
    """The plan of the last start is worked through, and a moment more has gone
    by for what should not come."""
    done = until(lambda: plan() is None)
    e2e_service.settle(1500)
    return done


def out_of_time(*_args) -> None:
    raise TimeoutError("the check ran out of time")


signal.signal(signal.SIGALRM, out_of_time)
signal.alarm(110)

try:
    # 1. a session at work
    boot("boot-1")
    check("the service's claude is the shim", link.call({"t": "service.status"}).get("cli") == SHIM)
    one = start_session()
    check("a session runs, its row naming it and its CLI", bool(one) and bool(row_of(one)[0]), rows())
    first_pty, _row = row_of(one)
    check("one CLI on it", len(clis(one)) == 1, told())
    typed = len(told("typed"))

    # 2. the machine goes down
    crash()
    check("the CLI went with the keeper", clis(one) == [], told())
    check("its row stayed", row_of(one)[0] == first_pty, rows())

    # 3. and comes up again
    before = time.time()
    boot("boot-2")
    drop_link()  # nobody is there
    check("the session runs again by itself", until(lambda: row_of(one)[0] not in ("", first_pty)), rows())
    second_pty, _row = row_of(one)
    check("the plan is gone", until(lambda: plan() is None), plan())
    went = "Sessions resumed after the machine went down unexpectedly (1): build it"
    check("the person is told, once", news() == [("Collins", "", went, False)], news())
    [resumed, *more] = clis(one) or [{"args": []}]
    check("exactly one CLI", not more and resumed["args"] != [], told())
    check("resumed by its id", resumed["args"][:2] == ["--resume", one], resumed["args"])
    e2e_service.settle(1500)
    check("it stays, with nobody attached", row_of(one)[0] == second_pty and len(clis(one)) == 1, rows())
    check("on the one pty", list(rows()) == [second_pty], rows())
    check("nothing was typed into it", len(told("typed")) == typed, told("typed")[typed:])
    stamp = on_disk().get("auto_resumed", {}).get(one, 0)
    check("its stamp says when", before <= stamp <= time.time(), stamp)

    # 4. what it did may be what takes the machine down
    crash()
    boot("boot-3")
    check("the plan is worked through", settled(), plan())
    check("a session resumed a moment ago stays stopped", clis(one) == [] and rows() == {}, rows())
    held = "Sessions stopped again soon after an automatic resume, and left stopped (1): build it"
    check("and is said to be", news()[1:] == [("Collins", "", held, False)], news())
    check("its stamp stands", on_disk().get("auto_resumed", {}).get(one) == stamp, on_disk().get("auto_resumed"))

    # 5. a service that dies alone
    two = start_session()
    pty, _row = row_of(two)
    [mine] = clis(two) or [{}]
    drop_link()
    kill(e2e_service._services[-1])
    check("the CLI outlives the service", len(clis(two)) == 1, told())
    boot("boot-3")
    check("no plan is made of it", settled() and two not in on_disk().get("auto_resumed", {}))
    check("the next service has the session on its pty", row_of(two)[0] == pty != "", rows())
    check("and its CLI, the one there was", [said["pid"] for said in clis(two)] == [mine.get("pid")], told())

    # 6. both stopped, on a machine that runs on
    three = start_session()
    check("another session runs", bool(three) and len(clis(three)) == 1, rows())
    drop_link()
    e2e_service.stop_service(e2e_service._services[-1])
    e2e_service._stop(e2e_service._keepers[-1])
    check("the sessions ended", until(lambda: clis(two) == [] == clis(three)), told())
    boot("boot-3", its_keeper=True)
    check("nothing is made of a stop by hand", settled() and rows() == {}, rows())
    check("and nothing comes back", clis(two) == [] == clis(three), told())
    drop_link()
    e2e_service.stop_service(e2e_service._services[-1])
    theirs = e2e_service.keeper_pid(APP_ID)
    check("the service had started a keeper", theirs is not None)
    if theirs is not None:
        os.kill(ours(theirs), signal.SIGTERM)
        until(lambda: not alive(theirs))
    boot("boot-3")

    # 7. the setting off
    entry = {"t": "state.set", "key": "settings", "entry": "resume_interrupted_sessions", "value": "off"}
    link.call(entry)
    four = start_session()
    check("one more session runs", bool(four) and len(clis(four)) == 1, rows())
    crash()
    boot("boot-4")
    check("with the setting off the plan is worked through", settled(), plan())
    check("and nothing is started", clis(four) == [] and rows() == {}, rows())
    off = "Sessions stopped when the machine went down unexpectedly (1): build it"
    check("which is all there is to tell of since", news()[2:] == [("Collins", "", off, False)], news())
    check("nor stamped", four not in on_disk().get("auto_resumed", {}), on_disk().get("auto_resumed"))
finally:
    signal.alarm(0)
    drop_link()
    e2e_service.clear_scratch(E2E)

print(f"\n{PASSED} passed, {FAILED} failed")
sys.exit(1 if FAILED or not PASSED else 0)
