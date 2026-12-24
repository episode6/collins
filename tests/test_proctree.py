import os
import signal
import subprocess
import sys
import time

import pytest

from collins import proctree

pytestmark = pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs a Linux /proc")

# A wrapper that parks in one directory and runs its child in another: the
# shape a daemon-hosted agent session has, where only the child follows the
# session into a worktree. Each process is a python sleeping under an argv
# of the test's choosing (argv[0] set through `executable=`, the rest after
# `-c <code>`), since the program in argv is what marks an agent process.
_CHILD = "import time\ntime.sleep(30)\n"
_PARENT = (
    "import subprocess, sys, time\n"
    "subprocess.Popen({argv!r}, executable={python!r}, cwd={cwd!r})\n"
    "time.sleep(30)\n"
)


def _argv(shape, code):
    """The argv a python runs *code* under while looking like *shape*:
    `[shape[0], "-c", code, *shape[1:]]`."""
    return [shape[0], "-c", code, *shape[1:]]


def _spawn_tree(parent_dir, child_dir, parent_shape, child_shape):
    """A python parent in *parent_dir* whose python child sits in *child_dir*,
    each running under the argv shape it is given."""
    child_argv = _argv(child_shape, _CHILD)
    # The real interpreter is spelled out: a python started as `claude` or
    # `bwrap` finds *that* program on PATH as its own sys.executable.
    parent_code = _PARENT.format(argv=child_argv, python=sys.executable, cwd=str(child_dir))
    proc = subprocess.Popen(_argv(parent_shape, parent_code), executable=sys.executable, cwd=str(parent_dir))
    deadline = time.monotonic() + 10
    # Wait for the child to exist *and* to have exec'd: between the fork and
    # the exec it still carries its parent's command line.
    while time.monotonic() < deadline:
        children = proctree.process_children(proc.pid)
        if children and proctree.process_argv(children[0]) == child_argv:
            return proc
        time.sleep(0.05)
    proc.kill()
    proc.wait(timeout=5)
    pytest.skip("child process never appeared")


@pytest.fixture
def tree(tmp_path):
    procs = []

    def make(parent_shape, child_shape):
        parent_dir = tmp_path / "repo"
        child_dir = tmp_path / "repo" / ".claude" / "worktrees" / "wt"
        child_dir.mkdir(parents=True, exist_ok=True)
        proc = _spawn_tree(parent_dir, child_dir, parent_shape, child_shape)
        procs.append(proc)
        return proc, str(parent_dir), str(child_dir)

    yield make
    for proc in procs:
        proc.kill()
        proc.wait(timeout=5)


WRAPPER = ["claude", "bg-pty-host"]
AGENT = ["/home/u/.local/share/claude/versions/2.1.332", "--resume", "x"]
# One of the agent's own Bash tool calls: the CLI's name is all over its
# arguments (the shell snapshot under ~/.claude, a worktree path), never in
# the program it runs.
TOOL_SHELL = [
    "/bin/bash",
    "source /home/u/.claude/shell-snapshots/snapshot-bash-1.sh && "
    "flock /home/u/repo/.claude/worktrees/validate.lock ./gradlew test",
]


def test_finds_agent_child_that_moved_into_a_worktree(tree):
    """The regression: the group leader stays put, the agent child moves."""
    proc, _parent_dir, child_dir = tree(WRAPPER, AGENT)
    assert proctree.agent_descendant_cwd(proc.pid, "claude") == child_dir


def test_reading_the_leader_alone_reports_the_stale_directory(tree):
    """Why the descent is needed: the leader's own cwd never followed."""
    proc, parent_dir, child_dir = tree(WRAPPER, AGENT)
    assert proctree.process_cwd(proc.pid) == parent_dir
    assert parent_dir != child_dir


def test_ignores_children_that_are_not_the_agent(tree):
    """A tool call that shells out and cd's elsewhere must not win."""
    proc, parent_dir, _child_dir = tree(WRAPPER, TOOL_SHELL)
    assert proctree.agent_descendant_cwd(proc.pid, "claude") == parent_dir


def test_returns_none_when_the_process_is_not_the_agent(tree):
    proc, _parent_dir, _child_dir = tree(["unrelated-program"], ["also-unrelated"])
    assert proctree.agent_descendant_cwd(proc.pid, "claude") is None


def test_no_cli_name_matches_nothing(tree):
    proc, _parent_dir, _child_dir = tree(WRAPPER, AGENT)
    assert proctree.agent_descendant_cwd(proc.pid, "") is None


