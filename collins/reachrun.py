# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The launcher of a session that can use a client's network:

    python3 <…>/collins/reachrun.py <config.json> -- claude --resume <id> …

Named by file, as `sandboxrun.py` is and for its reasons. It runs the
command it was handed in a network namespace of the session's own, where
TCP for the subnets a client lends is redirected to a forwarder
(`reachfwd.py`) and everything else goes out as it does outside. Three
roles, one file:

    the pty's shell
    └─ reachrun.py <config> -- CMD…          the supervisor (the user, outside)
       ├─ pasta …                            a session of its own, no terminal
       │  └─ reachrun.py --holder <config>   the namespace's uid 0: the forwarder
       └─ nsenter … unshare … CMD…           the session: the user again, the
                                             terminal's foreground job

pasta makes the namespace **beside** the session, never above it, and the
session joins it by pid. With pasta in the terminal's foreground group a
Ctrl+C at a cooked-mode program would end the network, and the session
would be pid 1 of a pid namespace; joined, it differs from a plain one in
its user and network namespaces only.

**It never stands between a person and their session.** Whatever goes wrong
before the session is started (a config that can't be read, a pasta that
may make no namespace, a forwarder that can't load its rule, a join that is
refused) ends what was started, prints one line, and runs the command as it
was handed over, exactly as a plain launch would.

The config may carry variables for the session (`env`, a person's *Client
network environment*). It is started with them when it joins, and only then:
pasta, the holder, the join tried first and a plain start have none of them,
and no value is printed.

The supervisor stays for the session's life: it stops when the session
stops and exits with its status, so the shell sees the job it would have
seen. It ends nothing but its own pasta: what the session left behind stays,
as it does after a plain one.

    python3 reachrun.py --probe <pasta> <nft> <nsenter> <unshare> -- <pasta's options>

is the same launch with nothing in it: exit 0 when this machine can do it,
else 1 and the reason on stderr.

Standard library only, and nothing imported from the collins package but
`reachfwd.py`, the file beside this one, by the holder.
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import re
import select
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass

VERSION = 1
ERR_SUFFIX = ".err"  # beside the config: what pasta says
# pasta's options a launch may use, in the order it is given them; the config
# has the ones this pasta knows. Only the first is one it can't do without.
PASTA_FLAGS = ("--config-net", "--quiet", "--no-map-gw", "--host-lo-to-ns-lo")
READY_S = 8.0
JOIN_S = 5.0
LEAVE_S = 2.0
WHY_MAX = 200
_STATUS_MAX = 4096
# The bounds of the config's `env`. A name Collins keeps for itself is none of
# a person's to set (`sessionenv.PROTECTED_PREFIX`).
ENV_MAX = 64
ENV_NAME_MAX = 256
ENV_VALUE_MAX = 32768  # bytes, as the environment holds it
_ENV_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_ENV_OURS = "COLLINS_"
ENV_TOO_BIG = "collins: the client network's variables are more than the system takes; starting without them"
_TOOLS = ("pasta", "nft", "nsenter", "unshare")
# What the session starts with at its default, whatever this process (or the
# Python under it) ignores.
_SIGNALS = (
    signal.SIGHUP,
    signal.SIGINT,
    signal.SIGQUIT,
    signal.SIGTERM,
    signal.SIGPIPE,
    signal.SIGTSTP,
    signal.SIGTTIN,
    signal.SIGTTOU,
    signal.SIGCHLD,
    signal.SIGXFSZ,
)

_USAGE = (
    "usage: python3 reachrun.py <config.json> -- <command> [args…]\n"
    "       python3 reachrun.py --probe <pasta> <nft> <nsenter> <unshare> -- <pasta options…>"
)


class Unavailable(Exception):
    """The namespace can't be had: why, in a few words."""


# -- the config -------------------------------------------------------------------


def flags_fit(flags: object) -> bool:
    """Whether *flags* are options pasta may be handed: of `PASTA_FLAGS`,
    each at most once, `--config-net` among them."""
    return (
        isinstance(flags, list)
        and all(isinstance(flag, str) and flag in PASTA_FLAGS for flag in flags)
        and len(set(flags)) == len(flags)
        and PASTA_FLAGS[0] in flags
    )


