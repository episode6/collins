# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The claude.ai address of a remote-controlled session."""

import json
import os

import pytest

from collins import remotelink


def test_the_address_is_the_id_with_its_prefix_swapped():
    assert (
        remotelink.url_for("cse_01ATZ91pwHT23xH36gMLf9gG")
        == "https://claude.ai/code/session_01ATZ91pwHT23xH36gMLf9gG"
    )


@pytest.mark.parametrize(
    "bridge_id",
    [None, "", "cse_", "cse_short", "session_01ATZ91pwHT23", "cse_01ATZ91p/../x", "cse_01ATZ91pwHT\n",
     "cse_" + "a" * 65],
)
def test_anything_else_is_no_link(bridge_id):
    assert remotelink.url_for(bridge_id) == ""


def test_a_transcripts_link(tmp_path):
    path = tmp_path / "s.jsonl"
    path.write_text('{"type": "user"}\n')
    assert remotelink.session_url(path) == ""
    with path.open("a") as handle:
        handle.write(json.dumps({"type": "bridge-session", "bridgeSessionId": "cse_0123456789"}) + "\n")
    assert remotelink.session_url(path) == "https://claude.ai/code/session_0123456789"
    assert remotelink.session_url(tmp_path / "gone.jsonl") == ""
    assert remotelink.session_url(None) == ""


# -- the bounded read ------------------------------------------------------------------

ID_A, ID_B = "cse_aaaaaaaaaa", "cse_bbbbbbbbbb"
FILLER = b'{"type": "user", "text": "' + b"x" * 1000 + b'"}\n'


def record(bridge_id):
    return json.dumps({"type": "bridge-session", "bridgeSessionId": bridge_id}).encode() + b"\n"