def test_depth_limit_stops_the_descent(tree):
    """At depth 0 nothing is inspected, so the agent child is never reached."""
    proc, _parent_dir, _child_dir = tree(WRAPPER, AGENT)
    assert proctree.agent_descendant_cwd(proc.pid, "claude", depth=0) is None


def test_has_live_descendant_true_when_something_runs_below_the_agent(tree):
    """A build script the agent shelled out to (or left running) is a live
    child of the deepest agent process — exactly what a background job left
    running looks like."""
    proc, _parent_dir, _child_dir = tree(WRAPPER, TOOL_SHELL)
    assert proctree.has_live_descendant(proc.pid, "claude") is True


def test_has_live_descendant_false_with_nothing_left_running(tree):
    """The deepest agent process here is the leaf child, which has spawned
    nothing of its own."""
    proc, _parent_dir, _child_dir = tree(WRAPPER, AGENT)
    assert proctree.has_live_descendant(proc.pid, "claude") is False


def test_has_live_descendant_false_when_not_the_agent(tree):
    proc, _parent_dir, _child_dir = tree(["unrelated-program"], ["also-unrelated"])
    assert proctree.has_live_descendant(proc.pid, "claude") is False


def test_has_live_descendant_ignores_baselined_plumbing(tree):
    """The MCP-server shape: a child the CLI spawned for itself at startup and
    keeps for its whole life. With its cmdline in the baseline it must not
    read as the agent leaving work running — that child is why sessions with
    MCP configured showed a busy pole forever."""
    proc, _parent_dir, _child_dir = tree(WRAPPER, ["/usr/bin/mcp-plumbing-server", "--stdio"])
    plumbing = proctree.descendant_cmdlines(proc.pid, "claude")
    assert plumbing
    assert proctree.has_live_descendant(proc.pid, "claude", ignore=plumbing) is False


def test_has_live_descendant_sees_work_beyond_the_ignored_plumbing(tree):
    proc, _parent_dir, _child_dir = tree(WRAPPER, TOOL_SHELL)
    ignore = {"an unrelated baseline cmdline"}
    assert proctree.has_live_descendant(proc.pid, "claude", ignore=ignore) is True


def test_descendant_cmdlines_list_what_runs_below_the_agent(tree):
    """The child's argv comes back space-joined, exactly as a captured
    baseline will later be compared against it."""
    proc, _parent_dir, _child_dir = tree(WRAPPER, TOOL_SHELL)
    expected = " ".join(_argv(TOOL_SHELL, _CHILD))
    assert proctree.descendant_cmdlines(proc.pid, "claude") == {expected}


def test_descendant_cmdlines_empty_when_not_the_agent(tree):
    proc, _parent_dir, _child_dir = tree(["unrelated-program"], ["also-unrelated"])
    assert proctree.descendant_cmdlines(proc.pid, "claude") == set()


def test_process_cmdline_joins_argv_with_spaces(tree):
    proc, _parent_dir, _child_dir = tree(WRAPPER, AGENT)
    cmdline = proctree.process_cmdline(proc.pid)
    assert cmdline is not None
    assert cmdline.startswith("claude -c ")
    assert cmdline.endswith(" bg-pty-host")


def test_ppid_of_a_spawned_child_is_this_process(tree):
    proc, _parent_dir, _child_dir = tree(WRAPPER, AGENT)
    assert proctree.process_ppid(proc.pid) == os.getpid()


def test_ancestors_of_a_grandchild_reach_back_to_this_process(tree):
    """The MCP-shim shape: a leaf process traced up through every layer that
    spawned it, so a membership test against a tab's own pids can claim it."""
    proc, _parent_dir, _child_dir = tree(WRAPPER, AGENT)
    grandchild = proctree.process_children(proc.pid)[0]
    ancestors = proctree.ancestor_pids(grandchild)
    assert grandchild in ancestors
    assert proc.pid in ancestors
    assert os.getpid() in ancestors


def test_ancestor_limit_stops_the_climb(tree):
    proc, _parent_dir, _child_dir = tree(WRAPPER, AGENT)
    grandchild = proctree.process_children(proc.pid)[0]
    assert proctree.ancestor_pids(grandchild, limit=1) == {grandchild}


def test_ancestors_of_a_dead_pid_hold_only_that_pid():
    """The walk can't read a dead pid's parent, but the pid itself stays in
    the set — a membership test against it simply never matches a live tab."""
    assert proctree.ancestor_pids(2**31 - 1) == {2**31 - 1}


