# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""The descriptor watch the leak tests use (tests/openfds.py): what the
process closes by itself is no failure, and hides none."""

import gc
import os
import socket

from openfds import open_fds, opened_since


class _LeftBehind:
    """An earlier test's client in a reference cycle: closed when Python
    collects it, whenever that is."""

    def __init__(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.cycle = self


def test_a_collection_during_the_test_is_not_a_leak_and_hides_none(tmp_path):
    left = _LeftBehind()
    fd = left.sock.fileno()
    before = open_fds()
    assert before[fd].startswith("socket:")
    del left
    gc.collect()
    assert before[fd] not in open_fds().values()
    assert opened_since(before, paths=True) == {}
    # One closed and one left open by this test: a count would not have moved.
    leaked = os.open(tmp_path, os.O_PATH)
    try:
        assert opened_since(before)[leaked] == str(tmp_path)
        assert opened_since(before, paths=True) == {leaked: str(tmp_path)}
    finally:
        os.close(leaked)
    assert opened_since(before, paths=True) == {}


def test_paths_alone_leaves_out_what_opens_on_none(tmp_path):
    before = open_fds()
    ends = os.pipe()
    held = os.open(tmp_path, os.O_PATH)
    try:
        assert {*ends, held} <= set(opened_since(before))
        assert opened_since(before, paths=True) == {held: str(tmp_path)}
    finally:
        for fd in (*ends, held):
            os.close(fd)
