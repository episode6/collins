# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""A QR code as rows of modules, and as terminal text (mobile-web spec §3.10).

GTK-free. The encoding is the vendored `qrcodegen`; this module only shapes its
result: the rows the `web.pair` reply carries and the half-block text
`collins-service --web-pair` prints.
"""

from __future__ import annotations

from collections.abc import Sequence

from collins.qrcodegen import QrCode, QrSegment

QUIET_ZONE = 4  # light modules on every side, the width the QR standard asks for

# (top module dark, bottom module dark) -> the character showing both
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


def half_blocks(rows: Sequence[str]) -> str:
    """`matrix` rows as text, two module rows per line, with no trailing newline.

    A dark module is drawn in the terminal's foreground and a light one is left
    blank (no ANSI colours), so it reads black on white on a light background
    and inverted on a dark one. An odd last row is paired with a light one.
    """
    lines = []
    for i in range(0, len(rows), 2):
        top = rows[i]
        bottom = rows[i + 1] if i + 1 < len(rows) else "0" * len(top)
        lines.append("".join(_HALF_BLOCKS[t == "1", b == "1"] for t, b in zip(top, bottom, strict=True)))
    return "\n".join(lines)
