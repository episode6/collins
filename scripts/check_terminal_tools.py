#!/usr/bin/env python3
"""End-to-end check for the read_terminal / run_in_terminal MCP tools.

Exercises the read_terminal and run_in_terminal tools (toolclient.ToolClient) against a real
App: a real window, a real PanelDock, real VTE shells running real commands.
The claims that matter are exactly the ones the GTK-free unit tests
(tests/test_mcptools.py — schemas, tailing, framing) can't make: that a run
with no panel opens one and the command actually executes in it, that a read
comes back with what the shell really printed, that a busy shell is refused
while an idle one is reused, that "all busy" opens a second tab, that two runs
in one turn of the main loop get a terminal each, that a run says why when no
shell can be started and leaves no pile of dead pages behind — and that
none of it ever hands a panel shell the keyboard, not even over the
terminal the user is typing in.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \
        python3 scripts/check_terminal_tools.py

Run it behind the headless wrapper, or a window opens on the user's screen —
and the focus claims are exactly what a stray click would falsify.

`claude` is a stub that draws an idle prompt and holds the terminal open, so
the caller tab looks like any session; the tools under test only ever touch
the panel shells beside it, which are real `$SHELL` processes.
"""

import os
import shutil
import signal
import sys
import tempfile

E2E = tempfile.mkdtemp(prefix="collins-terminaltools-")
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())

# Isolation first: every one of these is read at import time somewhere below.
os.environ["COLLINS_DEBUG_API"] = "1"  # the e2e probe (debug.*): served only with this set
os.environ["COLLINS_APP_ID"] = f"com.episode6.Collins.E2E.{RUN}"
os.environ["COLLINS_PROJECTS_DIR"] = f"{E2E}/projects"
os.environ["COLLINS_CLAUDE_CONFIG"] = f"{E2E}/claude.json"
os.environ["COLLINS_CHATS_DIR"] = f"{E2E}/chats"
os.environ["XDG_CONFIG_HOME"] = f"{E2E}/config"
os.environ["XDG_STATE_HOME"] = f"{E2E}/state"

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

_SHIM = r"""#!/usr/bin/env python3
import sys, time
if "--help" in sys.argv:
    sys.exit(0)
if sys.argv[1:2] == ["agents"]:
    print("[]")
    sys.exit(0)
sys.stdout.write("❯ ")  # the CLI's idle prompt: ❯ + no-break space
sys.stdout.flush()
while True:
    time.sleep(3600)
"""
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
from e2e_focus import broken_links  # noqa: E402
from gi.repository import GLib  # noqa: E402

from collins import i18n, trust  # noqa: E402
from collins.api.protocol import RequestRefused  # noqa: E402
from collins.app import App  # noqa: E402
from collins.state import AppState  # noqa: E402
from collins.terminal import PanelTerminal  # noqa: E402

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


i18n.init(AppState().get_setting("language"))
trust.trust_dir(TRUSTED)
# The service is its own process (PR-1.12b): started here, with this
# check's environment, before the app connects to it.
e2e_service.start_service()
app = App()

tries = 0
state: dict = {}


def found():
    return state["win"], state["caller"]


def keyboard_stays(when: str) -> None:
    """The tools' promise: the keyboard is where the user had it. Read off
    the window's focus widget (see e2e_focus). Asked right after a run it
    guards only what moves the focus within the call; a queued
    grab, and GTK's own move after a split, land by the next stage, which is
    why each stage asks again."""
    held, focus = state["held"], state["win"].get_focus()
    check(f"the keyboard stays with the agent {when}", held is not None and focus is held, focus)
    links = broken_links(held)
    check(f"...and Tab still starts from there {when}", links == [], links)


def nobody_has_it(front, when: str) -> None:
    """*front* came up over the terminal the user was typing in: it is on
    top, and the keyboard is on the tab row, in no page, for no key to land
    in a shell the user never opened (PanelStrip._selecting)."""
    strip = state["caller"]._dock._strip_of(front)
    focus = state["win"].get_focus()
    check(f"Terminal {front.number} is in front {when}", strip.selected_page_widget() is front)
    check(f"...with the keyboard in no terminal {when}", focus is strip, focus)
    check(f"...and Tab starting at its row {when}", broken_links(focus) == [], broken_links(focus))


def stage() -> bool:
    """Wait for the window, open the session tab whose panel the tools drive."""
    global tries
    tries += 1
    win = app.get_active_window()
    if win is None:
        if tries > 40:
            print("timed out waiting for the window", file=sys.stderr)
            app.quit()
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE
    # An empty tab view makes the background launch fall through to the
    # foreground: an ordinary session tab on screen, panel closed.
    state["win"] = win
    state["caller"] = win.start_background_session(TRUSTED)
    GLib.timeout_add(2500, take_the_keyboard)  # let the caller settle on screen
    return GLib.SOURCE_REMOVE


def take_the_keyboard() -> bool:
    """As a user has it who is talking to the agent when it runs something."""
    state["caller"].grab_terminal_focus()
    GLib.timeout_add(300, first_run)
    return GLib.SOURCE_REMOVE


