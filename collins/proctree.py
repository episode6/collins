"""Reading process state out of /proc.

Split out of `terminal.py` so it carries no GTK imports and stays testable on
CI, which has no GTK stack (see tests/conftest.py).
"""

from __future__ import annotations

import os
from collections.abc import Callable, Collection

# A session's process tree is a handful of levels deep at most; the cap only
# stops a pathological tree (or a /proc that lies) from recursing forever.
_MAX_DEPTH = 8


def process_cwd(pid: int | None) -> str | None:
    """The working directory of *pid*, or None if it can't be read."""
    if not pid or pid <= 0:
        return None
    try:
        return os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        return None


def process_children(pid: int) -> list[int]:
    """Direct children of *pid*, or [] when the kernel won't say."""
    try:
        with open(f"/proc/{pid}/task/{pid}/children") as fh:
            return [int(p) for p in fh.read().split()]
    except (OSError, ValueError):
        return []


def process_ppid(pid: int) -> int | None:
    """The parent pid of *pid*, or None when it can't be read.

    Parsed from /proc/<pid>/status rather than /proc/<pid>/stat: the stat
    line embeds the command name in parentheses — a name that may itself
    contain spaces and parentheses — so field-splitting stat is a hazard
    the status file doesn't have.
    """
    try:
        with open(f"/proc/{pid}/status") as fh:
            for line in fh:
                if line.startswith("PPid:"):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        return None
    return None


# The upward walk gets a looser cap than _MAX_DEPTH: an MCP shim's chain up
# to the app crosses claude, its wrappers, the tab's shell and Collins
# itself, and how deep that stack runs isn't ours to bound.
_MAX_ANCESTORS = 32


def ancestor_pids(pid: int, limit: int = _MAX_ANCESTORS) -> set[int]:
    """*pid* plus every ancestor of it, following parent links toward init.

    Membership tests against this set answer "was this process launched
    from under that one?" — how a tool call arriving from an MCP shim is
    traced back to the terminal tab whose shell spawned its `claude`. The
    walk stops at pid 1, at an unreadable /proc entry (the set still holds
    what was collected), or after *limit* steps, so a /proc that lies can't
    loop forever.
    """
    seen: set[int] = set()
    while pid > 1 and pid not in seen and len(seen) < limit:
        seen.add(pid)
        parent = process_ppid(pid)
        if parent is None:
            break
        pid = parent
    return seen


def process_session(pid: int) -> tuple[int, int] | None:
    """The session of *pid* and its controlling terminal's device number (0
    for none), or None when they can't be read.

    Only /proc/<pid>/stat has them, behind the command's name in parentheses:
    the fields are read after the last `)`, which the name can't add to.
    """
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            fields = fh.read().rpartition(b")")[2].split()
        # state, ppid, pgrp, session, tty_nr
        return int(fields[3]), int(fields[4])
    except (OSError, ValueError, IndexError):
        return None


def _started(stat: bytes) -> int | None:
    """The start time in the text of a /proc/<pid>/stat, None for a process
    that is over and only waits to be reaped: it has left its namespaces, and
    comes back to nothing. Raises for a text that is no such thing."""
    # The state is the 3rd field, the first after the name's `)`; this the 22nd.
    fields = stat.rpartition(b")")[2].split()
    return None if fields[0] in (b"Z", b"X") else int(fields[19])


def process_start_time(pid: int) -> int | None:
    """When the process *pid* started, in clock ticks since boot, or None when
    it is over or can't be read. With the pid it names one process: a number
    that is another process's later has another start time.
    (`reachrun.start_time` is the same read, by a script that imports nothing
    of Collins.)"""
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            return _started(fh.read())
    except (OSError, ValueError, IndexError):
        return None


def process_gone(pid: int, start: int) -> bool:
    """Whether the process *pid* that started at *start* (`process_start_time`)
    is seen to be gone: nothing has its number, another process has, or it is a
    zombie. False for whatever else keeps it from being read, which says
    nothing about it."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            return _started(fh.read()) != start
    except (FileNotFoundError, ProcessLookupError):
        return True
    except (OSError, ValueError, IndexError):
        return False


def _group_member(pid: int, pgrp: int) -> bool | None:
    """Whether *pid* is a process of the group *pgrp* that can still run code;
    None when it is not one of the group's, or is gone. Raises when it is there
    and can't be read. A zombie runs nothing, unless it is a leader whose other
    threads go on (the kernel shows such a one as a zombie too)."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            fields = fh.read().rpartition(b")")[2].split()
    except (FileNotFoundError, ProcessLookupError):
        return None
    # state, ppid, pgrp, ..., num_threads
    if int(fields[2]) != pgrp:
        return None
    return fields[0] not in (b"Z", b"X") or int(fields[17]) > 1


