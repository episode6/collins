# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""What a piece of code leaves open, for the tests that check it leaves nothing.

The descriptors of a test process are not the running test's alone. Earlier
tests leave some behind in reference cycles (a `SocketLink`'s main context, a
keeper's client nobody closed) and Python closes those whenever its next
collection comes, which can be in the middle of any test; a thread or a child
watch of an earlier test closes its own when it ends. So the *number* of open
descriptors moves under a test that did nothing, and comparing two counts
failed one that leaked nothing (`62 == 74`, CI, 2026-12-23) as it would have
passed one that leaked as many as were collected. What a test can say of its
own code is what is open **now and was not before**, each descriptor by its
number and by what it is open on:

    before = open_fds()
    ...
    assert opened_since(before) == {}
"""

from __future__ import annotations

import os


def open_fds() -> dict[int, str]:
    """This process's descriptors, each with its `/proc/self/fd` link (a path,
    or `socket:[inode]`, `pipe:[inode]`, `anon_inode:[pidfd]`, ...)."""
    found = {}
    for name in os.listdir("/proc/self/fd"):
        try:
            found[int(name)] = os.readlink(f"/proc/self/fd/{name}")
        except OSError:
            pass  # the listing's own descriptor, closed by now
    return found


def opened_since(before: dict[int, str], paths: bool = False) -> dict[int, str]:
    """What is open now and was not in *before*, an `open_fds()`. A number that
    was closed and opened again on something else counts; one closed does not.
    With *paths* only what is open on a path: for code that opens nothing
    else, so that a pipe or a socket of somebody else's thread is not its."""
    return {
        fd: link
        for fd, link in open_fds().items()
        if before.get(fd) != link and (link.startswith("/") or not paths)
    }
