#!/usr/bin/env python3
"""End-to-end check of what `start_session` says about a worktree — dev machine.

The reply used to infer the outcome by comparing the launch directory with the
client's mirror of the agent's cwd, which only the service's 2 s poll moved.
The resolver can bind a `-w` session between two polls (the CLI cuts its
worktree and writes its transcript well inside one), so a session that got its
worktree was reported as "this isn't a git checkout". Here the poll is held off
altogether, so only what the resolving event itself carries can reach the
reply:

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \
        python3 scripts/check_start_session_worktree.py

The `claude` shim draws the idle prompt, on `-w` moves into a directory under
`.claude/worktrees/` as the CLI does (or, in two projects, refuses as the CLI
does, at once and after a while), and writes its transcript under the cwd it
ended up in once the prompt lands. Every scene asserts both the argv that
really ran and the reply, so a request that is ignored can't pass on its
wording alone.

Run it behind the headless wrapper, or a window opens on the user's screen.
"""

import os
import signal
import sys
import tempfile

E2E = os.path.realpath(tempfile.mkdtemp(prefix="collins-sswt-"))
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())

os.environ["COLLINS_DEBUG_API"] = "1"  # the e2e probe (debug.*): served only with this set
os.environ["COLLINS_APP_ID"] = f"com.episode6.Collins.E2E.{RUN}"
os.environ["COLLINS_PROJECTS_DIR"] = f"{E2E}/projects"
os.environ["COLLINS_CLAUDE_CONFIG"] = f"{E2E}/claude.json"
os.environ["COLLINS_CHATS_DIR"] = f"{E2E}/chats"
os.environ["COLLINS_UPLOADS_DIR"] = f"{E2E}/uploads"
os.environ["XDG_CONFIG_HOME"] = f"{E2E}/config"
os.environ["XDG_STATE_HOME"] = f"{E2E}/state"

CALLER = f"{E2E}/caller"  # the session that calls the tool
REPO = f"{E2E}/repo"  # a checkout, its project's default off
DEFAULTED = f"{E2E}/defaulted"  # a checkout whose project starts sessions in a worktree
PLAIN = f"{E2E}/plain"  # no checkout at all
REFUSES = f"{E2E}/refuses"  # a checkout the CLI won't cut a worktree in
SLOWLY = f"{E2E}/slowly"  # another, where it takes its time to say so
UNANSWERED = f"{E2E}/unanswered"  # a checkout the service can't be asked about
LOG = f"{E2E}/launches.log"  # one line per shim run: cwd, then its argv
SHIM = f"{E2E}/bin/claude"

for path in (f"{E2E}/projects", f"{E2E}/chats", f"{E2E}/bin", f"{E2E}/config/collins", CALLER, PLAIN):
    os.makedirs(path, exist_ok=True)
for path in (REPO, DEFAULTED, REFUSES, SLOWLY, UNANSWERED):
    # A .git is all the launch asks of a checkout; the shim runs no git.
    os.makedirs(f"{path}/.git", exist_ok=True)
with open(f"{E2E}/claude.json", "w", encoding="utf-8") as fh:
    fh.write("{}")
with open(f"{E2E}/config/collins/state.json", "w", encoding="utf-8") as fh:
    fh.write(
        '{"settings": {"title_model": "none", "welcome_seen": true,'
        ' "gh_welcome_dismissed": true, "worktree_new_sessions": false}}'
    )

_SHIM = r'''#!/usr/bin/env python3
import os, re, sys, time, tty, uuid, pathlib
if "--help" in sys.argv:
    print("  --session-id <uuid>")
    sys.exit(0)
LOG, REFUSES, SLOWLY = @LOG@, @REFUSES@, @SLOWLY@
start = os.getcwd()
with open(LOG, "a", encoding="utf-8") as fh:
    fh.write(start + "\t" + " ".join(sys.argv[1:]) + "\n")
if "-w" in sys.argv[1:]:
    if start in (REFUSES, SLOWLY):
        if start == SLOWLY:
            time.sleep(2.5)  # past the service's 2 s poll, so this CLI is seen running, then gone
        sys.stderr.write("Error creating worktree: Workspace trust not yet accepted.\n")
        sys.exit(1)
    worktree = f"{start}/.claude/worktrees/wt{os.getpid()}"
    os.makedirs(worktree)
    os.chdir(worktree)
tty.setraw(0)
# At the start of a row and on a cleared one, where the CLI draws it. The retry is
# typed after Collins' own notice, which bash doesn't know moved the cursor: a
# command that fills its rows exactly ends one row too high for it, and a mark
# drawn there without the clear stands in front of the command's own tail.
sys.stdout.write("\r\x1b[K❯ ")
sys.stdout.flush()
buf = b""
while b"\x1b[201~" not in buf:
    ch = os.read(0, 1)
    if not ch:
        break
    buf += ch
cwd = os.getcwd()
proj = pathlib.Path(os.environ["COLLINS_PROJECTS_DIR"]) / re.sub(r"[^A-Za-z0-9]", "-", cwd)
proj.mkdir(parents=True, exist_ok=True)
sid = str(uuid.uuid4())
if "--session-id" in sys.argv:
    sid = sys.argv[sys.argv.index("--session-id") + 1]
(proj / (sid + ".jsonl")).write_text('{"type":"summary","cwd":"' + cwd + '"}\n')
sys.stdout.write("\r\nworking\r\n")
sys.stdout.flush()
while True:
    time.sleep(3600)
'''
with open(SHIM, "w", encoding="utf-8") as fh:
    for mark, path in (("@LOG@", LOG), ("@REFUSES@", REFUSES), ("@SLOWLY@", SLOWLY)):
        _SHIM = _SHIM.replace(mark, repr(path))
    fh.write(_SHIM)
