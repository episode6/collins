#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""End-to-end check for the start_session tool with no window open
(collins.service.startsession).

A scratch service (`e2e_service`) and one link to it that never subscribes:
what the service has when every window has quit and only it and the keeper
run. No `App`, no widget. A parent session is spawned over the link and
resolved, and then the tool is called as the MCP socket would hand it over,
from a pid under the parent's shell (the debug API's dispatch):

- a new session in the parent's folder that nobody uses leaves the parent's
  transcript to the parent;
- the service spawns the sibling itself, types the prompt into its box
  (bracketed, newlines and all) and answers with the id its resolver binds;
- the sibling runs on with nobody attached, a second agent pty of the
  service's, at its parent's grid;
- two calls back to back in one project each get a session of their own;
- a folder Collins was never trusted in is refused, and nothing is spawned;
- a relative `cwd` is taken against the parent's directory;
- a session still starting when the caller has to be answered is said to be,
  and gets its prompt once it is up, which is once.

`claude` is check_start_session.py's shim: it draws the CLI's idle prompt,
reads one bracketed paste, records it, writes a transcript for its cwd (the
file whose name is the session id) and holds the terminal.

    python3 scripts/check_start_session_headless.py
"""

import os
import sys
import tempfile

E2E = tempfile.mkdtemp(prefix="collins-startheadless-")
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())

# Isolation first: every one of these is read at import time somewhere below.
os.environ["COLLINS_DEBUG_API"] = "1"
os.environ["COLLINS_APP_ID"] = f"com.episode6.Collins.E2E.{RUN}"
os.environ["COLLINS_PROJECTS_DIR"] = f"{E2E}/projects"
os.environ["COLLINS_CLAUDE_CONFIG"] = f"{E2E}/claude.json"
os.environ["COLLINS_CHATS_DIR"] = f"{E2E}/chats"
os.environ["XDG_CONFIG_HOME"] = f"{E2E}/config"
os.environ["XDG_STATE_HOME"] = f"{E2E}/state"
os.environ["XDG_DATA_HOME"] = f"{E2E}/data"
os.environ["XDG_CACHE_HOME"] = f"{E2E}/cache"
os.environ["SPAWN_LOG"] = f"{E2E}/injected.log"
# A real shell types the command; whichever the user has, sh will do.
os.environ["SHELL"] = "/bin/sh"

TRUSTED = f"{E2E}/dev/alpha"
NESTED = f"{TRUSTED}/pkg"
STRANGER = f"{E2E}/elsewhere/beta"
SLOW = f"{E2E}/dev/slow"
HOLD = f"{SLOW}/.hold"  # while it is there, a CLI started in SLOW does not come up
SHIM = f"{E2E}/bin/claude"

for path in (f"{E2E}/projects", f"{E2E}/chats", f"{E2E}/bin", NESTED, STRANGER, SLOW):
    os.makedirs(path, exist_ok=True)
with open(f"{E2E}/claude.json", "w", encoding="utf-8") as fh:
    fh.write("{}")

_SHIM = r'''#!/usr/bin/env python3
import os, re, sys, time, tty, uuid, pathlib
if "--help" in sys.argv:
    print("  --session-id <uuid>")
    sys.exit(0)
tty.setraw(0)
while os.path.exists(".hold"):
    time.sleep(0.05)
# The prompt glyph + a no-break space at the start of a row, where the CLI draws
# it, whatever that row holds; the cursor parks after. The service types the
# command as soon as the shell is spawned: a shell slow to start finds it waiting,
# already echoed, and /bin/sh then prints its "$ " with no newline after it. A mark
# drawn there reads "$ ❯", which is no empty box, and no prompt is ever sent.
sys.stdout.write("\r\x1b[K❯ ")
sys.stdout.flush()
buf = b""
while b"\x1b[201~" not in buf:
    ch = os.read(0, 1)
    if not ch:
        break
    buf += ch
m = re.search(rb"\x1b\[200~(.*)\x1b\[201~", buf, re.S)
body = (m.group(1) if m else b"").decode("utf-8", "replace")
cwd = os.getcwd()
log = os.environ.get("SPAWN_LOG")
if log:
    with open(log, "a", encoding="utf-8") as fh:
        fh.write("<<<PROMPT " + cwd + ">>>\n" + body + "\n<<<END>>>\n")
enc = re.sub(r"[^A-Za-z0-9]", "-", cwd)
proj = pathlib.Path(os.environ["COLLINS_PROJECTS_DIR"]) / enc
proj.mkdir(parents=True, exist_ok=True)
sid = str(uuid.uuid4())
if "--session-id" in sys.argv:
    sid = sys.argv[sys.argv.index("--session-id") + 1]
(proj / (sid + ".jsonl")).write_text('{"type":"summary","cwd":"%s"}\n' % cwd)
sys.stdout.write("\r\nworking\r\n")
sys.stdout.flush()
while True:
    time.sleep(3600)
'''
with open(SHIM, "w", encoding="utf-8") as fh:
    fh.write(_SHIM)
os.chmod(SHIM, 0o755)
os.environ["PATH"] = f"{E2E}/bin:{os.environ['PATH']}"

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

import e2e_service  # noqa: E402

from collins import trust  # noqa: E402
from collins.service import startsession  # noqa: E402

PASSED = 0
FAILED = 0


def check(label: str, ok: bool, detail: object = "") -> None:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"  ok  {label}")
    else:
        FAILED += 1
        print(f"FAIL  {label}  {detail}")


trust.trust_dir(TRUSTED)
trust.trust_dir(SLOW)
link = e2e_service.harness_link()


def core_call(name: str, *args):
    return link.call({"t": "debug.sandbox", "target": "core", "name": name, "args": list(args)})["value"]


def session_fact(pty: int, name: str):
    return link.call({"t": "debug.session.get", "pty": pty, "name": name}).get("value")


def agent_ptys() -> dict:
    return dict(core_call("agent_pty_sessions", True))


def call_tool(pid: int, args: dict):
    """One start_session as the socket hands it over from *pid*: the
    settled ``(ok, text)``, waited for when the reply is deferred."""
    got = core_call("debug_tools_dispatch", pid, "start_session", args)
    if isinstance(got, dict) and got.get("deferred"):
        box = {}

        def settled() -> bool:
            box["result"] = core_call("debug_tools_result", got["deferred"])
            return box["result"] is not None

        e2e_service.wait_until(settled, timeout_s=20)
        got = box.get("result")
    return tuple(got) if isinstance(got, list) else got


def started_id(text: str) -> str:
    words = text.split()
    return words[2] if text.startswith("Started session ") and len(words) > 2 else ""


def injected() -> str:
    try:
        with open(os.environ["SPAWN_LOG"], encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return ""


try:
    # The parent: spawned and resolved, as a session calling a tool always is.
    # A new session in the same folder that nobody uses, older than the parent.
    unused = link.call({"t": "spawn", "kind": "agent", "cwd": TRUSTED, "cols": 97, "rows": 31})["pty"]
    check(
        "a session nobody uses comes to its box",
        e2e_service.wait_until(
            lambda: link.call({"t": "debug.session.call", "pty": unused, "name": "takes_prompt"})["value"],
            timeout_s=15,
        ),
    )
    parent = link.call({"t": "spawn", "kind": "agent", "cwd": TRUSTED, "cols": 97, "rows": 31})["pty"]
    check(
        "the parent's CLI comes to its box",
        e2e_service.wait_until(
            lambda: link.call({"t": "debug.session.call", "pty": parent, "name": "takes_prompt"})["value"],
            timeout_s=15,
        ),
    )
    link.call({"t": "prompt", "pty": parent, "text": "hello", "focus": False})
    e2e_service.wait_until(
        lambda: any(name.endswith(".jsonl") for _d, _s, names in os.walk(f"{E2E}/projects") for name in names),
        timeout_s=15,
    )
    # The unused one looks first, which is how it used to take the transcript.
    link.call({"t": "debug.session.call", "pty": unused, "name": "_resolve_transcript"})
    check("the session nobody uses takes no transcript", session_fact(unused, "session_id") is None)
    check(
        "the parent resolves",
        e2e_service.wait_until(lambda: bool(session_fact(parent, "session_id")), timeout_s=15),
    )
    parent_id = session_fact(parent, "session_id")
    check("...and the unused one still has no id", session_fact(unused, "session_id") is None)
    link.call({"t": "close", "pty": unused, "mode": "kill"})
    e2e_service.wait_until(lambda: str(unused) not in {str(pty) for pty in agent_ptys()}, timeout_s=15)
    pid = link.call({"t": "debug.pty", "pty": parent})["child_pid"]
    before = agent_ptys()

    # One call: spawned, typed, answered with the id.
    PROMPT = "first line of the brief\nsecond line, still the same prompt"
    result = call_tool(pid, {"prompt": PROMPT})
    ok, text = result if isinstance(result, tuple) else (False, repr(result))
    sid = started_id(text)
    check("the call answers with a started session", ok and bool(sid), text)
    check("the reply says where it started", text == f"Started session {sid} in {TRUSTED}.", text)
    check("the id is not the parent's", bool(sid) and sid != parent_id)
    after = agent_ptys()
    fresh = [pty for pty in after if pty not in before]
    check("one more agent pty runs on the service", len(fresh) == 1, after)
    check("the pty's row names the new session", [after[p] for p in fresh] == [sid], after)
    transcript = os.path.join(E2E, "projects")
    found = [name for _dir, _sub, names in os.walk(transcript) for name in names]
    check("its transcript is on disk", f"{sid}.jsonl" in found, found)
    log = injected()
    for line in PROMPT.split("\n"):
        check(f"the sibling was handed the line {line!r}", line in log, repr(log[-400:]))
    if fresh:
        info = link.call({"t": "pty.info", "pty": int(fresh[0])})
        check("the sibling has its parent's grid", (info.get("cols"), info.get("rows")) == (97, 31), info)
        check("the sibling still runs, with nobody attached", int(fresh[0]) in {int(p) for p in agent_ptys()})

    # Two calls back to back in one project: a session each.
    first = core_call("debug_tools_dispatch", pid, "start_session", {"prompt": "one"})
    second = core_call("debug_tools_dispatch", pid, "start_session", {"prompt": "two"})
    answers = []
    for got in (first, second):
        box = {}

        def settled(got=got, box=box) -> bool:
            box["result"] = core_call("debug_tools_result", got["deferred"])
            return box["result"] is not None

        e2e_service.wait_until(settled, timeout_s=25)
        answers.append(tuple(box.get("result") or (False, "no answer")))
    ids = [started_id(text) for _ok, text in answers]
    check("both back-to-back calls start a session", all(ok for ok, _t in answers), answers)
    check("each has an id of its own", len({*ids, sid, parent_id}) == 4 and all(ids), ids)
    check("four agent ptys run", len(agent_ptys()) == 4, agent_ptys())

    # A relative cwd is the parent's directory's.
    result = call_tool(pid, {"prompt": "nested", "cwd": "pkg"})
    ok, text = result if isinstance(result, tuple) else (False, repr(result))
    check("a relative cwd starts under the parent's", ok and text.endswith(f" in {NESTED}."), text)

    # A folder nobody trusted Collins in: refused, nothing spawned.
    count = len(agent_ptys())
    result = call_tool(pid, {"prompt": "go", "cwd": STRANGER})
    check(
        "an untrusted folder is refused",
        result == (False, startsession.NOT_TRUSTED.format(cwd=STRANGER)),
        result,
    )
    check("and nothing was spawned for it", len(agent_ptys()) == count)
    missing = f"{E2E}/nowhere"
    check(
        "a missing folder is refused",
        call_tool(pid, {"prompt": "go", "cwd": missing}) == (False, f"No such directory: {missing}"),
    )

    # A CLI that takes longer than the caller can be kept waiting.
    before = agent_ptys()
    with open(HOLD, "w", encoding="utf-8"):
        pass
    result = call_tool(pid, {"prompt": "the late one", "cwd": SLOW})
    check("a session still starting is said to be", result == (False, startsession.STILL_STARTING), result)
    fresh = [int(pty) for pty in agent_ptys() if pty not in before]
    check("it is kept", len(fresh) == 1, agent_ptys())
    check("with nothing typed into it", "the late one" not in injected())
    os.unlink(HOLD)
    check(
        "it gets its prompt once it is up",
        e2e_service.wait_until(lambda: "the late one" in injected(), timeout_s=15),
        injected()[-400:],
    )
    check(
        "and its id",
        bool(fresh) and e2e_service.wait_until(lambda: session_fact(fresh[0], "session_id"), timeout_s=15),
    )
    check("the prompt was typed once", injected().count("the late one") == 1, injected()[-400:])
    drafts = link.call({"t": "state.get", "key": "new_chat_drafts"}).get("value")
    check("and is no draft", not drafts, drafts)
finally:
    for pty in list(agent_ptys()):
        try:
            link.call({"t": "close", "pty": int(pty), "mode": "kill"})
        except Exception:
            pass
    e2e_service.clear_scratch(E2E)

print(f"\n{PASSED} passed, {FAILED} failed")
sys.exit(1 if FAILED or not PASSED else 0)
