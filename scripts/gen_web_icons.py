#!/usr/bin/env python3
"""Write collins/webicons.py: the app icon as the PNGs a phone's home screen takes.

A home screen wants a PNG (an iPhone takes no SVG at all), and the service has no
image library to make one with. The files are kept as text in a module, as the web
interface's style sheet is, because the collins-service packages ship modules and
no icons: those are the window's package's.

Run it after a change to data/icons/com.episode6.Collins.svg. It needs GdkPixbuf
with an SVG loader.

Usage: python3 scripts/gen_web_icons.py
"""

from __future__ import annotations

import base64
import textwrap
from pathlib import Path

import gi

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf

ROOT = Path(__file__).resolve().parent.parent
SOURCE = ROOT / "data" / "icons" / "com.episode6.Collins.svg"
TARGET = ROOT / "collins" / "webicons.py"

HEADER = '''\
# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The app icon as PNGs, for the web interface's page on a phone's home screen.

Written by scripts/gen_web_icons.py from data/icons/com.episode6.Collins.svg: change
that and run it again. Text in a module, since the collins-service packages ship no
icon files.
"""

from __future__ import annotations

from base64 import b64decode
'''


def replaced(svg: str, old: str, new: str) -> str:
    if svg.count(old) != 1:
        raise SystemExit(f"error: {SOURCE} no longer has exactly one {old!r}: update this script")
    return svg.replace(old, new)


def png(svg: str, size: int) -> bytes:
    loader = GdkPixbuf.PixbufLoader.new_with_type("svg")
    loader.set_size(size, size)
    loader.write(svg.encode())
    loader.close()
    ok, data = loader.get_pixbuf().save_to_bufferv("png", ["compression"], ["9"])
    if not ok:
        raise SystemExit("error: no PNG was written")
    return bytes(data)


def constant(name: str, comment: str, data: bytes) -> str:
    lines = "\n".join(f'    "{line}"' for line in textwrap.wrap(base64.b64encode(data).decode(), 100))
    return f"\n# {comment}\n{name} = b64decode(\n{lines}\n)\n"


def main() -> None:
    svg = SOURCE.read_text(encoding="utf-8")
    # The tile starts 8 in from each edge; its border is 1 more.
    tile = replaced(svg, 'viewBox="0 0 128 128"', 'viewBox="7 7 114 114"')
    # An iPhone rounds the corners itself, and paints what is transparent black.
    square = replaced(svg, 'viewBox="0 0 128 128"', 'viewBox="8 8 112 112"')
    square = replaced(square, 'rx="26" fill="#262320"', 'fill="#262320"')
    square = replaced(square, 'stroke-width="2" opacity="0.6"', 'stroke-width="0" opacity="0"')
    # A launcher cuts a maskable icon to its own shape, and keeps a circle of 80% of
    # its width: the tile's colour to every edge, and the glass within the circle.
    mask = replaced(svg, 'viewBox="0 0 128 128"', 'viewBox="-4 -4 136 136"')
    mask = replaced(
        mask,
        '<rect x="8" y="8" width="112" height="112" rx="26" fill="#262320"/>',
        '<rect x="-4" y="-4" width="136" height="136" fill="#262320"/>',
    )
    mask = replaced(mask, 'stroke-width="2" opacity="0.6"', 'stroke-width="0" opacity="0"')
    TARGET.write_text(
        HEADER
        + constant("ICON_192", "The tile with its round corners, 192 x 192: Android's.", png(tile, 192))
        + constant("ICON_512", "The same, 512 x 512: an installed page's splash screen.", png(tile, 512))
        + constant("MASKABLE_512", "To be cut to a launcher's shape, 512 x 512.", png(mask, 512))
        + constant("TOUCH_ICON_180", "Square and opaque, 180 x 180: an iPhone's.", png(square, 180)),
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
