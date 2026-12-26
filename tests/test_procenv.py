# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""The suite's reader of a child's environment (`procenv.environ_of`)."""

import io
import os

import procenv
import pytest
from procenv import environ_of

CAT = "/bin/cat"


def test_an_environment_is_read_once_the_exec_has_laid_it_out(monkeypatch):
    """The moment after a spawn returned, held open, and one that never ends."""
    program, reads = [os.path.realpath(CAT)], [b"", b"", b"A=1\0B=two = 2\0"]
    readlink = os.readlink
    monkeypatch.setattr(os, "readlink", lambda path: program[0] if path == "/proc/1/exe" else readlink(path))
    variables = lambda *_a: io.BytesIO(reads.pop(0) if reads else b"")  # noqa: E731
    monkeypatch.setattr(procenv, "open", variables, raising=False)
    assert environ_of(1, CAT) == {"A": "1", "B": "two = 2"} and not reads
    with pytest.raises(AssertionError, match="0 bytes"):
        environ_of(1, CAT, seconds=0.01)
    # Its parent's, which it has until the exec.
    program[0] = "/usr/bin/python3"
    reads.append(b"PARENT=1\0")
    with pytest.raises(AssertionError, match="is /usr/bin/python3"):
        environ_of(1, CAT, seconds=0)
