#!/usr/bin/env python3
"""End-to-end check for the start_session MCP tool — run on a dev machine.

Exercises the start_session tool (service/startsession.py, called through the service's dispatcher as the MCP
socket hands it over) with a real App attached: a real window, a real
AdwTabView, real VTEs spawning real children. It builds on
check_background_session.py (the launch path PR) and adds the tool half — the
deferred spawn → inject → resolve dance, and the per-project-root serialization
that keeps two back-to-back spawns from racing each other's transcript.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \
        python3 scripts/check_start_session.py

None of this is reachable from pytest (tests/conftest.py blocks the GTK stack),
and the claims that matter are exactly the ones a headless unit test can't
make: that the tool never moves what the user is looking at, that it resolves
with a real session id, that a second spawn waits for the first, and that the
tool asks the service whether there is a `claude` (the client process loses the
shim's folder from its PATH before the calls, as a desktop-launched window has
no `~/.local/bin`; the service keeps it).

`claude` is a Python shim that draws Claude Code's idle prompt (❯ + NBSP, cursor
parked so takes_prompt says yes), captures the bracketed-paste prompt injected
into it, and then "resolves" by writing a uuid.jsonl transcript under its cwd —
which is how Collins binds a session id. The shim can't emulate the real CLI's
paste heuristic, so the multi-line-stays-literal question is the one thing here
that isn't a live proof; _bracketed_paste's own sanitizing is asserted directly
instead (the wrapper is what makes the CLI keep the newlines).

Run it behind the headless wrapper, or a window opens on the user's screen —
and this check is precisely about selection and focus, which a stray click
would falsify.
"""

import os
import re
import shutil
import signal
import sys
import tempfile

E2E = tempfile.mkdtemp(prefix="collins-startsession-")
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())

# Isolation first: every one of these is read at import time somewhere below.
os.environ["COLLINS_DEBUG_API"] = "1"  # the e2e probe (debug.*): served only with this set
os.environ["COLLINS_APP_ID"] = f"com.episode6.Collins.E2E.{RUN}"
os.environ["COLLINS_PROJECTS_DIR"] = f"{E2E}/projects"
os.environ["COLLINS_CLAUDE_CONFIG"] = f"{E2E}/claude.json"
os.environ["COLLINS_CHATS_DIR"] = f"{E2E}/chats"
os.environ["XDG_CONFIG_HOME"] = f"{E2E}/config"
os.environ["XDG_STATE_HOME"] = f"{E2E}/state"
# Where the shim records the prompt it was handed, so the test can read it back.
os.environ["SPAWN_LOG"] = f"{E2E}/injected.log"

TRUSTED = f"{E2E}/dev/alpha"
SHIM = f"{E2E}/bin/claude"

for path in (f"{E2E}/projects", f"{E2E}/chats", f"{E2E}/bin", TRUSTED):
    os.makedirs(path, exist_ok=True)
with open(f"{E2E}/claude.json", "w", encoding="utf-8") as fh:
    fh.write("{}")
# The first-launch welcome (collins.welcome) is answered already: it would
# otherwise sit over the window under test.
os.makedirs(f"{E2E}/config/collins", exist_ok=True)
with open(f"{E2E}/config/collins/state.json", "w", encoding="utf-8") as fh:
    fh.write('{"settings": {"welcome_seen": true, "gh_welcome_dismissed": true}}')

# The child under test. It draws the idle prompt, reads the injected bracketed
# paste (capturing its body so the test can confirm the prompt survived the
# wrapper), writes a transcript keyed by its cwd — the file whose stem Collins
# reads as the session id — and then holds the terminal open like a real CLI.
_SHIM = r'''#!/usr/bin/env python3
import os, re, sys, time, uuid, pathlib
if "--help" in sys.argv:
    print("  --session-id <uuid>")
    sys.exit(0)
sys.stdout.write("❯ ")  # ❯ + no-break space; cursor parks right after
sys.stdout.flush()
buf = b""
while b"\x1b[201~" not in buf:
    ch = os.read(0, 1)
    if not ch:
        break
    buf += ch
m = re.search(rb"\x1b\[200~(.*)\x1b\[201~", buf, re.S)
body = (m.group(1) if m else b"").decode("utf-8", "replace")
log = os.environ.get("SPAWN_LOG")
if log:
    with open(log, "a", encoding="utf-8") as fh:
        fh.write("<<<PROMPT>>>\n" + body + "\n<<<END>>>\n")
cwd = os.getcwd()
enc = re.sub(r"[^A-Za-z0-9]", "-", cwd)
proj = pathlib.Path(os.environ["COLLINS_PROJECTS_DIR"]) / enc
proj.mkdir(parents=True, exist_ok=True)
sid = str(uuid.uuid4())
if "--session-id" in sys.argv:
    sid = sys.argv[sys.argv.index("--session-id") + 1]
(proj / (sid + ".jsonl")).write_text('{"type":"summary","cwd":"%s"}\n' % cwd)
sys.stdout.write("\nworking\n")
sys.stdout.flush()
while True:
    time.sleep(3600)
'''
with open(SHIM, "w", encoding="utf-8") as fh:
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