def _only_zombies_in(pgrp: int) -> bool:
    """One look at /proc: the group *pgrp* has members and none can run code."""
    if _group_member(pgrp, pgrp):
        return False  # its leader, asked first: the look of a job still up is one read
    found = False
    for name in os.listdir("/proc"):
        if name.isdigit():
            member = _group_member(int(name), pgrp)
            if member:
                return False
            found = found or member is not None
    return found


def group_lives(pgrp: int) -> bool:
    """Whether a process of the group *pgrp*, one this user can signal, can
    still run code.

    The kernel's own answer (`killpg(pgrp, 0)`) counts zombies, and an orphan
    stays one for good where nothing reaps it: a container whose first process
    is no init. So a group that answers is looked at in /proc, twice before it
    is called dead, since a member can start another behind one look and end.
    Where /proc doesn't say, the kernel's answer stands.
    """
    try:
        os.killpg(pgrp, 0)
    except (ProcessLookupError, PermissionError):
        return False
    try:
        return not (_only_zombies_in(pgrp) and _only_zombies_in(pgrp))
    except (OSError, ValueError, IndexError):
        return True


def is_agent_process(pid: int, cli: str) -> bool:
    """Whether *pid* looks like the agent CLI rather than something it spawned.

    Decided on the program the process runs, never on its arguments: every
    Bash tool call the CLI makes is `bash -c source ~/.claude/shell-snapshots/…`,
    and a command's own arguments name `.claude/worktrees/…` paths often
    enough, so "the name appears anywhere in the command line" took the
    agent's own tool shells (and what they ran) for the agent. See
    `argv_is_agent` for the rule.
    """
    if not cli:
        return False
    argv = process_argv(pid)
    return argv is not None and argv_is_agent(argv, cli)


# Programs that run a script named by their first argument: the CLI installed
# through npm runs as `node …/@anthropic-ai/claude-code/cli.js`, and a wrapper
# script named after the CLI runs as its shebang's interpreter, `sh ~/bin/claude`
# or `python3 ~/bin/claude` (the e2e checks' and the conformance kit's fakes).
_INTERPRETERS = frozenset({"node", "nodejs", "bun", "deno", "sh", "bash", "dash", "zsh", "python", "python3"})
# An interpreter option that hands it inline code instead of a script file:
# `bash -c …`, `python3 -c …` / `-m …`, `node -e …`. What follows is no script.
_INLINE_CODE = frozenset({"--eval", "--print"})
# The same as short options, alone or in a cluster: `bash -lc …`, `bash -ic …`,
# `node -pe …`.
_INLINE_CODE_LETTERS = frozenset("cemp")


def _is_interpreter(program: str) -> bool:
    name = os.path.basename(program)
    if name in _INTERPRETERS:
        return True
    # python3.12 and the like
    return name.startswith("python3.") and name[len("python3.") :].isdigit()


def _interpreted_script(argv: list[str]) -> str | None:
    """The script an interpreter's *argv* runs: its first argument that is
    not an option (a shebang's flags, `python3 -u script`), or None when it
    runs inline code or nothing at all."""
    for arg in argv[1:]:
        if arg in _INLINE_CODE:
            return None
        if arg.startswith("-") and not arg.startswith("--") and _INLINE_CODE_LETTERS & set(arg[1:]):
            return None
        if not arg.startswith("-"):
            return arg
    return None


def _names_the_cli(path: str, cli: str) -> bool:
    """Whether a program path is the CLI's: its basename is the CLI's name, or
    one of its directories is the CLI's install directory (the native launcher
    execs a versioned binary, `~/.local/share/claude/versions/2.1.332`; npm
    installs under `claude-code/`). Nothing else named after the CLI counts:
    not `.claude`, the CLI's config directory, where hooks and shell
    snapshots live, and not a `claude-flow` or a `~/src/claude-something/`."""
    *directories, name = path.split("/")
    return name == cli or any(part in (cli, cli + "-code") for part in directories)


# Collins' own launchers, each a script with the command it starts behind a
# `--`: the sandbox's, and the one of a session that can use a client's
# network, whose supervisor stays between the shell and the CLI.
_REACH_LAUNCHER = "reachrun.py"
_LAUNCHERS = ("sandboxrun.py", _REACH_LAUNCHER)