def first_run() -> bool:
    state["held"] = held = state["win"].get_focus()
    check("the agent's terminal has the keyboard", held is state["caller"].terminal, held)
    check(
        "read with no panel says so",
        app.tool_client.read_terminal(found(), {})
        == (True, "No terminal-panel tabs are open in this session."),
        app.tool_client.read_terminal(found(), {}),
    )
    got = app.tool_client.run_in_terminal(found(), {"command": "echo collins-agent-was-here"})
    keyboard_stays("as Terminal 1 opens")
    check("run with no panel opens one", got == (True, "Running in new Terminal 1."), got)
    caller = state["caller"]
    check("the panel came on screen", caller.panel_visible)
    GLib.timeout_add(4000, first_read)  # the shell spawns and runs the echo
    return GLib.SOURCE_REMOVE


def first_read() -> bool:
    ok, text = app.tool_client.read_terminal(found(), {})
    check("read is a success", ok, text)
    check("read names the terminal, idle again", "── Terminal 1 (idle) ──" in text, text)
    check("read sees the command's output", "collins-agent-was-here" in text, text)
    check(
        "a missing number is an error naming the open ones",
        app.tool_client.read_terminal(found(), {"terminal": 9})
        == (False, "No terminal numbered 9 — open: 1"),
    )
    shells = state["caller"].panel_shells()
    check("one terminal is open", len(shells) == 1, shells)
    keyboard_stays("with Terminal 1 on screen")
    got = app.tool_client.run_in_terminal(found(), {"command": "sleep 60", "terminal": 1})
    keyboard_stays("as Terminal 1 is reused")
    check("an idle terminal named outright is reused", got == (True, "Running in Terminal 1."), got)
    GLib.timeout_add(2500, second_run)  # the sleep takes the foreground
    return GLib.SOURCE_REMOVE


def second_run() -> bool:
    keyboard_stays("with Terminal 1 reused")
    got = app.tool_client.run_in_terminal(found(), {"command": "echo nope", "terminal": 1})
    check(
        "a busy terminal is refused, not typed into",
        got
        == (
            False,
            "Terminal 1 is busy running a command — pick an idle one, or "
            "omit 'terminal' to open a new tab",
        ),
        got,
    )
    # The user goes to type in the busy terminal, and the agent opens another.
    first = state["caller"].panel_shells()[0]
    first.grab_page_focus()
    check("the user is typing in Terminal 1", state["win"].get_focus() is first.terminal, state["win"].get_focus())
    got = app.tool_client.run_in_terminal(found(), {"command": "echo second-terminal"})
    # At once: a key pressed in the same frame has nowhere to go either.
    nobody_has_it(state["caller"].panel_shells()[-1], "as it opens")
    check("all-busy opens a second tab", got == (True, "Running in new Terminal 2."), got)
    GLib.timeout_add(4000, verify)
    return GLib.SOURCE_REMOVE


def verify() -> bool:
    ok, text = app.tool_client.read_terminal(found(), {})
    check("the busy terminal reads as running", "── Terminal 1 (command running) ──" in text, text)
    check("the new terminal reads as idle", "── Terminal 2 (idle) ──" in text, text)
    check("the second command ran in it", "second-terminal" in text, text)
    ok, text = app.tool_client.read_terminal(found(), {"terminal": 2, "lines": 5})
    check("a single-terminal read filters", ok and "Terminal 1" not in text, text)
    check("…to the terminal asked for", "── Terminal 2 (idle) ──" in text, text)
    nobody_has_it(state["caller"].panel_shells()[-1], "with its command run")
    state["caller"].grab_terminal_focus()  # and the user is back with the agent

    # A shell that exits (typing `exit`, as a user would) is reset and
    # announced, and the next show spawns a fresh one.
    shell2 = next(s for s in state["caller"].panel_shells() if s.number == 2)
    state["shell2"] = shell2
    state["exited"] = []
    shell2.connect("shell-exited", lambda *_a: state["exited"].append(True))
    got = app.tool_client.run_in_terminal(found(), {"command": "exit", "terminal": 2})
    keyboard_stays("as `exit` is typed into Terminal 2")
    check("exit is typed into the idle shell", got == (True, "Running in Terminal 2."), got)
    GLib.timeout_add(3000, after_exit)
    return GLib.SOURCE_REMOVE


def after_exit() -> bool:
    shell2 = state["shell2"]
    check("the shell's exit emits shell-exited", state["exited"] == [True], state["exited"])
    check("the exited shell is marked unspawned", not shell2._spawned)
    check("its pid is cleared", shell2._child_pid is None)
    check(
        "the strip closed the dead page",
        all(sh is not shell2 for sh in state["caller"].panel_shells()),
    )
    # Its tab closed and the one beside it came forward, without the keyboard.
    keyboard_stays("across Terminal 2's exit")
    got = app.tool_client.run_in_terminal(found(), {"command": "echo after-exit"})
    keyboard_stays("as a fresh shell opens")
    check("a later run opens a fresh shell", got[0] and got[1].startswith("Running in new"), got)
    GLib.timeout_add(3500, two_at_once)
    return GLib.SOURCE_REMOVE