from collins import apilink, i18n, remotecli, terminal, trust  # noqa: E402
from collins.app import App  # noqa: E402
from collins.sessions import worktree_project_root  # noqa: E402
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


# -- the pure sanitizing _bracketed_paste does, tested directly ---------------
# This is the half a bash/python shim can't prove live: that the wrapper keeps
# a prompt's newlines literal and can't be closed early by the prompt's text.
_wrapped = terminal._bracketed_paste("one\r\ntwo\rthree\x1b[201~four")
check("bracketed paste opens and closes once", _wrapped.count("\x1b[200~") == 1
      and _wrapped.endswith("\x1b[201~"))
check(
    "carriage returns become newlines (no mid-prompt submit)",
    "\r" not in _wrapped and "one\ntwo\nthree" in _wrapped,
    repr(_wrapped),
)
check(
    "a paste-end marker in the text can't close the wrapper early",
    _wrapped.count("\x1b[201~") == 1 and "threefour" in _wrapped,
    repr(_wrapped),
)

i18n.init(AppState().get_setting("language"))
trust.trust_dir(TRUSTED)
# The service is its own process (PR-1.12b): started here, with this
# check's environment, before the app connects to it.
e2e_service.start_service()
app = App()

PROMPT = "Do the first thing.\nThen the second thing.\nReport back when done."
ROOT = os.path.realpath(worktree_project_root(TRUSTED) or TRUSTED)
tries = 0
state: dict = {}


def stage() -> bool:
    """Wait for the window, open the caller tab everything spawns behind."""
    global tries
    tries += 1
    win = app.get_active_window()
    if win is None:
        if tries > 40:
            print("timed out waiting for the window", file=sys.stderr)
            app.quit()
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE
    # The caller: an ordinary foreground session (an empty tab view makes the
    # background launch fall through to the foreground, which is what we want
    # here — a tab on screen for the spawn not to disturb).
    caller = win.start_background_session(TRUSTED)
    state["win"] = win
    state["caller"] = caller
    state["caller_page"] = win.tab_view.get_selected_page()
    check("caller tab is the selected one", state["caller_page"].get_child() is caller)
    GLib.timeout_add(2500, warm_caller)  # let the caller settle on screen
    return GLib.SOURCE_REMOVE


def warm_caller() -> bool:
    """A session that calls a tool has had a prompt, so it has its id: give
    the caller one. Left unresolved, its own resolver would be looking for a
    new transcript in the very directory the siblings write theirs to."""
    state["caller"].inject_prompt_unfocused("The caller's own first prompt.")
    GLib.timeout_add(2500, fire_tool)
    return GLib.SOURCE_REMOVE


def fire_tool() -> bool:
    """Call the tool twice, same cwd, back to back — the case the per-root
    queue exists for — and pin that the second waits behind the first."""
    win = app.get_active_window()
    caller = state["caller"]
    before = win.tab_view.get_n_pages()
    check("the caller has its id", bool(caller.session.session_id), caller.session.session_id)

    # The CLI is the service's, not this process's: a window started from a
    # desktop launcher has a PATH without the CLI's folder while the service
    # (the login shell's PATH, the `claude_cli_path` setting appended) runs
    # it fine. The tool used to ask this process's PATH (`provider.
    # new_command()`) and refused with "The Claude CLI isn't available" on
    # exactly that machine. So the client loses the shim's folder for the
    # calls (and any folder with a real `claude` in it, on a dev machine):
    # the service, started above with it, keeps it.
    state["path"] = os.environ["PATH"]
    os.environ["PATH"] = ":".join(
        p for p in state["path"].split(":") if p and not os.path.exists(f"{p}/claude")
    )
    check("the client process can't see the shim itself", shutil.which("claude") is None)
    check(
        "the service says where its claude is",
        remotecli.found_at() == SHIM,
        remotecli.found_at(),
    )

    # The tool is the service's: called as the MCP socket hands it over,
    # from a pid under the caller's shell. The window is only told of each
    # session the service starts, and one that shows a tab opens none on it.
    pid = caller.probe_call("child_pid")
    running = len(e2e_service.core_call("agent_pty_sessions", True))
    first = e2e_service.call_tool(pid, "start_session", {"prompt": PROMPT, "cwd": TRUSTED})
    second = e2e_service.call_tool(pid, "start_session", {"prompt": "Second sibling, go.", "cwd": TRUSTED})
    check("the tool returns a deferred answer", isinstance(first, str), first)
    check("both calls deferred", isinstance(second, str), second)

    # Two enqueued for the root, on the service; only the first has spawned.
    queue = e2e_service.core_call("debug_start_queue")
    check("both spawns queued under one root", queue.get(ROOT) == 2, queue)
    now = len(e2e_service.core_call("agent_pty_sessions", True))
    check("only the first spawn started a session (the second waits)", now == running + 1, now)
    check("selection didn't move to spawn", win.tab_view.get_selected_page() is state["caller_page"])

    state["calls"] = {"first": first, "second": second}
    state["before"] = before
    state["running"] = running
    GLib.timeout_add(9000, verify)  # both spawn, inject, resolve well within this
    return GLib.SOURCE_REMOVE


