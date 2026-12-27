"""The web interface's project icons as held in memory (`service/webprojecticons.py`)."""

from collins.service import webprojecticons
from collins.service.webprojecticons import Icon, Shelf


class Run:
    def __init__(self):
        self.jobs = []

    def __call__(self, work, landed):
        self.jobs.append((work, landed))

    def land(self):
        work, landed = self.jobs.pop(0)
        landed(work())


def shelf(files):
    """A shelf over *files* (folder -> bytes), its thread, its clock (a list)
    and the folders it read, in order."""
    run, now, read = Run(), [0.0], []

    def reader(root):
        read.append(root)
        if files.get(root) == "raise":
            raise OSError("no")
        return Icon(files[root], "v") if root in files else None

    return Shelf(run, lambda: now[0], reader), run, now, read


def test_nothing_is_held_until_the_thread_has_read_it():
    held, run, _now, read = shelf({"/a": b"A"})
    held.look(["/a", "/b", ""])
    assert held.held("/a") is None and not read and len(run.jobs) == 1
    run.land()
    assert held.held("/a").data == b"A" and held.held("/b") is None and read == ["/a", "/b"]


def test_one_thread_at_a_time_and_a_folder_once_in_a_while():
    held, run, now, read = shelf({"/a": b"A"})
    held.look(["/a"])
    held.look(["/a", "/b"])
    held.look(["/b"])
    assert len(run.jobs) == 1
    run.land()
    assert read == ["/a"] and len(run.jobs) == 1  # what was asked for meanwhile
    run.land()
    assert read == ["/a", "/b"] and not run.jobs
    held.look(["/a", "/b"])
    assert not run.jobs
    now[0] += webprojecticons.LOOK_S
    held.look(["/a"])
    run.land()
    assert read == ["/a", "/b", "/a"]


def test_an_icon_that_goes_is_gone_and_one_that_fails_is_none():
    files = {"/a": b"A", "/b": "raise"}
    held, run, now, _read = shelf(files)
    held.look(["/a", "/b"])
    run.land()
    assert held.held("/a") and held.held("/b") is None
    del files["/a"]
    now[0] += webprojecticons.LOOK_S
    held.look(["/a"])
    assert held.held("/a")  # until it is read again
    run.land()
    assert held.held("/a") is None


def test_a_thread_that_cannot_start_is_tried_again():
    held, run, _now, _read = shelf({"/a": b"A"})
    held._run = lambda *_a: 1 / 0
    held.look(["/a"])
    held._run = run
    held.look(["/a"])
    run.land()
    assert held.held("/a")


def test_a_thread_that_never_lands_is_given_up_on():
    """A folder on a mount that hangs: the others are read again, and what the
    lost thread says, if it ever does, counts for nothing."""
    files = {"/a": b"A", "/b": b"B"}
    held, run, now, read = shelf(files)
    held.look(["/a"])
    lost = run.jobs.pop()
    now[0] += webprojecticons.GIVE_UP_S - 1
    held.look(["/b"])
    assert not run.jobs
    now[0] += 1
    held.look(["/b"])
    run.land()
    assert held.held("/b") and held.held("/a") is None and read == ["/b"]
    held.look(["/a"])
    assert not run.jobs  # not at once
    files["/a"] = b"old"
    lost[1](lost[0]())
    assert held.held("/a") is None
    now[0] += webprojecticons.LOOK_S
    files["/a"] = b"new"
    held.look(["/a"])
    run.land()
    assert held.held("/a").data == b"new"


def test_the_folders_remembered_are_bounded(monkeypatch):
    monkeypatch.setattr(webprojecticons, "ROOTS_MAX", 3)
    held, run, now, _read = shelf({f"/{n}": b"x" for n in range(10)})
    for n in range(10):
        held.look([f"/{n}"])
        run.land()
        now[0] += 1
    assert len(held._seen) == 3 and held.held("/9") and held.held("/0") is None


def test_the_version_is_of_the_bytes(tmp_path):
    (tmp_path / "project-icon.svg").write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg"/>')
    one = webprojecticons._read(str(tmp_path))
    assert one.data.startswith(b"<svg") and len(one.version) == 16
    assert webprojecticons._read(str(tmp_path)) == one
    (tmp_path / "project-icon.svg").write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg" />')
    assert webprojecticons._read(str(tmp_path)).version != one.version
    assert webprojecticons._read(str(tmp_path / "none")) is None
