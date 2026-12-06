# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""What source the running debug build came from.

The debug build runs straight out of a git checkout, so "which build is
this?" is really a question about that checkout: the commit, the branch, and
whether the tree had uncommitted changes. The answer is captured once at
startup — dirtiness especially is a statement about launch time, since the
checkout keeps changing under a long-lived instance — and the About dialog
shows whatever was captured.

An installed copy has no checkout to ask, so `scripts/install-service.sh`
(a pipx install of whatever is checked out, for a box reached with
*Connect to…*) writes the commit into the package as `build-stamp`
(`stamped`). Either answer is the build a service names in its hello and a
window compares with its own (`own_build`, `versionmismatch`).

Everything here is best-effort. A missing git, a checkout that isn't a
repository (an installed package), or a slow answer all degrade to "no build
info", never to an error: this is a developer convenience, not a feature the
app depends on.
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
from dataclasses import dataclass
from html import escape
from pathlib import Path

from . import gitinfo

log = logging.getLogger(__name__)

# Startup runs this synchronously, so the budget matches gitinfo's: long
# enough for `git log`/`git status` in any repository worth working in,
# short enough that launch never visibly stalls on it.
_TIMEOUT_S = 2.0

# The checkout the running code was imported from: this file lives at
# <repo>/collins/buildinfo.py.
_SOURCE_ROOT = Path(__file__).resolve().parent.parent

# The commit `scripts/install-service.sh` stamps into the package it
# installs (package data; gitignored, and removed from the checkout once
# pipx has copied it): a full hash, with `.dirty` for a tree that had
# changes. Untrusted as any file is: read bounded, kept only if it fits.
STAMP = Path(__file__).resolve().parent / "build-stamp"
_STAMP_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})(?:\.dirty)?$")


@dataclass(frozen=True)
class BuildInfo:
    """The source checkout's git state, as captured at startup."""

    sha: str  # short commit hash
    title: str  # the commit's subject line
    branch: str | None  # None on a detached HEAD
    dirty: bool  # uncommitted changes at launch (staged, unstaged or untracked)
    commit: str = ""  # the full hash (short ones differ in length between clones)

    def ident(self) -> str:
        """The full commit, with ``.dirty`` for a tree that had changes at
        launch: the build a debug service names in its hello's `build` and
        the window compares (`versionmismatch`). The format a stamp has."""
        return (self.commit or self.sha) + (".dirty" if self.dirty else "")

    def chip(self) -> str:
        """Build-metadata suffix for the About dialog's version chip — the
        part of the story that fits on the dialog's front page."""
        return f"+{self.sha}" + (".dirty" if self.dirty else "")

    def describe(self) -> str:
        """The About-dialog paragraph, as Pango markup (AdwAboutDialog parses
        its comments as markup, so the git-sourced strings are escaped).
        Deliberately not translated: it only ever appears in the debug build,
        for whoever is developing Collins."""
        state = (
            "The worktree had uncommitted changes at launch"
            if self.dirty
            else "The worktree was clean at launch"
        )
        return (
            f"<b>Commit:</b> [{escape(self.sha, quote=False)}] "
            f"{escape(self.title, quote=False)}\n"
            f"<b>Branch:</b> {escape(self.branch or '(detached HEAD)', quote=False)}\n"
            f"\n{state}"
        )


_captured: BuildInfo | None = None


def capture() -> None:
    """Record the source checkout's git state; called once at startup."""
    global _captured
    _captured = _read(_SOURCE_ROOT)


def captured() -> BuildInfo | None:
    """Whatever `capture` recorded, or None when it found no repository."""
    return _captured


# The stamp as this process first read it: a reinstall rewrites the file
# under a running window, which still runs the build it was loaded from.
_UNREAD = object()
_stamp: object = _UNREAD


def stamped() -> str | None:
    """The build `install-service.sh` stamped into this install, or None
    (no stamp, as in every package but that script's, or one that does
    not have the stamp's shape). Read once per process (`_stamp`)."""
    global _stamp
    if _stamp is _UNREAD:
        _stamp = _read_stamp()
    return _stamp  # type: ignore[return-value]


def _read_stamp() -> str | None:
    try:
        with open(STAMP, "rb") as handle:
            text = handle.read(128).decode("ascii", "replace").strip()
    except OSError:
        return None
    return text if _STAMP_RE.fullmatch(text) else None


def own_build() -> str | None:
    """This process's build, for the hello's `build` and the window's
    comparison: the checkout's, as `capture` read it (a debug instance),
    else the install's stamp, else None (a package, which names none)."""
    info = _captured
    if info is not None:
        return info.ident()
    return stamped()


def short(build: str) -> str:
    """A build as the banner shows it: the hash cut to nine characters,
    its ``.dirty`` kept."""
    commit, dot, rest = build.partition(".")
    return commit[:9] + dot + rest


def _read(root: Path) -> BuildInfo | None:
    # The package's own checkout, never a repository it merely sits in (an
    # install under a home directory kept in git). A worktree's .git is a file.
    if not (root / ".git").exists():
        return None
    git = shutil.which("git")
    if git is None:
        return None
    try:
        result = subprocess.run(
            [git, "--no-optional-locks", "log", "-1", "--format=%H%n%h%n%s"],
            capture_output=True,
            text=True,
            timeout=_TIMEOUT_S,
            cwd=str(root),
        )
    except (OSError, subprocess.SubprocessError) as err:
        log.debug("buildinfo: git log in %s failed: %s", root, err)
        return None
    if result.returncode != 0:
        return None
    commit, _, rest = result.stdout.strip().partition("\n")
    sha, _, title = rest.partition("\n")
    if not sha or not commit:
        return None
    # A branch name read straight off .git/HEAD, and the same dirty question
    # the PR menu asks. On a detached HEAD current_branch echoes back a
    # prefix of the commit hash, which the description already leads with.
    branch = gitinfo.current_branch(root)
    if branch and (branch.startswith(sha) or sha.startswith(branch)):
        branch = None
    return BuildInfo(
        sha=sha,
        title=title,
        branch=branch,
        dirty=gitinfo.has_changes(root),
        commit=commit,
    )
