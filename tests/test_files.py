# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""Files over the API, the service's end (collins.service.files; split-service
spec §3.23, PR-2.3): `fs.read` answers a file's text with its encoding,
mtime and size, flags latin-1 bytes and a binary file, refuses a read over
5 MiB (and over the request's own `max`), a directory and a missing file,
and confines the path; `fs.write` writes through a temp file and a
replace, keeps the mode, follows a symlink to the file, writes latin-1
back and falls back to UTF-8 when latin-1 can't carry the text, is refused
`stale` with the file untouched when the mtime moved, and writes
regardless with `expect_mtime` null; `fs.watch` reports a change once per
debounce with the file's stat, a deletion as `gone`, replaces a handle's
earlier watch, is dropped by `fs.unwatch` and by the client going away,
and (PR-2.4) watches a directory too, one `dir-changed` per debounce;
`fs.stat` answers the kind a symlink names, a file's size, the mtime and
whether the path is inside a root; `fs.list` answers a directory's entries
in the tree's order with the ignored names marked, cut at 5000 and saying
so, confined to a known root and to the root it names; `fs.walk` answers a
root's files, capped at 20 000; `fs.names` (PR-2.6) a root's non-directory
names for the bare root-name links, bounded at 5000, a root outside every
root refused unless the client is `local`; every read and write is a `Deferred`
settled off the main loop, and a worker that raises settles `failed`.

The core over the in-process harness (tests/inproc.py) with the worker
and the landing made inline, so a reply settles before `request` returns;
the watch tests pump the default main context for the debounce."""

from __future__ import annotations

import os
import stat
import threading
import time

import inproc
import pytest
from gi.repository import GLib

from collins.api import protocol
from collins.service import files
from collins.service.core import ServiceCore


@pytest.fixture
def served(tmp_path, monkeypatch):
    """A core whose files answer inline, a local loopback client and a
    project directory with one file."""
    monkeypatch.setenv("SHELL", "/bin/cat")
    core = ServiceCore(state_dir=tmp_path / "pty", get_setting=lambda key: True)
    core.files = files.Files(core, dispatch=lambda fn: fn(), spawn=lambda fn, name: fn())
    server = inproc.LoopbackServer(core)
    events: list[dict] = []
    client = server.connect(lambda *a: None, events.append, device="laptop")
    client.local = True
    project = tmp_path / "project"
    project.mkdir()
    (project / "a.txt").write_text("one\ntwo\n")
    yield core, client, project, events
    server.shutdown()


def pump(seconds: float, until=None) -> bool:
    ctx = GLib.MainContext.default()
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        ctx.iteration(False)
        if until is not None and until():
            return True
        time.sleep(0.005)
    return until() if until is not None else True


def mtime_of(path) -> int:
    return os.stat(path).st_mtime_ns // 1000


# -- fs.read ---------------------------------------------------------------------------


def test_read_answers_text_encoding_mtime_and_size(served):
    core, client, project, _events = served
    reply = client.request({"t": "fs.read", "path": str(project / "a.txt")})
    assert reply["text"] == "one\ntwo\n" and reply["encoding"] == "utf-8"
    assert reply["mtime"] == mtime_of(project / "a.txt") and reply["size"] == 8
    assert reply["binary"] is False


def test_read_flags_latin_1(served):
    core, client, project, _events = served
    (project / "l1.txt").write_bytes(b"caf\xe9\n")
    reply = client.request({"t": "fs.read", "path": str(project / "l1.txt")})
    assert reply["encoding"] == "latin-1" and reply["text"] == "café\n"


def test_read_flags_a_binary_file_with_no_text(served):
    core, client, project, _events = served
    (project / "bin").write_bytes(b"\x89PNG\x00\x00abc")
    reply = client.request({"t": "fs.read", "path": str(project / "bin")})
    assert reply["binary"] is True and reply["text"] == "" and reply["size"] == 9


def test_read_flags_a_nul_past_eight_kib_as_binary(served):
    """The Fable review of PR 609, must-fix 1: the sniff covered the first
    8 KiB only, so a text file with a NUL at byte 9000 was answered as text
    with the NUL in it; the client's `set_text` stopped there and a save
    wrote the cut. A NUL anywhere is `binary`."""
    core, client, project, _events = served
    data = b"head\n" + b"x" * 9000 + b"\n\x00tail-after-nul\nmore\n"
    assert data.index(b"\x00") > 8192
    (project / "late-nul.log").write_bytes(data)
    reply = client.request({"t": "fs.read", "path": str(project / "late-nul.log")})
    assert reply["binary"] is True and reply["text"] == "" and reply["size"] == len(data)


def test_read_over_five_mib_is_refused(served):
    core, client, project, _events = served
    big = project / "big.txt"
    with open(big, "wb") as fh:
        fh.truncate(protocol.FILE_TEXT_MAX + 1)
    with pytest.raises(inproc.RequestRefused) as refused:
        client.request({"t": "fs.read", "path": str(big)})
    assert refused.value.error == protocol.ERROR_REFUSED and "too large" in refused.value.msgid
    # The request's own cap, below the service's.
    with pytest.raises(inproc.RequestRefused) as refused:
        client.request({"t": "fs.read", "path": str(project / "a.txt"), "max": 4})
    assert refused.value.error == protocol.ERROR_REFUSED
    # At the cap exactly, it is read.
    with open(big, "wb") as fh:
        fh.truncate(protocol.FILE_TEXT_MAX)
    reply = client.request({"t": "fs.read", "path": str(big)})
    assert reply["size"] == protocol.FILE_TEXT_MAX and reply["binary"] is True


def test_read_refuses_a_directory_and_a_missing_file(served):
    core, client, project, _events = served
    with pytest.raises(inproc.RequestRefused) as refused:
        client.request({"t": "fs.read", "path": str(project)})
    assert refused.value.error == protocol.ERROR_REFUSED and "not a file" in refused.value.msgid
    with pytest.raises(inproc.RequestRefused) as refused:
        client.request({"t": "fs.read", "path": str(project / "nope.txt")})
    assert refused.value.error == protocol.ERROR_GONE


def test_write_and_a_directory_watch_are_confined(served, tmp_path):
    """A client that is not local may write, or watch a directory, under a
    root the service knows and nothing else; a symlink out of the root is
    outside it."""
    core, client, project, _events = served
    client.local = False
    for message in (
        {"t": "fs.write", "path": str(project / "a.txt"), "text": "x", "expect_mtime": None},
        {"t": "fs.watch", "path": str(project), "kind": "dir", "handle": "w1"},
    ):
        with pytest.raises(inproc.RequestRefused) as refused:
            client.request(message)
        assert refused.value.error == protocol.ERROR_REFUSED
    core.store = type("Store", (), {"all_sessions": lambda self: [type("S", (), {"cwd": str(project)})()]})()
    client.request({"t": "fs.write", "path": str(project / "a.txt"), "text": "x\n", "expect_mtime": None})
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    (project / "link.txt").symlink_to(outside)
    with pytest.raises(inproc.RequestRefused):
        link = str(project / "link.txt")
        client.request({"t": "fs.write", "path": link, "text": "x", "expect_mtime": None})
    assert outside.read_text() == "secret"


def test_read_and_a_file_watch_are_unconfined(served, tmp_path):
    """The remote window's read-only view: a client that is not local reads
    and follows a file outside every root (a read leaks nothing a shell
    could not); writing it stays refused."""
    _core, client, _project, _events = served
    client.local = False
    outside = tmp_path / "elsewhere" / "notes.md"
    outside.parent.mkdir()
    outside.write_text("# notes\n")
    assert client.request({"t": "fs.read", "path": str(outside)})["text"] == "# notes\n"
    client.request({"t": "fs.watch", "path": str(outside), "kind": "file", "handle": "w1"})
    with pytest.raises(inproc.RequestRefused) as refused:
        client.request({"t": "fs.write", "path": str(outside), "text": "x", "expect_mtime": None})
    assert refused.value.error == protocol.ERROR_REFUSED
    assert outside.read_text() == "# notes\n"


# -- fs.write --------------------------------------------------------------------------


def test_write_round_trips_and_answers_the_mtime_the_next_read_has(served):
    core, client, project, _events = served
    path = project / "a.txt"
    read = client.request({"t": "fs.read", "path": str(path)})
    message = {"t": "fs.write", "path": str(path), "text": "ONE\n", "encoding": "utf-8"}
    reply = client.request({**message, "expect_mtime": read["mtime"]})
    assert path.read_text() == "ONE\n" and reply["size"] == 4 and reply["encoding"] == "utf-8"
    assert reply["mtime"] == mtime_of(path) == client.request({"t": "fs.read", "path": str(path)})["mtime"]
    assert not [name for name in os.listdir(project) if name.startswith(".collins-")]  # no temp left


def test_write_with_a_moved_mtime_is_refused_stale_and_the_file_untouched(served):
    core, client, project, _events = served
    path = project / "a.txt"
    read = client.request({"t": "fs.read", "path": str(path)})
    path.write_text("edited elsewhere\n")
    os.utime(path, ns=(0, (read["mtime"] + 5_000_000) * 1000))  # 5 s later, whatever the clock did
    with pytest.raises(inproc.RequestRefused) as refused:
        client.request({"t": "fs.write", "path": str(path), "text": "mine\n", "expect_mtime": read["mtime"]})
    assert refused.value.error == protocol.ERROR_STALE
    assert path.read_text() == "edited elsewhere\n"
    # The Overwrite the user confirmed: null writes regardless.
    reply = client.request({"t": "fs.write", "path": str(path), "text": "mine\n", "expect_mtime": None})
    assert path.read_text() == "mine\n" and reply["mtime"] == mtime_of(path)


def test_write_of_a_vanished_file_with_an_expectation_is_stale(served):
    core, client, project, _events = served
    path = project / "a.txt"
    read = client.request({"t": "fs.read", "path": str(path)})
    path.unlink()
    with pytest.raises(inproc.RequestRefused) as refused:
        client.request({"t": "fs.write", "path": str(path), "text": "x", "expect_mtime": read["mtime"]})
    assert refused.value.error == protocol.ERROR_STALE and not path.exists()
    client.request({"t": "fs.write", "path": str(path), "text": "new\n", "expect_mtime": None})
    assert path.read_text() == "new\n"


def test_write_keeps_the_mode_and_follows_a_symlink(served):
    core, client, project, _events = served
    script = project / "run.sh"
    script.write_text("#!/bin/sh\n")
    script.chmod(0o755)
    link = project / "link.sh"
    link.symlink_to(script)
    client.request({"t": "fs.write", "path": str(link), "text": "#!/bin/sh\necho\n", "expect_mtime": None})
    assert link.is_symlink() and script.read_text() == "#!/bin/sh\necho\n"
    assert stat.S_IMODE(script.stat().st_mode) == 0o755


def test_write_latin_1_back_and_utf_8_when_it_cannot_carry_the_text(served):
    core, client, project, _events = served
    path = project / "l1.txt"
    path.write_bytes(b"caf\xe9\n")
    read = client.request({"t": "fs.read", "path": str(path)})
    message = {"t": "fs.write", "path": str(path), "text": "café!\n", "encoding": "latin-1"}
    reply = client.request({**message, "expect_mtime": read["mtime"]})
    assert path.read_bytes() == b"caf\xe9!\n" and reply["encoding"] == "latin-1"
    reply = client.request({**message, "text": "café €\n", "expect_mtime": reply["mtime"]})
    assert path.read_bytes() == "café €\n".encode() and reply["encoding"] == "utf-8"


def test_write_failure_is_failed_with_the_reason(served):
    core, client, project, _events = served
    with pytest.raises(inproc.RequestRefused) as refused:
        client.request(
            {"t": "fs.write", "path": str(project / "no" / "dir.txt"), "text": "x", "expect_mtime": None}
        )
    assert refused.value.error == protocol.ERROR_FAILED and "Couldn't save" in refused.value.msgid


# -- off the main loop -----------------------------------------------------------------


def test_read_and_write_are_deferreds_settled_later(served):
    """With a real thread the reply settles on the dispatcher, never in
    the handler."""
    core, client, project, _events = served
    landed: list = []
    core.files = files.Files(core, dispatch=landed.append)  # the real thread, a captured landing
    frame = {"t": "fs.read", "id": 7, "path": str(project / "a.txt")}
    raw = core.handle(protocol.validate(frame, protocol.CLIENT), client)
    assert isinstance(raw, protocol.Deferred) and not raw.settled
    deadline = time.monotonic() + 5
    while not landed and time.monotonic() < deadline:
        time.sleep(0.01)
    assert landed
    landed[0]()
    assert raw.settled and raw.reply["text"] == "one\ntwo\n"


def test_a_worker_that_raises_settles_failed(served, monkeypatch):
    """The refusal's words name no file (the chunk's rule; the Fable review
    of PR 609, nit 10): an unexpected OSError's `strerror`, not its `str`,
    which carries the filename; any other exception its type."""
    core, client, project, _events = served

    def boom(path, max_bytes, roots=None):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(files, "read_file", boom)
    with pytest.raises(inproc.RequestRefused) as refused:
        client.request({"t": "fs.read", "path": str(project / "a.txt")})
    assert refused.value.error == protocol.ERROR_FAILED and refused.value.details["error"] == "RuntimeError"

    def boom_os(path, max_bytes, roots=None):
        raise OSError(5, "Input/output error", str(project / "a.txt"))

    monkeypatch.setattr(files, "read_file", boom_os)
    with pytest.raises(inproc.RequestRefused) as refused:
        client.request({"t": "fs.read", "path": str(project / "a.txt")})
    assert refused.value.details["error"] == "Input/output error"
    assert "a.txt" not in refused.value.details["error"]


# -- the watch -------------------------------------------------------------------------


def changes(events: list[dict]) -> list[dict]:
    return [e for e in events if e.get("t") == "file-changed"]


def test_watch_reports_a_change_once_per_debounce(served):
    core, client, project, events = served
    path = project / "a.txt"
    client.request({"t": "fs.watch", "path": str(path), "kind": "file", "handle": "w1"})
    assert core.files.watching(client, "w1")
    watch = core.files._watches[(id(client), "w1")]
    # Two writes in one burst: one check, one event, the file's stat now.
    path.write_text("one\ntwo\nthree\n")
    watch._on_event()
    path.write_text("one\ntwo\nthree\nfour\n")
    watch._on_event()
    assert watch._debounce != 0
    assert pump(2.0, lambda: changes(events))
    pump(0.5)
    assert len(changes(events)) == 1
    event = changes(events)[0]
    assert event["handle"] == "w1" and event["path"] == str(path) and event["gone"] is False
    assert event["mtime"] == mtime_of(path) and event["size"] == 19
    # A burst that changed nothing is no event; the next real change is one.
    watch._on_event()
    pump(0.5)
    assert len(changes(events)) == 1
    path.write_text("five\n")
    os.utime(path, ns=(0, (event["mtime"] + 1_000_000) * 1000))
    watch._on_event()
    assert pump(2.0, lambda: len(changes(events)) == 2)
    assert changes(events)[1]["size"] == 5


def test_the_monitor_itself_fires_the_watch(served):
    """The Gio monitor is real: a write with no hand-fired event lands."""
    core, client, project, events = served
    path = project / "a.txt"
    client.request({"t": "fs.watch", "path": str(path), "kind": "file", "handle": "w1"})
    pump(0.2)
    path.write_text("changed by a shell\n")
    assert pump(3.0, lambda: changes(events)), "the monitor never fired"


def test_watch_reports_a_deletion_as_gone(served):
    core, client, project, events = served
    path = project / "a.txt"
    client.request({"t": "fs.watch", "path": str(path), "kind": "file", "handle": "w1"})
    watch = core.files._watches[(id(client), "w1")]
    path.unlink()
    watch._on_event()
    assert pump(2.0, lambda: changes(events))
    assert changes(events)[0] == {
        "t": "file-changed", "handle": "w1", "path": str(path), "mtime": None, "size": None, "gone": True
    }


def test_watch_handles_unwatch_and_a_client_going_away(served):
    core, client, project, _events = served
    path = str(project / "a.txt")
    client.request({"t": "fs.watch", "path": path, "kind": "file", "handle": "w1"})
    first = core.files._watches[(id(client), "w1")]
    client.request({"t": "fs.watch", "path": path, "kind": "file", "handle": "w1"})
    assert first._stopped and core.files._watches[(id(client), "w1")] is not first
    client.request({"t": "fs.watch", "path": path, "kind": "file", "handle": "w2"})
    client.request({"t": "fs.unwatch", "handle": "w1"})
    assert not core.files.watching(client, "w1") and core.files.watching(client, "w2")
    client.request({"t": "fs.unwatch", "handle": "w1"})  # twice is fine
    core.client_gone(client)
    assert not core.files.watching(client, "w2")


def dir_changes(events: list[dict]) -> list[dict]:
    return [e for e in events if e.get("t") == "dir-changed"]


def test_a_dir_watch_reports_once_per_debounce(served):
    """PR-2.4: a burst of changes in a watched directory is one
    `dir-changed {handle, path}`; the next burst is another; the watch
    goes with `fs.unwatch`."""
    core, client, project, events = served
    client.request({"t": "fs.watch", "path": str(project), "kind": "dir", "handle": "d1"})
    watch = core.files._watches[(id(client), "d1")]
    assert isinstance(watch, files._DirWatch)
    for name in ("b.txt", "c.txt", "d.txt"):
        (project / name).write_text("x")
        watch._on_event()
    assert pump(2.0, lambda: dir_changes(events))
    pump(0.6)
    assert dir_changes(events) == [{"t": "dir-changed", "handle": "d1", "path": str(project)}]
    (project / "e.txt").write_text("x")
    watch._on_event()
    assert pump(2.0, lambda: len(dir_changes(events)) == 2)
    client.request({"t": "fs.unwatch", "handle": "d1"})
    assert watch._stopped and not core.files.watching(client, "d1")


def test_a_dir_watchs_monitor_is_real(served):
    """A file a shell makes in the directory lands with no hand-fired
    event (what the tree's live refresh rides)."""
    core, client, project, events = served
    client.request({"t": "fs.watch", "path": str(project), "kind": "dir", "handle": "d1"})
    pump(0.2)
    (project / "from-a-shell.txt").write_text("hello\n")
    assert pump(3.0, lambda: dir_changes(events)), "the directory monitor never fired"


def test_a_dir_watch_is_confined_and_bounded_like_a_files(served):
    core, client, project, _events = served
    client.local = False
    with pytest.raises(inproc.RequestRefused) as refused:
        client.request({"t": "fs.watch", "path": str(project), "kind": "dir", "handle": "d1"})
    assert refused.value.error == protocol.ERROR_REFUSED


# -- fs.stat, fs.list, fs.walk (PR-2.4) ------------------------------------------------


def test_stat_answers_kind_size_mtime_and_inside(served, tmp_path):
    core, client, project, _events = served
    path = project / "a.txt"
    reply = client.request({"t": "fs.stat", "path": str(path), "root": str(project)})
    assert reply["kind"] == "file" and reply["size"] == 8 and reply["mtime"] == mtime_of(path)
    assert reply["inside"] is True
    reply = client.request({"t": "fs.stat", "path": str(project), "root": str(project)})
    assert reply["kind"] == "dir" and reply["size"] is None and reply["inside"] is True
    assert "empty" not in reply  # not asked: no folder read
    reply = client.request({"t": "fs.stat", "path": str(project), "check_empty": True})
    assert reply["empty"] is False  # it holds a.txt
    asked = {"t": "fs.stat", "path": str(path), "check_empty": True}
    assert "empty" not in client.request(asked)  # a file's has none
    reply = client.request({"t": "fs.stat", "path": str(project / "nope"), "root": str(project)})
    missing = {"kind": "missing", "size": None, "mtime": None, "inside": False}
    assert reply == {**missing, "path": str(project / "nope")}
    (project / "dangling").symlink_to(project / "nowhere")
    assert client.request({"t": "fs.stat", "path": str(project / "dangling")})["kind"] == "symlink"
    # A link to a file is the file; one out of the root is not inside it.
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    (project / "out.txt").symlink_to(outside)
    reply = client.request({"t": "fs.stat", "path": str(project / "out.txt"), "root": str(project)})
    assert reply["kind"] == "file" and reply["inside"] is False


def test_stat_says_whether_a_folder_is_empty(served, tmp_path):
    """`empty`: no entry at all, a dotted one counted; a file alone makes a
    folder taken (the clone dialog's destination); a folder that cannot be
    read leaves it out."""
    core, client, project, _events = served
    folder = project / "fresh"
    folder.mkdir()
    assert client.request({"t": "fs.stat", "path": str(folder), "check_empty": True})["empty"] is True
    (folder / ".hidden").write_text("")
    assert client.request({"t": "fs.stat", "path": str(folder), "check_empty": True})["empty"] is False
    (folder / ".hidden").unlink()
    (folder / "only-a-file").write_text("x")
    assert client.request({"t": "fs.stat", "path": str(folder), "check_empty": True})["empty"] is False
    (folder / "only-a-file").unlink()
    (project / "via-link").symlink_to(folder)
    via_link = {"t": "fs.stat", "path": str(project / "via-link"), "check_empty": True}
    assert client.request(via_link)["empty"] is True
    if os.geteuid() != 0:
        folder.chmod(0o300)  # enterable, not listable
        try:
            reply = client.request({"t": "fs.stat", "path": str(folder), "check_empty": True})
            assert reply["kind"] == "dir" and "empty" not in reply
        finally:
            folder.chmod(0o700)


def test_expand_home_is_this_machines_home_for_a_leading_tilde(monkeypatch):
    """PR-3.0 item 4 (D54 (5)): the one place a client's `~` is expanded."""
    from collins.service.files import expand_home

    monkeypatch.setenv("HOME", "/srv/u")
    assert expand_home("~") == "/srv/u"
    assert expand_home("~/notes/a.md") == "/srv/u/notes/a.md"
    assert expand_home("~/../x") == "/srv/x"  # one spelling (the Fable review of PR 622, N6)
    assert expand_home("/abs/~/x") == "/abs/~/x"
    assert expand_home("~other/x") == "~other/x"  # another user's home is no path a client names


def test_stat_expands_a_tilde_with_the_services_home(served, tmp_path, monkeypatch):
    core, client, project, _events = served
    monkeypatch.setenv("HOME", str(project))
    reply = client.request({"t": "fs.stat", "path": "~/a.txt"})
    assert reply["kind"] == "file" and reply["path"] == str(project / "a.txt")
    reply = client.request({"t": "fs.stat", "path": "~"})
    assert reply["kind"] == "dir" and reply["path"] == str(project)


def test_stat_is_unconfined_and_inside_of_every_root_without_one(served, tmp_path):
    """A stat leaks nothing a shell could not: a client that is not local
    may stat anything; with no root named, `inside` is of every root the
    service knows."""
    core, client, project, _events = served
    client.local = False
    elsewhere = tmp_path / "elsewhere.txt"
    elsewhere.write_text("x")
    reply = client.request({"t": "fs.stat", "path": str(elsewhere)})
    assert reply["kind"] == "file" and reply["inside"] is False
    assert client.request({"t": "fs.stat", "path": str(project / "a.txt")})["inside"] is False
    core.store = type("Store", (), {"all_sessions": lambda self: [type("S", (), {"cwd": str(project)})()]})()
    assert client.request({"t": "fs.stat", "path": str(project / "a.txt")})["inside"] is True


def test_list_answers_the_trees_order_and_kinds(served):
    core, client, project, _events = served
    (project / "src").mkdir()
    (project / "Zeta.md").write_text("z")
    (project / ".hidden").write_text("h")
    (project / "node_modules").mkdir()
    (project / "link").symlink_to(project / "src")
    message = {"t": "fs.list", "path": str(project), "hidden": False, "root": str(project)}
    reply = client.request(message)
    assert [(e["name"], e["kind"]) for e in reply["entries"]] == [
        ("link", "symlink"), ("src", "dir"), ("a.txt", "file"), ("Zeta.md", "file"),
    ]
    assert reply["truncated"] is False
    names = [e["name"] for e in client.request({**message, "hidden": True})["entries"]]
    assert ".hidden" in names and "node_modules" not in names


def test_list_marks_the_ignored_names(served):
    """The check-ignore the tree ran on the main loop runs on the service,
    in the listing's directory, and marks the entries."""
    import shutil
    import subprocess

    if shutil.which("git") is None:
        pytest.skip("no git")
    core, client, project, _events = served
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    (project / ".gitignore").write_text("build.log\nout/\n")
    (project / "build.log").write_text("x")
    (project / "out").mkdir()
    reply = client.request({"t": "fs.list", "path": str(project), "hidden": True, "root": str(project)})
    ignored = {e["name"]: e["ignored"] for e in reply["entries"]}
    assert ignored == {"out": True, ".gitignore": False, "a.txt": False, "build.log": True}


def test_list_of_more_than_5000_entries_is_truncated(served):
    core, client, project, _events = served
    big = project / "big"
    big.mkdir()
    for index in range(5003):
        (big / f"f{index:05d}").touch()
    reply = client.request({"t": "fs.list", "path": str(big), "hidden": False, "root": str(project)})
    assert len(reply["entries"]) == protocol.FS_LIST_MAX == 5000
    assert reply["truncated"] is True and reply["entries"][-1]["name"] == "f04999"


def test_list_is_confined_to_a_known_root_and_to_its_own(served, tmp_path):
    core, client, project, _events = served
    other = tmp_path / "other"
    other.mkdir()
    # The root it names: the directory must resolve inside it.
    with pytest.raises(inproc.RequestRefused) as refused:
        client.request({"t": "fs.list", "path": str(other), "hidden": False, "root": str(project)})
    assert refused.value.error == protocol.ERROR_REFUSED
    (project / "escape").symlink_to(other)
    with pytest.raises(inproc.RequestRefused):
        client.request(
            {"t": "fs.list", "path": str(project / "escape"), "hidden": False, "root": str(project)}
        )
    # A client that is not local: only under a root the service knows,
    # whatever root it names.
    client.local = False
    with pytest.raises(inproc.RequestRefused):
        client.request({"t": "fs.list", "path": str(other), "hidden": False, "root": str(other)})
    core.store = type("Store", (), {"all_sessions": lambda self: [type("S", (), {"cwd": str(project)})()]})()
    # Nor may it name a looser root than the ones the service knows: an
    # ancestor would let the link out of the project be listed.
    with pytest.raises(inproc.RequestRefused):
        client.request({"t": "fs.list", "path": str(project), "hidden": False, "root": str(tmp_path)})
    reply = client.request({"t": "fs.list", "path": str(project), "hidden": False, "root": str(project)})
    assert [e["name"] for e in reply["entries"]] == ["a.txt"]  # the link out of the root is not listed
    with pytest.raises(inproc.RequestRefused) as refused:
        client.request({"t": "fs.list", "path": str(project / "gone"), "hidden": False, "root": str(project)})
    assert refused.value.error == protocol.ERROR_GONE


def test_walk_answers_relative_paths_breadth_first(served):
    core, client, project, _events = served
    (project / "src" / "deep").mkdir(parents=True)
    (project / "src" / "b.py").write_text("b")
    (project / "src" / "deep" / "c.py").write_text("c")
    (project / ".env").write_text("e")
    reply = client.request({"t": "fs.walk", "root": str(project), "hidden": False})
    assert reply == {"paths": ["a.txt", "src/b.py", "src/deep/c.py"], "truncated": False}
    hidden = client.request({"t": "fs.walk", "root": str(project), "hidden": True})["paths"]
    assert ".env" in hidden


def test_a_walk_is_capped_at_20000(served):
    core, client, project, _events = served
    for part in range(5):  # under the listing's 5000 each, 22 501 in all
        directory = project / f"d{part}"
        directory.mkdir()
        for index in range(4500):
            (directory / f"f{index}").touch()
    reply = client.request({"t": "fs.walk", "root": str(project), "hidden": False})
    assert len(reply["paths"]) == protocol.FS_WALK_MAX == 20_000 and reply["truncated"] is True
    assert reply["paths"][0] == "a.txt"


def test_walk_is_confined_to_a_known_root(served, tmp_path):
    core, client, project, _events = served
    client.local = False
    with pytest.raises(inproc.RequestRefused) as refused:
        client.request({"t": "fs.walk", "root": str(project), "hidden": False})
    assert refused.value.error == protocol.ERROR_REFUSED
    core.store = type("Store", (), {"all_sessions": lambda self: [type("S", (), {"cwd": str(project)})()]})()
    assert client.request({"t": "fs.walk", "root": str(project), "hidden": False})["paths"] == ["a.txt"]


def test_names_answers_the_non_directory_names_of_a_root(served, tmp_path):
    core, client, project, _events = served
    (project / "README.md").write_text("r")
    (project / ".env").write_text("e")
    (project / "src").mkdir()
    (project / "elsewhere").symlink_to(tmp_path)  # a link to a directory is a directory
    (project / "alias.txt").symlink_to(project / "a.txt")  # a link to a file is a file
    (project / "dangling").symlink_to(project / "nope")  # a link naming nothing is not a directory
    reply = client.request({"t": "fs.names", "root": str(project)})
    assert reply == {"names": [".env", "README.md", "a.txt", "alias.txt", "dangling"], "truncated": False}


def test_names_leaves_out_a_name_over_the_bound(served, monkeypatch):
    core, client, project, _events = served
    (project / "a-name-over-the-bound").write_text("long")
    monkeypatch.setattr(protocol, "FS_NAME_MAX", 12)  # the filesystem's own is 255
    assert "a-name-over-the-bound" not in files.names_reply(str(project))["names"]


def test_names_lists_an_entry_it_cannot_stat_as_a_name(served, tmp_path):
    """The 2026-10-18 review's nit 2: `DirEntry.is_dir()` follows a link
    and raises for a target the service cannot stat; that entry is a name
    (as a dangling link is), and the listing is not `gone` for it."""
    if os.geteuid() == 0:
        pytest.skip("root stats anything")
    core, client, project, _events = served
    locked = tmp_path / "locked"
    locked.mkdir()
    (locked / "inner").mkdir()
    os.chmod(locked, 0o000)
    try:
        (project / "into-locked").symlink_to(locked / "inner")
        with pytest.raises(PermissionError):
            os.stat(project / "into-locked")
        reply = client.request({"t": "fs.names", "root": str(project)})
        assert reply == {"names": ["a.txt", "into-locked"], "truncated": False}
    finally:
        os.chmod(locked, 0o755)


def test_names_stops_collecting_at_the_collection_bound(tmp_path, monkeypatch):
    """N3 of the 2026-10-18 pass: a pathological root is not read whole on
    the worker; the collection stops at FS_NAMES_COLLECT_MAX and the reply
    says `truncated` whatever the sorted cut would have said."""
    monkeypatch.setattr(files, "FS_NAMES_COLLECT_MAX", 7)
    for index in range(10):
        (tmp_path / f"f{index}").touch()
    fields = files.names_reply(str(tmp_path))
    assert len(fields["names"]) == 7 and fields["truncated"] is True
    monkeypatch.setattr(files, "FS_NAMES_COLLECT_MAX", 10)
    fields = files.names_reply(str(tmp_path))
    assert len(fields["names"]) == 10 and fields["truncated"] is False


def test_names_is_bounded(served):
    core, client, project, _events = served
    for index in range(protocol.FS_NAMES_MAX + 2):
        (project / f"f{index:05d}").touch()
    reply = client.request({"t": "fs.names", "root": str(project)})
    assert len(reply["names"]) == protocol.FS_NAMES_MAX == 5000 and reply["truncated"] is True
    assert all(len(name) <= protocol.FS_NAME_MAX for name in reply["names"])


def test_a_truncated_reply_is_the_sorted_first_names_whatever_order_the_directory_gives(
    tmp_path, monkeypatch
):
    """D45 (PR-2.8): the names are collected, sorted, then cut, so a
    truncated reply is the sorted first FS_NAMES_MAX and the same between
    asks. `scandir` is made to answer in two different orders, both with
    the names that sort first arriving last: a cut taken in `scandir`'s
    order (what `names_reply` did before) would keep neither set."""
    monkeypatch.setattr(protocol, "FS_NAMES_MAX", 4)
    names = [f"n{index:02d}.txt" for index in range(10)]
    for name in names:
        (tmp_path / name).touch()
    (tmp_path / "a-folder").mkdir()  # sorts first, and is not a name
    real_scandir = os.scandir

    class _Scan:
        """`os.scandir`, its entries handed over in the order *key* gives."""

        def __init__(self, path, key):
            with real_scandir(path) as entries:
                self.entries = sorted(entries, key=key)

        def __enter__(self):
            return iter(self.entries)

        def __exit__(self, *_exc):
            return False

    # Last name first, then an order with the first names in the middle.
    orders = [lambda e: [-ord(c) for c in e.name], lambda e: (e.name[2] != "5", e.name)]
    seen: list[list[str]] = []
    for key in orders:
        monkeypatch.setattr(files.os, "scandir", lambda path, key=key: _Scan(path, key))
        seen.append([entry.name for entry in _Scan(str(tmp_path), key).entries])
        assert files.names_reply(str(tmp_path)) == {"names": names[:4], "truncated": True}
    monkeypatch.setattr(files.os, "scandir", real_scandir)
    # The directory really was read in two orders, neither with the sorted
    # first names in its first four.
    assert seen[0] != seen[1]
    assert all(set(order[:4]) != set(names[:4]) for order in seen)
    # Exactly the bound is not truncated; one more is.
    monkeypatch.setattr(protocol, "FS_NAMES_MAX", 10)
    assert files.names_reply(str(tmp_path)) == {"names": names, "truncated": False}
    monkeypatch.setattr(protocol, "FS_NAMES_MAX", 9)
    assert files.names_reply(str(tmp_path)) == {"names": names[:9], "truncated": True}


def test_a_full_bound_of_long_names_chunks_through_the_real_framing(tmp_path):
    """Review of PR 614: 5000 names of 250 characters validate but are
    past a frame as one message; `names` travels as TAG_BLOB frames like a
    walk's paths, and the client's join gives the list back."""
    for index in range(protocol.FS_NAMES_MAX + 1):
        (tmp_path / f"{index:05d}-{'n' * 244}.txt").touch()
    fields = files.names_reply(str(tmp_path))
    assert len(fields["names"]) == protocol.FS_NAMES_MAX and fields["truncated"] is True
    reply = protocol.reply(77, **fields)
    assert not isinstance(protocol.validate_response(reply, "fs.names"), protocol.Refusal)
    with pytest.raises(ValueError, match="frame limit"):
        protocol.encode(reply)  # unchunked, it would not fit
    frames, slim = protocol.split_reply(reply)
    assert frames and "names" not in slim and slim["names_chunked"] is True
    data = b"".join(protocol.unpack_frame(frame)[1] for frame in frames)
    joined = protocol.join_reply(slim, data)
    assert joined["names"] == fields["names"] and "names_chunked" not in joined
    assert not isinstance(protocol.validate_response(joined, "fs.names"), protocol.Refusal)


def test_names_skips_a_name_that_is_not_text(tmp_path):
    (tmp_path / "ok.txt").write_text("x")
    try:
        (tmp_path / os.fsdecode(b"bad-\xff.txt")).write_text("x")
    except OSError:
        pytest.skip("this filesystem refuses a non-UTF-8 name")
    fields = files.names_reply(str(tmp_path))
    assert fields == {"names": ["ok.txt"], "truncated": False}
    # 611's rule for `fs.list` and `fs.walk`, held here too: the reply the
    # skipped name would have failed whole validates and encodes.
    reply = protocol.reply(1, **fields)
    assert not isinstance(protocol.validate_response(reply, "fs.names"), protocol.Refusal)
    protocol.encode(reply)


def test_names_over_the_request_skips_a_name_that_is_not_text(served):
    _core, client, project, _events = served
    try:
        (project / os.fsdecode(b"bad-\xff.txt")).write_text("x")
    except OSError:
        pytest.skip("this filesystem refuses a non-UTF-8 name")
    assert client.request({"t": "fs.names", "root": str(project)})["names"] == ["a.txt"]


def test_names_of_a_missing_root_is_gone(served):
    core, client, project, _events = served
    with pytest.raises(inproc.RequestRefused) as refused:
        client.request({"t": "fs.names", "root": str(project / "gone")})
    assert refused.value.error == protocol.ERROR_GONE


def test_names_is_confined_to_a_known_root_unless_local(served, tmp_path):
    core, client, project, _events = served
    other = tmp_path / "other"
    other.mkdir()
    (other / "secret.txt").write_text("s")
    # A local client may name any root...
    assert client.request({"t": "fs.names", "root": str(other)})["names"] == ["secret.txt"]
    # ...a client that is not local, only a root the service knows.
    client.local = False
    with pytest.raises(inproc.RequestRefused) as refused:
        client.request({"t": "fs.names", "root": str(other)})
    assert refused.value.error == protocol.ERROR_REFUSED
    core.store = type("Store", (), {"all_sessions": lambda self: [type("S", (), {"cwd": str(project)})()]})()
    assert client.request({"t": "fs.names", "root": str(project)})["names"] == ["a.txt"]
    with pytest.raises(inproc.RequestRefused):
        client.request({"t": "fs.names", "root": str(other)})
    # A link out of a known root is outside it.
    (project / "escape").symlink_to(other)
    with pytest.raises(inproc.RequestRefused):
        client.request({"t": "fs.names", "root": str(project / "escape")})


def test_stat_list_walk_and_names_are_deferreds_settled_later(served):
    core, client, project, _events = served
    landed: list = []
    core.files = files.Files(core, dispatch=landed.append)
    for frame in (
        {"t": "fs.stat", "id": 1, "path": str(project / "a.txt")},
        {"t": "fs.list", "id": 2, "path": str(project), "hidden": False, "root": str(project)},
        {"t": "fs.walk", "id": 3, "root": str(project), "hidden": False},
        {"t": "fs.names", "id": 4, "root": str(project)},
    ):
        raw = core.handle(protocol.validate(frame, protocol.CLIENT), client)
        assert isinstance(raw, protocol.Deferred) and not raw.settled


# -- the helpers -----------------------------------------------------------------------


def _ask(core, client, message: dict):
    """The handler's answer to *message* as the core would route it: a
    `Deferred` here, settled once the worker ran (the test runs it)."""
    message = {**message, "id": 99}
    checked = protocol.validate(message, protocol.CLIENT)
    assert not isinstance(checked, protocol.Refusal), checked
    return core.files.handle(checked, client)


def test_a_watch_confines_on_the_worker_not_the_main_loop(served, monkeypatch, tmp_path):
    """The Fable review of PR 609, should-fix 4: `fs.watch` ran `is_inside`
    (two `Path.resolve` per root) on the main loop. Now the roots' names
    are read there and the resolving runs on the worker, so the handler's
    main-loop part resolves nothing; the monitor is installed when the
    worker's verdict lands, and a path outside is refused the same way."""
    core, client, project, _events = served
    client.local = False
    core.store = type("Store", (), {"all_sessions": lambda self: [type("S", (), {"cwd": str(project)})()]})()
    workers: list = []
    core.files = files.Files(core, dispatch=lambda fn: fn(), spawn=lambda fn, name: workers.append(fn))
    import pathlib

    resolves: list[str] = []
    real_resolve = pathlib.Path.resolve

    def counting(self, *args, **kwargs):
        resolves.append(str(self))
        return real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "resolve", counting)
    inside = {"t": "fs.watch", "path": str(project), "kind": "dir", "handle": "w1"}
    deferred = _ask(core, client, inside)
    assert isinstance(deferred, protocol.Deferred) and not deferred.settled
    assert resolves == [] and len(workers) == 1  # the main-loop half resolved no root
    assert not core.files.watching(client, "w1")
    workers.pop()()  # the worker: the resolves, then the install lands
    assert resolves and core.files.watching(client, "w1")
    assert deferred.settled and deferred.reply.get("ok") is True
    outside = tmp_path / "outside"
    outside.mkdir()
    deferred = _ask(core, client, {"t": "fs.watch", "path": str(outside), "kind": "dir", "handle": "w2"})
    workers.pop()()
    reply = deferred.reply
    assert reply["ok"] is False and reply["error"] == protocol.ERROR_REFUSED
    assert reply["msgid"] == files.OUTSIDE_MSGID
    assert not core.files.watching(client, "w2")


