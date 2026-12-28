#!/usr/bin/env python3
"""Wiring check for PanelDock layout capture/restore — run on a dev machine.

Exercises the GTK side of dock-layout persistence that the unit tests in
tests/test_panellayout.py (validation/prune/migration) and
tests/test_docktree.py (tree mutations) can't reach: building a multi-strip
dock out of real PanelStrips, serializing it with capture_layout, and
rebuilding it into a fresh dock with restore_layout — ordinals, scrollback
routing, home marker, hidden-strip semantics and all. It goes on to the
docking rules the same widgets decide: where `open_page` puts a page, and
what Ctrl+J shows and hides now that it is bound to one terminal rather
than to a strip (`check_panel_terminal`). It ends on the same kind of check
for `close_recent_page`, the walk out through the panel tabs Ctrl+W makes
before it reaches the session tab. Last, on a window that is presented,
where the keyboard is after a terminal nobody asked for came on screen
(`check_quiet_terminal`), after a page came up over the one being typed in
(`check_quiet_front`), after a shell ended (`check_shell_exits`), after a page
opened by itself (`check_quiet_page`) and after everything that moves one
(`check_moves`): GTK moves the focus of a widget that lost its
parent with the next frame, so only a drawn window shows it.

It ends on the saved records themselves (`saved_records`), in a real App on
a service of this check's own with a stand-in `claude`: what a session's
layout and editor state say once its restored pages were closed, once
nothing was touched, after a service that lists no pull requests, and for a
session left before its files have loaded.

This is a script, not a pytest test, on purpose: tests/conftest.py blocks
the GTK-stack namespaces for the whole suite so local runs reproduce CI
(which installs python3-gi only — no gir packages, no display). Testing
widgets for real means running this by hand:

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_panel_layout.py

Up to `saved_records` no other window is ever shown, and the shells are
stand-ins (no VTE spawns, no processes) — only the strip/dock plumbing is
real.
"""

import json
import os
import shutil
import sys
import tempfile
import threading
import time

E2E = tempfile.mkdtemp(prefix="collins-playout-")
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())

# Isolation first, for `saved_records`: every one of these is read at import
# time somewhere below.
os.environ["SHELL"] = "/bin/bash"
os.environ["COLLINS_DEBUG_API"] = "1"
os.environ["COLLINS_APP_ID"] = f"com.episode6.Collins.E2E.{RUN}"
os.environ["COLLINS_PROJECTS_DIR"] = f"{E2E}/projects"
os.environ["COLLINS_CLAUDE_CONFIG"] = f"{E2E}/claude.json"
os.environ["COLLINS_CHATS_DIR"] = f"{E2E}/chats"
os.environ["COLLINS_UPLOADS_DIR"] = f"{E2E}/uploads"
os.environ["COLLINS_PTY_STATE_DIR"] = f"{E2E}/pty"
os.environ["XDG_CONFIG_HOME"] = f"{E2E}/config"
os.environ["XDG_STATE_HOME"] = f"{E2E}/state"
os.environ["XDG_CACHE_HOME"] = f"{E2E}/cache"

REPO = f"{E2E}/repo"
PROJECT = f"{E2E}/projects/" + "".join(c if c.isalnum() else "-" for c in REPO)
A = "11111111-aaaa-4aaa-8aaa-111111111111"
B = "22222222-bbbb-4bbb-8bbb-222222222222"
PULL = "https://github.com/o/r/pull/1"
NOTE = f"{REPO}/note.txt"
OTHER = f"{REPO}/other.txt"

for path in (PROJECT, f"{E2E}/chats", f"{E2E}/bin", f"{E2E}/config/collins", REPO):
    os.makedirs(path, exist_ok=True)
for path, text in ((f"{E2E}/claude.json", "{}"), (NOTE, "one\ntwo\nthree\n"), (OTHER, "other\n")):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
with open(f"{E2E}/config/collins/state.json", "w", encoding="utf-8") as fh:
    json.dump({"settings": {"welcome_seen": True, "gh_welcome_dismissed": True, "title_model": "none"}}, fh)
for minute, sid in enumerate((A, B)):
    with open(f"{PROJECT}/{sid}.jsonl", "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "user", "cwd": REPO, "sessionId": sid,
                             "timestamp": f"2026-12-01T10:0{minute}:00.000Z",
                             "message": {"role": "user", "content": f"session {minute}"}}) + "\n")
# The stand-in shows the CLI's box and leaves on Ctrl+C; nothing here reaches
# the real gh.
_SHIM = r"""#!/usr/bin/env python3
import os, sys, tty
if sys.argv[1:2] == ["agents"]:
    print("[]")
    sys.exit(0)
if "-p" in sys.argv or "--version" in sys.argv or "--help" in sys.argv:
    sys.exit(0)
tty.setraw(0)
sys.stdout.write("\r\x1b[K\u276f\u00a0")
sys.stdout.flush()
while b"\x03" not in (os.read(0, 4096) or b"\x03"):
    pass
"""
for name, text in (("claude", _SHIM), ("gh", "#!/bin/sh\nexit 1\n")):
    with open(f"{E2E}/bin/{name}", "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(f"{E2E}/bin/{name}", 0o755)
os.environ["PATH"] = f"{E2E}/bin:{os.environ['PATH']}"

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import e2e_service  # noqa: E402

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Vte", "3.91")
from e2e_focus import ORDERS, Told, broken_links, frames, landings  # noqa: E402
from e2e_keys import XKeys  # noqa: E402
from gi.repository import Adw, Gdk, GLib, GObject, Gtk  # noqa: E402

Adw.init()

from collins import paneldock, panellayout, panelstrip  # noqa: E402
from collins.paneldock import PanelDock  # noqa: E402
from collins.panelstrip import PanelStrip  # noqa: E402
from collins.prview import PrViewPage  # noqa: E402

PASSED = 0
FAILED = 0


def check(label: str, ok: bool, detail: object = "") -> None:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"  ok  {label}")
    else:
        FAILED += 1
        print(f"FAIL  {label}  {detail}")


