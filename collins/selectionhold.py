# Original to the ghackett fork of agent-session-manager
# (https://github.com/r4nd3l/agent-session-manager, GPL-3.0): this file has no
# upstream version, so it carries no modification notice. Licensed GPL-3.0
# with the rest of the project.

"""Output waits while text is being selected with the mouse, GTK-free.

VTE 0.84 drops a selection still being dragged on any `feed()`, whatever is
in it: another row, the same text again, a window title. (Output read from a
child of its own does not do this; measured.) A client's terminal has no
child, so a busy agent, which moves a counter every second, ended every drag
a moment after it began. A finished selection lives through a feed as long
as its own text stays.

So from the primary button's press to its release the frames are kept, and
fed in order after it. Only for a drag that is VTE's: with mouse tracking on
and no Shift the press goes to the program, which needs its repaints to show
a selection of its own. VTE says so itself, by committing a mouse report for
the press.

`SelectionHold` is the state; `ptyclient.ClientTerminal` owns the widget.
"""

from __future__ import annotations

# Past this much kept output the selection is given up: the service was told
# the frames arrived, so its own bound no longer covers them.
HOLD_MAX_BYTES = 4 * 1024 * 1024
_MOUSE_REPORTS = (b"\x1b[<", b"\x1b[M")


class SelectionHold:
    """`press`, `commit` and `release` say what the mouse did; `take` is asked
    with every frame. After anything that returns True, feed `drain()`."""

    def __init__(self) -> None:
        self.held = False
        self.presses = 0  # which drag this is: a drain put off for one must not end the next
        self._frames: list[tuple[bytes, int]] = []
        self._size = 0

    def press(self) -> None:
        self.held = True
        self.presses += 1

    def commit(self, data: bytes) -> bool:
        """VTE committed *data*. True when that ends the hold: the press was
        reported to the program, so the drag is the program's."""
        if not self.held or not data.startswith(_MOUSE_REPORTS):
            return False
        return self.release()

    def release(self) -> bool:
        """The drag is over. True when there are frames to feed."""
        self.held = False
        return bool(self._frames)

    def take(self, data: bytes, flags: int) -> bool:
        """Whether the frame is kept. A False can come with frames kept before
        it: feed `drain()` first."""
        if not self.held:
            return False
        if self._size + len(data) > HOLD_MAX_BYTES:
            self.held = False
            return False
        self._frames.append((data, flags))
        self._size += len(data)
        return True

    def drain(self) -> list[tuple[bytes, int]]:
        """The kept frames, oldest first, and the hold is over."""
        frames, self._frames = self._frames, []
        self._size = 0
        self.held = False
        return frames
