# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""`reachguard`, the process that ends a window's commands when the window
dies (client-reach spec §3.4.3, "A command's life and its ends", item 12):
the module by itself, and under a stand-in window that is really killed
(tests/reach_window.py: the real `ReachClient`, no GTK). What the client does
with its guard is tests/test_reach_client.py's.

Every process here is this test's own, and is signalled by its pid. A bound
of `KILL_S` is behaviour: what was over before it was not waited out, or not
the `SIGKILL`'s work. Every other wait has `wait_for`'s, which only gives up."""

import ast
import json
import os
import signal
import subprocess
import sys
import time

import pytest
from test_reach_client import _naps, process_state, running, wait_for

from collins import reachclient, reachguard

WINDOW = os.path.join(os.path.dirname(os.path.abspath(__file__)), "reach_window.py")
KILL_S = reachguard.KILL_S
FREE = 99_999_999  # no pid: above what Linux gives out (2**22)


def ended(pid):
    """Gone, or a zombie: an orphan is the init's to reap, and CI's reaps none."""
    return process_state(pid) in (None, "Z")


class Window:
    """The stand-in, running *argvs*."""

    def __init__(self, *argvs):
        self.process = subprocess.Popen(
            [sys.executable, WINDOW, json.dumps(argvs)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        said = json.loads(self.process.stdout.readline())
        self.pids, self.guard = said["pids"], said["guard"]

    def ask(self, line):
        self.process.stdin.write(line + "\n")
        self.process.stdin.flush()
        return json.loads(self.process.stdout.readline())

    def die(self, how):
        if how == "exit":
            self.process.stdin.write("die\n")
            self.process.stdin.flush()
        else:
            self.process.send_signal(how)
        self.process.wait(10)

    def stop(self):
        """Its quit, or what is left of it after a test that killed it."""
        try:
            self.process.communicate(timeout=10)
        except subprocess.TimeoutExpired:  # held (`hold`)
            self.process.kill()
            self.process.communicate()
        if process_state(self.guard) == "T":  # a test stopped it, and went no further
            os.kill(self.guard, signal.SIGCONT)
        assert wait_for(lambda: ended(self.guard))


class World:
    def __init__(self):
        self.windows, self.naps = [], []

    def window(self, *argvs):
        self.windows.append(Window(*argvs))
        return self.windows[-1]

    def nap(self):
        self.naps.append(str(next(_naps)))
        return self.naps[-1]

    def stop(self):
        try:
            for window in self.windows:
                window.stop()
        finally:
            for nap in self.naps:
                for pid in running(nap):
                    try:
                        os.kill(pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass


@pytest.fixture
def world():
    made = World()
    yield made
    made.stop()


# ---- the module ------------------------------------------------------------------


@pytest.fixture
def guard():
    """A guard alone, past its `ok`, as `ReachClient` starts one."""
    process = subprocess.Popen(
        [sys.executable, "-I", reachguard.__file__],
        bufsize=0,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        cwd="/",
        start_new_session=True,
    )
    assert process.stdout.read(3) == b"ok\n"
    yield process
    process.kill()
    process.wait(10)
    process.stdin.close()
    process.stdout.close()


def left_in(guard):
    """How long the guard took to exit from the end of its input."""
    guard.stdin.close()
    began = time.monotonic()
    assert guard.wait(10) == 0
    return time.monotonic() - began


def test_it_imports_four_modules_and_can_start_nothing():
    with open(reachguard.__file__, encoding="utf-8") as fh:
        tree = ast.parse(fh.read())
    imported = set()
    starts = ("exec", "spawn", "fork", "posix_spawn", "system", "popen")
    for node in ast.walk(tree):
        assert not isinstance(node, ast.ImportFrom)
        if isinstance(node, ast.Import):
            assert all(alias.asname is None for alias in node.names)
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.Name):
            assert node.id not in ("subprocess", "socket", "__import__", "eval", "exec")
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "os":
            assert not node.attr.startswith(starts), node.attr
    assert imported <= {"os", "signal", "sys", "time"}


def test_its_grace_is_the_clients():
    assert reachguard.KILL_S == reachclient.REACH_KILL_S


def test_with_nothing_listed_it_exits_at_once(guard):
    assert left_in(guard) < KILL_S


@pytest.mark.parametrize(
    "line",
    [
        b"+ 0 0\n", b"+ 1 0\n", b"+ -5 0\n", b"+ x 0\n", b"+ %d x\n" % FREE, b"+ %d\n" % FREE,
        b"+ %d 0 0\n" % FREE, b"* %d 0\n" % FREE, b"+ %d 0" % FREE, b"- %d\n" % FREE, b"-\n", b"\n",
        b"rubbish\n", b"+ 2147483648 0\n", b"+ %s 0\n" % (b"9" * 5000), b"+ %d %s\n" % (FREE, b"9" * 5000),
        b"- %s\n" % (b"9" * 5000),
    ],
    ids=lambda line: repr(line[:16])[2:-1],
)  # fmt: skip
def test_a_line_that_lists_nothing(guard, line):
    guard.stdin.write(line)
    assert left_in(guard) < KILL_S


def test_what_is_listed_and_taken_off_again_is_left(guard):
    guard.stdin.write(b"+ %d 0\n+ %d 7\n- %d\n- %d\n" % (FREE, FREE + 1, FREE, FREE + 1))
    assert left_in(guard) < KILL_S


def test_a_number_that_is_another_process_now_is_left_alone(guard, world):
    """Listed with a start time that is not the leader's: skipped, both
    times. With 0, which says it was not known, it is signalled. (The lines
    before them, which it cannot use, cost it nothing.)"""
    sleeps = [subprocess.Popen(["sleep", world.nap()], start_new_session=True) for _ in range(3)]
    stale, unknown, right = sleeps
    assert reachguard.start_time(stale.pid) > 1
    lines = [(stale.pid, 1), (unknown.pid, 0), (right.pid, reachguard.start_time(right.pid))]
    guard.stdin.write(b"+ %s 0\n+ 2147483648 0\nrubbish\n" % (b"9" * 5000))
    guard.stdin.write(b"".join(b"+ %d %d\n" % line for line in lines))
    assert left_in(guard) >= KILL_S
    assert [sleep.poll() for sleep in sleeps] == [None, -signal.SIGHUP, -signal.SIGHUP]
    stale.kill()
    stale.wait(10)


# ---- the window dies ----------------------------------------------------------------


@pytest.mark.parametrize("how", [signal.SIGKILL, signal.SIGTERM, "exit"])
def test_a_window_that_dies_takes_its_commands_with_it(world, how):
    plain, deaf, member, piped, over = (world.nap() for _ in range(5))
    window = world.window(
        ["sleep", plain],
        ["sh", "-c", f"trap '' HUP; sleep {deaf}; :"],
        # The leader goes; its member ignores the hangup and holds no pipe.
        ["sh", "-c", f"(trap '' HUP; exec sleep {member} </dev/null >/dev/null 2>&1) & read line; exit 0"],
        ["sh", "-c", f"sleep {piped} | cat"],
        ["sh", "-c", f"trap '' HUP; sleep {over}; :"],
    )
    naps = (plain, deaf, member, piped, over)
    assert wait_for(lambda: all(running(nap) for nap in naps))
    window.ask("end 5")
    assert window.ask("hold 3")["held"]  # its leader has exited, and the window has not seen it
    time.sleep(0.3)
    assert running(over) and running(member) and process_state(window.pids[2]) == "Z"
    before = time.monotonic()
    window.die(how)

    def left():
        pids = (*window.pids, window.guard)
        return [nap for nap in naps if running(nap)] + [pid for pid in pids if not ended(pid)]

    soon = (plain, piped, window.pids[0], window.pids[3])
    assert wait_for(lambda: not set(soon) & set(left()), before + KILL_S - time.monotonic()), left()
    assert wait_for(lambda: not left()), left()


def test_what_a_finished_command_left_running_outlives_the_window(world):
    """D24: once the service was told `exit`, the group is off the list."""
    nap = world.nap()
    window = world.window(["sh", "-c", f"sleep {nap} </dev/null >/dev/null 2>&1 &"])
    assert window.ask("exit 1")["code"] == 0
    before = time.monotonic()
    window.die(signal.SIGKILL)
    assert wait_for(lambda: ended(window.guard), before + KILL_S - time.monotonic())
    time.sleep(KILL_S + 1)
    assert len(running(nap)) == 1


# ---- its pipe -----------------------------------------------------------------------


def test_nobody_else_holds_the_pipe(world):
    nap = world.nap()
    window = world.window(["sleep", nap], ["sh", "-c", "ls /proc/self/fd"])
    said = window.ask("exit 2")
    assert said["output"].split() == ["0", "1", "2", "3"]  # (3: the directory `ls` reads)
    assert sorted(os.listdir(f"/proc/{window.guard}/fd")) == ["0", "1", "2"]
    assert sorted(os.listdir(f"/proc/{window.pids[0]}/fd")) == ["0", "1", "2"]


def test_a_guard_that_is_stopped_blocks_nothing_and_is_replaced(world):
    """Stopped, it takes no line: its pipe fills, and it is given up. Killed
    before its pipe is closed, it never reads the end of a living window."""
    first, second = world.nap(), world.nap()
    window = world.window(["sleep", first])
    os.kill(window.guard, signal.SIGSTOP)
    assert wait_for(lambda: process_state(window.guard) == "T")
    window.ask(f'run ["sleep", "{second}"]')
    window.ask("end 2")
    assert wait_for(lambda: not running(second))
    assert process_state(window.guard) == "T"
    window.ask("fill")
    assert wait_for(lambda: window.ask("guard")["guard"] not in (None, window.guard))
    assert wait_for(lambda: process_state(window.guard) is None)  # the window's own child: reaped
    window.guard = window.ask("guard")["guard"]
    time.sleep(KILL_S + 0.3)  # past all that the first could have done
    assert len(running(first)) == 1 and not ended(window.pids[0])
    window.die(signal.SIGKILL)
    assert wait_for(lambda: not running(first) and ended(window.guard))