os.chmod(SHIM, 0o755)
os.environ["PATH"] = f"{E2E}/bin:{os.environ['PATH']}"

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Vte", "3.91")
import e2e_service  # noqa: E402
from gi.repository import GLib  # noqa: E402

from collins import apilink, i18n, trust  # noqa: E402
from collins.app import App  # noqa: E402
from collins.sessions import project_name_for_cwd  # noqa: E402
from collins.state import AppState  # noqa: E402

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


def launches(cwd: str) -> list[list[str]]:
    """The argv of every shim run started in *cwd*, oldest first."""
    try:
        with open(LOG, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return []
    return [line.split("\t", 1)[1].split() for line in lines if line.split("\t", 1)[0] == cwd]


def flags(cwd: str) -> list[bool]:
    """Whether each run in *cwd* carried the worktree flag."""
    return ["-w" in argv for argv in launches(cwd)]


i18n.init(AppState().get_setting("language"))
trust.trust_dir(E2E)
for path in (CALLER, REPO, DEFAULTED, PLAIN, REFUSES, SLOWLY, UNANSWERED):
    trust.trust_dir(path)
AppState().set_project_worktree(project_name_for_cwd(DEFAULTED), True)

e2e_service.start_service()
app = App()
exit_code = 1
tries = 0
state: dict = {}

STARTED = "Started session "
SCENES = [
    # (name, cwd, the tool's `worktree` argument or absent, the flags that ran)
    ("worktree=true in a checkout", REPO, True, [True]),
    ("worktree=false over a project default that is on", DEFAULTED, False, [False]),
    ("no argument under a project default that is on", DEFAULTED, None, [False, True]),
    ("worktree=true outside a checkout", PLAIN, True, [False]),
    ("no argument outside a checkout", PLAIN, None, [False, False]),
    ("worktree=true where the CLI refuses", REFUSES, True, [True, False]),
    # Nobody shows the sibling: the shell the CLI left waits for the retry,
    # and must not be ended as a shell alone (SessionRecord.close_if_orphan_shell).
    ("worktree=true where the CLI refuses after a while", SLOWLY, True, [True, False]),
]


def stage() -> bool:
    global tries
    tries += 1
    win = app.get_active_window()
    if win is None:
        if tries > 40:
            print("timed out waiting for the window", file=sys.stderr)
            app.quit()
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE
    # Hold the service's cwd poll off: after its first read (the launch
    # directory) nothing but the resolving event can move the mirror.
    apilink.call(
        {"t": "debug.sandbox", "target": "core", "name": "debug_patch",
         "args": ["collins.service.session", "CWD_POLL_MS", 3_600_000]}
    )
    state["win"] = win
    state["caller"] = win.start_background_session(CALLER)
    GLib.timeout_add(2500, next_scene)
    return GLib.SOURCE_REMOVE


def next_scene() -> bool:
    if not SCENES:
        return done()
    name, cwd, worktree, _expected = SCENES[0]
    args = {"prompt": "go", "cwd": cwd}
    if worktree is not None:
        args["worktree"] = worktree
    pid = state["caller"].probe_call("child_pid")
    call = e2e_service.call_tool(pid, "start_session", args)
    check(f"{name}: the tool defers", isinstance(call, str), call)
    if not isinstance(call, str):
        return done()
    GLib.timeout_add(100, scene_poll, call)
    return GLib.SOURCE_REMOVE


def scene_poll(call: str) -> bool:
    answer = e2e_service.tool_result(call)
    if answer is None:
        return GLib.SOURCE_CONTINUE
    scene_landed(*answer)
    return GLib.SOURCE_REMOVE


def scene_landed(ok: bool, text: str) -> bool:
    name, cwd, worktree, expected = SCENES.pop(0)
    print(f"      {name}: {text}")
    check(f"{name}: succeeded", ok, text)
    check(f"{name}: the flags that really ran", flags(cwd) == expected, launches(cwd))
    if cwd == REPO or (cwd == DEFAULTED and worktree is None):
        check(
            f"{name}: says it is in the worktree",
            text.startswith(STARTED) and f" in a fresh worktree at {cwd}/.claude/worktrees/wt" in text,
            text,
        )
    elif cwd == PLAIN and worktree:
        check(f"{name}: says why there is none", "isn't a git checkout" in text and cwd in text, text)
    elif cwd in (REFUSES, SLOWLY):
        check(
            f"{name}: says the worktree failed, not that it is no checkout",
            "couldn't be created" in text and "isn't a git checkout" not in text and cwd in text,
            text,
        )
    else:
        check(f"{name}: names the directory and nothing else", text.endswith(f" in {cwd}."), text)
    next_scene()
    return GLib.SOURCE_REMOVE


def done() -> bool:
    global exit_code
    win = state["win"]
    for i in range(win.tab_view.get_n_pages()):
        tab = win.tab_view.get_nth_page(i).get_child()
        probe = getattr(tab, "probe_call", None)
        pid = probe("child_pid") if probe is not None else None
        if pid:
            try:
                os.killpg(os.getpgid(pid), signal.SIGKILL)
            except OSError:
                pass
    print(f"\n{PASSED} passed, {FAILED} failed")
    exit_code = 0 if FAILED == 0 and PASSED else 1
    app.quit()
    return GLib.SOURCE_REMOVE


def _deadline() -> bool:
    print("FAIL  the check's own deadline")
    e2e_service._stop_all()
    os._exit(1)


GLib.timeout_add(250, stage)
GLib.timeout_add_seconds(100, _deadline)
app.run([])
e2e_service.clear_scratch(E2E)
sys.exit(exit_code)