def test_a_watch_whose_client_left_during_confinement_is_not_installed(served):
    core, client, project, _events = served
    workers: list = []
    core.files = files.Files(core, dispatch=lambda fn: fn(), spawn=lambda fn, name: workers.append(fn))
    inside = {"t": "fs.watch", "path": str(project / "a.txt"), "kind": "file", "handle": "w1"}
    deferred = _ask(core, client, inside)
    assert core.files._installing
    core.client_gone(client)
    assert not core.files._installing
    workers.pop()()
    assert deferred.settled and deferred.reply["ok"] is False
    assert deferred.reply["error"] == protocol.ERROR_GONE
    assert not core.files._watches and not core.files._installing


def test_an_unwatch_during_confinement_installs_no_monitor(served):
    """The verification of PR 609: an `fs.unwatch` while the watch's
    confinement was on its worker popped nothing, the install landed after
    and the monitor leaked until the client left (past 512 leaks every new
    watch of that client was refused). The in-flight registry is what the
    unwatch clears and the install checks; a normal install still works."""
    core, client, project, _events = served
    workers: list = []
    core.files = files.Files(core, dispatch=lambda fn: fn(), spawn=lambda fn, name: workers.append(fn))
    inside = {"t": "fs.watch", "path": str(project / "a.txt"), "kind": "file", "handle": "w1"}
    deferred = _ask(core, client, inside)
    assert client.request({"t": "fs.unwatch", "handle": "w1"}) == {}
    assert not core.files._installing
    workers.pop()()
    assert deferred.settled and deferred.reply["ok"] is False
    assert deferred.reply["error"] == protocol.ERROR_GONE
    assert not core.files._watches and not core.files.watching(client, "w1")
    deferred = _ask(core, client, inside)
    workers.pop()()
    assert deferred.reply.get("ok") is True and core.files.watching(client, "w1")
    assert not core.files._installing
    del workers[:]  # the installed watch's own first stat
    # A second watch of the same handle while the first is on its worker
    # supersedes it: only the newer one installs.
    first = _ask(core, client, {**inside, "handle": "w2"})
    second = _ask(core, client, {**inside, "handle": "w2"})
    workers.pop(0)()
    assert first.reply["ok"] is False and not core.files.watching(client, "w2")
    workers.pop()()
    assert second.reply["ok"] is True and core.files.watching(client, "w2")