class FakeShell(Gtk.Box):
    """A PanelPage of kind shell without the VTE: enough protocol for the
    strip and dock, plus the persistence hooks the real PanelTerminal has."""

    page_kind = "shell"

    __gsignals__ = {
        "shell-exited": (GObject.SignalFlags.RUN_FIRST, None, ()),
        "bell": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(self, number):
        super().__init__()
        self.number = number
        self.hist = 0
        self.restored_text = None

    def page_title(self):
        return f"Terminal {self.number}"

    def page_icon(self):
        return None

    def grab_page_focus(self):
        pass

    def page_busy(self):
        return False

    def apply_settings(self, settings):
        pass

    def open_shell(self, cwd, restore_text=None):
        self.restored_text = restore_text

    def capture_contents(self):
        return f"scrollback-{self.hist}"

    def clear(self):
        pass

    def page_state(self):
        return {"kind": "shell", "hist": self.hist}


class FakePage(FakeShell):
    """The same stand-in, docked as a page rather than a shell — what
    `open_page` puts in a strip (a PR view, the attachments list)."""

    page_kind = "page"


class FakeTerminal(Gtk.Label):
    """The agent terminal at a width of our choosing: nothing is ever shown
    in this script, so no widget here is allocated. `open_page` asks the
    terminal how wide it is (see PanelDock._split_is_free), and get_width is
    a plain method a Python subclass can answer for."""

    def __init__(self, width=0):
        super().__init__(label="agent")
        self._width = width

    def get_width(self):
        return self._width


_WINDOWS = []  # keep roots alive for the run


def make_dock(home="bottom", terminal=None) -> PanelDock:
    """A dock wired the way TerminalTab wires the real one: strips spawn
    FakeShells numbered and ordinal'd by the dock."""
    terminal = terminal if terminal is not None else Gtk.Label(label="agent")
    dock = PanelDock(terminal, None, home)

    def make_shell(sandboxed=False, reach=False):
        # The strip always passes the keyword (panelstrip.PanelStrip); these
        # fakes are never the sandboxed kind.
        shell = FakeShell(dock.next_shell_number())
        shell.hist = dock.next_hist_ordinal()
        return shell

    def factory():
        strip = PanelStrip(shell_factory=make_shell)
        strip.set_cwd_lookup(lambda: None)
        return strip

    dock._strip_factory = factory
    window = Gtk.Window()
    window.set_child(dock)
    _WINDOWS.append(window)
    return dock


def drain() -> None:
    ctx = GLib.MainContext.default()
    while ctx.pending():
        ctx.iteration(False)


def split_layout():
    """A dock with the home strip below the terminal (2 shells, one moved
    to a satellite right of the terminal), and its captured layout."""
    dock = make_dock()
    dock.show_panel_terminal()
    home = dock.strips()[0]
    second = home.new_shell()
    drain()
    dock.split_move(home, second, dock._terminal, "right")
    drain()
    check("split produced two strips", len(dock.strips()) == 2, dock.strips())
    return dock, dock.capture_layout()


def shape(node):
    """Structure fingerprint, ignoring sizes (nothing allocates headlessly)."""
    if "terminal" in node:
        return "terminal"
    if "strip" in node:
        strip = node["strip"]
        return (
            "strip",
            strip["open"],
            strip["home"],
            tuple((page["kind"], page["hist"]) for page in strip["pages"]),
        )
    return ("split", node["split"], node["managed"], shape(node["a"]), shape(node["b"]))


def check_close_recent() -> None:
    """Ctrl+W's first stop: `close_recent_page` walks out through the panel
    tabs one press at a time and only then answers False, which is the
    window's cue to close the session tab itself (win.close-tab)."""
    print("close-recent:")
    dock = make_dock()
    dock.show_panel_terminal()
    home = dock.strips()[0]
    second = home.new_shell()
    drain()
    dock.split_move(home, second, dock._terminal, "right")
    drain()
    closed = dock.close_recent_page()
    drain()
    check(
        "closes the last-touched tab, leaving the other",
        closed and second not in dock.pages() and len(dock.pages()) == 1,
        dock.pages(),
    )
    closed = dock.close_recent_page()
    drain()
    check("the next press takes the tab behind it", closed and dock.pages() == [], dock.pages())
    check("an emptied dock keeps no strips", dock.strips() == [], dock.strips())
    check("nothing on show answers False", dock.close_recent_page() is False)

    hidden = make_dock()
    hidden.show_panel_terminal()
    drain()
    hidden.hide_panel_terminal()
    drain()
    check(
        "a hidden home strip is not closed unseen",
        hidden.close_recent_page() is False and len(hidden.pages()) == 1,
        hidden.pages(),
    )

    maxed = make_dock()
    maxed.show_panel_terminal()
    drain()
    strip = maxed.strips()[0]
    maxed.maximize_page(strip, strip.selected_page_widget())
    drain()
    closed = maxed.close_recent_page()
    drain()
    check(
        "a maximized page comes down and closes",
        closed and maxed.maximized_page is None and maxed.pages() == [],
        (maxed.maximized_page, maxed.pages()),
    )


def open_page_dock(width: int, max_width: int, seed: int = 400, home="bottom") -> PanelDock:
    """A dock whose terminal is *width* px across and stops growing at
    *max_width*, with *seed* px as the app-wide size for docked-page strips
    (0 = never sized, so a new strip opens at the default fraction)."""
    dock = make_dock(home=home, terminal=FakeTerminal(width))
    dock.apply_settings({"terminal_max_width": max_width})
    dock.set_size_lookup(lambda _scope, _mode, s=seed: s)
    return dock


def check_open_page_splits() -> None:
    """open_page's join-don't-split rule yielding to spare width: past the
    maximum terminal width the terminal is sitting on gutter it will never
    use, so a second page opens in a column of its own rather than as
    another tab in the first one's strip."""
    print("open-page splits:")
    wide = open_page_dock(2400, 1200)  # 1200 px of gutter, 408 of it needed
    wide.open_page(FakePage(1))
    drain()
    second = FakePage(2)
    wide.open_page(second)
    drain()
    check(
        "a terminal past its maximum gives the second page a column",
        len(wide.strips()) == 2,
        wide.strips(),
    )
    check(
        "the new column lands beside the terminal",
        wide._strip_past_terminal("h") is wide._strip_of(second),
    )

    tight = open_page_dock(1400, 1200)  # 200 px of gutter: not enough
    tight.open_page(FakePage(1))
    drain()
    tight.open_page(FakePage(2))
    drain()
    check(
        "a terminal with no room to spare takes the tab",
        len(tight.strips()) == 1 and tight.strips()[0].page_count == 2,
        tight.strips(),
    )

    unlimited = open_page_dock(4000, 0)  # no maximum: the terminal uses it all
    unlimited.open_page(FakePage(1))
    drain()
    unlimited.open_page(FakePage(2))
    drain()
    check(
        "no maximum width means no free room",
        len(unlimited.strips()) == 1 and unlimited.strips()[0].page_count == 2,
        unlimited.strips(),
    )

    # Nothing ever sized: the column opens at the default fraction of the
    # terminal, which is what has to fit in the gutter.
    unsized = open_page_dock(2400, 1200, seed=0)
    unsized.open_page(FakePage(1))
    drain()
    unsized.open_page(FakePage(2))
    drain()
    check(
        "an unsized column is measured at its real width",
        len(unsized.strips()) == 2,
        unsized.strips(),
    )
    unsized_tight = open_page_dock(1800, 1200, seed=0)
    unsized_tight.open_page(FakePage(1))
    drain()
    unsized_tight.open_page(FakePage(2))
    drain()
    check(
        "...and refused when that width won't fit",
        len(unsized_tight.strips()) == 1 and unsized_tight.strips()[0].page_count == 2,
        unsized_tight.strips(),
    )

    # A right-docked home strip is a strip on that axis like any other: with
    # room to spare the page takes its own column rather than a seat in the
    # shells' tab row, and the panel Ctrl+J toggles is left as it was — same
    # pages, same home role, same divider against the terminal.
    right_home = open_page_dock(2400, 1200, home="right")
    right_home.show_panel_terminal()
    drain()
    home_strip = right_home._home_strip
    page = FakePage(1)
    right_home.open_page(page)
    drain()
    check(
        "a right-docked panel isn't joined when there's room beside it",
        len(right_home.strips()) == 2 and right_home._strip_of(page) is not home_strip,
        right_home.strips(),
    )
    check(
        "...and keeps its shells, its home role and its divider",
        right_home._home_strip is home_strip
        and len(home_strip.shell_pages()) == 1
        and right_home._home_rec() is not None,
        (right_home._home_strip, home_strip.shell_pages()),
    )
    tight_home = open_page_dock(1400, 1200, home="right")
    tight_home.show_panel_terminal()
    drain()
    tight_home.open_page(FakePage(1))
    drain()
    check(
        "with no room it joins the panel as before",
        len(tight_home.strips()) == 1 and tight_home.strips()[0] is tight_home._home_strip,
        tight_home.strips(),
    )

    below = open_page_dock(2400, 1200)
    below.open_page(FakePage(1), side="below")
    drain()
    below.open_page(FakePage(2), side="below")
    drain()
    check(
        "spare width doesn't split the bottom axis",
        len(below.strips()) == 1 and below.strips()[0].page_count == 2,
        below.strips(),
    )


class PrPage(FakePage):
    """A page that opens beside its own kind, as the PR view does."""

    page_kind = "pr"
    joins_own_kind = True


def check_joins_own_kind() -> None:
    """A PR page opens as a tab beside the PR page already docked, spare
    width or not, wherever that one is; the first one opens as any page."""
    print("joins-own-kind:")
    check("the real PR page asks for it", PrViewPage.joins_own_kind and PrViewPage.page_kind == "pr")
    wide = open_page_dock(2400, 1200)
    wide.open_page(FakePage(1))
    drain()
    first = PrPage(2)
    wide.open_page(first)
    drain()
    check("the first PR still gets the free column", len(wide.strips()) == 2, wide.strips())
    other = FakePage(3)
    wide.open_page(other)
    drain()
    columns = len(wide.strips())
    second = PrPage(4)
    wide.open_page(second, focus=False)
    drain()
    check(
        "the second joins it, past a nearer strip and spare width",
        len(wide.strips()) == columns
        and wide._strip_of(second) is wide._strip_of(first)
        and wide._strip_of(other) is not wide._strip_of(first),
        wide.strips(),
    )
    # Two strips with a PR each: the last touched one takes the next.
    wide.split_move(wide._strip_of(second), second, wide._terminal, "below")
    drain()
    for number, touched in enumerate((first, second), 5):
        wide._strip_of(touched).select_widget(touched)
        wide._set_recent(touched)
        page = PrPage(number)
        wide.open_page(page)
        drain()
        check(
            "with two PR strips, the last touched one is joined",
            wide._strip_of(page) is wide._strip_of(touched),
            wide.strips(),
        )

    maxed = open_page_dock(2400, 1200)
    first = PrPage(1)
    maxed.open_page(first)
    drain()
    maxed.maximize_page(maxed._strip_of(first), first)
    drain()
    second = PrPage(2)
    maxed.open_page(second)
    drain()
    check(
        "a maximized PR page comes down and is joined",
        maxed.maximized_page is None
        and len(maxed.strips()) == 1
        and maxed._strip_of(second) is maxed._strip_of(first),
        maxed.strips(),
    )


class FlooredPage(FakePage):
    """A page that declares a column floor, as the PR view does: the dock
    opens it at up to twice this when the terminal's gutter can pay for it."""

    column_floor = 320


def check_column_floor() -> None:
    """A page with a column floor opens at twice it when the gutter covers
    the double, at the whole gutter when that covers the floor but not the
    double, and falls back to the ordinary seed (and so the join-don't-split
    rule) when the gutter is thinner than the floor."""
    print("column floor:")

    def floored_dock(width: int):
        dock = open_page_dock(width, 1200, seed=0)
        dock.open_page(FakePage(1))
        drain()
        page = FlooredPage(2)
        dock.open_page(page)
        drain()
        return dock, page

    def floor_of(dock, page) -> int:
        strip = dock._strip_of(page)
        rec = next(r for r in dock._panes.values() if r.managed is strip)
        return rec.sizer._floor("right", dock._terminal.get_width())

    # 1900 px: the 38% fraction (722) would squeeze the terminal, but the
    # doubled floor (640) leaves it exactly its 1200 and more.
    dock, page = floored_dock(1900)
    check("the double fits, so the page gets a column", len(dock.strips()) == 2, dock.strips())
    check("...seeded at twice the floor", floor_of(dock, page) == 640, floor_of(dock, page))

    # 1700 px: 492 spare — between one floor and two: the whole gutter.
    dock, page = floored_dock(1700)
    check("a gutter between 1x and 2x still earns a column", len(dock.strips()) == 2, dock.strips())
    check("...seeded at the whole gutter", floor_of(dock, page) == 492, floor_of(dock, page))

    # 1500 px: 292 spare, under one floor — no floor, the fraction, no room.
    dock, page = floored_dock(1500)
    check(
        "a gutter under the floor falls back to joining",
        len(dock.strips()) == 1 and dock.strips()[0].page_count == 2,
        dock.strips(),
    )

    # A page without a floor in the same column adds nothing to it.
    dock, page = floored_dock(1900)
    plain = FakePage(3)
    dock._strip_of(page).add_page(plain)
    check("a plain page beside it leaves the floor alone", floor_of(dock, page) == 640)
    dock2 = open_page_dock(1900, 1200, seed=0)
    dock2.open_page(FakePage(1))
    drain()
    strip = dock2._strip_of(dock2.pages()[0])
    rec = next(r for r in dock2._panes.values() if r.managed is strip)
    check("a column of floorless pages has no floor", rec.sizer._floor("right", 1900) == 0)


def check_panel_terminal() -> None:
    """Ctrl+J is bound to one terminal, not to a strip: it opens its own
    rather than moving into somebody else's panel, and takes only that page
    off screen again — see PanelDock.show_panel_terminal."""
    print("panel terminal (Ctrl+J):")
    docked = open_page_dock(1400, 1200, home="right")  # 200 px of gutter: none free
    pr = FakePage(1)
    docked.open_page(pr)
    drain()
    docked.show_panel_terminal()
    drain()
    shell = docked.panel_terminal
    row = docked._strip_of(pr)
    check(
        "no width for a column: the shell takes a seat in the docked row",
        shell is not None and len(docked.strips()) == 1 and docked._strip_of(shell) is row,
        docked.strips(),
    )
    check(
        "...selected, so Ctrl+J shows what it opened",
        docked.panel_terminal_showing and row.selected_page_widget() is shell,
    )
    check("the row is joined, not adopted as home", docked._home_strip is not row)
    docked.hide_panel_terminal()
    drain()
    check(
        "hiding it stows the terminal and leaves the PR page up",
        not docked.panel_terminal_showing
        and row.get_visible()
        and pr in row.pages()
        and shell not in row.pages(),
        row.pages(),
    )
    docked.show_panel_terminal()
    drain()
    check(
        "and it comes back to its seat",
        docked.panel_terminal_showing and row.pages() == [pr, shell],
        row.pages(),
    )

    stacked = open_page_dock(1400, 1200, home="right")  # none free, edge split in two
    top_page, bottom_page = FakePage(1), FakePage(2)
    stacked.open_page(top_page)
    drain()
    stacked.open_page(bottom_page)  # joins the same row (no free width)
    drain()
    row = stacked._strip_of(top_page)
    stacked.split_move(row, bottom_page, row, "below")
    drain()
    stacked.show_panel_terminal()
    drain()
    check(
        "an edge split into strips seats the shell in the topmost",
        len(stacked.strips()) == 2 and stacked._strip_of(stacked.panel_terminal) is row,
        stacked.strips(),
    )

    roomy = open_page_dock(2400, 1200, home="right")  # 1200 px of gutter
    roomy_pr = FakePage(1)
    roomy.open_page(roomy_pr)
    drain()
    roomy.show_panel_terminal()
    drain()
    check(
        "with width to spare the docked row is never joined",
        len(roomy.strips()) == 2
        and roomy._strip_of(roomy.panel_terminal) is not roomy._strip_of(roomy_pr),
        roomy.strips(),
    )

    wide = open_page_dock(2400, 1200, home="right")  # 1200 px of gutter
    wide.show_panel_terminal()
    drain()
    first = wide.panel_terminal
    strip = wide.strips()[0]
    other = strip.new_shell()
    drain()
    check("a second shell doesn't steal the binding", wide.panel_terminal is first)
    wide.close_page(first)
    drain()
    check("closing the bound terminal frees the shortcut", wide.panel_terminal is None)
    wide.show_panel_terminal()
    drain()
    check(
        "the next press opens a column of its own in the free width",
        len(wide.strips()) == 2 and wide._strip_of(wide.panel_terminal) is not strip,
        wide.strips(),
    )
    check("...and binds to it", wide.panel_terminal is not other)

    print("stowing a shared tab row:")
    shared = open_page_dock(1400, 1200, home="right")
    shared.show_panel_terminal()
    drain()
    shell = shared.panel_terminal
    row = shared._strip_of(shell)
    page = FakePage(2)
    row.add_page(page)  # dragged in beside the shells by hand, and selected
    drain()
    check(
        "a terminal in the background of its row isn't showing",
        not shared.panel_terminal_showing,
    )
    shared.show_panel_terminal()
    drain()
    check(
        "so Ctrl+J fronts it rather than hiding it",
        shared.panel_terminal_showing and row.selected_page_widget() is shell,
    )
    shared.hide_panel_terminal()
    drain()
    check(
        "the row stays up with its other page",
        row.get_visible() and page in row.pages() and shell not in row.pages(),
        row.pages(),
    )
    check(
        "the stowed terminal is still the dock's",
        shell in shared.shell_pages() and not shared.panel_terminal_showing,
        shared.shell_pages(),
    )
    check(
        "its scrollback still saves",
        shell.hist in shared.capture_shell_texts(),
        shared.capture_shell_texts(),
    )
    shared.show_panel_terminal()
    drain()
    check(
        "Ctrl+J puts it back where it was",
        row.pages() == [shell, page] and shared.panel_terminal_showing,
        row.pages(),
    )

    shared.hide_panel_terminal()
    drain()
    shared.close_page(page)
    drain()
    check(
        "emptying the row around it hides the strip instead of collapsing it",
        row in shared._tree and not row.get_visible() and row.pages() == [shell],
        (row in shared._tree, row.pages()),
    )
    shared.show_panel_terminal()
    drain()
    check("and Ctrl+J still finds it there", shared.panel_terminal_showing)

    # The same emptying, by the other route: a rotation carrying the row's
    # last live tab to the far axis. The home role goes with it (a strip
    # with no shells left in it is no home), and the collapse the move
    # leaves behind lands on the stowed terminal a deferred idle later —
    # two independently deferred paths that have to agree on where the
    # page ends up.
    rotated = open_page_dock(1400, 1200, home="right")
    rotated.show_panel_terminal()
    drain()
    bound = rotated.panel_terminal
    row = rotated._strip_of(bound)
    mate = row.new_shell()
    drain()
    rotated.hide_panel_terminal()
    drain()
    rotated.rotate_page(row, mate)
    drain()
    check(
        "a rotation out of a stowed terminal's row leaves it hidden, not homeless",
        row in rotated._tree and not row.get_visible() and row.pages() == [bound],
        (row in rotated._tree, row.pages()),
    )
    check(
        "the home role follows the shell that moved",
        rotated._home_strip is rotated._strip_of(mate) and rotated.home_position == "bottom",
        (rotated._home_strip, rotated.home_position),
    )
    check("the binding is untouched", rotated.panel_terminal is bound)
    rotated.show_panel_terminal()
    drain()
    check(
        "and Ctrl+J brings it back where it was left",
        rotated.panel_terminal_showing and row.get_visible(),
    )


def check_quiet_open() -> None:
    """A page that opens without being asked for: `room_for_a_column` is the
    same answer `open_page` acts on, and `focus=False` leaves the keyboard
    where it was — what the attachments panel docking itself relies on (see
    TerminalTab._consider_attachments_dock)."""
    print("quiet open:")
    wide = open_page_dock(2400, 1200)
    check("room where a column is free", wide.room_for_a_column() is True)
    # Nothing here is allocated, so the fake terminal answers the same width
    # however many columns come off it: what a second open shows is that the
    # room this reports and the room `open_page` acts on are the one answer.
    wide.open_page(FakePage(1))
    drain()
    wide.open_page(FakePage(2))
    drain()
    check(
        "the room it reports is the room open_page spends",
        len(wide.strips()) == 2 and wide.room_for_a_column() is True,
        wide.strips(),
    )
    tight = open_page_dock(1400, 1200)
    check("no room where the terminal would pay for it", tight.room_for_a_column() is False)
    unlimited = open_page_dock(4000, 0)
    check("no maximum width means no free room", unlimited.room_for_a_column() is False)

    grabbed = []

    class LoudPage(FakePage):
        def grab_page_focus(self):
            grabbed.append(self)

    quiet = open_page_dock(2400, 1200)
    quiet.open_page(LoudPage(1), focus=False)
    drain()
    check("a quiet open takes no focus", grabbed == [], grabbed)
    quiet.open_page(LoudPage(2))
    drain()
    check("...while an ordinary one still does", len(grabbed) == 1, grabbed)


class FocusShell(FakeShell):
    """A shell with something in it to hold the keyboard."""

    def __init__(self, number):
        super().__init__(number)
        self.text = Gtk.TextView(hexpand=True, vexpand=True)
        self.append(self.text)
        # Somewhere else in the page, as a row of the attachments list is:
        # not where `grab_page_focus` goes.
        self.aside = Gtk.Button(label="aside")
        self.append(self.aside)
        self.told = [Told(self.text), Told(self.aside)]

    def grab_page_focus(self):
        self.text.grab_focus()


class FocusPage(FocusShell):
    page_kind = "page"


def settle(ms: int = 400, landed: bool = True) -> None:
    """Run for *ms*, and on until every idle queued by then has run: on a
    loaded machine a frame can take that long, and a grab the user's own open
    queued would land in the next step. Not with *landed* False, for the case
    that holds the idles off."""
    loop = GLib.MainLoop()

    def finish() -> bool:
        if landed:
            GLib.idle_add(loop.quit)
        else:
            loop.quit()
        return GLib.SOURCE_REMOVE

    GLib.timeout_add(ms, finish)
    loop.run()


class Presented:
    """A dock in a window on screen, below a search entry with text in it."""

    def __init__(
        self, home: str = "bottom", max_width: int = 0, width: int = 1600, host: bool = False
    ):
        self.agent = Gtk.TextView(hexpand=True, vexpand=True)
        self.dock = make_dock(home, self.agent)
        self.dock._strip_factory = self._strip
        self.dock.set_focus_terminal(self.agent.grab_focus)
        self.dock.apply_settings({"terminal_max_width": max_width})
        self.search = Gtk.SearchEntry(text="abc")
        self.told = [Told(self.agent), Told(self.search.get_delegate())]
        self.win = self.dock.get_root()
        self.win.set_child(None)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.append(self.search)
        if host:
            # As the session tab has it: a maximized page floats in an
            # overlay above the dock, round the editor column too.
            beside = Gtk.Box()
            beside.append(self.dock)
            beside.append(Gtk.Button(label="editor"))
            overlay = Gtk.Overlay(child=beside)
            self.dock.set_maximize_host(overlay)
            box.append(overlay)
        else:
            box.append(self.dock)
        self.win.set_child(box)
        self.win.set_default_size(width, 900)
        self.win.present()
        frames(self.win)  # laid out

    def _strip(self):
        def make_shell(sandboxed=False, reach=False):
            shell = FocusShell(self.dock.next_shell_number())
            shell.hist = self.dock.next_hist_ordinal()
            return shell

        strip = PanelStrip(shell_factory=make_shell)
        strip.set_cwd_lookup(lambda: None)
        return strip

    def hold(self, widget, landed: bool = True) -> object:
        """Put the keyboard in *widget* (None: nowhere) as a user has it, an
        entry with its cursor at the end; returns the window's focus widget.
        A strip is no tab stop: it has it as a quiet front leaves it there."""
        if widget is None:
            self.win.set_focus(None)
        elif isinstance(widget, PanelStrip):
            Gtk.Root.set_focus(self.win, widget)
        else:
            widget.grab_focus()
        if widget is self.search:
            self.search.set_position(-1)
        settle(100, landed)
        return self.win.get_focus()

    def keeps(self, label: str, held) -> None:
        """The keyboard is still in *held*, and Tab still starts there."""
        focus = self.win.get_focus()
        check(label, held is not None and focus is held, focus)
        links = broken_links(held)
        check("...and Tab still starts from there", links == [], links)
        for told in self.told + [told for page in self.dock.pages() for told in page.told]:
            if told.widget is held:
                check("...and it has been told so where it is now", told.told)

    def on_the_row(self, label: str, front) -> None:
        """*front* came up over the page being typed in: it is on top of its
        row, and the keyboard is on the row itself, in no page."""
        strip = self.dock._strip_of(front)
        focus = self.win.get_focus()
        check(label, strip.selected_page_widget() is front, strip.selected_page_widget())
        check("...with the keyboard on the row, in no page", focus is strip, focus)
        links = broken_links(focus)
        check("...and Tab starts from the row", links == [], links)

    def with_a_page(self) -> FocusPage:
        page = FocusPage(1)
        self.dock.open_page(page)
        settle()
        return page

    def done(self) -> None:
        self.win.destroy()


def check_quiet_terminal() -> None:
    """`show_panel_terminal(focus=False)`, what run_in_terminal opens its
    first terminal with, leaves the keyboard where it was: the split that
    makes the strip, a view selecting the first page it is handed, and one
    selecting a page that comes back to it all used to move it."""
    print("quiet terminal, on screen:")

    world = Presented()
    held = world.hold(world.search)
    world.dock.show_panel_terminal(focus=False)
    settle()
    check("the first terminal is on screen", world.dock.panel_terminal_showing)
    world.keeps("...and the search keeps the keyboard", held)
    check(
        "...with its text not selected, for the next key to replace",
        world.search.get_selection_bounds() == (),
        world.search.get_selection_bounds(),
    )
    world.done()

    world = Presented()
    held = world.hold(world.agent)
    world.dock.show_panel_terminal(focus=False)
    settle()
    world.keeps("the agent's terminal keeps it, split and all", held)
    world.done()

    world = Presented()
    held = world.hold(None)
    check("a window where nothing holds the keyboard", held is None, held)
    world.dock.show_panel_terminal(focus=False)
    settle()
    check("...is left with nothing holding it", world.win.get_focus() is None, world.win.get_focus())
    world.done()

    world = Presented(home="right", max_width=1200, width=1400)  # no width free: one tab row
    page = world.with_a_page()
    world.dock.show_panel_terminal(focus=False)
    settle()
    shell = world.dock.panel_terminal
    check("a terminal shares the page's row", world.dock._strip_of(shell) is world.dock._strip_of(page))
    world.dock.hide_panel_terminal()
    settle()
    check("...and is stowed out of it", world.dock._stowed is not None and page in world.dock.pages())
    held = world.hold(world.agent)
    world.dock.show_panel_terminal(focus=False)
    settle()
    check("it comes back to its row", world.dock.panel_terminal_showing)
    world.keeps("...and the agent keeps the keyboard", held)
    world.done()

    world = Presented()
    page = world.with_a_page()
    world.dock.maximize_page(world.dock._strip_of(page), page)
    settle()
    held = world.hold(world.search)
    world.dock.show_panel_terminal(focus=False)
    settle()
    check("a maximized page comes down for it", world.dock.maximized_page is None)
    check("...the terminal is on screen", world.dock.panel_terminal_showing)
    world.keeps("...and the search keeps the keyboard", held)
    world.done()

    for focus in (True, False):
        world = Presented(host=True)
        page = world.with_a_page()
        world.dock.maximize_page(world.dock._strip_of(page), page)
        settle()
        held = world.hold(page.text)
        world.dock.restore_maximized(focus=focus)
        settle()
        check(f"a maximized page is put back, focus={focus}", page in world.dock.pages())
        world.keeps("...with the keyboard it had", held)
        world.done()

    world = Presented()
    world.hold(world.agent)
    world.dock.show_panel_terminal(focus=True)
    settle()
    shell = world.dock.panel_terminal
    focus = world.win.get_focus()
    check("the user's own Ctrl+J still lands in the shell", focus is shell.text, focus)
    world.done()


def arrow_taken(strip) -> bool:
    """Whether a key controller of *strip*'s own stops Up on its way from the
    focus widget up to the window, which would move the focus on it."""
    controllers = strip.observe_controllers()
    return any(
        controller.emit("key-pressed", Gdk.KEY_Up, 0, 0)
        for controller in (controllers.get_item(i) for i in range(controllers.get_n_items()))
        if isinstance(controller, Gtk.EventControllerKey)
        and controller.get_propagation_phase() == Gtk.PropagationPhase.BUBBLE
    )


def check_parked_keys(world, strip, shells) -> None:
    """Real keys at a window whose keyboard is on the row: on X11 only."""
    keys = XKeys.open(world.win)
    if keys is None:
        print("  --  real keys at the row: not on this display (X11 only)")
        return
    seen = []
    watch = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
    watch.connect("key-pressed", lambda _c, keyval, *_: bool(seen.append(keyval)))
    world.win.add_controller(watch)
    keys.focus()
    settle(100)
    typed = [Gdk.KEY_a, Gdk.KEY_Up, Gdk.KEY_Down, Gdk.KEY_Left, Gdk.KEY_Right, Gdk.KEY_Return]
    strayed = []
    for key in typed:
        keys.press(key)
        settle(100)
        if world.win.get_focus() is not strip:
            strayed.append((Gdk.keyval_name(key), world.win.get_focus()))
            Gtk.Root.set_focus(world.win, strip)
    check("real keys reach the window", seen == typed, seen)
    check("...and a letter, the arrows and Enter leave the keyboard on the row", strayed == [], strayed)
    text = [shell.text.get_buffer().props.text for shell in shells]
    check("...and type into no page", text == ["", ""], text)
    # The same key from a page is the page's: what is pressed does type.
    shells[1].text.grab_focus()
    keys.press(Gdk.KEY_a)
    settle(100)
    text = shells[1].text.get_buffer().props.text
    check("...where the user's own click has them typed", text == "a", text)
    Gtk.Root.set_focus(world.win, strip)
    world.win.remove_controller(watch)
    keys.close()


def check_quiet_front() -> None:
    """A page fronted without being asked for over the one the user is
    typing in: it is on top, and no page has the keyboard. Adw.TabView hands
    it from the page going behind to the one coming forward by itself."""
    print("quiet front, on screen:")

    world = Presented()
    dock = world.dock
    dock.show_panel_terminal()
    settle()
    first = dock.panel_terminal
    held = world.hold(first.text)
    check("the user is typing in Terminal 1", held is first.text, held)
    second = dock.open_shell_page()
    dock.reveal_page(second, focus=False)
    # Before any frame: a key already on its way finds no page either.
    world.on_the_row("Terminal 2 comes up over it", second)
    settle()
    world.on_the_row("...and is still there a frame later", second)
    strip = dock._strip_of(second)
    check(
        "an arrow, a shell's history to who still types, is taken there",
        arrow_taken(strip),
    )
    check_parked_keys(world, strip, (first, second))
    world.win.child_focus(Gtk.DirectionType.TAB_FORWARD)
    focus = world.win.get_focus()
    check("Tab goes to the row's tabs", focus is not None and focus.is_ancestor(strip.tab_bar), focus)
    Gtk.Root.set_focus(world.win, strip)
    world.win.child_focus(Gtk.DirectionType.TAB_BACKWARD)
    focus = world.win.get_focus()
    check("Shift+Tab goes back to the agent, before the row", focus is world.agent, focus)
    check("...where the arrows are its own", not arrow_taken(strip))
    Gtk.Root.set_focus(world.win, strip)
    third = dock.open_shell_page()
    dock.reveal_page(third, focus=False)
    settle()
    world.on_the_row("a third over the second leaves it there", third)
    strip.select_widget(first)
    settle()
    world.keeps("the tab the user picks gets it", first.text)
    dock.reveal_page(first, focus=False)
    settle()
    world.keeps("one already in front keeps it", first.text)
    dock.reveal_page(second, focus=False)
    dock.show_panel_terminal(focus=False)  # the bound one, first
    settle()
    world.on_the_row("the bound terminal shown again", first)
    for shell in (second, third):
        shell.emit("shell-exited")
    settle()
    world.on_the_row("the ones that came over it end, and it stays there", first)
    dock.hide_panel_terminal()
    settle()
    world.keeps("hidden from there, the row gives it to the agent", world.agent)
    world.done()

    world = Presented(home="right", max_width=1200, width=1400)  # no width free: one tab row
    dock = world.dock
    page = world.with_a_page()
    world.hold(page.text)
    dock.show_panel_terminal(focus=False)
    shell = dock.panel_terminal
    check("a first terminal joins the row of the page", dock._strip_of(shell) is dock._strip_of(page))
    world.on_the_row("...over the page", shell)
    settle()
    world.on_the_row("...a frame later too", shell)
    dock.hide_panel_terminal()
    settle()
    check("...and is stowed out of it", dock._stowed is not None)
    world.hold(page.text)
    dock.show_panel_terminal(focus=False)
    world.on_the_row("it comes back over the page", shell)
    settle()
    world.on_the_row("...a frame later too", shell)
    dock._strip_of(page).select_widget(page)
    settle()
    world.keeps("the user goes back to the page", page.text)
    other = FocusPage(2)
    dock.open_page(other, focus=False)
    world.on_the_row("a page opens over it", other)
    settle()
    world.on_the_row("...a frame later too", other)
    world.done()

    # Up over the tab, the page has the keyboard as it comes down into its
    # row, and what brought it down is fronted over it.
    world = Presented()
    dock = world.dock
    page = world.with_a_page()
    dock.maximize_page(dock._strip_of(page), page)
    settle()
    world.hold(page.text)
    other = FocusPage(2)
    dock.open_page(other, focus=False)
    settle()
    check("a maximized page comes down for one", dock.maximized_page is None)
    world.on_the_row("...which is in front of it", other)
    world.done()


def check_shell_exits() -> None:
    """A shell that ends closes its tab, and Adw.TabView fronts the one
    beside it: that one gets the keyboard from the shell that ended, and
    from nowhere else."""
    print("a shell exits, on screen:")
    for where in ("search", "agent"):
        world = Presented()
        dock = world.dock
        dock.show_panel_terminal()
        settle()
        first = dock.panel_terminal
        second = dock.open_shell_page()
        dock.reveal_page(second)
        settle()
        held = world.hold(getattr(world, where))
        second.emit("shell-exited")
        settle()
        check("the tab beside it is in front", dock._strip_of(first).selected_page_widget() is first)
        world.keeps(f"...and the {where} keeps the keyboard", held)
        first.emit("shell-exited")
        settle()
        check("the last one takes its row with it", dock.strips() == [], dock.strips())
        world.keeps(f"...and the {where} still has it", held)
        world.done()

    world = Presented()
    dock = world.dock
    dock.show_panel_terminal()
    settle()
    first = dock.panel_terminal
    second = dock.open_shell_page()
    dock.reveal_page(second)
    settle()
    world.hold(second.text)
    second.emit("shell-exited")
    settle()
    world.keeps("the keyboard in the shell that ends goes to the tab beside it", first.text)
    second = dock.open_shell_page()
    dock.reveal_page(second)
    settle()
    dock.maximize_page(dock._strip_of(second), second)
    settle()
    held = world.hold(world.search)
    second.emit("shell-exited")
    settle()
    check("a maximized one ends", dock.maximized_page is None and dock.shell_pages() == [first])
    world.keeps("...and the search keeps the keyboard", held)
    world.done()

    # The row round a stowed terminal closes: the terminal is put back in it
    # to be hidden with it, and is not to take the keyboard on the way.
    world = Presented(home="right", max_width=1200, width=1400)
    dock = world.dock
    page = world.with_a_page()
    dock.show_panel_terminal()
    settle()
    dock.hide_panel_terminal()
    settle()
    held = world.hold(world.search)
    dock.close_page(page)
    settle()
    check("the row round a stowed terminal closes", dock._stowed is None and not dock.panel_terminal_showing)
    world.keeps("...and the search keeps the keyboard", held)
    world.done()


def check_quiet_page() -> None:
    """`open_page(focus=False)`, what a pull request's page opens itself
    with, leaves the keyboard where it was too, and at once. The split
    makes GTK move the focus after the next frame; an idle that put it back
    could come long after, with the keys in between going to a divider. So
    no default-idle callback runs here until the first look is over, as
    under a frame clock that never goes quiet."""
    print("quiet page, on screen:")

    def opened(world, then=lambda: None):
        page = FocusPage(1)
        starve = GLib.idle_add(lambda: GLib.SOURCE_CONTINUE, priority=GLib.PRIORITY_DEFAULT_IDLE - 1)
        world.dock.open_page(page, focus=False)
        then()
        settle(landed=False)
        return page, starve

    for name in ("agent", "search"):
        world = Presented()
        held = world.hold(getattr(world, name))
        page, starve = opened(
            world, lambda: world.keeps(f"a page opens by itself: the {name} keeps the keyboard", held)
        )
        check("the page is up, split off the terminal", page in world.dock.pages() and len(world.dock.strips()) == 1)
        world.keeps(f"...and the {name} has the keyboard before any idle", held)
        GLib.source_remove(starve)
        settle()
        world.keeps("...and after them", held)
        if name == "search":
            bounds = world.search.get_selection_bounds()
            check("...its text not selected, for the next key to replace", bounds == (), bounds)
        world.done()

    world = Presented()
    held = world.hold(None)
    check("a window where nothing holds the keyboard", held is None, held)
    page, starve = opened(world)
    GLib.source_remove(starve)
    settle()
    check("...is left with nothing holding it", world.win.get_focus() is None, world.win.get_focus())
    world.done()

    world = Presented()
    world.hold(world.agent)
    page, starve = opened(world)
    held = world.hold(world.search, landed=False)
    GLib.source_remove(starve)
    settle()
    world.keeps("a keyboard the user moved meanwhile stays where they put it", held)
    world.done()

    world = Presented()
    world.hold(world.agent)
    page, starve = opened(world)
    held = world.hold(page.text, landed=False)
    GLib.source_remove(starve)
    settle()
    world.keeps("...in the page itself too", held)
    world.done()

    # What a VTE hands the keyboard to its input method on: the split realizes
    # it again, with a new context that knows of no focus.
    world = Presented()
    held = world.hold(world.agent)
    entered = []
    controller = Gtk.EventControllerFocus()
    controller.connect("enter", lambda *_a: entered.append(True))
    world.agent.add_controller(controller)
    page, starve = opened(world)
    check("the agent is told it has the keyboard once it is under the divider", len(entered) == 1, entered)
    GLib.source_remove(starve)
    world.done()

    class GrabbyPage(FocusPage):
        """A page that takes the keyboard by itself as it comes on screen."""

        def __init__(self, number):
            super().__init__(number)
            self.text.connect("map", lambda text: text.grab_focus())

    for name in ("agent", None):
        world = Presented()
        held = world.hold(world.agent if name else None)
        page = GrabbyPage(1)
        world.dock.open_page(page, focus=False)
        settle()
        check(f"a page that takes the keyboard by itself gives it back to {name or 'nobody'}",
              world.win.get_focus() is held, world.win.get_focus())
        world.done()

    world = Presented()
    first = world.with_a_page()
    world.hold(first.text)
    second = GrabbyPage(2)
    world.dock.open_page(second, focus=False)
    world.on_the_row("...and to the row, over the page being typed in", second)
    settle()
    world.on_the_row("...a frame later too", second)
    world.done()

    world = Presented()
    gone = Gtk.TextView()
    world.search.get_parent().append(gone)
    settle(100)
    held = world.hold(gone)
    gone.get_parent().remove(gone)
    world.dock.open_page(FocusPage(1), focus=False)
    settle()
    check("a widget that has left the window is not held on to",
          held is gone and world.win.get_focus() is not gone, world.win.get_focus())
    world.done()

    world = Presented()
    world.hold(world.agent)
    page = world.with_a_page()
    check("a page the user opens still takes it", world.win.get_focus() is page.text, world.win.get_focus())
    world.done()

    world = Presented()
    world.hold(world.search)
    world.dock.open_page(FocusPage(1), focus=False)
    world.agent.grab_focus()  # the user is elsewhere before the idle is due
    settle()
    world.keeps("a keyboard moved right after it stays where it went", world.agent)
    world.done()

    world = Presented()
    dock = world.dock
    held = world.hold(world.agent)
    raised = None
    try:
        with dock.focus_held():
            dock._split_leaf(dock._terminal, dock._new_strip(), "right")
            raise LookupError("a page the record named")
    except Exception as err:
        raised = err
    settle()
    check("surgery that fails says why", isinstance(raised, LookupError), repr(raised))
    world.keeps("...and the agent keeps the keyboard", held)
    dock.strips()[0].new_shell(select=True, focus=False)
    settle()
    world.keeps("a shell fronted quietly as it is made leaves it too", held)
    dock.strips()[0].new_shell(select=True, focus=False)
    settle()
    world.keeps("...and so does the one after it", held)
    world.done()

    world = Presented()
    dock = world.dock
    dock.show_panel_terminal()
    settle()
    held = world.hold(dock.panel_terminal.text)
    dock.swap_home()
    settle()
    world.keeps("a terminal being typed in keeps the keyboard across a swap", held)
    dock.hide_panel_terminal()
    settle()
    world.keeps("...and gives it to the agent when it is hidden", world.agent)
    world.done()


def check_lifted_links() -> None:
    """A page lifted out of its row with the keyboard, and one put back into
    a row that is gone: Tab starts where the keyboard is after both."""
    print("lifted pages, on screen:")
    world = Presented(host=True)
    dock = world.dock
    page = world.with_a_page()
    for turn in range(4):
        held = world.hold(page.text)
        dock.maximize_page(dock._strip_of(page), page)
        settle(150)
        world.keeps(f"maximized with the keyboard, time {turn + 1}", held)
        dock.restore_maximized()
        settle(150)

    # No strip left to go back to, as a collapse racing it would leave it.
    held = world.hold(world.agent)
    dock.maximize_page(dock._strip_of(page), page)
    strip = dock._max.strip
    dock._disarm_focus_trap()
    settle(150)
    dock._remove_leaf(strip)
    settle(150)
    world.hold(world.agent)
    dock.restore_maximized(focus=False)
    settle()
    check("a page whose row is gone gets a new one", dock._strip_of(page) in dock.strips())
    world.keeps("...and the agent keeps the keyboard", held)
    world.done()

    world = Presented(home="right", max_width=1200, width=1400)
    dock = world.dock
    page = world.with_a_page()
    dock.show_panel_terminal()
    settle()
    dock.hide_panel_terminal()
    settle()
    dock._remove_leaf(dock._stowed.strip)
    settle(150)
    held = world.hold(world.agent)
    dock.show_panel_terminal(focus=False)
    settle()
    check("a stowed terminal whose row is gone gets a new one", dock.panel_terminal_showing)
    world.keeps("...and the agent keeps the keyboard", held)
    world.done()


def _do(world, action) -> None:
    """*action*, with all it queued landed and drawn."""
    with landings(world.win, "landing", paneldock, panelstrip):
        action()


def _page(world) -> FocusPage:
    page = FocusPage(1)
    _do(world, lambda: world.dock.open_page(page))
    return page


def _terminal(world):
    _do(world, world.dock.show_panel_terminal)
    return world.dock.panel_terminal


def _second_terminal(world):
    shell = world.dock.open_shell_page()
    _do(world, lambda: world.dock.reveal_page(shell))
    return shell


def _split_off(world, shell) -> None:
    _do(world, lambda: world.dock.split_page(world.dock._strip_of(shell), shell, "right"))


# Each of these arranges a dock and returns (what is typed in, what the user
# or the app then does, what has the keyboard after): the last None where it
# is what had it before.


def _swap(world):
    return _terminal(world).text, world.dock.swap_home, None


def _swap_from_the_agent(world):
    _terminal(world)
    return world.agent, world.dock.swap_home, None


def _swap_into_a_row(world):
    shell = _terminal(world)
    _page(world)
    return shell.text, world.dock.swap_home, None


def _swap_gathers(world):
    _terminal(world)
    shell = _second_terminal(world)
    _split_off(world, shell)
    return shell.text, world.dock.swap_home, None


def _swap_makes_a_home(world):
    shell = FocusShell(1)
    _do(world, lambda: world.dock.open_page(shell))
    world.dock._home_position = "right"  # so that the swap is to an empty edge
    return shell.text, world.dock.swap_home, None


def _rehome_a_hidden_panel(world):
    _terminal(world)
    _do(world, world.dock.hide_panel_terminal)
    return world.agent, lambda: world.dock.set_home_position("right"), None


def _restore_a_layout(world):
    pages = [{"kind": "shell", "hist": 0}]
    strip = {"open": True, "home": True, "selected": 0, "pages": pages}
    tree = {"split": "v", "size": 200, "managed": "b", "a": {"terminal": True}, "b": {"strip": strip}}
    return world.agent, lambda: world.dock.restore_layout(tree, {}), None


def _move(world):
    shell, page, dock = _terminal(world), _page(world), world.dock
    return page.text, lambda: dock.move_page(dock._strip_of(page), page, dock._strip_of(shell)), None


def _split_its_row(world):
    shell, dock = _terminal(world), world.dock
    return shell.text, lambda: dock.split_page(dock._strip_of(shell), shell, "right"), None


def _drop_at_the_agent(world):
    shell, dock = _terminal(world), world.dock
    move = lambda: dock.split_move(dock._strip_of(shell), shell, dock._terminal, "above")  # noqa: E731
    return shell.text, move, None


def _rotate(world):
    page, dock = _page(world), world.dock
    return page.text, lambda: dock.rotate_page(dock._strip_of(page), page), None


def _rotate_into_a_row(world):
    _terminal(world)
    return _rotate(world)


def _maximize(world):
    page, dock = _page(world), world.dock
    return page.text, lambda: dock.maximize_page(dock._strip_of(page), page), None


def _restore_maximized(world):
    typed_in, maximize, _then = _maximize(world)
    _do(world, maximize)
    return typed_in, world.dock.restore_maximized, None


# With the keyboard on a row, where a tab the agent fronted over the one being
# typed in left it, a move is no pick of that tab.


def _cover(world, shell):
    """A terminal comes up over *shell*, being typed in, in its row."""
    strip = world.dock._strip_of(shell)
    Gtk.Root.set_focus(world.win, shell.text)
    _do(world, lambda: strip.new_shell(focus=False))
    return strip


def _swap_from_a_row(world):
    return _cover(world, _terminal(world)), world.dock.swap_home, None


def _swap_from_a_row_into_another(world):
    row = _cover(world, _terminal(world))
    return row, world.dock.swap_home, world.dock._strip_of(_page(world))


def _swap_gathers_from_a_row(world):
    home = world.dock._strip_of(_terminal(world))
    shell = _second_terminal(world)
    _split_off(world, shell)
    return _cover(world, shell), world.dock.swap_home, home


def _swap_over_the_page(world):
    _terminal(world)
    page = _page(world)
    return page.text, world.dock.swap_home, world.dock._strip_of(page)


def _swap_gathers_over_the_terminal(world):
    shell = _terminal(world)
    _split_off(world, _second_terminal(world))
    return shell.text, world.dock.swap_home, world.dock._strip_of(shell)


def _swap_gathers_two(world):
    home = world.dock._strip_of(_terminal(world))
    shell = _second_terminal(world)
    _split_off(world, shell)
    _cover(world, shell)
    _do(world, lambda: world.dock.reveal_page(shell))  # the first of its row, in front
    return shell.text, world.dock.swap_home, home


def _swap_into_a_row_from_the_agent(world):
    _swap_into_a_row(world)
    return world.agent, world.dock.swap_home, None


def _swap_gathers_from_the_agent(world):
    _swap_gathers(world)
    return world.agent, world.dock.swap_home, None


# With it in a page, at a place that is not the page's first choice, it stays
# at that place.


def _aside(arrange):
    def aside(world):
        typed_in, move, after = arrange(world)
        page = next(page for page in world.dock.pages() if page.text is typed_in)
        return page.aside, move, after

    return aside


def _swap_two_into_a_row(world):
    shell = _terminal(world)
    _second_terminal(world)
    _do(world, lambda: world.dock.reveal_page(shell))
    return _swap_into_a_row(world)


def _split_from_two(world):
    _terminal(world)
    shell, dock = _second_terminal(world), world.dock
    return shell.text, lambda: dock.split_page(dock._strip_of(shell), shell, "right"), None


def _close_the_last(world):
    page = _page(world)
    return page.text, lambda: world.dock.close_page(page), world.agent


def _close_a_row(world):
    _terminal(world)
    return _close_the_last(world)


def _last_shell_exits(world):
    shell = _terminal(world)
    return shell.text, lambda: shell.emit("shell-exited"), world.agent


def _refill(world, focus: bool):
    """The last page of a row closes, and another opens in the row before its
    collapse has landed."""
    page, new, dock = _page(world), FocusPage(2), world.dock
    strip = dock._strip_of(page)

    def refill() -> None:
        dock.close_page(page)
        dock.open_page(new, focus=focus)
        assert dock._strip_of(new) is strip, "the page opened in another row"

    return page.text, refill, new.text if focus else world.agent


def _refill_quietly(world):
    return _refill(world, False)


def _refill_by_the_user(world):
    return _refill(world, True)


def _exit_refilled(world):
    shell = _terminal(world)
    strip = world.dock._strip_of(shell)

    def refill() -> None:
        shell.emit("shell-exited")
        strip.new_shell(focus=False)

    return shell.text, refill, world.agent


MOVES = {
    "a swap": _swap,
    "a swap, typing at the agent": _swap_from_the_agent,
    "a swap into another row": _swap_into_a_row,
    "a swap that gathers the terminal": _swap_gathers,
    "a swap that makes the panel": _swap_makes_a_home,
    "re-homing a hidden panel": _rehome_a_hidden_panel,
    "a layout coming back": _restore_a_layout,
    "a move to another row": _move,
    "splitting its row": _split_its_row,
    "a drop above the agent": _drop_at_the_agent,
    "a rotation": _rotate,
    "a rotation into a row": _rotate_into_a_row,
    "maximizing": _maximize,
    "restoring a maximized page": _restore_maximized,
    "closing the last page": _close_the_last,
    "closing a row beside another": _close_a_row,
    "the only terminal exiting": _last_shell_exits,
    "a swap, waiting on the row": _swap_from_a_row,
    "a swap into another row, waiting on the row": _swap_from_a_row_into_another,
    "a gathering swap, waiting on the row": _swap_gathers_from_a_row,
    "a swap over the page": _swap_over_the_page,
    "a gathering swap over the terminal": _swap_gathers_over_the_terminal,
    "a swap that gathers two, one over the other": _swap_gathers_two,
    "a swap into another row, typing at the agent": _swap_into_a_row_from_the_agent,
    "a gathering swap, typing at the agent": _swap_gathers_from_the_agent,
    "a swap, aside in the page": _aside(_swap),
    "a swap into another row, aside in the page": _aside(_swap_two_into_a_row),
    "a gathering swap, aside in the page": _aside(_swap_gathers),
    "a move to another row, aside in the page": _aside(_move),
    "splitting a row of two, aside in the page": _aside(_split_from_two),
    "a rotation, aside in the page": _aside(_rotate),
    "maximizing, aside in the page": _aside(_maximize),
    "restoring a maximized page, aside in it": _aside(_restore_maximized),
    "another page opening as the last one closes": _refill_quietly,
    "the user opening one as the last one closes": _refill_by_the_user,
    "a terminal opening as the only one exits": _exit_refilled,
}


def check_moves() -> None:
    """Everything that takes the page or terminal being typed in out of its
    place and puts it in another, in both orders: what the dock queues behind
    it before the next frame, and after (see e2e_focus)."""
    print("moves, on screen:")
    for first in ORDERS:
        for label, arrange in MOVES.items():
            world = Presented()
            typed_in, move, after = arrange(world)
            held = world.hold(typed_in)
            check(f"before {label}, the keyboard is there", held is typed_in, held)
            with landings(world.win, first, paneldock, panelstrip) as between:
                move()
            if after is None:
                check(
                    f"{label}: no frame finds it elsewhere",
                    all(focus is held for focus in between),
                    between,
                )
            world.keeps(f"{label}, {first} first: the keyboard is where it should be", after or held)
            world.done()


def watchdog() -> None:
    time.sleep(110)
    print("timed out", file=sys.stderr)
    e2e_service._stop_all()
    os._exit(3)


def until(predicate, seconds: float = 15):
    """Step the running generator until *predicate* holds; whether it did."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        yield 20
    return bool(predicate())


def saved_records():
    """A session's saved layout and editor state, through the tab that
    restores them and the window that writes them: a generator, stepped by
    the App's own loop."""
    from collins import apilink, remotefiles, trust
    from collins.api import protocol
    from collins.app import App
    from collins.connection import CONNECTED

    trust.trust_dir(REPO)
    service = e2e_service.start_service()
    app = App()
    yield app
    yield from until(lambda: app.get_active_window() is not None)
    win = app.get_active_window()
    store = app.store
    yield from until(lambda: store.get_session(A) is not None and store.get_session(B) is not None)

    def tab_of(sid: str):
        page = win._page_for(sid)
        return page.get_child() if page is not None else None

    def go(sid: str):
        """*sid* in the window's one tab; the switch saved what it left."""
        win.open_session(store.get_session(sid))
        yield from until(lambda: tab_of(sid) is not None and tab_of(sid).takes_prompt()
                         and win.tab_view.get_n_pages() == 1)
        return tab_of(sid)

    def close(sid: str):
        """*sid*'s tab closed for good, its CLI with it."""
        win._graceful_close(win._page_for(sid))
        yield from until(lambda: win._page_for(sid) is None)

    def kinds(tab) -> list[str]:
        return [page.page_kind for page in tab._dock.pages()]

    def layout() -> str:
        return json.dumps(win.state.get_panel_layout(A))

    def editor() -> str:
        return json.dumps(win.state.get_editor_state(A))

    print("a saved layout:")
    tab = yield from go(A)
    yield from go(B)
    check("a session whose panel nobody used saves no layout", layout() == "null", layout())
    check("...and no editor state", editor() == "null", editor())
    tab = yield from go(A)
    tab.open_pr_page_url(PULL)
    yield from until(lambda: kinds(tab) == ["pr"])
    yield from go(B)
    kept = layout()
    check("one page, and no size of its own", '"pr"' in kept and "sizes" not in json.loads(kept), kept)
    tab = yield from go(A)
    check("it comes back", kinds(tab) == ["pr"], kinds(tab))
    yield from go(B)
    check("left untouched, the saved layout is byte for byte what it was", layout() == kept, (kept, layout()))

    # A service that lists no pull requests: the page is not there, and what
    # the dock shows is a view of the record.
    def restarted(stubs):
        nonlocal service
        e2e_service.stop_service(service)
        yield from until(lambda: app._connection.state != CONNECTED)
        service = e2e_service.start_service(stubs=stubs)
        dropped = protocol.CAP_PRS in (stubs or {}).get("caps_drop", ())
        up = yield from until(lambda: app._connection.state == CONNECTED
                              and apilink.has(protocol.CAP_PRS) is not dropped, 30)
        check("the service is back" + (", with no pull requests" if dropped else ""), up)

    yield from restarted({"caps_drop": [protocol.CAP_PRS]})
    tab = yield from go(A)
    check("the page of a family the service lacks is not there", kinds(tab) == [], kinds(tab))
    tab.dock_composer()
    yield from until(lambda: kinds(tab) == ["composer"])
    tab._dock.close_page(tab._dock.pages()[0])
    yield from until(lambda: kinds(tab) == [])
    yield from go(B)
    check("the view's pages closed, the record stands", layout() == kept, (kept, layout()))
    yield from restarted(None)
    tab = yield from go(A)
    check("...and brings the page back with the family", kinds(tab) == ["pr"], kinds(tab))

    tab._dock.close_page(tab._dock.pages()[0])
    yield from until(lambda: kinds(tab) == [])
    yield from close(A)
    after = json.loads(layout())
    check("closed, the page is off the saved layout", after == {"mode": json.loads(kept)["mode"]}, after)
    tab = yield from go(A)
    check("...and a reopen shows none", kinds(tab) == [], kinds(tab))

    print("a saved editor state:")
    tab.open_in_editor(NOTE, cursor=[2, 3])
    yield from until(lambda: tab._editor._open[NOTE].filled)
    yield from go(B)
    kept = editor()
    check("open, with its file", (json.loads(kept)["open"], json.loads(kept)["files"]) == (True, [NOTE]), kept)
    check("...and the cursor's place in it", json.loads(kept)["cursors"] == {NOTE: [2, 3]}, kept)
    tab = yield from go(A)
    yield from until(lambda: tab._editor._open[NOTE].filled)
    check("it comes back", tab.editor_visible and tab._editor.open_paths() == [NOTE], tab._editor.open_paths())
    yield from go(B)
    check("left untouched, the saved state is byte for byte what it was", editor() == kept, (kept, editor()))

    # Every read held back: the session is left before its files are there.
    read, let_go = remotefiles.read, threading.Event()

    def held(path):
        let_go.wait(60)
        return read(path)

    remotefiles.read = held
    tab = yield from go(A)
    check("with its load held back, the file is open and empty",
          tab._editor.open_paths() == [NOTE] and not tab._editor._open[NOTE].filled, tab._editor.open_paths())
    yield from go(B)
    check("left before its file has loaded, the saved state is what it was", editor() == kept, (kept, editor()))
    tab = yield from go(A)
    tab.open_in_editor(OTHER)
    yield from go(B)
    now = json.loads(editor())
    check("a file with no place of its own yet is saved with none",
          (now["files"], now["cursors"]) == ([NOTE, OTHER], {NOTE: [2, 3]}), now)
    let_go.set()
    remotefiles.read = read
    tab = yield from go(A)
    yield from until(lambda: all(opened.filled for opened in tab._editor._open.values()))
    yield from go(B)
    now = json.loads(editor())
    check("loaded, both have theirs", now["cursors"] == {NOTE: [2, 3], OTHER: [0, 0]}, now)
    os.unlink(OTHER)
    tab = yield from go(A)
    yield from until(lambda: tab._editor.open_paths() == [NOTE] and tab._editor._open[NOTE].filled)
    yield from go(B)
    now = json.loads(editor())
    check("a file that fails to load goes with its place", (now["files"], now["cursors"]) == ([NOTE], {NOTE: [2, 3]}), now)

    tab = yield from go(A)
    yield from until(lambda: tab._editor._open[NOTE].filled)
    tab._editor._tab_view.close_page(tab._editor._pages[NOTE])
    yield from until(lambda: tab._editor.open_paths() == [])
    tab.hide_editor()
    yield from until(lambda: not tab.editor_visible)
    yield from close(A)
    after = json.loads(editor())
    check("its file closed and the pane hidden, the saved state says so",
          (after["open"], after["files"], "active" in after) == (False, [], False), after)
    tab = yield from go(A)
    check("...and a reopen shows neither", not tab.editor_visible and tab._editor.open_paths() == [],
          (tab.editor_visible, tab._editor.open_paths()))

    e2e_service.settle()
    for pty in list(store.agent_ptys()):
        apilink.current().call({"t": "close", "pty": pty, "mode": "kill"})


def check_saved_records() -> None:
    threading.Thread(target=watchdog, daemon=True).start()
    steps = saved_records()
    app = next(steps)

    def step() -> bool:
        try:
            delay = next(steps)
        except StopIteration:
            app.quit()
            return GLib.SOURCE_REMOVE
        except Exception as exc:
            import traceback

            traceback.print_exc()
            check("the script ran to its end", False, exc)
            app.quit()
            return GLib.SOURCE_REMOVE
        GLib.timeout_add(delay, step)
        return GLib.SOURCE_REMOVE

    GLib.timeout_add(250, step)
    app.run([])
    shutil.rmtree(E2E, ignore_errors=True)


def main() -> int:
    print("capture:")
    dock, layout = split_layout()
    check("capture validates unchanged", panellayout.validate(layout) == layout, layout)
    check(
        "capture survives prune to shells",
        panellayout.prune(layout, {"shell"}) == layout,
    )
    check(
        "shell texts keyed by ordinal",
        dock.capture_shell_texts() == {0: "scrollback-0", 1: "scrollback-1"},
        dock.capture_shell_texts(),
    )
    check("never-used dock captures None", make_dock().capture_layout() is None)

    print("restore:")
    dock2 = make_dock()
    dock2.set_home_position(layout["mode"])
    dock2.seed_home_sizes(layout.get("sizes", {}))
    dock2.restore_layout(layout["tree"], {0: "one", 1: "two"})
    drain()
    check("two strips rebuilt", len(dock2.strips()) == 2, dock2.strips())
    shells = dock2.shell_pages()
    check(
        "hist ordinals restored",
        sorted(shell.hist for shell in shells) == [0, 1],
        [shell.hist for shell in shells],
    )
    check(
        "scrollback routed by ordinal",
        {shell.hist: shell.restored_text for shell in shells} == {0: "one", 1: "two"},
        {shell.hist: shell.restored_text for shell in shells},
    )
    check("home marker restored", dock2._home_strip is not None and dock2.panel_terminal_showing)
    check(
        "restored tab titles stay unique",
        sorted(shell.number for shell in shells) == [1, 2],
        [shell.number for shell in shells],
    )
    relayout = dock2.capture_layout()
    check(
        "recapture keeps the structure",
        shape(relayout["tree"]) == shape(layout["tree"]),
        (shape(relayout["tree"]), shape(layout["tree"])),
    )
    extra = dock2.strips()[0].new_shell()
    check("new ordinals continue after restored ones", extra.hist == 2, extra.hist)

    print("hidden home strip:")
    dock3 = make_dock()
    dock3.show_panel_terminal()
    drain()
    dock3.hide_panel_terminal()
    drain()
    hidden = dock3.capture_layout()
    node = hidden["tree"]["b"] if "strip" in hidden["tree"].get("b", {}) else hidden["tree"]["a"]
    check("hidden strip captures open=false", node["strip"]["open"] is False, hidden)
    dock4 = make_dock()
    dock4.restore_layout(hidden["tree"], {})
    drain()
    check(
        "restores hidden, shell running",
        dock4._home_strip is not None
        and not dock4.panel_terminal_showing
        and len(dock4.shell_pages()) == 1,
    )
    dock4.show_panel_terminal()
    check("Ctrl+J reveals it", dock4.panel_terminal_showing)

    print("guards:")
    dock5 = make_dock()
    dock5.show_panel_terminal()  # the user got there first
    drain()
    before = len(dock5.strips())
    dock5.restore_layout(layout["tree"], {})
    drain()
    check("restore refuses a dock already split", len(dock5.strips()) == before)

    check_open_page_splits()
    check_joins_own_kind()
    check_column_floor()
    check_quiet_open()
    check_panel_terminal()
    check_close_recent()
    check_quiet_terminal()
    check_quiet_front()
    check_shell_exits()
    check_quiet_page()
    check_lifted_links()
    check_moves()
    check_saved_records()

    print(f"\n{PASSED} passed, {FAILED} failed")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