def two_at_once() -> bool:
    """The first of two runs made together has its shell still at the prompt,
    by its foreground: the second is not typed in behind it."""
    ok, text = app.tool_client.read_terminal(found(), {})
    check("the fresh shell ran the command", "after-exit" in text, text)
    keyboard_stays("with the fresh shell on screen")
    fresh = state["fresh"] = state["caller"].panel_shells()[-1]
    check("(and is idle)", not fresh.has_running_command())
    got = [app.tool_client.run_in_terminal(found(), {"command": f"echo at-once-{n}"}) for n in ("a", "b")]
    other = state["other"] = state["caller"].panel_shells()[-1]
    said = [(True, f"Running in Terminal {fresh.number}."), (True, f"Running in new Terminal {other.number}.")]
    check("two runs in one turn get a terminal each", got == said and other is not fresh, got)
    got = app.tool_client.run_in_terminal(found(), {"command": "echo nope", "terminal": fresh.number})
    check(
        "...and the first is refused by its number, as any busy one",
        got[0] is False and got[1].startswith(f"Terminal {fresh.number} is busy"),
        got,
    )
    keyboard_stays("as two terminals are typed into")
    GLib.timeout_add(3500, finish)
    return GLib.SOURCE_REMOVE


def finish() -> bool:
    fresh, other = state["fresh"], state["other"]
    texts = [shell.capture_contents() for shell in (fresh, other)]
    check(
        "each ran its own",
        "at-once-a" in texts[0] and "at-once-b" not in texts[0] and "at-once-b" in texts[1],
        texts,
    )
    got = app.tool_client.run_in_terminal(found(), {"command": "true"})
    check("a moment later the first is used again", got == (True, f"Running in Terminal {fresh.number}."), got)
    GLib.timeout_add(1500, no_shell_to_be_had)
    return GLib.SOURCE_REMOVE


def run(**args) -> tuple:
    return app.tool_client.run_in_terminal(found(), args)


def no_shell_to_be_had() -> bool:
    """The service starts no shell: the page opened for one is no terminal of
    the tools', and is tried again before another is opened."""
    caller, spawn = state["caller"], PanelTerminal._service_spawn
    before = caller.panel_shells()
    for shell in before:
        if not shell.has_running_command():
            shell.run_command("sleep 4714")
    e2e_service.wait_until(lambda: all(shell.has_running_command() for shell in before), 20)

    def refused(page, *args, **kwargs):
        ask = page._client.request

        def request(message):
            if message["t"] == "spawn":
                raise RequestRefused("refused", "No terminal for {why}", {"why": "the check"})
            return ask(message)

        page._client.request = request
        try:
            spawn(page, *args, **kwargs)
        finally:
            del page._client.request

    PanelTerminal._service_spawn = refused
    why = (False, "Collins couldn't open a terminal in this session: No terminal for the check")
    got = run(command="echo lost")
    added = [shell for shell in caller.panel_shells() if shell not in before]
    check("with no shell to be had, a run says so and why", got == why, got)
    page = added[0]
    e2e_service.wait_until(lambda: "the check" in page.capture_contents())
    check("...its page stays, the reason in it and nothing waiting",
          len(added) == 1 and page.pty_id is None and not page.has_pending_input
          and "No terminal for the check" in page.capture_contents(), (added, page.capture_contents()))
    keyboard_stays("as no shell opens")
    got = run(command="echo lost")
    check("...a second run tries that page again and adds none",
          got == why and len(caller.panel_shells()) == len(before) + 1 and not page.has_pending_input, got)
    got = run(command="echo lost", terminal=page.number)
    check("...which is no terminal by its number", got[0] is False
          and got[1].startswith(f"No terminal numbered {page.number} "), got)
    ok, text = app.tool_client.read_terminal(found(), {})
    check("...nor one to read", ok and f"Terminal {page.number} " not in text, text)
    before[-1]._write(b"\x03")
    e2e_service.wait_until(lambda: not before[-1].has_running_command(), 20)
    got = run(command="sleep 4715")
    check("...and an idle terminal is used, not that page",
          got == (True, f"Running in Terminal {before[-1].number}.") and not page.has_pending_input, got)
    e2e_service.wait_until(before[-1].has_running_command, 20)
    PanelTerminal._service_spawn = spawn
    got = run(command="echo at-last")
    check("a shell to be had again, it opens in that same page",
          got == (True, f"Running in new Terminal {page.number}.") and page.pty_id is not None
          and len(caller.panel_shells()) == len(before) + 1, got)
    check("...and runs the command", e2e_service.wait_until(lambda: "\nat-last" in page.capture_contents(), 20),
          page.capture_contents())
    return over()


def over() -> bool:
    # Take the shim's process group out before quitting; it never exits on
    # its own. The panel shells die with their pty.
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
    app.quit()
    return GLib.SOURCE_REMOVE


GLib.timeout_add(250, stage)
app.run([])
shutil.rmtree(E2E, ignore_errors=True)
print(f"\n{PASSED} passed, {FAILED} failed")
sys.exit(1 if FAILED or not PASSED else 0)