def test_file_stat_of_a_directory_is_gone(tmp_path):
    assert files.file_stat(str(tmp_path)) == (None, None, True)
    assert files.file_stat(str(tmp_path / "nope")) == (None, None, True)
    (tmp_path / "f").write_text("x")
    mtime, size, gone = files.file_stat(str(tmp_path / "f"))
    assert (size, gone) == (1, False) and mtime == mtime_of(tmp_path / "f")


# -- the seeded watch and the saver's cases (the review of PR 609) -----------------------------


def test_a_watch_seeded_with_an_older_mtime_reports_the_change_at_once(served):
    """A change between the client's read and its watch (or while it was
    away): the first stat differs from the seed, so one `file-changed`
    arrives without any monitor event."""
    core, client, project, events = served
    path = project / "a.txt"
    was = mtime_of(path)
    path.write_text("changed before the watch\n")
    os.utime(path, ns=(0, (was + 5_000_000) * 1000))
    client.request({"t": "fs.watch", "path": str(path), "kind": "file", "handle": "w1", "mtime": was})
    assert pump(1.0, lambda: changes(events))
    event = changes(events)[0]
    assert event["mtime"] == mtime_of(path) and event["gone"] is False
    # A seed that matches the file is no event; a null seed never is.
    same = {"t": "fs.watch", "path": str(path), "kind": "file", "handle": "w2", "mtime": mtime_of(path)}
    client.request(same)
    client.request({"t": "fs.watch", "path": str(path), "kind": "file", "handle": "w3"})
    pump(0.3)
    assert len(changes(events)) == 1
    # A seed for a file that is gone is `gone` at once.
    path.unlink()
    client.request({"t": "fs.watch", "path": str(path), "kind": "file", "handle": "w4", "mtime": was})
    assert pump(1.0, lambda: any(e["gone"] for e in changes(events)))


