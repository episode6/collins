"""Tests for buildinfo: the debug build's launch-time snapshot of the source
checkout — commit, branch, and dirtiness — shown in the About dialog."""

import shutil
import subprocess
from pathlib import Path

import pytest

from collins import buildinfo
from collins.buildinfo import BuildInfo, _read

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="git isn't on PATH")


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    )
    return result.stdout.strip()


@pytest.fixture
def repo(tmp_path):
    """A real repository with one commit in it, and a clean tree."""
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Test")
    (root / "a.txt").write_text("one\n")
    _git(root, "add", "a.txt")
    _git(root, "commit", "-qm", "first commit")
    return root


# -- _read -------------------------------------------------------------------


@needs_git
def test_reads_commit_branch_and_clean_tree(repo):
    info = _read(repo)
    assert info == BuildInfo(
        sha=_git(repo, "log", "-1", "--format=%h"),
        title="first commit",
        branch="main",
        dirty=False,
        commit=_git(repo, "rev-parse", "HEAD"),
    )


@needs_git
def test_dirty_tree_is_noticed(repo):
    (repo / "a.txt").write_text("two\n")
    assert _read(repo).dirty is True


@needs_git
def test_detached_head_reports_no_branch(repo):
    _git(repo, "checkout", "-q", "--detach")
    info = _read(repo)
    assert info.branch is None
    assert info.sha  # the commit itself is still identified


@needs_git
def test_not_a_repository(tmp_path):
    assert _read(tmp_path) is None


# -- capture/captured ---------------------------------------------------------


def test_nothing_captured_by_default(monkeypatch):
    monkeypatch.setattr(buildinfo, "_captured", None)
    assert buildinfo.captured() is None


@needs_git
def test_capture_records_the_source_root(repo, monkeypatch):
    monkeypatch.setattr(buildinfo, "_captured", None)
    monkeypatch.setattr(buildinfo, "_SOURCE_ROOT", repo)
    buildinfo.capture()
    assert buildinfo.captured().title == "first commit"


# -- chip/describe -------------------------------------------------------------


def test_chip_is_build_metadata():
    info = BuildInfo(sha="abc1234", title="Fix the thing", branch="main", dirty=False)
    assert info.chip() == "+abc1234"
    assert BuildInfo("abc1234", "t", "main", dirty=True).chip() == "+abc1234.dirty"


def test_describe_clean_on_a_branch():
    info = BuildInfo(sha="abc1234", title="Fix the thing", branch="main", dirty=False)
    assert info.describe() == (
        "<b>Commit:</b> [abc1234] Fix the thing\n"
        "<b>Branch:</b> main\n"
        "\nThe worktree was clean at launch"
    )


def test_describe_dirty_and_detached():
    info = BuildInfo(sha="abc1234", title="Fix the thing", branch=None, dirty=True)
    assert info.describe() == (
        "<b>Commit:</b> [abc1234] Fix the thing\n"
        "<b>Branch:</b> (detached HEAD)\n"
        "\nThe worktree had uncommitted changes at launch"
    )


def test_describe_escapes_markup_in_git_strings():
    info = BuildInfo(sha="abc1234", title="Map A -> B & C <fast>", branch="a<b", dirty=False)
    assert "<b>Commit:</b> [abc1234] Map A -&gt; B &amp; C &lt;fast&gt;\n" in info.describe()
    assert "<b>Branch:</b> a&lt;b\n" in info.describe()


# -- the build a hello names -----------------------------------------------------

FULL = "0123456789abcdef0123456789abcdef01234567"


def test_ident_is_the_full_commit_and_dirtiness():
    assert BuildInfo("0123456", "t", "main", dirty=False, commit=FULL).ident() == FULL
    assert BuildInfo("0123456", "t", "main", dirty=True, commit=FULL).ident() == FULL + ".dirty"
    # The About chip keeps the short hash.
    assert BuildInfo("0123456", "t", "main", dirty=True, commit=FULL).chip() == "+0123456.dirty"


@pytest.fixture
def stamp(tmp_path, monkeypatch):
    path = tmp_path / "build-stamp"
    monkeypatch.setattr(buildinfo, "STAMP", path)
    monkeypatch.setattr(buildinfo, "_captured", None)
    monkeypatch.setattr(buildinfo, "_stamp", buildinfo._UNREAD)
    return path


def test_no_stamp_is_no_build(stamp):
    assert buildinfo.stamped() is None
    assert buildinfo.own_build() is None


@pytest.mark.parametrize("text", [FULL, FULL + ".dirty", "a" * 64, FULL + "\n"])
def test_a_stamp_of_the_right_shape_is_the_installs_build(stamp, text):
    stamp.write_text(text)
    assert buildinfo.stamped() == text.strip()
    assert buildinfo.own_build() == text.strip()


@pytest.mark.parametrize("text", ["0123456", FULL.upper(), FULL + ".modified", "<b>x</b>", "", FULL * 4])
def test_a_stamp_of_another_shape_is_dropped(stamp, text):
    stamp.write_text(text)
    assert buildinfo.stamped() is None


def test_the_stamp_is_read_once_per_process(stamp):
    """A reinstall rewrites the stamp under a running window, which still
    runs the build it was loaded from."""
    stamp.write_text(FULL)
    assert buildinfo.own_build() == FULL
    stamp.write_text("f" * 40)
    assert buildinfo.own_build() == FULL


def test_a_directory_inside_another_repository_is_no_checkout(repo):
    inner = repo / "site-packages"
    inner.mkdir()
    assert _read(inner) is None


def test_the_checkouts_build_wins_over_a_stamp(stamp, monkeypatch):
    stamp.write_text("f" * 40)
    monkeypatch.setattr(buildinfo, "_captured", BuildInfo("0123456", "t", "main", dirty=False, commit=FULL))
    assert buildinfo.own_build() == FULL


def test_short_cuts_the_hash_and_keeps_dirty():
    assert buildinfo.short(FULL) == "012345678"
    assert buildinfo.short(FULL + ".dirty") == "012345678.dirty"
