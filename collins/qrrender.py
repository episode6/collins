# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""A QR code as rows of modules, and as terminal text (mobile-web spec §3.10).

GTK-free. The encoding is the vendored `qrcodegen`; this module only shapes its
result: the rows the `web.pair` reply carries, and the terminal text of them
that `collins-service --web-pair` is to print (§3.10, "The QR code in a
terminal"). A phone does not read an inverted code, so the text either names
its colours (`ansi_blocks`) or is drawn for one background (`half_blocks`).
"""

from __future__ import annotations

from collections.abc import Sequence

from collins.qrcodegen import QrCode, QrSegment

QUIET_ZONE = 4  # light modules on every side, the width the QR standard asks for

# Black on white out of the 256-colour cube, which no theme remaps, and the reset.
_BLACK_ON_WHITE = "\x1b[38;5;16;48;5;231m"
_RESET = "\x1b[0m"

# (top half inked, bottom half inked) -> the character showing both
_HALF_BLOCKS = {(False, False): " ", (True, False): "▀", (False, True): "▄", (True, True): "█"}


def matrix(text: str) -> list[str]:
    """The QR code of `text` at error-correction level M, quiet zone included.

    One string per module row, "1" dark and "0" light, all as long as the list.
    Raises ValueError when the text fits no QR code.
    """
    # boostecl off: the level stays M even where a higher one would fit.
    code = QrCode.encode_segments(QrSegment.make_segments(text), QrCode.Ecc.MEDIUM, boostecl=False)
    side = range(-QUIET_ZONE, code.get_size() + QUIET_ZONE)
    # get_module() answers light for anything outside the symbol.
    return ["".join("1" if code.get_module(x, y) else "0" for x in side) for y in side]


def half_blocks(rows: Sequence[str], *, invert: bool = False) -> str:
    """`matrix` rows as text, two module rows per line, with no trailing newline.

    No escapes, so which modules are inked (drawn in the terminal's foreground)
    decides which background it is right on: dark ones by default, for a light
    background; with `invert` the light ones, quiet zone included, for a dark
    background. An odd last row is paired with a light one.
    """
    lines = []
    for i in range(0, len(rows), 2):
        top = rows[i]
        bottom = rows[i + 1] if i + 1 < len(rows) else "0" * len(top)
        lines.append(
            "".join(
                _HALF_BLOCKS[(t == "1") != invert, (b == "1") != invert]
                for t, b in zip(top, bottom, strict=True)
            )
        )
    return "\n".join(lines)


def ansi_blocks(rows: Sequence[str]) -> str:
    """`half_blocks(rows)` in black on white, whatever the terminal's theme.

    Every line sets the colours and resets them at its end, so the white never
    runs past the code. No trailing newline.
    """
    return "\n".join(f"{_BLACK_ON_WHITE}{line}{_RESET}" for line in half_blocks(rows).split("\n"))