def test_watches_per_client_are_bounded(served, monkeypatch):
    core, client, project, _events = served
    monkeypatch.setattr(files, "MAX_WATCHES_PER_CLIENT", 2)
    path = str(project / "a.txt")
    client.request({"t": "fs.watch", "path": path, "kind": "file", "handle": "w1"})
    client.request({"t": "fs.watch", "path": path, "kind": "file", "handle": "w2"})
    client.request({"t": "fs.watch", "path": path, "kind": "file", "handle": "w1"})  # a replace is fine
    with pytest.raises(inproc.RequestRefused) as refused:
        client.request({"t": "fs.watch", "path": path, "kind": "file", "handle": "w3"})
    assert refused.value.error == protocol.ERROR_REFUSED


def test_write_through_a_hard_link_updates_both_names(served):
    core, client, project, _events = served
    a, b = project / "a.txt", project / "b.txt"
    os.link(a, b)
    client.request({"t": "fs.write", "path": str(a), "text": "linked\n", "expect_mtime": None})
    assert a.read_text() == b.read_text() == "linked\n" and a.stat().st_nlink == 2


def test_write_into_a_read_only_directory_writes_the_writable_file_in_place(served):
    core, client, project, _events = served
    if os.geteuid() == 0:
        pytest.skip("root writes anywhere")
    sub = project / "ro"
    sub.mkdir()
    target = sub / "f.txt"
    target.write_text("old\n")
    sub.chmod(0o555)
    try:
        reply = client.request({"t": "fs.write", "path": str(target), "text": "new\n", "expect_mtime": None})
        assert target.read_text() == "new\n" and reply["size"] == 4
        # A stale compare still holds in place: nothing written.
        target.write_text("theirs\n")
        os.utime(target, ns=(0, (reply["mtime"] + 5_000_000) * 1000))
        with pytest.raises(inproc.RequestRefused) as refused:
            client.request(
                {"t": "fs.write", "path": str(target), "text": "mine\n", "expect_mtime": reply["mtime"]}
            )
        assert refused.value.error == protocol.ERROR_STALE and target.read_text() == "theirs\n"
    finally:
        sub.chmod(0o755)


