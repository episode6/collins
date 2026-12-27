# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The project icons the web interface's pages show: each project's
`project-icon.svg`, held in memory.

A page is made on the main loop of the process that owns every pty, where no
file is read. So the files are read on a thread (`blobs.read_icon`, which has
the gate of `projecticons`), and a page shows what is held by then: `look` asks
for the folders a page lists, `held` answers at once. The first page after a
start may therefore come before its icons, which is why the listener looks as
it starts and the pairing page as it is shown.

An icon has a `version`, a hash of its bytes, which its address carries: a
browser keeps the picture for good and asks again only for another.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from . import blobs

log = logging.getLogger(__name__)

LOOK_S = 30.0  # a folder is read again this long after it was
# The folders remembered, and the most read at once. With more projects than
# this the oldest are forgotten at each landing and read again by the page that
# lists them, which shows the picture of their kind meanwhile.
ROOTS_MAX = 256
# A thread that has not landed by then is given up on: a folder on a mount that
# hangs (a stale NFS, a dead FUSE) would otherwise stop every icon for good.
GIVE_UP_S = 60.0


@dataclass(frozen=True)
class Icon:
    data: bytes
    version: str


def _read(root: str) -> Icon | None:
    found = blobs.read_icon(root)
    if found is None:
        return None
    return Icon(found[0], hashlib.sha256(found[0]).hexdigest()[:16])


class Shelf:
    """*run(work, landed)* runs `work` on a thread and `landed` with its answer
    on the main loop; every method here is the main loop's."""

    def __init__(
        self,
        run: Callable[[Callable, Callable], None],
        clock: Callable[[], float],
        read: Callable[[str], Icon | None] = _read,
    ) -> None:
        self._run = run
        self._clock = clock
        self._read = read
        # folder -> when it was read, and what was there
        self._seen: dict[str, tuple[float, Icon | None]] = {}
        self._wanted: set[str] = set()
        self._reading: set[str] = set()  # on the thread now
        self._began = 0.0  # when that thread started
        self._batch = 0  # which thread's landing counts

    def held(self, root: str) -> Icon | None:
        """The icon of the project in *root* as last read; None for none, and
        for a folder not read yet."""
        seen = self._seen.get(root)
        return seen[1] if seen else None

    def look(self, roots: Iterable[str]) -> None:
        """Read the icons of *roots* that were not read lately, on one thread
        at a time."""
        now = self._clock()
        for root in roots:
            seen = self._seen.get(root)
            due = seen is None or now - seen[0] >= LOOK_S
            if root and due and root not in self._reading:
                self._wanted.add(root)
        if self._reading and now - self._began >= GIVE_UP_S:
            log.warning("web interface: reading project icons took too long, and is given up on")
            # Not read again at once: the folder that hangs would take the next thread too.
            for root in self._reading:
                self._seen.setdefault(root, (now, None))
            self._wanted -= self._reading
            self._reading = set()
        self._start()

    def _start(self) -> None:
        if self._reading or not self._wanted:
            return
        batch = sorted(self._wanted)[:ROOTS_MAX]
        self._wanted.difference_update(batch)
        self._reading = set(batch)
        self._began = self._clock()
        self._batch += 1
        mine = self._batch

        def work() -> dict[str, Icon | None]:
            found = {}
            for root in batch:
                try:
                    found[root] = self._read(root)
                except Exception:  # a file of a repository's: nothing of it may end the thread
                    log.exception("web interface: a project icon could not be read")
                    found[root] = None
            return found

        try:
            self._run(work, lambda found: self._landed(mine, found))
        except Exception:
            self._reading = set()
            log.exception("web interface: the project icons are not read")

    def _landed(self, batch: int, found: dict[str, Icon | None]) -> None:
        if batch != self._batch or not self._reading:
            return  # given up on, and whatever it read is old
        self._reading = set()
        now = self._clock()
        for root, icon in found.items():
            self._seen.pop(root, None)  # the newest last
            self._seen[root] = (now, icon)
        while len(self._seen) > ROOTS_MAX:
            del self._seen[next(iter(self._seen))]
        self._start()
