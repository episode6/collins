#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""Wiring check for the editor's files over the API (collins/editor.py over
collins/remotefiles.py and the service's collins/service/files.py; the
split-service spec §3.23, PR-2.3) — run on a dev machine.

Exercises the GTK side that tests/test_files.py (the service's reads,
writes and watches) and tests/test_remotefiles.py (the client's calls)
can't reach: a real EditorPane in a real window against a service of this
check's own. A file opens through `fs.read` (the text in the buffer, the
mtime kept, a watch installed on the service); an edit dirties the tab; a
write from outside (what the agent does all day) reaches the pane as a
`file-changed` and raises the Reload banner over the dirty buffer, which
keeps the edit until the banner is clicked; the reload brings the disk's
text and the new mtime; a save after it writes through `fs.write` and the
file carries the edit; a clean buffer reloads silently, cursor kept; a
save over a file that moved underneath is refused `stale` and asks before
overwriting (the "changed on disk" dialog, stubbed), the file untouched
until Overwrite; a rename during a silent reload moves the watch to the
new name; a CRLF file is written back CRLF on every line; a
deleted file is told and marked dirty; a change that
waited for a reload is judged even when the reload fails; a save before
the first read lands writes nothing; a change between the read and the
watch reaches the buffer (the watch's seed); a closed tab's watch is
gone; the pane's shutdown drops every watch, and a read landing after it
installs none. The pane never opens a file itself.

This is a script, not a pytest test, on purpose: tests/conftest.py blocks
the GTK-stack namespaces for the whole suite so local runs reproduce CI.
Testing widgets for real means running this by hand, behind a display
nobody is looking at:

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_editor_save.py

(CI runs it under Xvfb through scripts/run_e2e.py.)
"""

import os
import shutil
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

# A service of this check's own, on a scratch tree and a fresh app id, so
# nothing of the user's is read or reaped. Set before anything of collins
# is imported.
_SCRATCH = tempfile.mkdtemp(prefix="collins-es-")
_RUN = "r" + "".join(c for c in os.path.basename(_SCRATCH) if c.isalnum())
os.environ["COLLINS_APP_ID"] = f"com.episode6.Collins.E2E.{_RUN}"
os.environ["COLLINS_PROJECTS_DIR"] = os.path.join(_SCRATCH, "projects")
os.environ["COLLINS_CLAUDE_CONFIG"] = os.path.join(_SCRATCH, "claude.json")
os.environ["COLLINS_CHATS_DIR"] = os.path.join(_SCRATCH, "chats")
os.environ["XDG_CONFIG_HOME"] = os.path.join(_SCRATCH, "config")
os.environ["XDG_STATE_HOME"] = os.path.join(_SCRATCH, "state")
os.environ["XDG_CACHE_HOME"] = os.path.join(_SCRATCH, "cache")
os.makedirs(os.environ["COLLINS_PROJECTS_DIR"])
with open(os.environ["COLLINS_CLAUDE_CONFIG"], "w") as _fh:
    _fh.write("{}")

import e2e_service  # noqa: E402
import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

Adw.init()

from collins import dialogs, remotefiles  # noqa: E402
from collins.api import protocol  # noqa: E402
from collins.api.protocol import RequestRefused  # noqa: E402
from collins.editor import EditorPane  # noqa: E402

PASSED = 0
FAILED = 0
# How long each asynchronous step gets: a read or write's round trip, or
# the service's 300 ms debounce plus a stat and the event's landing.
STEP_TIMEOUT_S = 8.0


def check(label: str, ok: bool, detail: object = "") -> None:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"  ok  {label}")
    else:
        FAILED += 1
        print(f"FAIL  {label}  {detail}")


def wait_for(condition, timeout: float = STEP_TIMEOUT_S) -> bool:
    """Spin the main loop until *condition()* holds or *timeout* passes."""
    deadline = time.monotonic() + timeout
    context = GLib.MainContext.default()
    while time.monotonic() < deadline:
        while context.pending():
            context.iteration(False)
        if condition():
            return True
        time.sleep(0.02)
    return condition()


def settle(seconds: float = 0.6) -> None:
    """Spin the main loop for *seconds*: long enough for the service's
    debounce and a `file-changed` that should (or should not) arrive."""
    wait_for(lambda: False, seconds)


def buffer_text(opened) -> str:
    start, end = opened.buffer.get_bounds()
    return opened.buffer.get_text(start, end, True)


def cursor_of(opened) -> tuple[int, int]:
    it = opened.buffer.get_iter_at_mark(opened.buffer.get_insert())
    return it.get_line(), it.get_line_offset()


def write_outside(path: str, text: str) -> None:
    """What a shell or the agent does: a plain write, mtime moved on from
    the editor's by a second so a coarse filesystem clock never hides it."""
    before = os.stat(path).st_mtime_ns if os.path.exists(path) else 0
    with open(path, "w") as fh:
        fh.write(text)
    after = os.stat(path).st_mtime_ns
    if after <= before:
        os.utime(path, ns=(before + 1_000_000_000, before + 1_000_000_000))


def run(root: str) -> int:
    first = os.path.join(root, "first.py")
    second = os.path.join(root, "second.txt")
    with open(first, "w") as fh:
        fh.write("print('hello')\n")
    with open(second, "w") as fh:
        fh.write("plain text\n")

    pane = EditorPane(root)
    pane.apply_settings({})
    window = Gtk.Window(default_width=900, default_height=700)
    window.set_child(pane)
    window.present()
    if not wait_for(lambda: pane.get_width() > 0):
        print("FAIL  the pane never allocated")
        return 1
    watcher = remotefiles.watcher()

    # -- open: the text arrives from the service, with its mtime and a watch --
    pane.open_file(first)
    opened = pane._open.get(first)
    check("open_file makes a buffer at once", opened is not None)
    if opened is None:
        return 1
    check("the buffer is loading until the read lands", opened.loading)
    if not wait_for(lambda: not opened.loading):
        print("FAIL  the read never landed")
        return 1
    # The file's final newline is implicit (what the loader stripped and
    # the saver put back): the buffer shows one line, not an empty second.
    check("the read filled the buffer", buffer_text(opened) == "print('hello')", buffer_text(opened))
    check("without an empty last line", opened.buffer.get_line_count() == 1, opened.buffer.get_line_count())
    check("the view is editable once filled", opened.view.get_editable())
    check("the buffer is clean after the load", not opened.buffer.get_modified())
    check("the file's mtime is kept for the save", opened.mtime == os.stat(first).st_mtime_ns // 1000, opened.mtime)
    check("the encoding is flagged", opened.encoding == "utf-8", opened.encoding)
    check("the cursor opens at the top", cursor_of(opened) == (0, 0), cursor_of(opened))
    check("a watch is installed under a handle", opened.watch_handle and watcher.watching(opened.watch_handle))
    check("the language came from the name", opened.buffer.get_language() is not None)
    page = pane._pages[first]
    check("the tab is titled after the file", page.get_title() == "first.py", page.get_title())

    # -- edit: the tab is dirty -----------------------------------------------
    opened.buffer.insert(opened.buffer.get_end_iter(), "\nx = 1")
    check("an edit dirties the buffer", opened.buffer.get_modified())
    check("the tab shows the dot", page.get_title() == "• first.py", page.get_title())

    # -- an external write over a dirty buffer: the Reload banner -------------
    write_outside(first, "print('changed')\n")
    if not wait_for(lambda: pane._banner.get_revealed()):
        print("FAIL  the external write raised no banner")
        return 1
    check(
        "the banner says the file changed on disk",
        pane._banner.get_title() == "first.py changed on disk.",
        pane._banner.get_title(),
    )
    check("the banner offers Reload", pane._banner.get_button_label() == "Reload", pane._banner.get_button_label())
    check("the dirty buffer kept the edit", buffer_text(opened) == "print('hello')\nx = 1", buffer_text(opened))
    check("the buffer is still dirty", opened.buffer.get_modified())

    # -- Reload: the disk's text, the new mtime, a clean buffer ------------------
    pane._banner.emit("button-clicked")
    if not wait_for(lambda: buffer_text(opened) == "print('changed')"):
        print("FAIL  the reload never brought the disk's text:", repr(buffer_text(opened)))
        return 1
    check("the banner came down", not pane._banner.get_revealed())
    check("the reloaded buffer is clean", not opened.buffer.get_modified())
    check("the reload took the new mtime", opened.mtime == os.stat(first).st_mtime_ns // 1000)
    check("the tab's dot is gone", page.get_title() == "first.py", page.get_title())

    # -- save after reload: fs.write lands the edit on disk --------------------
    opened.buffer.insert(opened.buffer.get_end_iter(), "\ny = 2")
    pane._select_page(page)
    pane.save_current()
    check("a save is in flight", opened.saving)
    if not wait_for(lambda: not opened.saving):
        print("FAIL  the save never landed")
        return 1
    with open(first) as fh:
        on_disk = fh.read()
    check("the file carries the edit", on_disk == "print('changed')\ny = 2\n", on_disk)
    check("the saved buffer is clean", not opened.buffer.get_modified())
    check("the save took the new mtime", opened.mtime == os.stat(first).st_mtime_ns // 1000)
    settle()
    check("the save's own change raised no banner", not pane._banner.get_revealed(), pane._banner.get_title())
    check("and reloaded nothing", buffer_text(opened) == "print('changed')\ny = 2" and not opened.loading)

    # -- a clean buffer follows the disk silently, cursor kept --------------------
    _found, it = opened.buffer.get_iter_at_line(1)
    it.set_line_offset(2)
    opened.buffer.place_cursor(it)
    write_outside(first, "print('again')\ny = 2\nz = 3\n")
    if not wait_for(lambda: buffer_text(opened) == "print('again')\ny = 2\nz = 3"):
        print("FAIL  the clean buffer never followed the disk:", repr(buffer_text(opened)))
        return 1
    check("a clean buffer reloads without a banner", not pane._banner.get_revealed(), pane._banner.get_title())
    check("the silent reload kept the cursor", cursor_of(opened) == (1, 2), cursor_of(opened))
    check("and the buffer is clean", not opened.buffer.get_modified())

    # -- a save over a file that moved: refused stale, asked before overwriting --
    asked: list[dict] = []

    def fake_confirm(parent, heading, body, confirm_label, on_confirm, on_dismiss=None, **kw):
        asked.append({"heading": heading, "label": confirm_label, "confirm": on_confirm, "dismiss": on_dismiss})

    real_confirm = dialogs.confirm_dialog
    dialogs.confirm_dialog = fake_confirm
    try:
        opened.buffer.insert(opened.buffer.get_end_iter(), "\nmine = 1")
        write_outside(first, "theirs = 1\n")
        if not wait_for(lambda: pane._banner.get_revealed()):
            print("FAIL  the second external write raised no banner")
            return 1
        pane.save_current()
        if not wait_for(lambda: asked):
            print("FAIL  the stale save never asked")
            return 1
        check("a stale save asks before overwriting", asked[0]["heading"] == "first.py changed on disk", asked[0])
        check("the ask offers Overwrite", asked[0]["label"] == "Overwrite", asked[0]["label"])
        with open(first) as fh:
            on_disk = fh.read()
        check("nothing was written before the answer", on_disk == "theirs = 1\n", on_disk)
        check("the buffer kept its edit", buffer_text(opened).endswith("mine = 1"))
        asked[0]["confirm"]()
        if not wait_for(lambda: not opened.buffer.get_modified()):
            print("FAIL  the overwrite never landed")
            return 1
        with open(first) as fh:
            on_disk = fh.read()
        check("Overwrite writes the buffer over the file", on_disk == buffer_text(opened) + "\n", on_disk)
        check("and takes the new mtime", opened.mtime == os.stat(first).st_mtime_ns // 1000)
    finally:
        dialogs.confirm_dialog = real_confirm

    # -- a deleted file is told, and the buffer marked dirty ------------------------
    pane.open_file(second)
    other = pane._open[second]
    if not wait_for(lambda: not other.loading):
        print("FAIL  the second read never landed")
        return 1
    pane._banner.set_revealed(False)
    os.unlink(second)
    if not wait_for(lambda: pane._banner.get_revealed()):
        print("FAIL  the deletion raised no banner")
        return 1
    check("a deleted file is told", pane._banner.get_title() == "second.txt was deleted.", pane._banner.get_title())
    check("and its buffer is dirty, so nothing saves over nothing silently", other.buffer.get_modified())
    check("its mtime is forgotten", other.mtime is None)

    # -- a change that waited for a reload is judged even when the reload fails ------
    # Two external changes racing one reload: the second is queued while the
    # read is in flight, and the read then fails (the file went away between
    # the monitor and the read). The queued `gone` is still judged, so the
    # buffer is told and marked dirty (the review of PR 609).
    third = os.path.join(root, "third.txt")
    with open(third, "w") as fh:
        fh.write("third\n")
    pane.open_file(third)
    racing = pane._open[third]
    if not wait_for(lambda: not racing.loading):
        print("FAIL  the third read never landed")
        return 1
    pane._banner.set_revealed(False)
    racing.loading = True  # a reload in flight...
    racing.reloading = True
    pane._check_external(
        racing, {"handle": racing.watch_handle, "path": third, "mtime": None, "size": None, "gone": True}
    )
    check("a change during a reload waits for it", racing.pending_change is not None and not racing.buffer.get_modified())
    pane._on_loaded(
        racing, racing.load_id, "refused", RequestRefused(protocol.ERROR_GONE, "{name} is not there", {"name": "third.txt"})
    )
    check("the failed reload is told", pane._banner.get_revealed())
    check(
        "and the waiting change is judged after it",
        racing.pending_change is None and racing.mtime is None and racing.buffer.get_modified(),
        (racing.pending_change, racing.mtime, racing.buffer.get_modified()),
    )

    # -- a save before the first fill writes nothing (the review of PR 609) -----------
    # Ctrl+S the instant a file opens: the read has not landed, the buffer
    # is empty and not editable, and the save is refused rather than
    # writing an empty buffer over the file.
    fourth = os.path.join(root, "fourth.txt")
    with open(fourth, "w") as fh:
        fh.write("keep me\n" * 1000)
    pane._banner.set_revealed(False)
    pane.open_file(fourth)
    early = pane._open[fourth]
    check("an unfilled buffer is not editable", not early.view.get_editable())
    saved: list[bool] = []
    pane._do_save(early, saved.append)
    pane.save_current()
    check("a save before the fill is refused at once", saved == [False] and not early.saving, saved)
    check("and says the file is still loading", "still loading" in pane._banner.get_title(), pane._banner.get_title())
    if not wait_for(lambda: not early.loading):
        print("FAIL  the fourth read never landed")
        return 1
    with open(fourth) as fh:
        on_disk = fh.read()
    check("the file is untouched", on_disk == "keep me\n" * 1000, len(on_disk))
    check("the filled buffer is clean and editable", not early.buffer.get_modified() and early.view.get_editable())

    # -- a change between the read and the watch is not lost ------------------------
    # The watch is installed once the read lands, seeded with the read's
    # mtime: a write that slipped in between is a `file-changed` at once,
    # and the clean buffer follows the disk.
    fifth = os.path.join(root, "fifth.txt")
    with open(fifth, "w") as fh:
        fh.write("before\n")
    real_read = remotefiles.read
    slipped: list[bool] = []

    def read_then_write(path, *args, **kwargs):
        result = real_read(path, *args, **kwargs)
        if path == fifth and not slipped:  # once: the reload's own read must not move it again
            slipped.append(True)
            write_outside(fifth, "after\n")
        return result

    remotefiles.read = read_then_write
    try:
        pane.open_file(fifth)
        raced = pane._open[fifth]
        if not wait_for(lambda: not raced.loading):
            print("FAIL  the fifth read never landed")
            return 1
        check("the read brought the text as it was", buffer_text(raced) in ("before", "after"), buffer_text(raced))
        if not wait_for(lambda: buffer_text(raced) == "after" and not raced.loading):
            print("FAIL  the change between the read and the watch was lost:", repr(buffer_text(raced)))
            return 1
        check("a change between the read and the watch reaches the buffer", buffer_text(raced) == "after")
        check(
            "and the mtime followed it",
            raced.mtime == os.stat(fifth).st_mtime_ns // 1000,
            (raced.mtime, os.stat(fifth).st_mtime_ns // 1000, raced.loading, raced.pending_change),
        )
    finally:
        remotefiles.read = real_read

    # -- a rename during a silent reload moves the watch (the Fable review of PR 609) --
    # The reload's read is held until the rename; the file is renamed on disk and the pane
    # told (`_retarget_open`, what the tree's rename does) while it is in
    # flight. The first split version left the service's watch on the old
    # name: it reported the file deleted, the buffer went dirty, the mtime
    # was lost and a write to the new name was never seen.
    pane._banner.set_revealed(False)
    old_name = os.path.join(root, "a-renamed.txt")
    new_name = os.path.join(root, "b-renamed.txt")
    with open(old_name, "w") as fh:
        fh.write("one\n")
    pane.open_file(old_name)
    moved = pane._open[old_name]
    if not wait_for(lambda: not moved.loading):
        print("FAIL  the rename case's read never landed")
        return 1
    real_read = remotefiles.read
    renamed = threading.Event()  # not a delay: a main loop that stalled longer never saw the reload

    def held_reload(path, *args, **kwargs):
        if path in (old_name, new_name):
            renamed.wait(2 * STEP_TIMEOUT_S)
        return real_read(path, *args, **kwargs)

    remotefiles.read = held_reload
    try:
        write_outside(old_name, "two\n")  # a clean buffer: a silent reload starts
        if not wait_for(lambda: moved.loading and moved.reloading):
            print("FAIL  the external write started no reload")
            return 1
        from pathlib import Path as _Path

        os.rename(old_name, new_name)
        pane._retarget_open(_Path(old_name), _Path(new_name))
        renamed.set()
        check("the rename re-keys the open file", new_name in pane._open and old_name not in pane._open)
        if not wait_for(lambda: not moved.loading and buffer_text(moved) == "two"):
            print("FAIL  the restarted reload never landed:", repr(buffer_text(moved)), moved.loading)
            return 1
    finally:
        remotefiles.read = real_read
    settle(1.0)
    check("no false deletion is told after the rename", not pane._banner.get_revealed(), pane._banner.get_title())
    check("the buffer stays clean", not moved.buffer.get_modified())
    check("and keeps its mtime", moved.mtime == os.stat(new_name).st_mtime_ns // 1000, moved.mtime)
    check(
        "the client's watch names the new path",
        moved.watch_handle and watcher._watches[moved.watch_handle].path == new_name,
        moved.watch_handle,
    )
    write_outside(new_name, "three\n")
    if not wait_for(lambda: buffer_text(moved) == "three"):
        print("FAIL  a write to the renamed file never reached the buffer:", repr(buffer_text(moved)))
        return 1
    check("a write to the new name reaches the buffer", buffer_text(moved) == "three")
    check("with no banner", not pane._banner.get_revealed(), pane._banner.get_title())

    # -- a CRLF file keeps CRLF on every line (the Fable review of PR 609) -----------
    # `FileSaver` converted every line ending to the file's type; the first
    # split version appended CRLF once and left the typed line as LF.
    crlf = os.path.join(root, "dos.txt")
    with open(crlf, "wb") as fh:
        fh.write(b"a\r\nb\r\n")
    pane.open_file(crlf)
    dos = pane._open[crlf]
    if not wait_for(lambda: not dos.loading):
        print("FAIL  the CRLF read never landed")
        return 1
    check("a CRLF file shows LF lines in the buffer", buffer_text(dos) == "a\nb", buffer_text(dos))
    check("and remembers its line ending", dos.newline == "\r\n", repr(dos.newline))
    dos.buffer.insert(dos.buffer.get_end_iter(), "\nnew")
    pane._select_page(pane._pages[crlf])
    pane.save_current()
    if not wait_for(lambda: not dos.saving and not dos.buffer.get_modified()):
        print("FAIL  the CRLF save never landed")
        return 1
    with open(crlf, "rb") as fh:
        dos_bytes = fh.read()
    check("every line ending is written as CRLF", dos_bytes == b"a\r\nb\r\nnew\r\n", dos_bytes)

    # -- closing a tab drops its watch -----------------------------------------------
    handle = other.watch_handle
    pane._close_confirmed.add(pane._pages[second])
    pane._tab_view.close_page(pane._pages[second])
    if not wait_for(lambda: second not in pane._open):
        print("FAIL  the tab never closed")
        return 1
    check("a closed tab's watch is gone", handle and not watcher.watching(handle))
    check("the first file's watch stays", watcher.watching(opened.watch_handle))

    # -- a file the service refuses: no tab, a banner --------------------------------
    binary = os.path.join(root, "blob.bin")
    with open(binary, "wb") as fh:
        fh.write(b"\x00\x01\x02binary")
    pane._banner.set_revealed(False)
    pane.open_file(binary)
    if not wait_for(lambda: binary not in pane._open and pane._banner.get_revealed()):
        print("FAIL  the binary file's refusal never landed")
        return 1
    check(
        "a binary file is refused with a banner and no tab",
        "binary" in pane._banner.get_title() and binary not in pane._pages,
        pane._banner.get_title(),
    )

    # -- the pane's shutdown drops every watch (a session tab closing) ---------------
    # And a read still in flight when the tab closes installs nothing when
    # it lands: a restored tab closed soon after its files reopened.
    sixth = os.path.join(root, "sixth.txt")
    with open(sixth, "w") as fh:
        fh.write("late\n")
    real_read = remotefiles.read

    def slow_read(path, *args, **kwargs):
        if path == sixth:
            time.sleep(0.5)
        return real_read(path, *args, **kwargs)

    remotefiles.read = slow_read
    try:
        pane.open_file(sixth)
        late = pane._open[sixth]
        handles = [o.watch_handle for o in pane._open.values() if o.watch_handle]
        check("every filled file holds a watch before the shutdown", len(handles) == len(pane._open) - 1)
        pane.shutdown()
        check(
            "shutdown drops every watch on the service",
            not any(watcher.watching(h) for h in handles) and not pane._watched,
            [h for h in handles if watcher.watching(h)],
        )
        check("and the files remember none", all(o.watch_handle is None for o in pane._open.values()))
        settle(1.5)  # the slow read lands after the shutdown
        check("a read landing after the shutdown fills nothing", late.loading and not late.filled)
        check("and installs no watch", late.watch_handle is None and not pane._watched, pane._watched)
        check("and nothing of the pane's is watched", not any(watcher.watching(h) for h in handles))
    finally:
        remotefiles.read = real_read

    print(f"\n{PASSED} passed, {FAILED} failed")
    return 1 if FAILED else 0


def main() -> int:
    root = tempfile.mkdtemp(prefix="collins-editor-save-")
    try:
        link = e2e_service.harness_link()
        remotefiles.install(link)
        return run(root)
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(_SCRATCH, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