def test_a_recreated_file_gets_the_umask_mode_not_the_temp_files(served):
    core, client, project, _events = served
    path = project / "fresh.txt"
    client.request({"t": "fs.write", "path": str(path), "text": "x\n", "expect_mtime": None})
    umask = os.umask(0)
    os.umask(umask)
    assert stat.S_IMODE(path.stat().st_mode) == (0o666 & ~umask)


def test_the_reply_mtime_is_the_written_files_own(served):
    """The mtime in the reply is read off the written descriptor, so it is
    exactly what the file carries after the replace and what the next
    read answers (a write right after by someone else is not mistaken for
    ours)."""
    core, client, project, _events = served
    path = project / "a.txt"
    reply = client.request({"t": "fs.write", "path": str(path), "text": "ours\n", "expect_mtime": None})
    assert reply["mtime"] == mtime_of(path) == client.request({"t": "fs.read", "path": str(path)})["mtime"]


def test_confinement_is_checked_on_the_worker_against_the_resolved_file(served, tmp_path):
    """The roots are computed on the main loop and the check runs on the
    worker right before the open, on the file the path resolves to."""
    core, client, project, _events = served
    client.local = False
    core.store = type("Store", (), {"all_sessions": lambda self: [type("S", (), {"cwd": str(project)})()]})()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    link = project / "link.txt"
    link.symlink_to(outside)
    with pytest.raises(inproc.RequestRefused) as refused:
        client.request({"t": "fs.write", "path": str(link), "text": "x", "expect_mtime": None})
    assert refused.value.error == protocol.ERROR_REFUSED and refused.value.msgid == files.OUTSIDE_MSGID
    assert outside.read_text() == "secret"
    inside = project / "inside.txt"
    inside.write_text("fine")
    (project / "link2.txt").symlink_to(inside)
    client.request({"t": "fs.write", "path": str(project / "link2.txt"), "text": "ok", "expect_mtime": None})
    assert inside.read_text() == "ok"


def test_read_of_a_fifo_is_refused_not_waited_on(served):
    core, client, project, _events = served
    fifo = project / "pipe"
    os.mkfifo(fifo)
    with pytest.raises(inproc.RequestRefused) as refused:
        client.request({"t": "fs.read", "path": str(fifo)})
    assert refused.value.error == protocol.ERROR_REFUSED and "not a file" in refused.value.msgid


def test_a_read_only_file_of_ones_own_is_refused_not_swapped_out(served):
    """0444 in a writable directory: the replace branch could swap the file
    out, but the saver this replaces refused with Permission denied, and
    so does the service — the content and the mode are untouched."""
    core, client, project, _events = served
    if os.geteuid() == 0:
        pytest.skip("root writes anywhere")
    path = project / "ro.txt"
    path.write_text("keep\n")
    path.chmod(0o444)
    try:
        with pytest.raises(inproc.RequestRefused) as refused:
            client.request({"t": "fs.write", "path": str(path), "text": "new\n", "expect_mtime": None})
        assert refused.value.error == protocol.ERROR_FAILED
        assert "Couldn't save" in refused.value.msgid and "denied" in refused.value.details["error"]
        assert path.read_text() == "keep\n" and stat.S_IMODE(path.stat().st_mode) == 0o444
        assert not [name for name in os.listdir(project) if name.startswith(".collins-")]
    finally:
        path.chmod(0o644)


# -- the Fable review of PR 611 ------------------------------------------------------------


def test_a_watch_unwatched_while_it_is_confined_installs_nothing(served):
    """The watch is confined on a thread and installed when that lands: an
    `fs.unwatch` of the handle first makes the landing install nothing and
    answers `gone` (609's `_installing` registry)."""
    core, client, project, _events = served
    landings: list = []
    core.files = files.Files(core, dispatch=landings.append, spawn=lambda fn, name: fn())
    frame = {"t": "fs.watch", "id": 3, "path": str(project), "kind": "dir", "handle": "d1"}
    raw = core.handle(protocol.validate(frame, protocol.CLIENT), client)
    assert isinstance(raw, protocol.Deferred) and not raw.settled and landings
    unwatch = protocol.validate({"t": "fs.unwatch", "id": 4, "handle": "d1"}, protocol.CLIENT)
    core.files.unwatch(unwatch, client)
    landings.pop()()
    assert raw.settled and raw.reply["ok"] is False and raw.reply["error"] == protocol.ERROR_GONE
    assert not core.files.watching(client, "d1") and not core.files._installing


def test_a_watch_gio_cannot_monitor_is_refused_failed(served, monkeypatch):
    core, client, project, _events = served
    monkeypatch.setattr(files._DirWatch, "start", lambda self: "No space left on device")
    with pytest.raises(inproc.RequestRefused) as refused:
        client.request({"t": "fs.watch", "path": str(project), "kind": "dir", "handle": "d1"})
    assert refused.value.error == protocol.ERROR_FAILED
    assert refused.value.details["error"] == "No space left on device"
    assert not core.files.watching(client, "d1")


def test_the_watch_bound_holds_a_tree_of_folders(served):
    assert files.MAX_WATCHES_PER_CLIENT == 4096


def test_list_and_walk_confine_on_the_worker(served, monkeypatch):
    """The resolving half of the confinement (`Confinement.allows`, which
    resolves every root and path through its links) never runs on the main
    loop for a listing, a walk, the names or a directory watch: the roots'
    names are read there, and every `allows` runs inside the worker. The
    fixture's worker is inline, so it is marked here to tell the two apart
    (the verification of PR 614: the test used to patch `files.allowed`,
    which nothing has called since 609's `Confinement`)."""
    core, client, project, _events = served
    client.local = False
    core.store = type("Store", (), {"all_sessions": lambda self: [type("S", (), {"cwd": str(project)})()]})()
    where = {"worker": 0}
    seen: list[bool] = []

    def spawn(fn, name):
        where["worker"] += 1
        try:
            fn()
        finally:
            where["worker"] -= 1

    core.files = files.Files(core, dispatch=lambda fn: fn(), spawn=spawn)
    real_allows = files.Confinement.allows

    def allows(self, path):
        seen.append(where["worker"] > 0)
        return real_allows(self, path)

    monkeypatch.setattr(files.Confinement, "allows", allows)
    reply = client.request({"t": "fs.list", "path": str(project), "hidden": False, "root": str(project)})
    assert [e["name"] for e in reply["entries"]] == ["a.txt"]
    assert client.request({"t": "fs.walk", "root": str(project), "hidden": False})["paths"] == ["a.txt"]
    assert client.request({"t": "fs.names", "root": str(project)})["names"] == ["a.txt"]
    client.request({"t": "fs.watch", "path": str(project), "kind": "dir", "handle": "d1"})
    assert core.files.watching(client, "d1")
    assert len(seen) >= 4 and all(seen), seen  # each request confined, all on the worker