def verify() -> bool:
    win = app.get_active_window()
    results = {}
    for name, call in state["calls"].items():
        answer = e2e_service.tool_result(call) if isinstance(call, str) else call
        if answer is not None:
            results[name] = answer
    os.environ["PATH"] = state["path"]  # the client sees the shim again (the cleanup below)
    check("the first call resolved", "first" in results, results)
    check("the second call resolved", "second" in results, results)

    first = results.get("first", (False, ""))
    second = results.get("second", (False, ""))
    check("first reported success", first[0], first)
    check("second reported success", second[0], second)

    ids = re.findall(r"session ([0-9a-f-]{36})", first[1] + " " + second[1])
    check("each reply carries a session id", len(ids) == 2, first[1] + " | " + second[1])
    check("the two sessions are distinct", len(set(ids)) == 2, ids)
    check(
        "the reply names the directory it started in",
        TRUSTED in first[1] and TRUSTED in second[1],
        first[1] + " | " + second[1],
    )

    # Both siblings run with no tab (a window shows one session), each a
    # running row, and the user was never moved off the caller.
    running = e2e_service.core_call("agent_pty_sessions", True)
    check(
        "both siblings run beside the caller",
        len(running) == state["running"] + 2 and set(ids) <= set(running.values()),
        running,
    )
    items = {sid: win.store.get_item(sid) for sid in ids}
    check(
        "…each a running row",
        all(item is not None and item.running for item in items.values()),
        items,
    )
    check(
        "the window still shows the caller alone",
        win.tab_view.get_n_pages() == state["before"],
        win.tab_view.get_n_pages(),
    )
    check(
        "selection never moved through the whole run",
        win.tab_view.get_selected_page() is state["caller_page"],
    )
    check("the root's queue drained", ROOT not in e2e_service.core_call("debug_start_queue"))

    # The prompt reached the child intact, newlines and all — the paste wrapper
    # carried it without a line submitting early.
    log = ""
    if os.path.exists(os.environ["SPAWN_LOG"]):
        with open(os.environ["SPAWN_LOG"], encoding="utf-8") as fh:
            log = fh.read()
    for line in PROMPT.split("\n"):
        check(f"the child received the line {line!r}", line in log, repr(log[-400:]))

    # A draft the service writes (a prompt it could not send) is a row here at
    # once, and gone with it: nothing in this window asked for either.
    record = {"cwd": TRUSTED, "provider": "claude", "text": "never sent", "created": 1.0}
    for label, value in (("a draft the service keeps is a row at once", record), ("…and goes with it", None)):
        apilink.call(
            {"t": "state.set", "key": "new_chat_drafts", "entry": "draft-kept", "value": value}
        )
        check(
            label,
            e2e_service.wait_until(
                lambda there=value is not None: ("draft-kept" in win.sidebar._placeholder_rows) is there,
                timeout_s=5,
            ),
        )

    # Take every shim's process group out before quitting; none exit on their own.
    for i in range(win.tab_view.get_n_pages()):
        tab = win.tab_view.get_nth_page(i).get_child()
        probe = getattr(tab, "probe_call", None)
        pid = probe("child_pid") if probe is not None else None
        if pid:
            try:
                os.killpg(os.getpgid(pid), signal.SIGKILL)
            except OSError:
                pass
    app.quit()
    return GLib.SOURCE_REMOVE


GLib.timeout_add(250, stage)
app.run([])
e2e_service.clear_scratch(E2E)
print(f"\n{PASSED} passed, {FAILED} failed")
sys.exit(1 if FAILED or not PASSED else 0)