def _is_sandbox_launch(argv: list[str]) -> bool:
    """Whether *argv* is one of the processes a launch puts in front of the
    CLI, judged by its program: bubblewrap, or one of Collins' launchers as
    the script an interpreter runs (`python3 …/sandboxrun.py <plan> -- …`; a
    script standing in for bwrap, as the e2e checks' fake does, counts too).
    One may be behind the other. (The holder that `reachrun.py` starts has no
    `--`, so it wraps nothing.)"""
    if os.path.basename(argv[0]) == "bwrap":
        return True
    script = _interpreted_script(argv) if _is_interpreter(argv[0]) else None
    return script is not None and os.path.basename(script) in (*_LAUNCHERS, "bwrap")


def argv_is_agent(argv: list[str], cli: str) -> bool:
    """Whether a process running *argv* is the agent CLI *cli*.

    The program decides: argv[0], or for an interpreter (`_INTERPRETERS`) the
    script it runs (`_interpreted_script`: none for `bash -c` and the like). A
    wrapper (Collins' `sandboxrun.py` and `reachrun.py` launchers and the two
    bwrap processes, `_is_sandbox_launch`) is judged by the command it wraps,
    what follows its `--`, so the descent walks through it to the CLI."""
    if not argv or not cli:
        return False
    if _is_sandbox_launch(argv) and "--" in argv:
        return argv_is_agent(argv[argv.index("--") + 1 :], cli)
    program = argv[0]
    if _names_the_cli(program, cli):
        return True
    if _is_interpreter(program):
        script = _interpreted_script(argv)
        return script is not None and _names_the_cli(script, cli)
    return False


def process_argv(pid: int) -> list[str] | None:
    """The argument vector of *pid*, or None when it can't be read or the
    process is a zombie (an empty cmdline; see `process_cmdline`)."""
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            raw = fh.read()
    except OSError:
        return None
    if not raw.rstrip(b"\0"):
        return None
    return [part.decode("utf-8", errors="replace") for part in raw.rstrip(b"\0").split(b"\0")]


def is_reach_holder(
    pid: int,
    shell: int | None,
    config: str,
    *,
    ppid_of: Callable[[int], int | None] = process_ppid,
    argv_of: Callable[[int], list[str] | None] = process_argv,
    session_of: Callable[[int], tuple[int, int] | None] = process_session,
) -> bool:
    """Whether *pid* stands where a launch able to route to a client's network
    puts its forwarder (`reachrun.py`'s drawing): the child of pasta, which is
    the child of the supervisor that the line typed in *shell* started, by its
    argv the launcher on this launch's *config*. The launcher goes by its file's
    name alone: an upgrade may have moved the file since a session that is still
    running was launched, and the config's path, made for this launch, is what
    tells its supervisor from any other.

    Exactly three steps, because what the session runs is under the same
    supervisor: the session itself is its other child, so its programs are
    four steps or more from the shell. pasta is told from it by the session of
    its own and no terminal that it was given. A launcher that fell back to a
    plain launch has become the command, and a CLI run again by hand never was
    one, so neither has the argv. What can't be read is no holder.
    """
    if not shell or shell <= 1 or not config:
        return False
    pasta = ppid_of(pid)
    supervisor = ppid_of(pasta) if pasta else None
    if not supervisor or ppid_of(supervisor) != shell:
        return False
    argv = argv_of(supervisor)
    if argv is None or argv[2:4] != [config, "--"] or os.path.basename(argv[1]) != _REACH_LAUNCHER:
        return False
    return session_of(pasta) == (pasta, 0)


def process_cmdline(pid: int) -> str | None:
    """The full command line of *pid* as one space-joined string, or None
    when it can't be read.

    An *empty* cmdline also reads as None: that is what a zombie — exited,
    not yet reaped — reports, and a process that no longer runs is not
    evidence of anything happening.
    """
    argv = process_argv(pid)
    return " ".join(argv) if argv is not None else None


def _deepest_agent_pid(pid: int, cli: str, depth: int = _MAX_DEPTH) -> int | None:
    """The pid of the deepest agent process at or below *pid*, or None when
    *pid* is not an agent process at all.

    The head of a terminal's foreground process group is not always the process
    that moves. A daemon-hosted session keeps a wrapper (`claude bg-pty-host`,
    `claude attach`) at the head of the group and runs the real agent as its
    child, and only that child follows the session into a git worktree —
    reading the leader's own state reports what the session started with
    forever.

    Only processes that look like the CLI are followed, so a tool call that
    shells out and cd's somewhere else, or spawns something of its own, is
    never mistaken for the agent.
    """
    if depth <= 0 or not is_agent_process(pid, cli):
        return None
    for child in process_children(pid):
        found = _deepest_agent_pid(child, cli, depth - 1)
        if found is not None:
            return found
    return pid