# -- a name that is not UTF-8 (the Fable review of PR 611, should-fix 1) ----------------


def test_list_and_walk_stay_valid_beside_a_name_that_is_not_utf8(served):
    """One surrogate-escaped name made the whole `fs.list` reply fail the
    protocol's text check (the folder blank for the tab's life) and every
    `fs.walk` over it; now the name is not listed and the rest is."""
    core, client, project, _events = served
    (project / "sub").mkdir()
    (project / "sub" / "ok.txt").write_text("")
    for directory in (project, project / "sub"):
        with open(os.path.join(os.fsencode(str(directory)), b"caf\xe9.txt"), "wb"):
            pass
    reply = client.request({"t": "fs.list", "path": str(project), "hidden": False, "root": str(project)})
    assert [e["name"] for e in reply["entries"]] == ["sub", "a.txt"]
    sub = {"t": "fs.list", "path": str(project / "sub"), "hidden": False, "root": str(project)}
    reply = client.request(sub)
    assert [e["name"] for e in reply["entries"]] == ["ok.txt"]
    reply = client.request({"t": "fs.walk", "root": str(project), "hidden": False})
    assert reply["paths"] == ["a.txt", "sub/ok.txt"] and reply["truncated"] is False


# -- the watch bound counts what is in flight (the Fable review of PR 611, nit 6) ---------


def test_the_watch_bound_counts_pending_watches(served, monkeypatch):
    """A reconnect re-sends every live watch at once; the bound is checked
    before a worker is spent on one, against the installed and the pending,
    and the same handle again (a replacement) is not one more."""
    core, client, project, _events = served
    workers: list = []
    core.files = files.Files(core, dispatch=lambda fn: fn(), spawn=lambda fn, name: workers.append(fn))
    monkeypatch.setattr(files, "MAX_WATCHES_PER_CLIENT", 2)
    path = str(project / "a.txt")
    first = _ask(core, client, {"t": "fs.watch", "path": path, "kind": "file", "handle": "w1"})
    second = _ask(core, client, {"t": "fs.watch", "path": path, "kind": "file", "handle": "w2"})
    assert isinstance(first, protocol.Deferred) and isinstance(second, protocol.Deferred)
    third = _ask(core, client, {"t": "fs.watch", "path": path, "kind": "file", "handle": "w3"})
    assert isinstance(third, dict) and third["ok"] is False
    assert third["error"] == protocol.ERROR_REFUSED and "Too many watches" in third["msgid"]
    again = _ask(core, client, {"t": "fs.watch", "path": str(project), "kind": "dir", "handle": "w1"})
    assert isinstance(again, protocol.Deferred)  # the same handle: a replacement
    assert len(workers) == 3
    for run in workers:
        run()
    assert core.files.watching(client, "w1") and core.files.watching(client, "w2")
    assert not core.files.watching(client, "w3") and not core.files._installing
    assert core.files._watches[(id(client), "w1")].path == str(project)


# -- a newer watch of the same handle while one is pending (nit 7: probes B) -------------


@pytest.mark.parametrize("order", ["older first", "newer first"])
def test_a_newer_watch_of_a_pending_handle_wins_in_either_landing_order(served, order):
    core, client, project, _events = served
    workers: list = []
    core.files = files.Files(core, dispatch=lambda fn: fn(), spawn=lambda fn, name: workers.append(fn))
    (project / "b.txt").write_text("")
    watch = {"t": "fs.watch", "kind": "file", "handle": "w1"}
    older = _ask(core, client, {**watch, "path": str(project / "a.txt")})
    newer = _ask(core, client, {**watch, "path": str(project / "b.txt")})
    run_older, run_newer = workers
    for run in ((run_older, run_newer) if order == "older first" else (run_newer, run_older)):
        run()
    assert older.settled and older.reply["ok"] is False and older.reply["error"] == protocol.ERROR_GONE
    assert newer.settled and newer.reply.get("ok") is True
    assert core.files._watches[(id(client), "w1")].path == str(project / "b.txt")
    assert sum(1 for k in core.files._watches if k[0] == id(client)) == 1
    assert not core.files._installing


# -- fs.rename, fs.paste, fs.mkdir (PR-2.5) --------------------------------------------------


def _knows(core, *dirs) -> None:
    """The store knows a session in each of *dirs*: they are roots."""
    sessions = [type("S", (), {"cwd": str(d)})() for d in dirs]
    core.store = type("Store", (), {"all_sessions": lambda self: list(sessions)})()


def _rename(client, project, path, target, root=None) -> dict:
    return client.request(
        {"t": "fs.rename", "path": str(path), "target": str(target), "root": str(root or project)}
    )


def _paste(client, project, entries, target, cut=False, root=None) -> dict:
    return client.request(
        {
            "t": "fs.paste",
            "entries": [str(e) for e in entries],
            "target": str(target),
            "cut": cut,
            "root": str(root or project),
        }
    )


def _placed(reply: dict) -> list[str]:
    """The paths a paste landed at, in order: what the reply's `placed`
    said before D42 dropped it (derivable from `results`)."""
    return [r["target"] for r in reply["results"] if r["target"] is not None]


def test_rename_renames_in_place_and_answers_the_files_mtime(served):
    core, client, project, _events = served
    before = mtime_of(project / "a.txt")
    reply = _rename(client, project, project / "a.txt", project / "b.txt")
    assert not (project / "a.txt").exists() and (project / "b.txt").read_text() == "one\ntwo\n"
    assert reply["mtime"] == mtime_of(project / "b.txt") == before
    (project / "pkg").mkdir()
    reply = _rename(client, project, project / "pkg", project / "package")
    assert (project / "package").is_dir() and reply["mtime"] is None
    # The name unchanged: nothing to do, nothing to complain about.
    reply = _rename(client, project, project / "b.txt", project / "b.txt")
    assert reply["mtime"] is None and (project / "b.txt").exists()


def test_rename_never_lands_on_something_that_is_there(served):
    core, client, project, _events = served
    (project / "b.txt").write_text("mine")
    with pytest.raises(inproc.RequestRefused) as refused:
        _rename(client, project, project / "a.txt", project / "b.txt")
    assert refused.value.error == protocol.ERROR_REFUSED and refused.value.details["reason"] == "exists"
    assert (project / "b.txt").read_text() == "mine" and (project / "a.txt").exists()
    # A broken symlink is taken too.
    (project / "c.txt").symlink_to(project / "gone.txt")
    with pytest.raises(inproc.RequestRefused) as refused:
        _rename(client, project, project / "a.txt", project / "c.txt")
    assert refused.value.details["reason"] == "exists"


def test_rename_refuses_a_move_a_missing_entry_and_a_bad_name(served):
    core, client, project, _events = served
    (project / "sub").mkdir()
    # Another directory's: a rename keeps its folder (a paste of a cut moves).
    with pytest.raises(inproc.RequestRefused) as refused:
        _rename(client, project, project / "a.txt", project / "sub" / "a.txt")
    assert refused.value.details["reason"] == "not_a_name" and (project / "a.txt").exists()
    with pytest.raises(inproc.RequestRefused) as refused:
        _rename(client, project, project / "gone.txt", project / "b.txt")
    assert refused.value.error == protocol.ERROR_GONE and refused.value.details["reason"] == "missing"
    with pytest.raises(inproc.RequestRefused) as refused:
        _rename(client, project, project / "a.txt", project / "..")
    assert refused.value.details["reason"] == "not_a_name"


def test_rename_across_roots_is_refused(served, tmp_path):
    """The root the request names confines both paths: an entry of another
    root (or a target through a link out of this one) is `outside`, and a
    client that is not local may name only a root the service knows."""
    core, client, project, _events = served
    other = tmp_path / "other"
    other.mkdir()
    (other / "x.txt").write_text("x")
    with pytest.raises(inproc.RequestRefused) as refused:
        _rename(client, project, other / "x.txt", other / "y.txt")
    assert refused.value.error == protocol.ERROR_REFUSED and refused.value.details["reason"] == "outside"
    assert (other / "x.txt").exists()
    # A rename inside a directory that is itself a symlink out of the root
    # keeps the bare name and still lands outside it.
    (project / "link").symlink_to(other)
    with pytest.raises(inproc.RequestRefused) as refused:
        _rename(client, project, project / "link" / "x.txt", project / "link" / "y.txt")
    assert refused.value.details["reason"] == "outside" and (other / "x.txt").exists()
    # Not local: the root itself must be one the service knows.
    client.local = False
    with pytest.raises(inproc.RequestRefused) as refused:
        _rename(client, project, other / "x.txt", other / "y.txt", root=other)
    assert refused.value.error == protocol.ERROR_REFUSED and "reason" not in refused.value.details
    _knows(core, project)
    reply = _rename(client, project, project / "a.txt", project / "b.txt")
    assert reply["mtime"] == mtime_of(project / "b.txt")


def test_rename_reports_the_os_error(served):
    core, client, project, _events = served
    if os.geteuid() == 0:
        pytest.skip("root renames anywhere")
    locked = project / "locked"
    locked.mkdir()
    (locked / "a.txt").write_text("x")
    locked.chmod(0o500)
    try:
        with pytest.raises(inproc.RequestRefused) as refused:
            _rename(client, project, locked / "a.txt", locked / "b.txt")
    finally:
        locked.chmod(0o700)
    assert refused.value.error == protocol.ERROR_FAILED and "denied" in refused.value.details["error"]
    assert (locked / "a.txt").exists()


def test_paste_copies_and_never_overwrites(served):
    core, client, project, _events = served
    (project / "pkg").mkdir()
    (project / "pkg" / "a.txt").write_text("mine")
    reply = _paste(client, project, [project / "a.txt"], project / "pkg")
    copy = project / "pkg" / "a (copy).txt"
    assert _placed(reply) == [str(copy)]
    assert reply["results"] == [
        {
            "source": str(project / "a.txt"),
            "target": str(copy),
            "mtime": mtime_of(copy),
            "error": None,
            "message": "",
        }
    ]
    assert "placed" not in reply
    assert (project / "pkg" / "a.txt").read_text() == "mine"
    assert copy.read_text() == "one\ntwo\n"
    assert (project / "a.txt").exists()  # a copy leaves the original


