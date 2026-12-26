# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""What a child a test has just had started finds in its environment.

A spawn returns once the exec can't fail any more, which is a moment before the
kernel has laid the variables out: until then the process is the new program
already and `/proc/<pid>/environ` reads empty (4 of 36,000 spawns, measured on an
idle machine). It is never read in part, and never empty afterwards.
"""

from __future__ import annotations

import os
import time


def environ_of(pid: int, program: str, seconds: float = 10.0) -> dict[str, str]:
    """The variables *pid* was started with, once it is *program* (a path, a
    link followed) and has them."""
    program, deadline = os.path.realpath(program), time.monotonic() + seconds
    while True:
        exe = os.readlink(f"/proc/{pid}/exe")  # first: from the exec on, the rest is the new program's
        with open(f"/proc/{pid}/environ", "rb") as fh:
            found = fh.read()
        if exe == program and found:
            return dict(item.decode().split("=", 1) for item in found.split(b"\0") if b"=" in item)
        assert time.monotonic() < deadline, (
            f"after {seconds} s process {pid} is {exe}, not {program} with its environment: "
            f"{len(found)} bytes of one"
        )
        time.sleep(0.001)