def agent_descendant_cwd(pid: int, cli: str, depth: int = _MAX_DEPTH) -> str | None:
    """The cwd of the deepest agent process at or below *pid*, or None when
    *pid* is not an agent process at all. See `_deepest_agent_pid`."""
    agent_pid = _deepest_agent_pid(pid, cli, depth)
    return process_cwd(agent_pid) if agent_pid is not None else None


def agent_descendant_pid(pid: int, cli: str, depth: int = _MAX_DEPTH) -> int | None:
    """The pid of the deepest agent process at or below *pid*, or None when
    *pid* is not an agent process at all — the identity of the CLI a tab is
    talking to right now, for state that is only good for one of them (the
    composer's paste-back record: the CLI numbers its pasted-text stand-ins
    from one per process). See `_deepest_agent_pid`."""
    return _deepest_agent_pid(pid, cli, depth)


def _is_sandbox_wrapper(cmdline: str) -> bool:
    """Whether a command line is one of the processes a sandboxed launch
    puts between the spawner and what runs inside: a launcher of Collins'
    (`python3 …/sandboxrun.py <plan> -- …`) and bubblewrap itself (two
    `bwrap` processes, the inner one the box's init)."""
    head = cmdline.split(" ", 1)[0]
    return (
        os.path.basename(head) == "bwrap"
        or "bwrap --args " in cmdline  # the launcher's exec, argv[0] however spelled
        or any(launcher in cmdline for launcher in _LAUNCHERS)
    )


def inner_shell_pid(pid: int | None, depth: int = _MAX_DEPTH) -> int | None:
    """The pid of the first process at or below *pid* that is not a sandbox
    wrapper — the shell a sandboxed panel terminal runs inside its box
    (terminal.PanelTerminal), or *pid* itself for an unsandboxed spawn.
    None while the wrappers have not spawned it yet, or when nothing under
    *pid* can be read.

    A host-side `tcgetpgrp` names the foreground process group in the
    host's pid numbers even for a process inside a pid namespace, so the
    inside shell's pgid as read here is what the terminal's foreground is
    compared against to tell "the shell is at its prompt" from "something
    is running in it".
    """
    if not pid or pid <= 0 or depth <= 0:
        return None
    cmdline = process_cmdline(pid)
    if cmdline is None:
        return None
    if not _is_sandbox_wrapper(cmdline):
        return pid
    for child in process_children(pid):
        found = inner_shell_pid(child, depth - 1)
        if found is not None:
            return found
    return None


def descendant_cmdlines(pid: int, cli: str) -> set[str]:
    """The cmdlines of everything running directly below the agent process at
    or below *pid* — empty when *pid* is not an agent process, or when the
    agent has spawned nothing. Zombies (whose cmdline reads empty) are not
    running and don't appear.

    This is both halves of the baseline scheme in one shape: sampled on a
    freshly spawned tab it lists the agent's own plumbing (its MCP servers —
    the baseline), and sampled later it lists plumbing plus whatever work is
    in flight, ready to be compared against that baseline.
    """
    agent_pid = _deepest_agent_pid(pid, cli)
    if agent_pid is None:
        return set()
    cmdlines = set()
    for child in process_children(agent_pid):
        cmdline = process_cmdline(child)
        if cmdline is not None:
            cmdlines.add(cmdline)
    return cmdlines


def has_live_descendant(pid: int, cli: str, ignore: Collection[str] = frozenset()) -> bool:
    """Whether the agent process at or below *pid* has spawned anything still
    running below it right now — anything beyond *ignore*, that is.

    A tool call in flight looks exactly like a background job the agent
    started and left running (a dev server, a long build): both are a live
    child of the agent process. Used as a "the session is still working"
    signal alongside terminal and transcript output — see `activity.py`.

    Not every child is work, though: the CLI spawns its stdio MCP servers at
    startup and keeps them for its whole life, so "has any child at all"
    would read as busy forever on a session with MCP configured. *ignore*
    carries the cmdlines of that known plumbing — the session's captured
    baseline plus the servers Collins itself configures — and children
    matching it don't count.
    """
    return any(cmdline not in ignore for cmdline in descendant_cmdlines(pid, cli))