def test_paste_of_a_cut_moves(served):
    core, client, project, _events = served
    (project / "pkg").mkdir()
    (project / "folder" / "sub").mkdir(parents=True)
    (project / "folder" / "sub" / "deep.txt").write_text("deep")
    reply = _paste(client, project, [project / "a.txt", project / "folder"], project / "pkg", cut=True)
    assert _placed(reply) == [str(project / "pkg" / "a.txt"), str(project / "pkg" / "folder")]
    assert not (project / "a.txt").exists() and not (project / "folder").exists()
    assert (project / "pkg" / "a.txt").read_text() == "one\ntwo\n"
    assert (project / "pkg" / "folder" / "sub" / "deep.txt").read_text() == "deep"
    # A cut pasted back where it came from: nothing to do, no error.
    reply = _paste(client, project, [project / "pkg" / "a.txt"], project / "pkg", cut=True)
    assert _placed(reply) == [] and reply["results"][0]["target"] is None
    assert reply["results"][0]["error"] is None


def test_paste_source_outside_every_root_is_refused_unless_local(served, tmp_path):
    """Per entry: the rest of the clipboard still lands."""
    core, client, project, _events = served
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    (project / "pkg").mkdir()
    client.local = False
    _knows(core, project)
    reply = _paste(client, project, [outside, project / "a.txt"], project / "pkg")
    assert _placed(reply) == [str(project / "pkg" / "a.txt")]
    assert [r["error"] for r in reply["results"]] == ["source_outside", None]
    assert not (project / "pkg" / "outside.txt").exists()
    # A link inside to a file outside: the source is confined resolved.
    (project / "link.txt").symlink_to(outside)
    reply = _paste(client, project, [project / "link.txt"], project / "pkg")
    assert reply["results"][0]["error"] == "source_outside"
    # A local client (the same machine): a copy taken in a file manager is
    # exactly what paste is for, and the service does the copy.
    client.local = True
    reply = _paste(client, project, [outside], project / "pkg")
    assert _placed(reply) == [str(project / "pkg" / "outside.txt")]
    assert (project / "pkg" / "outside.txt").read_text() == "secret"


def test_paste_destination_is_confined_to_the_root(served, tmp_path):
    core, client, project, _events = served
    other = tmp_path / "other"
    other.mkdir()
    reply = _paste(client, project, [project / "a.txt"], other)
    assert _placed(reply) == [] and reply["results"][0]["error"] == "outside"
    assert not (other / "a.txt").exists()
    # Not local: the root must be one the service knows.
    client.local = False
    with pytest.raises(inproc.RequestRefused) as refused:
        _paste(client, project, [other / "x"], other, root=other)
    assert refused.value.error == protocol.ERROR_REFUSED


def test_paste_reports_each_entrys_rule(served):
    core, client, project, _events = served
    (project / "pkg").mkdir()
    sources = [project / "gone.txt", project / "pkg", project / "a.txt"]
    reply = _paste(client, project, sources, project / "pkg")
    assert [r["error"] for r in reply["results"]] == ["missing", "into_itself", None]
    assert _placed(reply) == [str(project / "pkg" / "a.txt")]
    reply = _paste(client, project, [project / "a.txt"], project / "nowhere")
    assert reply["results"][0]["error"] == "not_a_dir"
    if os.geteuid() != 0:
        locked = project / "locked"
        locked.mkdir()
        locked.chmod(0o500)
        try:
            reply = _paste(client, project, [project / "a.txt"], locked)
        finally:
            locked.chmod(0o700)
        assert reply["results"][0]["error"] == "failed" and "denied" in reply["results"][0]["message"]


def test_mkdir_makes_one_folder_inside_the_root(served, tmp_path):
    core, client, project, _events = served

    def mkdir(path, root=project):
        return client.request({"t": "fs.mkdir", "path": str(path), "root": str(root)})

    assert mkdir(project / "new") == {}
    assert (project / "new").is_dir()
    with pytest.raises(inproc.RequestRefused) as refused:
        mkdir(project / "new")
    assert refused.value.details["reason"] == "exists"
    with pytest.raises(inproc.RequestRefused) as refused:
        mkdir(project / "a.txt")
    assert refused.value.details["reason"] == "exists"  # never over a file either
    with pytest.raises(inproc.RequestRefused) as refused:
        mkdir(project / "no" / "parent")
    assert refused.value.details["reason"] == "no_parent"
    with pytest.raises(inproc.RequestRefused) as refused:
        mkdir(tmp_path / "elsewhere")
    assert refused.value.details["reason"] == "outside" and not (tmp_path / "elsewhere").exists()
    other = tmp_path / "other"
    other.mkdir()
    (project / "link").symlink_to(other)
    with pytest.raises(inproc.RequestRefused) as refused:
        mkdir(project / "link" / "made")
    assert refused.value.details["reason"] == "outside" and not (other / "made").exists()
    client.local = False
    with pytest.raises(inproc.RequestRefused) as refused:
        mkdir(other / "made", root=other)
    assert "reason" not in refused.value.details


def test_rename_paste_and_mkdir_are_deferreds_settled_later(served):
    core, client, project, _events = served
    (project / "pkg").mkdir()
    root = str(project)
    for frame in (
        {
            "t": "fs.rename",
            "id": 11,
            "path": str(project / "a.txt"),
            "target": str(project / "b.txt"),
            "root": root,
        },
        {
            "t": "fs.paste",
            "id": 12,
            "entries": [str(project / "b.txt")],
            "target": str(project / "pkg"),
            "cut": False,
            "root": root,
        },
        {"t": "fs.mkdir", "id": 13, "path": str(project / "made"), "root": root},
    ):
        landed: list = []
        core.files = files.Files(core, dispatch=landed.append)
        raw = core.handle(protocol.validate(frame, protocol.CLIENT), client)
        assert isinstance(raw, protocol.Deferred) and not raw.settled
        deadline = time.monotonic() + 5
        while not landed and time.monotonic() < deadline:
            time.sleep(0.01)
        assert landed
        landed[0]()
        assert raw.settled and raw.reply["ok"], raw.reply
    assert (project / "pkg" / "b.txt").exists() and (project / "made").is_dir()


def test_a_paste_worker_that_raises_settles_failed(served, monkeypatch):
    core, client, project, _events = served

    def boom(*args, **kwargs):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(files, "paste_entries", boom)
    with pytest.raises(inproc.RequestRefused) as refused:
        _paste(client, project, [project / "a.txt"], project)
    # The refusal's words are the exception's type, never `str(exc)` (PR 609's nit 10).
    assert refused.value.error == protocol.ERROR_FAILED and refused.value.details["error"] == "RuntimeError"


def test_paste_results_carry_the_landed_files_mtime(served):
    """Each result's `mtime` is the landed file's (null for a folder, or
    nothing landed): what `_retarget_open` takes for a moved open file,
    so a `gone` that beat the reply is taken back (D41, S1)."""
    core, client, project, _events = served
    (project / "pkg").mkdir()
    (project / "folder").mkdir()
    before = mtime_of(project / "a.txt")
    entries = [project / "a.txt", project / "folder", project / "gone"]
    reply = _paste(client, project, entries, project / "pkg", cut=True)
    assert [r["mtime"] for r in reply["results"]] == [mtime_of(project / "pkg" / "a.txt"), None, None]
    assert reply["results"][0]["mtime"] == before  # a move keeps the inode's


def test_the_replys_mtime_is_never_a_stat_by_path_after_the_holds_closed(served, monkeypatch):
    """The Fable review of PR 613, nit 1: `fs.rename` and `fs.paste`
    answered `mtime` with `file_stat(path)` after every hold was closed,
    so a file the agent wrote over the landed name in between gave the
    editor the stranger's mtime. The handlers now take the mtime
    `projectfiles` read from the descriptors it held: `file_stat` is not
    called on either path."""
    core, client, project, _events = served
    monkeypatch.setattr(files, "file_stat", lambda path: pytest.fail(f"file_stat({path!r}) after the hold"))
    before = mtime_of(project / "a.txt")
    reply = _rename(client, project, project / "a.txt", project / "b.txt")
    assert reply["mtime"] == before
    (project / "pkg").mkdir()
    reply = _paste(client, project, [project / "b.txt"], project / "pkg", cut=True)
    assert [r["mtime"] for r in reply["results"]] == [before]
    reply = _paste(client, project, [project / "pkg" / "b.txt"], project)
    assert reply["results"][0]["mtime"] == mtime_of(project / "b.txt")


def test_a_cut_from_another_known_root_lands_and_one_from_outside_every_root_is_refused(served, tmp_path):
    """D43: the roots are what a client may reach, not walls between
    projects: the one clipboard moves a cut from project B's tree into
    project A's, for a client that is not local too; a source inside no
    root the service knows is `source_outside`."""
    core, client, project, _events = served
    other = tmp_path / "other"
    other.mkdir()
    (other / "b.txt").write_text("from b")
    nowhere = tmp_path / "nowhere"
    nowhere.mkdir()
    (nowhere / "n.txt").write_text("n")
    client.local = False
    _knows(core, project, other)
    reply = _paste(client, project, [other / "b.txt", nowhere / "n.txt"], project, cut=True)
    assert [r["error"] for r in reply["results"]] == [None, "source_outside"]
    assert (project / "b.txt").read_text() == "from b" and not (other / "b.txt").exists()
    assert (nowhere / "n.txt").exists() and not (project / "n.txt").exists()


def test_the_root_is_confined_on_the_worker_not_the_handler(served, monkeypatch):
    """S3 of PR 613's review: `allowed` resolved every root on the main
    loop for the three operations; now the handler computes the roots
    and `_confine` runs on the thread, as `fs.list`'s does."""
    core, client, project, _events = served
    client.local = False
    _knows(core, project)
    resolved: list[str] = []
    real_allows = files.Confinement.allows

    def spy(self, path):
        resolved.append(threading.current_thread().name)
        return real_allows(self, path)

    monkeypatch.setattr(files.Confinement, "allows", spy)
    (project / "pkg").mkdir()
    root = str(project)
    frames = (
        {
            "t": "fs.rename",
            "id": 21,
            "path": str(project / "a.txt"),
            "target": str(project / "b.txt"),
            "root": root,
        },
        {
            "t": "fs.paste",
            "id": 22,
            "entries": [str(project / "b.txt")],
            "target": str(project / "pkg"),
            "cut": False,
            "root": root,
        },
        {"t": "fs.mkdir", "id": 23, "path": str(project / "made"), "root": root},
    )
    inline = core.files
    for frame in frames:
        work: list = []
        resolved.clear()
        collect = lambda fn, name, work=work: work.append(fn)  # noqa: E731
        core.files = files.Files(core, dispatch=lambda fn: fn(), spawn=collect)
        raw = core.handle(protocol.validate(frame, protocol.CLIENT), client)
        assert isinstance(raw, protocol.Deferred) and not raw.settled
        assert resolved == [], f"{frame['t']} resolved a path on the handler"
        work[0]()
        assert raw.settled and raw.reply["ok"], raw.reply
        assert resolved and all(name == threading.current_thread().name for name in resolved)
    assert (project / "pkg" / "b.txt").exists() and (project / "made").is_dir()
    # And a root the client may not name is refused by that worker check.
    core.files = inline
    with pytest.raises(inproc.RequestRefused) as refused:
        client.request({"t": "fs.mkdir", "path": str(project.parent / "x"), "root": str(project.parent)})
    assert refused.value.error == protocol.ERROR_REFUSED and not (project.parent / "x").exists()