def filler(size):
    """At least *size* bytes of whole lines."""
    return FILLER * (size // len(FILLER) + 1)


@pytest.fixture
def reads(monkeypatch):
    """Every read of a transcript, as (its name, offset, bytes read)."""
    asked = []

    class Handle:
        def __init__(self, path, mode):
            self.path, self.file = path, open(path, mode)

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            self.file.close()

        def __getattr__(self, name):
            return getattr(self.file, name)

        def read(self, size):
            at = self.file.tell()
            data = self.file.read(size)
            asked.append((os.path.basename(self.path), at, len(data)))
            return data

    monkeypatch.setattr(remotelink, "open", Handle, raising=False)
    return asked


def test_the_id_is_found_near_the_end(tmp_path):
    path = tmp_path / "s.jsonl"
    path.write_bytes(record(ID_A) + filler(remotelink.TAIL_BYTES) + record(ID_B) + FILLER)
    assert remotelink.bridge_id_bounded(path) == ID_B
    path.write_bytes(record(ID_A) + FILLER + record(ID_B) + FILLER)  # shorter than the tail
    assert remotelink.bridge_id_bounded(path) == ID_B
    path.write_bytes(record(ID_A))  # its first line and its last
    assert remotelink.bridge_id_bounded(path) == ID_A


def test_the_id_is_found_in_the_head_alone(tmp_path):
    path = tmp_path / "s.jsonl"
    path.write_bytes(FILLER + record(ID_A) + filler(remotelink.TAIL_BYTES))
    assert remotelink.bridge_id_bounded(path) == ID_A
    path.write_bytes(FILLER + record(ID_A) + filler(remotelink.HEAD_BYTES * 2))
    assert remotelink.bridge_id_bounded(path) == ID_A


def test_an_id_in_neither_is_not_looked_for(tmp_path, monkeypatch):
    path = tmp_path / "s.jsonl"
    path.write_bytes(filler(remotelink.TAIL_BYTES * 2))
    assert remotelink.bridge_id_bounded(path) is None
    path.write_bytes(filler(remotelink.HEAD_BYTES) + record(ID_A) + filler(remotelink.TAIL_BYTES))
    assert remotelink.bridge_id_bounded(path) is None
    path.write_bytes(b"")
    assert remotelink.bridge_id_bounded(path) is None

    given = []
    real = remotelink._last_id
    monkeypatch.setattr(remotelink, "_last_id", lambda data: given.append(len(data)) or real(data))
    path.write_bytes(filler(remotelink.HEAD_BYTES * 3))
    assert remotelink.bridge_id_bounded(path) is None
    assert given[0] <= remotelink.TAIL_BYTES and given[1] <= remotelink.HEAD_BYTES and len(given) == 2


def test_a_line_the_read_begins_or_ends_in_is_not_read(tmp_path):
    path = tmp_path / "s.jsonl"
    # The tail begins inside a line, on what would read as a record by itself.
    inner = record(ID_A)
    path.write_bytes(
        FILLER + b"y" * 5000 + inner + b"z" * (remotelink.TAIL_BYTES - len(inner) - 1) + b"\n"
    )
    assert path.read_bytes()[-remotelink.TAIL_BYTES:].startswith(inner)
    assert remotelink.bridge_id_bounded(path) is None
    # A record being written is no record yet, and does not hide the one before.
    path.write_bytes(record(ID_A) + record(ID_B)[:-10])
    assert remotelink.bridge_id_bounded(path) == ID_A
    # The head ends inside a record that is whole in the file.
    head = b"y" * (remotelink.HEAD_BYTES - 21) + b"\n"
    path.write_bytes(head + record(ID_A) + filler(remotelink.TAIL_BYTES))
    assert remotelink.bridge_id_bounded(path) is None


def test_what_is_no_record_is_no_id(tmp_path):
    path = tmp_path / "s.jsonl"
    path.write_bytes(
        b'{"type": "user", "text": "\\"bridge-session\\""}\n["bridge-session"]\n{"bridge-session"\n'
        b'{"type": "bridge-session", "bridgeSessionId": 7}\n\xff"bridge-session"\xfe\n'
        b'{"type": "bridge-session", "bridgeSessionId": "cse_a/../b"}\n'
    )
    assert remotelink.bridge_id_bounded(path) is None
    assert remotelink.LinkCache().link(path) == ""


def test_the_bounded_read_agrees_with_the_whole_one(tmp_path):
    path = tmp_path / "s.jsonl"
    path.write_bytes(record(ID_A) + FILLER * 3 + record(ID_B) + FILLER)
    assert remotelink.LinkCache().link(path) == remotelink.session_url(path) == remotelink.url_for(ID_B)


# -- the cache ---------------------------------------------------------------------------


def append(path, data):
    with path.open("ab") as handle:
        handle.write(data)


def test_a_link_once_found_is_never_read_again(tmp_path, reads):
    path = tmp_path / "s.jsonl"
    path.write_bytes(record(ID_A))
    cache = remotelink.LinkCache()
    assert cache.link(path) == remotelink.url_for(ID_A)
    append(path, FILLER * 5)
    assert cache.link(path) == cache.link(str(path)) == remotelink.url_for(ID_A)
    path.unlink()
    assert cache.link(path) == remotelink.url_for(ID_A)
    assert len(reads) == 1


def test_after_a_miss_only_what_was_appended_is_read(tmp_path, reads):
    path = tmp_path / "s.jsonl"
    path.write_bytes(filler(remotelink.HEAD_BYTES * 2))
    size = path.stat().st_size
    cache = remotelink.LinkCache()
    assert cache.link(path) == cache.link(path) == ""
    assert reads == [
        ("s.jsonl", size - remotelink.TAIL_BYTES, remotelink.TAIL_BYTES),
        ("s.jsonl", 0, remotelink.HEAD_BYTES),
    ]
    del reads[:]
    for _ in range(3):
        append(path, FILLER * 2)
        assert cache.link(path) == cache.link(path) == ""
        assert reads == [("s.jsonl", size, 2 * len(FILLER))]
        size += 2 * len(FILLER)
        del reads[:]
    append(path, FILLER + record(ID_A) + FILLER)
    assert cache.link(path) == cache.link(path) == remotelink.url_for(ID_A)
    assert reads == [("s.jsonl", size, 2 * len(FILLER) + len(record(ID_A)))]


@pytest.mark.parametrize("before", [b"", FILLER, FILLER * 400])
def test_a_record_caught_half_written_is_read_whole_the_next_time(tmp_path, reads, before):
    path = tmp_path / "s.jsonl"
    whole = record(ID_A)
    path.write_bytes(before + whole[:30])
    cache = remotelink.LinkCache()
    assert cache.link(path) == ""
    del reads[:]
    assert cache.link(path) == "" and reads == []  # the same size
    append(path, whole[30:40])
    assert cache.link(path) == "" and reads == [("s.jsonl", len(before), 40)]
    del reads[:]
    append(path, whole[40:])
    assert cache.link(path) == remotelink.url_for(ID_A)
    assert reads == [("s.jsonl", len(before), len(whole))]


def test_a_long_append_is_entered_near_its_end(tmp_path, reads):
    path = tmp_path / "s.jsonl"
    path.write_bytes(FILLER)
    cache = remotelink.LinkCache()
    cache.link(path)
    del reads[:]
    # An id further back than the tail of what was appended is given up.
    append(path, record(ID_A) + filler(remotelink.TAIL_BYTES))
    size = path.stat().st_size
    assert cache.link(path) == ""
    assert reads == [("s.jsonl", size - remotelink.TAIL_BYTES, remotelink.TAIL_BYTES)]
    del reads[:]
    append(path, filler(remotelink.TAIL_BYTES) + record(ID_B))
    assert cache.link(path) == remotelink.url_for(ID_B)
    size = path.stat().st_size
    assert reads == [("s.jsonl", size - remotelink.TAIL_BYTES, remotelink.TAIL_BYTES)]


def test_a_line_longer_than_the_tail_is_given_up(tmp_path, reads):
    giant = b"y" * (remotelink.TAIL_BYTES + 5000)
    first, later = tmp_path / "first.jsonl", tmp_path / "later.jsonl"
    first.write_bytes(giant)
    later.write_bytes(FILLER)
    cache = remotelink.LinkCache()
    assert cache.link(first) == cache.link(later) == ""
    append(later, giant)
    assert cache.link(later) == ""
    for path in (first, later):
        size = path.stat().st_size
        append(path, b"z\n" + record(ID_A))
        del reads[:]
        assert cache.link(path) == remotelink.url_for(ID_A)
        assert reads == [(path.name, size, 2 + len(record(ID_A)))]


def test_a_file_cut_short_or_replaced_is_read_as_new(tmp_path, reads):
    path, other = tmp_path / "s.jsonl", tmp_path / "other"
    cache = remotelink.LinkCache()
    path.write_bytes(FILLER * 3)
    assert cache.link(path) == ""
    with path.open("r+b") as handle:  # the same file, with less in it
        handle.write(record(ID_A))
        handle.truncate(len(record(ID_A)))
    del reads[:]
    assert cache.link(path) == remotelink.url_for(ID_A) and reads == [("s.jsonl", 0, len(record(ID_A)))]

    cache = remotelink.LinkCache()
    path.write_bytes(FILLER * 3)
    assert cache.link(path) == ""
    other.write_bytes(record(ID_B) + FILLER * 5)  # another one, longer
    os.replace(other, path)
    del reads[:]
    assert cache.link(path) == remotelink.url_for(ID_B) and reads[0][1] == 0
    cache = remotelink.LinkCache()
    path.write_bytes(FILLER * 3)
    assert cache.link(path) == ""
    other.write_bytes(record(ID_B) + b"x" * (3 * len(FILLER) - len(record(ID_B)) - 1) + b"\n")
    os.replace(other, path)  # and one of the very same size
    assert cache.link(path) == remotelink.url_for(ID_B)


def test_a_read_that_fails_is_not_tried_again_at_that_size(tmp_path, monkeypatch):
    path = tmp_path / "s.jsonl"
    path.write_bytes(record(ID_A))
    tried, real = [], remotelink._first_read

    def broken(handle, size):
        tried.append(size)
        raise OSError("bad sector")

    monkeypatch.setattr(remotelink, "_first_read", broken)
    cache = remotelink.LinkCache()
    assert cache.link(path) == cache.link(path) == "" and len(tried) == 1
    monkeypatch.setattr(remotelink, "_first_read", real)
    assert cache.link(path) == ""
    append(path, FILLER)
    assert cache.link(path) == remotelink.url_for(ID_A)  # whole: nothing was read of it yet


def test_an_id_that_makes_no_link_is_a_miss(tmp_path):
    path = tmp_path / "s.jsonl"
    path.write_bytes(record("cse_short"))
    cache = remotelink.LinkCache()
    assert cache.link(path) == ""
    append(path, record(ID_A))
    assert cache.link(path) == remotelink.url_for(ID_A)


def test_the_cache_is_bounded_and_drops_the_least_recently_used(tmp_path, reads, monkeypatch):
    assert remotelink.CACHE_MAX == 1000
    monkeypatch.setattr(remotelink, "CACHE_MAX", 3)
    cache = remotelink.LinkCache()
    for kind, content in (("found", record(ID_A)), ("missed", FILLER)):
        paths = [tmp_path / f"{kind}{n}" for n in range(4)]
        for path in paths:
            path.write_bytes(content)
        for path in paths[:3]:
            cache.link(path)
        cache.link(paths[0])  # used last, so the next one drops the second
        cache.link(paths[3])
        del reads[:]
        cache.link(paths[0])
        assert reads == []
        cache.link(paths[1])
        assert [name for name, _at, _size in reads] == [paths[1].name]
    assert len(cache._found) == len(cache._missed) == 3


def test_a_file_that_cannot_be_read_is_no_link(tmp_path, monkeypatch):
    cache = remotelink.LinkCache()
    assert cache.link(None) == cache.link(tmp_path / "gone.jsonl") == cache.link(tmp_path) == ""
    assert cache.link("a\0b") == ""
    assert remotelink.bridge_id_bounded(tmp_path / "gone.jsonl") is None
    assert remotelink.bridge_id_bounded(tmp_path) is None
    path = tmp_path / "late.jsonl"
    assert cache.link(path) == ""
    path.write_bytes(record(ID_A))  # it was not there: nothing remembered
    assert cache.link(path) == remotelink.url_for(ID_A)

    def boom(_data):
        raise RecursionError("nested")

    monkeypatch.setattr(remotelink, "_last_id", boom)
    other = tmp_path / "other.jsonl"
    other.write_bytes(FILLER)
    assert cache.link(other) == ""