def _absolute(path: object) -> bool:
    return isinstance(path, str) and path.startswith("/") and "\0" not in path


def _number(value: object, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def _variable(name: object, value: object) -> bool:
    """Whether a config may start the session with *name* set to *value*."""
    if not isinstance(name, str) or not isinstance(value, str):
        return False
    if len(name) > ENV_NAME_MAX or not _ENV_NAME_RE.fullmatch(name) or name.startswith(_ENV_OURS):
        return False
    try:
        held = os.fsencode(value)
    except UnicodeEncodeError:  # half a character: no environment holds it
        return False
    return len(held) <= ENV_VALUE_MAX and b"\0" not in held


def env_fits(env: object) -> bool:
    """Whether *env* is the variables of a session, as a config has them."""
    return (
        isinstance(env, dict)
        and len(env) <= ENV_MAX
        and all(_variable(name, value) for name, value in env.items())
    )


def read_config(path: str) -> dict:
    """The config at *path*, held to the shape the service writes, or
    Unavailable. Its own file, 0600 under the runtime directory; checked
    all the same, since what it names is started."""
    try:
        with open(path, encoding="utf-8") as fh:
            config = json.load(fh)
    except (OSError, ValueError, RecursionError):
        raise Unavailable("its configuration can't be read") from None
    if not isinstance(config, dict) or not _number(config.get("v"), 1) or config["v"] != VERSION:
        raise Unavailable("its configuration is not one this launcher knows")
    for name in _TOOLS:
        tool = config.get(name)
        if not _absolute(tool) or not os.path.isfile(tool) or not os.access(tool, os.X_OK):
            raise Unavailable(f"{name} can't be run")
    if not flags_fit(config.get("pasta_flags")):
        raise Unavailable("its configuration has no usable pasta options")
    if not _absolute(config.get("socket")) or not _number(config.get("pty"), 1):
        raise Unavailable("its configuration names no session")
    if not _number(config.get("uid"), 0) or not _number(config.get("gid"), 0):
        raise Unavailable("its configuration names no user")
    if "env" in config and not env_fits(config["env"]):
        raise Unavailable("its configuration's variables can't be read")
    return config


# -- the lines that are run ----------------------------------------------------------


def pasta_argv(pasta: str, flags: list[str], holder: list[str]) -> list[str]:
    """pasta, starting *holder* (arguments of this file). Through `/bin/sh`,
    because pasta's AppArmor profile starts programs of /bin and /usr/bin
    only and the Python running this may live elsewhere."""
    return [
        pasta, *flags, "--",
        "/bin/sh", "-c", 'exec "$0" "$@"', sys.executable, os.path.abspath(__file__), *holder,
    ]  # fmt: skip


def join_argv(nsenter: str, unshare: str, holder: int, uid: int, gid: int, command: list[str]) -> list[str]:
    """*command* in the user and network namespaces of the process *holder*,
    as *uid* and *gid* again."""
    return [
        nsenter, "-U", "-n", "--preserve-credentials", "-t", str(holder), "--",
        unshare, "-U", f"--map-user={uid}", f"--map-group={gid}", "--",
        *command,
    ]  # fmt: skip


# -- the namespace --------------------------------------------------------------------


@dataclass
class Namespace:
    """pasta running beside us: its pid, the pipe its holder lives by and
    the one it reports on."""

    pasta: int
    life: int
    status: int
    gone: bool = False  # pasta has been waited for

    def close_life(self) -> None:
        if self.life >= 0:
            os.close(self.life)
            self.life = -1

    def close_status(self) -> None:
        if self.status >= 0:
            os.close(self.status)
            self.status = -1

    def end(self) -> None:
        """The holder's pipe closes, so it leaves, so pasta does; one that
        is still there after `LEAVE_S` is killed."""
        self.close_life()
        self.close_status()
        until = time.monotonic() + LEAVE_S
        killed = False
        while not self.gone:
            try:
                pid, _status = os.waitpid(self.pasta, 0 if killed else os.WNOHANG)
            except ChildProcessError:
                pid = self.pasta
            if pid == self.pasta:
                self.gone = True
            elif time.monotonic() >= until:
                os.kill(self.pasta, signal.SIGKILL)
                killed = True
            else:
                time.sleep(0.01)


def start_namespace(argv: list[str], stderr: int) -> Namespace:
    """Start pasta (*argv*) in a session of its own with no terminal: stdin
    the pipe the holder lives by, stdout the one it reports on, *stderr* a
    descriptor of the caller's."""
    life_read, life = os.pipe()
    status, status_write = os.pipe()
    pid = os.fork()
    if pid == 0:
        try:
            os.setsid()
            # (Duplicated first: one of them may itself be 0, 1 or 2.)
            ends = [os.dup(fd) for fd in (life_read, status_write, stderr)]
            while min(ends) < 3:
                ends = [os.dup(fd) for fd in ends]
            for number, fd in enumerate(ends):
                os.dup2(fd, number)
            os.closerange(3, _descriptors_max())
            os.execv(argv[0], argv)
        finally:
            os._exit(127)
    os.close(life_read)
    os.close(status_write)
    return Namespace(pid, life, status)


def _descriptors_max() -> int:
    try:
        return max(1024, os.sysconf("SC_OPEN_MAX"))
    except (OSError, ValueError):
        return 65536


def _default_signals() -> None:
    for signum in _SIGNALS:
        signal.signal(signum, signal.SIG_DFL)


def read_status(fd: int, seconds: float) -> bytes:
    """The holder's one line, or what there was of it when the pipe closed
    or the time ran out."""
    line = b""
    until = time.monotonic() + seconds
    while b"\n" not in line and len(line) < _STATUS_MAX:
        left = until - time.monotonic()
        if left <= 0 or not select.select([fd], [], [], left)[0]:
            break
        chunk = os.read(fd, _STATUS_MAX)
        if not chunk:
            break
        line += chunk
    return line


def children_of(pid: int) -> list[int]:
    try:
        with open(f"/proc/{pid}/task/{pid}/children", encoding="ascii") as fh:
            return [int(word) for word in fh.read().split()]
    except (OSError, ValueError):
        return []


def await_holder(
    space: Namespace,
    read: Callable[[int, float], bytes] = read_status,
    children: Callable[[int], list[int]] = children_of,
) -> int:
    """The holder's pid, once it has said that its rule is loaded. It is
    pasta's one child: being pid 1 where it runs, it can't name itself."""
    line = read(space.status, READY_S)
    space.close_status()
    try:
        said = json.loads(line) if line.endswith(b"\n") else None
    except (ValueError, RecursionError):
        said = None
    if not isinstance(said, dict) or said.get("ready") is not True:
        why = said.get("why") if isinstance(said, dict) else None
        raise Unavailable(why if isinstance(why, str) else "")
    found = children(space.pasta)
    if len(found) != 1:
        raise Unavailable(f"pasta has {len(found)} children, not one")
    return found[0]


def try_join(argv: list[str], run: Callable = subprocess.run) -> None:
    """Run *argv*, the join with nothing in it: refused here, the session is
    started without the namespace; refused later, there would be none."""
    quiet = subprocess.DEVNULL
    try:
        done = run(argv, stdin=quiet, stdout=quiet, stderr=quiet, timeout=JOIN_S, check=False)
    except (OSError, subprocess.SubprocessError):
        raise Unavailable("the namespace can't be joined") from None
    if done.returncode != 0:
        raise Unavailable("the namespace can't be joined")


def last_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else ""


def _shown(why: str) -> str:
    """*why* on one line of a terminal: a program's words, so no control
    character of theirs."""
    return "".join(c if c.isprintable() else " " for c in why).strip()[:WHY_MAX]


# -- the supervisor --------------------------------------------------------------------


def errors_path(config_path: str) -> str:
    """Where pasta and the holder write their stderr."""
    return config_path + ERR_SUFFIX


def _read_errors(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return last_line(fh.read(64 * 1024))
    except OSError:
        return ""


def _forget(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def prepare(config_path: str) -> tuple[dict, Namespace, int]:
    """A namespace with its forwarder up and a join that works: the config,
    pasta and the holder's pid. Unavailable, with nothing left running, when
    any of it can't be had."""
    config = read_config(config_path)
    errors = errors_path(config_path)
    try:
        _forget(errors)
        stderr = os.open(errors, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        try:
            holder = ["--holder", os.path.abspath(config_path)]
            argv = pasta_argv(config["pasta"], config["pasta_flags"], holder)
            space = start_namespace(argv, stderr)
        finally:
            os.close(stderr)
    except OSError as err:
        _forget(errors)
        raise Unavailable(f"it can't be started: {err.strerror}") from None
    try:
        holder = await_holder(space)
        try_join(_join(config, holder, ["/bin/sh", "-c", ":"]))
    except BaseException as err:
        space.end()
        if isinstance(err, Unavailable) and not str(err):
            err = Unavailable(_read_errors(errors) or "pasta made no namespace")
        _forget(errors)
        raise err from None
    return config, space, holder


def _join(config: dict, holder: int, command: list[str]) -> list[str]:
    return join_argv(config["nsenter"], config["unshare"], holder, config["uid"], config["gid"], command)


def supervise(
    session: int,
    space: Namespace,
    waitpid: Callable[[int, int], tuple[int, int]] = os.waitpid,
    kill: Callable[[int, int], None] = os.kill,
) -> int:
    """Wait for *session* as the shell's job it stands for: stop when it
    stops, and hand its exit status on (128 plus the signal for a death by
    one). pasta leaving first is not the session's end: it keeps the
    terminal, with no network left."""
    while True:
        try:
            pid, status = waitpid(-1, os.WUNTRACED)
        except InterruptedError:
            continue
        except ChildProcessError:
            return 1  # somebody else took its status: nothing to hand on
        if pid == space.pasta:
            if not os.WIFSTOPPED(status):
                space.gone = True
                space.close_life()
            continue
        if pid != session:
            continue
        if os.WIFSTOPPED(status):
            kill(os.getpid(), signal.SIGSTOP)
            try:
                kill(session, signal.SIGCONT)
            except ProcessLookupError:
                pass
            continue
        return 128 + os.WTERMSIG(status) if os.WIFSIGNALED(status) else os.WEXITSTATUS(status)


def start_session(argv: list[str], space: Namespace, env: Mapping[str, str] | None = None) -> int:
    """Fork the session (*argv*, the join with its command in it), in this
    process's group, terminal and directory, and in its environment with
    *env*, the config's variables, over it, or without them, and a line that
    says so, when they are more than the system takes. The session is the one
    process that is given them. This process leaves the terminal's own signals
    to it from here on, and hands on the ones a program sends."""
    # Blocked over the fork, so that a Ctrl+C in between reaches the one it
    # is for and ends neither half on the way.
    mask = signal.pthread_sigmask(signal.SIG_BLOCK, _SIGNALS)
    session = os.fork()
    if session == 0:
        try:
            space.close_life()
            _default_signals()
            signal.pthread_sigmask(signal.SIG_SETMASK, mask)
            if env:
                try:
                    os.execve(argv[0], argv, {**os.environ, **env})
                except OSError as err:
                    if err.errno == errno.E2BIG:
                        with contextlib.suppress(OSError):  # nobody to read it ends no launch
                            os.write(2, f"{ENV_TOO_BIG}\n".encode())
            os.execv(argv[0], argv)
        finally:
            os._exit(127)

    # A hangup of the terminal, and a signal sent to the whole group, reach the
    # session twice: from the kernel, and from here. Accepted: the end of a
    # plain launch hangs the CLI up more than once too (the service signals the
    # group and closes the pty, and the shell hangs its jobs up as it leaves),
    # and without this a signal sent to this process alone, which is the job's
    # pid, would not reach the session. Python tells a handler nothing of who
    # sent it.
    def hand_on(signum: int, _frame: object) -> None:
        try:
            os.kill(session, signum)
        except ProcessLookupError:
            pass

    for signum in (signal.SIGINT, signal.SIGQUIT, signal.SIGTSTP):
        signal.signal(signum, signal.SIG_IGN)
    for signum in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(signum, hand_on)
    signal.pthread_sigmask(signal.SIG_SETMASK, mask)
    return session


def run_plainly(command: list[str], exec_fn: Callable = os.execvp) -> int:
    """Become *command*, unchanged. (With the signals Python ignores for
    itself back at their default, as a shell would start it.)"""
    _default_signals()
    try:
        exec_fn(command[0], command)
    except OSError as err:
        print(f"collins: {command[0]}: {err.strerror}", file=sys.stderr)
        return 127
    return 0  # an injected exec_fn that returned


def split_argv(argv: list[str]) -> tuple[str, list[str]]:
    """(config path, the command to run) out of `<config> -- <command…>`.
    Raises ValueError for anything else."""
    if len(argv) < 3 or argv[1] != "--" or argv[0].startswith("-"):
        raise ValueError(_USAGE)
    return argv[0], argv[2:]


def launch(config_path: str, command: list[str], exec_fn: Callable = os.execvp) -> int:
    try:
        config, space, holder = prepare(config_path)
        try:
            session = start_session(_join(config, holder, command), space, config.get("env"))
        except BaseException:
            space.end()
            _forget(errors_path(config_path))
            raise
    except KeyboardInterrupt:
        return 128 + signal.SIGINT  # as a launch interrupted before it began
    except Exception as err:  # noqa: BLE001 - whatever it is, the session starts
        why = _shown(str(err) if isinstance(err, Unavailable) else f"{type(err).__name__}: {err}")
        line = f"collins: client network unavailable ({why}); starting without it"
        print(line, file=sys.stderr, flush=True)
        return run_plainly(command, exec_fn)
    code = supervise(session, space)
    space.end()
    _forget(errors_path(config_path))
    return code


# -- the holder and the probe ------------------------------------------------------------


def _reachfwd():
    """`reachfwd.py`, the file beside this one (this one runs as a script,
    so there is no package to import it from)."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import reachfwd

    return reachfwd


def hold(config_path: str) -> int:
    """The namespace's uid 0: the forwarder, until stdin ends."""
    forwarder = _reachfwd()
    try:
        config = read_config(config_path)
    except Unavailable as err:
        forwarder.say(1, str(err))
        return 0
    config.pop("env", None)  # the session's, and nothing of a forwarder's
    forwarder.serve(config)
    return 0


def probe(tools: Mapping[str, str], flags: list[str]) -> str:
    """Whether a launch would work here: "" or why not. The launch's own
    steps, with a holder that serves nothing."""
    said_read, said_write = os.pipe()
    try:
        argv = pasta_argv(tools["pasta"], flags, ["--probe-holder", tools["nft"]])
        space = start_namespace(argv, said_write)
        os.close(said_write)
        said_write = -1
        try:
            holder = await_holder(space)
            user = {**tools, "uid": os.getuid(), "gid": os.getgid()}
            try_join(_join(user, holder, ["/bin/sh", "-c", ":"]))
        except Unavailable as err:
            why = str(err)
        else:
            return ""
        finally:
            space.end()
        return why or last_line(_drain(said_read)) or "pasta made no namespace"
    except OSError as err:
        return f"it can't be started: {err.strerror}"
    finally:
        os.close(said_read)
        if said_write >= 0:
            os.close(said_write)


def _drain(fd: int) -> str:
    """What a pipe holds now."""
    os.set_blocking(fd, False)
    try:
        return os.read(fd, 64 * 1024).decode("utf-8", errors="replace")
    except BlockingIOError:
        return ""


def main(argv: list[str] | None = None, exec_fn: Callable = os.execvp) -> int:
    """One of the roles, by *argv* (sys.argv[1:] by default). *exec_fn* is
    what a launch without the namespace becomes the command with."""
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["--holder"] and len(argv) == 2:
        return hold(argv[1])
    if argv[:1] == ["--probe-holder"] and len(argv) == 2:
        _reachfwd().rehearse(argv[1])
        return 0
    if argv[:1] == ["--probe"]:
        tools, dashes, flags = argv[1:5], argv[5:6], argv[6:]
        if len(tools) != len(_TOOLS) or dashes != ["--"] or not flags_fit(flags):
            print(_USAGE, file=sys.stderr)
            return 2
        why = probe(dict(zip(_TOOLS, tools, strict=True)), flags)
        if why:
            print(_shown(why), file=sys.stderr)
        return 1 if why else 0
    try:
        config_path, command = split_argv(argv)
    except ValueError as err:
        print(err, file=sys.stderr)
        return 2
    return launch(config_path, command, exec_fn)


if __name__ == "__main__":
    sys.exit(main())
