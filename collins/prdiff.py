# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""A pull request's changed files as the native diff view's model.

The PR page's Files view draws through `diffview.DiffView` in its review
shape — the git page's renderer, read-only — so the files `prdetail`
fetched (`PrFile`: a path, gh's counts, and the file's stanza of `gh pr
diff`, or None) have to become `diffmodel.File`s. GTK-free, so the
mapping is unit-tested.

The rules:

- A stanza is parsed with `diffmodel.parse`. One that arrives without its
  ``diff --git`` header (bare hunks) gets one written for its path, so the
  parser takes it; a stanza that still parses to nothing stands in as a
  placeholder.
- A file with no patch at all (binary, a diff over `prdetail`'s cap, a
  failed diff call) is a `KIND_TOO_LARGE` placeholder carrying gh's counts
  — the header and the badge alone, as the old stat-only row was. Binary
  stanzas parse as `KIND_BINARY` themselves.
- The file keeps the PR's path (gh's files list is what the navigation
  list and the review threads are keyed by), and two files with one key —
  never in a real diff — keep the first.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable
from dataclasses import replace

from . import diffmodel, prdetail


def diff_files(files: Iterable[prdetail.PrFile]) -> list[diffmodel.File]:
    """*files* as `diffmodel.File`s, in the PR's order (see the module)."""
    out: list[diffmodel.File] = []
    seen: set[tuple[str | None, str]] = set()
    for pr_file in files:
        file = diff_file(pr_file)
        key = (file.previous_path, file.path)
        if key in seen:
            continue
        seen.add(key)
        out.append(file)
    return out


def diff_file(pr_file: prdetail.PrFile) -> diffmodel.File:
    """One `PrFile` as a `diffmodel.File` (see the module)."""
    patch = pr_file.patch
    if patch:
        if not patch.startswith("diff --git "):
            patch = _with_header(pr_file.path, patch, pr_file.change_type)
        parsed = diffmodel.parse(patch)
        if parsed:
            file = parsed[0]
            if file.path != pr_file.path:
                file = replace(file, path=pr_file.path)
            return file
    return placeholder(pr_file)


def placeholder(pr_file: prdetail.PrFile) -> diffmodel.File:
    """The stat-only stand-in: no hunks, gh's counts, KIND_TOO_LARGE."""
    return diffmodel.File(
        path=pr_file.path,
        previous_path=None,
        kind=diffmodel.KIND_TOO_LARGE,
        old_mode=None,
        new_mode=None,
        similarity=None,
        untracked=False,
        hunks=(),
        additions=max(0, pr_file.additions),
        deletions=max(0, pr_file.deletions),
        patch="",
        patch_hash=hashlib.sha1(b"").hexdigest(),
    )


def _with_header(path: str, body: str, change_type: str = "") -> str:
    """*body* (bare hunks) under a ``diff --git`` header for *path*, its
    ``---`` / ``+++`` sides following gh's change type."""
    change_type = change_type.upper()
    old = "/dev/null" if change_type == "ADDED" else f"a/{path}"
    new = "/dev/null" if change_type == "REMOVED" else f"b/{path}"
    head = f"diff --git a/{path} b/{path}\n--- {old}\n+++ {new}\n"
    return head + body
