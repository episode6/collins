#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""A stand-in window for tests/test_reach_guard.py, run as a program so that
it can be killed: a real `ReachClient`, and so a real guard, on a link that
goes nowhere, with Commands on for one pty.

    python3 tests/reach_window.py '[["sleep", "60"], ...]'

runs each argv as a stream of its own (1, 2, ...) and prints a line of JSON,
`{"pids": [...], "guard": pid}`. Then it does what each line of its standard
input says and answers with a line of JSON:

    end N       the service closes stream N
    exit N      wait until stream N's `reach.close` was sent; its code and output
    run ARGV    one more command (JSON); its pid
    hold N      write a line to stream N's command, wait for its leader to
                exit, and never let the client see that: its thread stays here
    fill        write lines to the guard until it is given up
    guard       the pid of the guard there is
    die         `os._exit`, this instant

With its input at the end it quits as a window does. Its own kill of an
ended command is put off for good, so what a test sees ended after a hangup
that was ignored was the guard's doing.
"""

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from collins import reachclient  # noqa: E402

reachclient.REACH_KILL_S = 600.0
reachclient.GUARD_START_S = 10.0  # (a loaded machine)
PTY = 1
BOUND_S = 10.0


class Link:
    """What a `ReachClient` uses of `SocketLink`: everything is sent, to nobody."""

    connected = reach_open = True

    def __init__(self) -> None:
        self.events: list[dict] = []
        self.output: dict[int, bytes] = {}

    def open_reach(self) -> bool:
        return True

    def send_event(self, message: dict) -> None:
        pass

    def send_reach_event(self, message: dict) -> bool:
        self.events.append(message)
        return True

    def send_reach_frame(self, stream: int, flags: int, offset: int, data: bytes) -> bool:
        self.output[stream] = self.output.get(stream, b"") + data
        return True

    def heard(self, kind: str, stream: int) -> dict:
        return wait(lambda: next((e for e in self.events if e["t"] == kind and e["stream"] == stream), None))


def wait(condition):
    deadline = time.monotonic() + BOUND_S
    while not (value := condition()):
        if time.monotonic() > deadline:
            sys.exit("the stand-in window waited too long")
        time.sleep(0.002)
    return value


def main() -> None:
    link = Link()
    client = reachclient.ReachClient(link, is_local=lambda: False, has_family=lambda _cap: True)
    pids: dict[int, int] = {}
    streams = iter(range(1, 1000))
    spawn = client._spawn
    started: list[subprocess.Popen] = []

    def recorded(argv: list[str]) -> subprocess.Popen:
        started.append(spawn(argv))
        return started[-1]

    client._spawn = recorded
    client.set_session(PTY, "session", exec_=True)

    def run(argv: list[str]) -> int:
        stream = next(streams)
        client.on_event({"t": "reach.open", "stream": stream, "pty": PTY, "kind": "exec", "argv": argv})
        assert link.heard("reach.result", stream)["ok"], argv
        pids[stream] = started[-1].pid
        return pids[stream]

    def hold(stream: int, held: threading.Event) -> None:
        os.write(client._streams[stream].stdin.fileno(), b"\n")
        wait(lambda: reachclient._leader_exit(pids[stream]) is not None)
        held.set()
        time.sleep(3600)

    def fill() -> None:
        with client._commands_lock:
            while client._tell_guard_locked(b"- 999999999\n"):
                pass

    def say(**facts) -> None:
        print(json.dumps(facts), flush=True)

    commands = [run(argv) for argv in json.loads(sys.argv[1])]
    say(pids=commands, guard=client._guard_held.pid)
    for line in sys.stdin:
        word, _space, rest = line.strip().partition(" ")
        if word == "end":
            client.on_event({"t": "reach.close", "stream": int(rest), "reason": "closed"})
            command = client._commands[pids[int(rest)]]
            wait(lambda command=command: command.hung_up_at is not None)
            say(ended=True)
        elif word == "exit":
            code = link.heard("reach.close", int(rest)).get("code")
            say(code=code, output=link.output.get(int(rest), b"").decode())
        elif word == "run":
            say(pid=run(json.loads(rest)))
        elif word == "hold":
            held = threading.Event()
            client._queue(lambda stream=int(rest), held=held: hold(stream, held))
            say(held=held.wait(BOUND_S))
        elif word == "fill":
            client._queue(fill)
            say(filled=True)
        elif word == "guard":
            with client._commands_lock:  # (it is told of what runs before this is let go)
                guard = client._guard_held
            say(guard=guard.pid if guard is not None else None)
        elif word == "die":
            os._exit(1)
    client.shutdown()


if __name__ == "__main__":
    main()