def test_source_confinement_never_resolves_the_held_path_again(tmp_path, monkeypatch):
    """The third verification's probe (H1, D48). A paste source's parent is
    swapped for a link to a directory outside every root after the first
    question; the paste holds that outside directory; then the outside
    path the kernel printed for it is replaced by a link into the root
    before the second question. Resolved again (`is_inside`), that path
    reads as inside and the outside file lands in the root; compared as
    it stands, it is `source_outside` and nothing lands."""
    import shutil

    from collins import projectfiles

    root = tmp_path / "project"
    (root / "d").mkdir(parents=True)
    (root / "p").mkdir()
    (root / "p" / "secret").write_text("inside, harmless")
    outside = tmp_path / "outside"
    (outside / "dir").mkdir(parents=True)
    (outside / "dir" / "secret").write_text("OUTSIDE SECRET")
    real_target, real_held = projectfiles.paste_target, projectfiles._held_path

    def check_then_swap_the_parent(*args, **kwargs):
        answer = real_target(*args, **kwargs)
        if not (root / "p").is_symlink():
            shutil.rmtree(root / "p")
            os.symlink(outside / "dir", root / "p")
        return answer

    def read_then_swap_the_outside_path(fd):
        held = real_held(fd)
        if held == str(outside.resolve() / "dir") and not (outside / "dir").is_symlink():
            os.rename(outside / "dir", outside / "dir-moved")
            os.symlink(root / "d", outside / "dir")  # the kernel's path now resolves inside the root
        return held

    monkeypatch.setattr(projectfiles, "paste_target", check_then_swap_the_parent)
    monkeypatch.setattr(projectfiles, "_held_path", read_then_swap_the_outside_path)
    asked: list[str] = []
    confine = files.source_confinement(files.Confinement(False, [str(root)]))

    def source_allowed(path: str) -> bool:
        asked.append(path)
        return confine(path)

    sources = [str(root / "p" / "secret")]
    (outcome,) = projectfiles.paste_entries(root, root / "d", sources, False, source_allowed)
    assert asked == [str(root.resolve() / "p" / "secret"), str(outside.resolve() / "dir")]
    assert files.is_inside(root, asked[1])  # the premise: resolving it again says inside
    assert outcome.error is projectfiles.PasteError.SOURCE_OUTSIDE
    assert os.listdir(root / "d") == []
    assert (outside / "dir-moved" / "secret").read_text() == "OUTSIDE SECRET"


def test_source_confinement_answers_the_roots_and_what_is_under_them(tmp_path):
    root, other = tmp_path / "alpha", tmp_path / "beta"
    (root / "sub").mkdir(parents=True)
    other.mkdir()
    (tmp_path / "alpha-evil").mkdir()
    (tmp_path / "way-in").symlink_to(root)
    roots = [str(tmp_path / "way-in"), str(other)]  # a root named by a link
    confine = files.source_confinement(files.Confinement(False, roots))
    real = str(root.resolve())
    assert confine(real) and confine(real + "/sub") and confine(str(other.resolve()) + "/x")
    assert not confine(str(tmp_path.resolve())) and not confine(real + "-evil") and not confine("/")
    assert files.source_confinement(files.Confinement(True, ()))("/anything/at/all")  # a `local` client
    assert not files.source_confinement(files.Confinement(False, []))("/anything/at/all")


# -- the path picker's two (PR-3.2, D60): unconfined ------------------------------------


@pytest.fixture
def remote(served, tmp_path, monkeypatch):
    """`served` with the client no longer `local` (a client over ssh), the
    service's home at the scratch tree, and one folder outside every root
    the service knows."""
    core, client, project, events = served
    client.local = False
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    outside = tmp_path / "outside"
    outside.mkdir()
    return core, client, home, outside


def test_dirs_answers_a_non_local_client_outside_every_root(remote):
    """The home and a folder no session or project names are listed (the
    picker's whole point, D60), while `fs.list` of the same folder stays
    refused `outside`: the editor's confinement is untouched."""
    core, client, home, outside = remote
    (outside / "b").mkdir()
    (outside / "A").mkdir()
    (outside / "file.txt").write_text("x")
    reply = client.request({"t": "fs.dirs", "path": str(outside), "hidden": False})
    assert reply["path"] == str(outside)
    assert reply["entries"] == [{"name": "A", "symlink": False}, {"name": "b", "symlink": False}]
    assert reply["truncated"] is False
    (home / "src").mkdir()
    reply = client.request({"t": "fs.dirs", "path": "~", "hidden": False})
    assert reply["path"] == str(home) and [e["name"] for e in reply["entries"]] == ["src"]
    reply = client.request({"t": "fs.dirs", "path": "~/src/../", "hidden": False})
    assert reply["path"] == str(home)  # `~` expanded and normalised, echoed
    with pytest.raises(inproc.RequestRefused) as refused:
        client.request({"t": "fs.list", "path": str(outside), "hidden": False, "root": str(outside)})
    assert refused.value.error == protocol.ERROR_REFUSED and refused.value.msgid == files.OUTSIDE_MSGID


def test_dirs_sorts_case_folded_flags_links_and_hides_dotted_names(remote):
    core, client, home, outside = remote
    for name in ("zeta", "Beta", "alpha", ".hidden", "node_modules"):
        (outside / name).mkdir()
    target = home / "elsewhere"
    target.mkdir()
    (outside / "linked").symlink_to(target)
    (outside / "dangling").symlink_to(outside / "nothing")
    (outside / "file-link").symlink_to(outside / "zeta" / "nope.txt")
    reply = client.request({"t": "fs.dirs", "path": str(outside), "hidden": False})
    assert reply["entries"] == [
        {"name": "alpha", "symlink": False},
        {"name": "Beta", "symlink": False},
        {"name": "linked", "symlink": True},  # a link to a folder: listed, flagged
        {"name": "node_modules", "symlink": False},  # SKIP_DIR_NAMES not applied
        {"name": "zeta", "symlink": False},
    ]
    reply = client.request({"t": "fs.dirs", "path": str(outside), "hidden": True})
    assert reply["entries"][0] == {"name": ".hidden", "symlink": False}
    # The listed path is never resolved through its links.
    reply = client.request({"t": "fs.dirs", "path": str(outside / "linked"), "hidden": False})
    assert reply["path"] == str(outside / "linked")


def test_dirs_leaves_out_what_no_request_could_name(remote, monkeypatch):
    core, client, home, outside = remote
    (outside / "ok").mkdir()
    (outside / "abcdefgh").mkdir()
    os.mkdir(os.path.join(os.fsencode(str(outside)), b"caf\xe9"))
    # A name over FS_NAME_MAX (lowered here: most filesystems stop at 255).
    monkeypatch.setattr(protocol, "FS_NAME_MAX", 4)
    reply = client.request({"t": "fs.dirs", "path": str(outside), "hidden": False})
    assert [e["name"] for e in reply["entries"]] == ["ok"]


def test_dirs_is_cut_at_the_list_bound(remote, monkeypatch):
    core, client, home, outside = remote
    monkeypatch.setattr(protocol, "FS_LIST_MAX", 3)
    for n in range(5):
        (outside / f"d{n}").mkdir()
    reply = files.dirs_reply(str(outside), False)
    assert [e["name"] for e in reply["entries"]] == ["d0", "d1", "d2"] and reply["truncated"] is True


def test_dirs_refuses_gone_and_an_unreadable_folder_failed(remote):
    core, client, home, outside = remote
    (outside / "f.txt").write_text("x")
    for path in (outside / "missing", outside / "f.txt"):
        with pytest.raises(inproc.RequestRefused) as refused:
            client.request({"t": "fs.dirs", "path": str(path), "hidden": False})
        assert refused.value.error == protocol.ERROR_GONE
        assert refused.value.msgid == protocol.FOLDER_GONE_MSGID
    shut = outside / "shut"
    shut.mkdir()
    shut.chmod(0)
    try:
        if os.access(shut, os.R_OK):
            pytest.skip("running as a user every mode lets in")
        with pytest.raises(inproc.RequestRefused) as refused:
            client.request({"t": "fs.dirs", "path": str(shut), "hidden": False})
        assert refused.value.error == protocol.ERROR_FAILED
    finally:
        shut.chmod(0o700)


def test_newdir_makes_one_folder_anywhere_a_parent_is(remote):
    """Under any folder that is there, for a client that is not local (the
    picker's New folder, D60), while `fs.mkdir` there stays refused."""
    core, client, home, outside = remote
    reply = client.request({"t": "fs.newdir", "path": str(outside / "made")})
    assert reply == {"path": str(outside / "made")} and (outside / "made").is_dir()
    reply = client.request({"t": "fs.newdir", "path": "~/new"})
    assert reply == {"path": str(home / "new")} and (home / "new").is_dir()
    with pytest.raises(inproc.RequestRefused) as refused:
        client.request({"t": "fs.newdir", "path": str(outside / "made")})
    assert refused.value.details["reason"] == "exists"  # exclusive
    (outside / "f.txt").write_text("x")
    with pytest.raises(inproc.RequestRefused) as refused:
        client.request({"t": "fs.newdir", "path": str(outside / "f.txt")})
    assert refused.value.details["reason"] == "exists"  # never over a file
    with pytest.raises(inproc.RequestRefused) as refused:
        client.request({"t": "fs.newdir", "path": str(outside / "no" / "parent")})
    assert refused.value.details["reason"] == "no_parent"  # one level, no -p
    assert not (outside / "no").exists()
    with pytest.raises(inproc.RequestRefused) as refused:
        client.request({"t": "fs.newdir", "path": "/"})
    assert refused.value.details["reason"] == "not_a_name"
    with pytest.raises(inproc.RequestRefused) as refused:
        client.request({"t": "fs.mkdir", "path": str(outside / "other"), "root": str(outside)})
    assert refused.value.msgid == files.OUTSIDE_MSGID and not (outside / "other").exists()


def test_roots_count_the_stores_virtual_projects(tmp_path):
    """A project added from the picker is a root from its row on (D60)."""
    added = tmp_path / "added"
    added.mkdir()
    state = type("State", (), {"get_virtual_projects": lambda self: {"added": str(added)}})()
    core = type("Core", (), {"sessions": {}, "store": None, "state": state})()
    assert files.roots(core) == [str(added)]
    assert files.allowed(core, type("C", (), {"local": False})(), str(added / "sub"))
