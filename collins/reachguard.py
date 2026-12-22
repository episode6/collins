# Original to the ghackett fork of agent-session-manager
# (https://github.com/r4nd3l/agent-session-manager, GPL-3.0): this file has no
# upstream version, so it carries no modification notice. Licensed GPL-3.0
# with the rest of the project.

"""The guard of client reach: a program of its own that ends the commands a
window runs for a session when the window dies without ending them (a crash,
a `kill -9`). `ReachClient._start_guard` runs this file by its path with
`python3 -I`, before the window's first command
(`~/specs/collins/client-reach.md` §3.4.3, "A command's life and its ends",
item 12).

It is told what to end, one line each on its standard input:

    + <pid> <start time>    a command's process group and its leader's start
                            time (`start_time`; 0: not known)
    - <pid>                 that one is over: leave it alone

A line that is not exactly one of these is dropped. The window alone holds
the other end of that pipe, so its end of file is the window's: with nothing
listed the guard is done; else each group gets a `SIGHUP`, and `KILL_S`
later a `SIGKILL`.

It starts no process, signals nothing it was not told of, and says one thing,
`ok`, once a signal meant for the window can no longer end it too.

Standard library only: nothing of Collins is on its path.
"""

import os
import signal
import sys
import time

# From the hangup to the kill (`reachclient.REACH_KILL_S`).
KILL_S = 2.0
# The largest pid there can be, and the digits of the largest start time.
PID_MAX = 2**31 - 1
DIGITS_MAX = 20


def start_time(pid):
    """When *pid* started (field 22 of its stat, in clock ticks since boot),
    a zombie's included; None when it cannot be read."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as stat:
            return int(stat.read().rpartition(b")")[2].split()[19])
    except (OSError, IndexError, ValueError):
        return None


def _take(groups, line):
    """Read one line into *groups* (pid -> start time). No line may end the
    guard: what `int` or `killpg` would raise on is dropped here."""
    word, *numbers = line.split() or [b""]
    if not line.endswith(b"\n") or not all(n.isdigit() and len(n) <= DIGITS_MAX for n in numbers):
        return
    numbers = [int(number) for number in numbers]
    if not numbers or not 1 < numbers[0] <= PID_MAX:
        return  # to killpg, 0 is this process's own group
    if word == b"+" and len(numbers) == 2:
        groups[numbers[0]] = numbers[1]
    elif word == b"-" and len(numbers) == 1:
        groups.pop(numbers[0], None)


def _signal(groups, number):
    """*number* to every group whose id is still the one that was listed. A
    leader that cannot be read is gone, and its group is signalled: Linux
    gives a number to no new process while a group carries it."""
    for pid, listed in groups.items():
        now = start_time(pid)
        if listed and now is not None and now != listed:
            continue  # another process has the number now
        try:
            os.killpg(pid, number)
        except OSError:
            pass


def main():
    for number in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM, signal.SIGPIPE):
        signal.signal(number, signal.SIG_IGN)
    os.write(1, b"ok\n")
    groups = {}
    try:
        for line in sys.stdin.buffer:
            _take(groups, line)
    except OSError:
        pass
    if groups:
        _signal(groups, signal.SIGHUP)
        time.sleep(KILL_S)
        _signal(groups, signal.SIGKILL)


if __name__ == "__main__":
    main()