def test_missing_pids_are_not_fatal():
    assert proctree.process_cwd(None) is None
    assert proctree.process_cwd(0) is None
    assert proctree.process_cwd(-1) is None
    assert proctree.process_children(2**31 - 1) == []
    assert proctree.process_ppid(2**31 - 1) is None
    assert proctree.process_ppid(0) is None
    assert proctree.process_ppid(-1) is None
    assert proctree.ancestor_pids(0) == set()
    assert proctree.ancestor_pids(-1) == set()
    assert proctree.ancestor_pids(1) == set()
    assert proctree.is_agent_process(2**31 - 1, "claude") is False
    assert proctree.agent_descendant_cwd(2**31 - 1, "claude") is None
    assert proctree.has_live_descendant(2**31 - 1, "claude") is False
    assert proctree.process_cmdline(2**31 - 1) is None
    assert proctree.descendant_cmdlines(2**31 - 1, "claude") == set()


def test_self_is_an_agent_process_when_its_program_is_named_after_the_cli():
    program = os.path.basename(proctree.process_argv(os.getpid())[0])
    assert proctree.is_agent_process(os.getpid(), program)
    assert not proctree.is_agent_process(os.getpid(), "definitely-not-in-argv-xyz")


@pytest.mark.parametrize(
    "argv",
    [
        ["claude"],
        ["/home/u/.local/bin/claude", "--resume", "x"],
        ["/home/u/.local/share/claude/versions/2.1.332", "--model", "m"],
        ["claude", "bg-pty-host"],
        ["node", "/usr/lib/node_modules/@anthropic-ai/claude-code/cli.js", "--resume", "x"],
        ["/bin/sh", "/home/u/bin/claude"],
        ["python3", "/tmp/scratch/bin/claude", "--resume", "x"],
        ["/usr/bin/python3.12", "-u", "/tmp/scratch/bin/claude"],
        ["bwrap", "--args", "5", "--", "claude", "--resume", "x"],
        ["/usr/bin/python3", "/x/collins/sandboxrun.py", "/run/p.json", "--", "claude"],
        ["python3", "/tmp/e2e/bin/bwrap", "--args", "5", "--", "claude"],
        ["/usr/bin/python3", "/x/collins/reachrun.py", "/run/c.json", "--", "/home/u/bin/claude", "-w"],
        ["python3", "/x/reachrun.py", "/c", "--", "python3", "/x/sandboxrun.py", "/p", "--", "claude"],
        ["/usr/lib/node_modules/@anthropic-ai/claude-code/cli.js"],
    ],
)
def test_argv_is_agent_reads_the_program(argv):
    assert proctree.argv_is_agent(argv, "claude")


@pytest.mark.parametrize(
    "argv",
    [
        [],
        TOOL_SHELL,
        ["/bin/bash", "-c", "source /home/u/.claude/shell-snapshots/s.sh && claude --version"],
        ["flock", "/home/u/repo/.claude/worktrees/validate.lock", "./gradlew", "test"],
        ["tee", "/tmp/claude-1000/scratchpad/run.log"],
        ["/home/u/.claude/hooks/notify.sh"],
        ["node", "-e", "require('/x/claude/cli.js')"],
        ["bash", "-lc", "cd /home/u/src/claude-code-action && npm start"],
        ["bash", "-ic", "exec /home/u/.local/share/claude/tools/x"],
        ["node", "-pe", "require('/x/claude/cli.js')"],
        ["node", "/home/u/node_modules/.bin/claude-flow", "mcp", "start"],
        ["/home/u/src/claude-something/run.sh"],
        ["/usr/bin/claude-flow", "mcp"],
        ["grep", "foo", "--", "claude/sandboxrun.py", "--", "claude"],
        ["python3", "-m", "claude"],
        ["/usr/bin/python3", "-m", "collins.mcp_shim", "--claude"],
        ["bwrap", "--args", "5", "--", "/bin/sh"],
        ["/usr/bin/python3", "/x/collins/reachrun.py", "--holder", "/run/c.json"],
        ["/usr/bin/python3", "/x/claude/collins/reachrun.py", "/run/c.json", "--", "/bin/sh"],
        [
            "/usr/bin/pasta", "--config-net", "--", "/bin/sh", "-c", 'exec "$0" "$@"',
            "/usr/bin/python3", "/x/collins/reachrun.py", "--holder", "/run/c.json",
        ],
        ["bwrap", "--ro-bind", "/home/u/.local/share/claude", "/x"],
    ],
)
def test_argv_is_agent_ignores_the_arguments(argv):
    """The regression: every Bash tool call the CLI makes names
    `~/.claude/shell-snapshots/…` in its arguments, and substring matching
    took it (and what it ran) for the agent, so nothing below it read as
    work and a session waiting on a background shell lost its pole."""
    assert not proctree.argv_is_agent(argv, "claude")
    assert not proctree.argv_is_agent(["claude"], "")


def test_a_tool_shell_below_the_agent_is_work_not_the_agent(tree):
    """The shape that lost the pole: the agent idle between turns with a
    Bash tool call left running. The agent is the parent, and the shell is
    what runs below it."""
    proc, parent_dir, _child_dir = tree(AGENT, TOOL_SHELL)
    assert proctree.agent_descendant_pid(proc.pid, "claude") == proc.pid
    assert proctree.agent_descendant_cwd(proc.pid, "claude") == parent_dir
    assert proctree.has_live_descendant(proc.pid, "claude") is True


def test_a_bubblewrap_wrapper_is_walked_through_to_the_agent(tree):
    """A sandboxed session runs as `bwrap … -- claude …`: two bwrap
    processes sit between the shell and the CLI, each carrying the CLI's
    argv in its own command line. They read as agent processes and the
    descent continues below them, so the deepest agent is the CLI itself
    and the two wrappers are never its descendants — nothing joins the
    plumbing baseline for them (see sandboxplan)."""
    proc, _parent_dir, child_dir = tree(
        ["bwrap", "--args", "5", "--", "claude", "--resume", "x"], ["claude", "--resume", "x"]
    )
    assert proctree.agent_descendant_cwd(proc.pid, "claude") == child_dir
    assert proctree.agent_descendant_pid(proc.pid, "claude") != proc.pid
    assert proctree.descendant_cmdlines(proc.pid, "claude") == set()
    assert not proctree.has_live_descendant(proc.pid, "claude")


def test_inner_shell_pid_walks_through_the_sandbox_wrappers(tree):
    """A sandboxed panel shell spawns `python3 …/sandboxrun.py <plan> --
    $SHELL`, which execs bubblewrap, which runs the shell inside the box:
    the shell the terminal's foreground is compared against is the first
    process below the wrappers, and a plain spawn is its own shell."""
    proc, _parent_dir, _child_dir = tree(["bwrap", "--args", "5", "--", "/bin/sh"], ["/bin/sh", "-i"])
    children = proctree.process_children(proc.pid)
    assert children
    assert proctree.inner_shell_pid(proc.pid) == children[0]
    # The launcher itself, above the bwrap pair, is walked through the same way.
    proc2, _p, _c = tree(
        ["python3", "/x/collins/sandboxrun.py", "/run/x/plan.json", "--", "/bin/sh"], ["/bin/sh", "-i"]
    )
    assert proctree.inner_shell_pid(proc2.pid) == proctree.process_children(proc2.pid)[0]
    # A plain shell is its own answer; a dead pid and a bad one are None.
    assert proctree.inner_shell_pid(os.getpid()) == os.getpid()
    assert proctree.inner_shell_pid(2**31 - 1) is None
    assert proctree.inner_shell_pid(None) is None
    assert proctree.inner_shell_pid(0) is None


def test_the_supervisor_of_a_ready_session_is_walked_through(tmp_path):
    """A session that can use a client's network keeps `reachrun.py` between
    the pty's shell and the CLI, with pasta (and the forwarder below it)
    beside the CLI: the CLI is the one found, and neither the supervisor nor
    pasta's half is work of the agent's."""
    launcher = tmp_path / "reachrun.py"
    sleep = "import time; time.sleep(30)"
    pasta = [
        "/usr/bin/pasta", "-c", sleep, "--config-net", "--", "/bin/sh", "-c", "x",
        "python3", str(launcher), "--holder", "/run/c.json",
    ]  # fmt: skip
    cli = ["claude", "-c", sleep]
    launcher.write_text(
        "import subprocess, sys, time\n"
        f"subprocess.Popen({pasta!r}, executable=sys.executable)\n"
        f"subprocess.Popen({cli!r}, executable=sys.executable, cwd={str(tmp_path)!r})\n"
        "time.sleep(30)\n"
    )
    argv = [sys.executable, str(launcher), "/run/c.json", "--", "claude"]
    proc = subprocess.Popen(argv, cwd="/", start_new_session=True)
    try:
        deadline = time.monotonic() + 10
        found = None
        while time.monotonic() < deadline and found in (None, proc.pid):
            found = proctree.agent_descendant_pid(proc.pid, "claude")
            time.sleep(0.02)
        assert proctree.process_argv(found)[0] == "claude"
        assert proctree.agent_descendant_cwd(proc.pid, "claude") == str(tmp_path)
        assert not proctree.has_live_descendant(proc.pid, "claude")
        assert proc.pid in proctree.ancestor_pids(found)
    finally:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait(timeout=5)
