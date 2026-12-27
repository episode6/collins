#!/usr/bin/env python3
"""End-to-end check of the stack rail on the PR page — dev machine.

A pull request that is in a GitHub stack shows the stack down the left edge
of its page (prstackrail.StackRail, wired in prview.PrViewPage): one node per
PR, top of the stack first, the page's own highlighted, a ``+N`` at each end
that has members the rail does not show, the base branch at the bottom. None
of it is reachable from pytest (tests/conftest.py blocks the GTK stack), so it
is checked here against the real page in a real panel dock:

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_pr_stack_rail.py

`prdetail.fetch` is stubbed in the service (scripts/e2e_stubs.py) to answer
whatever detail record the step under way staged, the stack riding its
``stack`` key, so nothing leaves the machine. The hub is a stand-in that
emits ``status-changed`` after the client's cache absorbs an entry, as the
real mirror (remoteprs.RemotePrStore) does for a ``pr-status`` event.

The steps: the rail as staged, packed from the top (the base label right
under the bottom node); the two ``+N`` labels; a refetch with the same
stack keeping every node's widget, and one whose entries moved keeping
them too; a detail with no ``stack`` key leaving the rail as it was, one
with ``stack`` null hiding it, and the stack back moving neither the page's
height nor the window; a neighbour's status moving its node's mark alone;
the cache's word drawn over a stack that calls a neighbour merged, until
the cache's own ``pr-status`` says so; the popovers; the rail beside the Files view;
the stack's actions (without the extension a hint line and today's header
button; with it "Merge up to" on the entries a stack merge could run up to,
"Rebase stack" sending its prompt, and "Merge stack" as the header's
button; the same over members hidden below, the question then saying that
more may land than it can name; a merge pressed in a
popover and one pressed on the header each asking first, reaching the
service's stubbed ``practions.perform`` (never a real gh), holding the rail
insensitive meanwhile and re-reading the page afterwards, a failed one
included; and, for a host with a session to archive, "Merge stack and archive
session" in the header's right-click where "Merge and archive session" was,
archiving once the stack merge has landed and never after a refused one;
the same row pressed on a page that is not the top of its stack warning of
the pull requests that stay open above, whatever the merges' setting says,
running nothing when cancelled and merging and archiving when accepted; the
plain "Merge and archive session" of a PR at the bottom of its stack, whose
header keeps the plain merge, warning the same way; and
a draft in a stack offered no "Mark ready, merge & archive session", which
a draft in no stack keeps);
a 320 px page with the
rail shown laying out with no GTK warning (and its current node scrolled
into view in a short window); and a click on a neighbour opening its page
in the dock, with no GTK warning either.

Run it behind the headless wrapper, or a window opens on the user's screen.
"""

import os
import re
import sys
import tempfile
import time

E2E = tempfile.mkdtemp(prefix="collins-prrail-")
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())

# Isolation first: every one of these is read at import time somewhere below.
os.environ["COLLINS_DEBUG_API"] = "1"  # the e2e probe (debug.*): served only with this set
os.environ["COLLINS_APP_ID"] = f"com.episode6.Collins.E2E.{RUN}"
os.environ["COLLINS_PROJECTS_DIR"] = f"{E2E}/projects"
os.environ["COLLINS_CLAUDE_CONFIG"] = f"{E2E}/claude.json"
os.environ["COLLINS_CHATS_DIR"] = f"{E2E}/chats"
os.environ["COLLINS_UPLOADS_DIR"] = f"{E2E}/uploads"
os.environ["XDG_CONFIG_HOME"] = f"{E2E}/config"
os.environ["XDG_STATE_HOME"] = f"{E2E}/state"

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
import e2e_service  # noqa: E402
from gi.repository import Adw, Gdk, GLib, GObject, Gtk  # noqa: E402

from collins import (  # noqa: E402
    contextmenu,
    i18n,
    practions,
    prdetail,
    prstack,
    prstackrail,
    prstatus,
    prview,
    remoteprs,
)
from collins.app import apply_gtk_settings  # noqa: E402
from collins.paneldock import PanelDock  # noqa: E402
from collins.panelstrip import PanelStrip  # noqa: E402
from collins.prstatus import PullRequest  # noqa: E402

REPO = "episode6/collins"
BASE_URL = f"https://github.com/{REPO}/pull"
PR_NUMBER = 55
PR_URL = f"{BASE_URL}/{PR_NUMBER}"
# The stack, bottom first: 53 sits on main, 57 at the top; the page's is 55.
NUMBERS = (53, 54, 55, 56, 57)
# The same stack with the page's PR at its top: nothing above it.
TIP = (53, 54, 55)
# And with it at the bottom: nothing below, two open above.
BOTTOM = (55, 56, 57)
NEIGHBOUR = 56  # the one whose status moves
CLICKED = 54  # the one whose page the click opens
NARROW_PAGE = 320  # prview._MIN_PAGE_WIDTH, the page's one minimum
NARROW_WINDOW = 360  # a libadwaita window's own minimum
NARROW_HEIGHT = 420  # shorter than a 20-node rail's natural height
# The page's own URL as a pr-link or attach_pr may spell it: GitHub ignores
# the case of the owner and name, and the stack's copy is GitHub's.
MIXED_URL = f"https://github.com/Episode6/Collins/pull/{PR_NUMBER}"


def entry(number: int, state: str = "OPEN") -> prstack.StackEntry:
    return prstack.StackEntry(
        number=number, url=f"{BASE_URL}/{number}", title=f"Stack step {number}", state=state
    )


def stack_of(
    numbers=NUMBERS, size=None, hidden_below=0, states=None, extension=False
) -> prstack.PrStack:
    states = states or {}
    entries = tuple(entry(n, states.get(n, "OPEN")) for n in numbers)
    return prstack.PrStack(
        number=650,
        base="main",
        entries=entries,
        size=size if size is not None else len(entries),
        extension=extension,
        hidden_below=hidden_below,
    )


def detail(
    stack=None, known: bool = True, url: str = PR_URL, state: str = "OPEN", passed: int | None = None
) -> prdetail.PullRequestDetail:
    pr = PullRequest(
        number=PR_NUMBER, url=url, repository=REPO, title="A title", state=state,
        passed=passed, failed=None if passed is None else 0, pending=None if passed is None else 0,
    )
    return prdetail.PullRequestDetail(
        summary=pr, body="First paragraph of the description.", author="me",
        created_at="2026-08-16T09:00:00Z", base_ref="stack-54", head_ref="stack-55",
        base_oid="a", head_oid="b", head_repository="", additions=1, deletions=1,
        changed_files=0, labels=(), checks=(), timeline=(), files=(), threads=(),
        viewer_is_author=True, stack=stack, stack_known=known,
    )


# `pr_action` stands in for practions.perform in the service: every action
# this check presses lands there, never on a real gh.
e2e_service.harness_link(
    stubs={"pr_detail": prdetail.detail_record(detail(stack_of())), "pr_action": None}
)

# What GitHub says when a stack merge is refused (the extension's own lines).
REFUSAL = (
    "Merging #53, #54, #55 into main via squash...\n"
    "✗ merge failed: Pull request cannot be merged because it has a merge conflict.\n"
    "Stack merges are atomic, so nothing was merged."
)

PASSED = 0
FAILED = 0


def check(label: str, ok: bool, detail_: object = "") -> None:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"  ok  {label}")
    else:
        FAILED += 1
        print(f"FAIL  {label}  {detail_}")


# -- the page's surroundings ---------------------------------------------------


class Hub(GObject.Object):
    """The PR hub's one signal the page listens to (see prstore)."""

    __gsignals__ = {"status-changed": (GObject.SignalFlags.RUN_FIRST, None, (str,))}


HUB = Hub()
state: dict = {}


def make_page(pr: PullRequest) -> prview.PrViewPage:
    return prview.PrViewPage(pr, lambda: HOST, pr_store=HUB, home_repository=REPO)


def view_pr(pr: PullRequest) -> None:
    """TerminalTab.open_pr_page's shape: one page per URL, fronted when open."""
    dock = state["dock"]
    for page in dock.pages():
        if getattr(page, "page_kind", None) == "pr" and page.pr_url == pr.url:
            dock.reveal_page(page)
            page.refresh()
            return
    dock.open_page(make_page(pr))


class Host:
    archive = None
    view_pr = staticmethod(view_pr)

    @staticmethod
    def refresh() -> None:
        pass

    @staticmethod
    def prompt_block() -> str:
        return state.get("block", "")

    @staticmethod
    def send_prompt(prompt: str) -> None:
        state.setdefault("prompts", []).append(prompt)

    @staticmethod
    def confirm_merges() -> bool:
        return state.get("confirm_merges", True)


HOST = Host()


def make_dock() -> PanelDock:
    terminal = Gtk.Label(label="agent", hexpand=True, vexpand=True)
    dock = PanelDock(terminal, None, "bottom")

    def factory():
        strip = PanelStrip(shell_factory=lambda sandboxed=False, reach=False: None)
        strip.set_cwd_lookup(lambda: None)
        return strip

    dock._strip_factory = factory
    dock.set_size_lookup(lambda _scope, _mode: 520)
    dock.apply_settings({"terminal_max_width": 600})
    return dock


# -- reading the widget tree -----------------------------------------------------


def walk(widget: Gtk.Widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        yield from walk(child)
        child = child.get_next_sibling()


def numbers(rail) -> list[str]:
    return [node.number.get_label() for node in rail.nodes()]


def current(rail) -> list[str]:
    return [node.number.get_label() for node in rail.nodes() if node.has_css_class("pr-stack-current")]


def node_for(rail, number: int):
    return next(node for node in rail.nodes() if node.entry.number == number)


def popover_of(node) -> Gtk.Popover | None:
    """The popover open at *node*, which hangs on a box above it."""
    return node.get_ancestor(prstackrail.StackRail).popover_of(node)


def labels_in(widget: Gtk.Widget) -> list[str]:
    return [w.get_label() for w in walk(widget) if isinstance(w, Gtk.Label) and w.get_visible()]


def buttons_in(widget: Gtk.Widget) -> dict[str, bool]:
    return {
        w.get_label(): w.get_visible()
        for w in walk(widget)
        if isinstance(w, Gtk.Button) and w.get_label()
    }


def button_in(widget: Gtk.Widget, label: str) -> Gtk.Button | None:
    return next(
        (w for w in walk(widget) if isinstance(w, Gtk.Button) and w.get_label() == label), None
    )


def font_px(widget: Gtk.Widget) -> int:
    """The font size *widget* resolved to, in whole pixels."""
    return round(widget.get_pango_context().get_font_description().get_size() / 1024)


def header_keys(page) -> list[str]:
    """The header's action buttons that are showing, by action key."""
    bar = page._actions
    if not bar.get_visible():
        return []
    return [key for key, button in bar._buttons.items() if button.get_visible()]


def plain_keys(page) -> list[str]:
    """What the header offers a PR in no stack: today's button."""
    return [action.key for action in practions.header_actions(page._pr)]


def offers(page, number: int) -> dict[str, bool]:
    """The buttons of the popover the page builds for the stack's *number*."""
    node = node_for(page._rail, number)
    return buttons_in(page._stack_popover(node.entry, node.index))


def calls_of(stub: str) -> list[list]:
    return [call["args"] for call in e2e_service.stub_calls() if call["stub"] == stub]


def top_of(widget: Gtk.Widget, within: Gtk.Widget) -> float:
    ok, bounds = widget.compute_bounds(within)
    return bounds.get_y() if ok else -1.0


def bottom_of(widget: Gtk.Widget, within: Gtk.Widget) -> float:
    ok, bounds = widget.compute_bounds(within)
    return bounds.get_y() + bounds.get_height() if ok else -1.0


# -- stderr, for GTK's warnings ------------------------------------------------------

_WARNING_MARKS = ("-WARNING", "-CRITICAL", "needs at least", "Segmentation")


def capture_start() -> tuple[int, object]:
    sys.stderr.flush()
    saved = os.dup(2)
    sink = tempfile.TemporaryFile()
    os.dup2(sink.fileno(), 2)
    return saved, sink


def capture_stop(handle) -> list[str]:
    """GTK's warnings written since `capture_start`; everything captured is
    passed on to the real stderr too, so the run's log keeps it."""
    saved, sink = handle
    sys.stderr.flush()
    os.dup2(saved, 2)
    os.close(saved)
    sink.seek(0)
    text = sink.read().decode("utf-8", "replace")
    sink.close()
    sys.stderr.write(text)
    return [line for line in text.splitlines() if any(m in line for m in _WARNING_MARKS)]


# -- the run ---------------------------------------------------------------------------

i18n.init("en")
app = Adw.Application(application_id=os.environ["COLLINS_APP_ID"])
exit_code = 1


def later(fn, ms: int = 150) -> bool:
    GLib.timeout_add(ms, fn)
    return GLib.SOURCE_REMOVE


def land(staged: prdetail.PullRequestDetail, then, page=None) -> bool:
    """Stage *staged*, fetch it the way the page does, and run *then* once it
    has landed and laid out."""
    e2e_service.update_stubs(pr_detail=prdetail.detail_record(staged))
    page = page or state["page"]
    page._fetch(force=True)

    def wait() -> bool:
        if page._fetching:
            return later(wait, 50)
        return later(then, 200)

    return later(wait, 50)


def on_activate(app: Adw.Application) -> None:
    apply_gtk_settings()
    win = Adw.ApplicationWindow(application=app, default_width=1200, default_height=760)
    dock = make_dock()
    win.set_content(dock)
    win.present()
    state["win"] = win
    state["dock"] = dock
    page = make_page(PullRequest(number=PR_NUMBER, url=PR_URL, repository=REPO))
    dock.open_page(page)
    state["page"] = page
    later(step_loaded, 800)


def step_loaded() -> bool:
    page = state["page"]
    if page._detail is None and state.setdefault("load_waits", 0) < 20:
        state["load_waits"] += 1
        return later(step_loaded, 250)
    check("the page loaded its detail", page._detail is not None)
    if page._detail is None:
        return done()
    rail = page._rail
    check("a stacked PR shows the rail", rail.get_visible() and rail.get_mapped())
    check("…one node per PR, top of the stack first", numbers(rail) == ["57", "56", "55", "54", "53"],
          numbers(rail))
    check("…the page's own wearing pr-stack-current, alone", current(rail) == ["55"], current(rail))
    check("…no +N above", not rail._above.get_visible())
    check("…no +N below", not rail._below.get_visible())
    base = rail._base
    check("…and the base named under the nodes", base.get_visible() and base.get_label() == "main",
          base.get_label())
    tip = node_for(rail, 56).get_tooltip_text() or ""
    check("a node's tooltip is its title, then its status line",
          tip == "Stack step 56\n#56 · Open pull request", tip)
    # Packed from the top: the base label right under the bottom node, the
    # scrolled window its nodes' natural height, a short stack not scrolling.
    bottom = bottom_of(node_for(rail, 53), rail)
    check("…the base label one connector under the bottom node",
          top_of(base, rail) == bottom + prstackrail.LINK_HEIGHT, (top_of(base, rail), bottom))
    natural = rail._nodes_box.measure(Gtk.Orientation.VERTICAL, -1)[1]
    check("…the scrolled window its nodes' natural height", rail._scroller.get_height() == natural,
          (rail._scroller.get_height(), natural))
    adj = rail._scroller.get_vadjustment()
    check("…and a short stack shows whole, not scrolling", adj.get_upper() <= adj.get_page_size(),
          (adj.get_upper(), adj.get_page_size()))
    state["rail_minimum"] = rail.measure(Gtk.Orientation.VERTICAL, -1)[0]
    # Five nodes and four links between them.
    links = [w for w in rail._slots.widgets if w.has_css_class("pr-stack-link")]
    check("…a connector between each two nodes", len(links) == 4, len(links))
    state["nodes"] = list(rail.nodes())
    state["marks"] = [node.mark_slot.get_child() for node in rail.nodes()]
    return land(detail(stack_of()), step_same)


def step_same() -> bool:
    rail = state["page"]._rail
    check("a refetch with the same stack keeps every node's widget", rail.nodes() == state["nodes"])
    check("…and every mark", [n.mark_slot.get_child() for n in rail.nodes()] == state["marks"])
    # The bottom PR merged and a sixth arrived on top: the nodes still there
    # keep their widgets, in their new places.
    moved = stack_of((53, 54, 55, 56, 57, 58), states={53: "MERGED"})
    return land(detail(moved), step_moved)


def step_moved() -> bool:
    rail = state["page"]._rail
    nodes = rail.nodes()
    check("a moved stack adds the new node on top", numbers(rail) == ["58", "57", "56", "55", "54", "53"],
          numbers(rail))
    check("…keeping the widgets of the ones still there", nodes[1:] == state["nodes"])
    check("…the merged one's mark redrawn", nodes[-1].mark_slot.get_child() is not state["marks"][-1]
          and nodes[-1].drawn.state == "MERGED")
    check("…the others' marks kept", [n.mark_slot.get_child() for n in nodes[1:-1]] == state["marks"][:-1])
    # A popover left open on the node the next refetch drops.
    rail.open_popover(nodes[0])
    state["dropped_popover"] = popover_of(nodes[0])
    # The same five, of a stack of nine: one hidden above, three below.
    return land(detail(stack_of(size=9, hidden_below=3)), step_hidden)


def step_hidden() -> bool:
    rail = state["page"]._rail
    check("back to five, the dropped node gone", numbers(rail) == ["57", "56", "55", "54", "53"],
          numbers(rail))
    check("…the five kept", rail.nodes() == state["nodes"])
    gone = state["dropped_popover"]
    check("…the dropped node's open popover closed and let go",
          gone is not None and not gone.get_visible() and gone.get_parent() is None)
    above, below = rail._above, rail._below
    check("hidden members above read +1", above.get_visible() and above.get_label() == "+1",
          above.get_label())
    check("…with its tooltip", above.get_tooltip_text() == "1 more pull request on GitHub",
          above.get_tooltip_text())
    check("hidden members below read +3", below.get_visible() and below.get_label() == "+3",
          below.get_label())
    check("…with its tooltip", below.get_tooltip_text() == "3 more pull requests on GitHub",
          below.get_tooltip_text())
    tops = [top_of(w, rail) for w in (above, rail._scroller, below, rail._base)]
    check("…+1 above the nodes, +3 between the nodes and the base",
          tops == sorted(tops) and len(set(tops)) == 4, tops)
    bottom = bottom_of(node_for(rail, 53), rail)
    check("…+3 one connector under the bottom node", top_of(below, rail) == bottom + prstackrail.LINK_HEIGHT,
          (top_of(below, rail), bottom))
    check("…and the base one connector under +3",
          top_of(rail._base, rail) == bottom_of(below, rail) + prstackrail.LINK_HEIGHT,
          (top_of(rail._base, rail), bottom_of(below, rail)))
    check("…neither is a node", len(rail.nodes()) == 5)
    # A detail that could not say (no `stack` key, as an older service or a
    # failed stack query sends) leaves the rail as it is.
    return land(detail(known=False), step_unknown)


def step_unknown() -> bool:
    rail = state["page"]._rail
    check("a detail with no stack key leaves the rail shown", rail.get_visible())
    check("…its nodes as they were", rail.nodes() == state["nodes"])
    check("…and its labels", rail._above.get_label() == "+1" and rail._below.get_label() == "+3")
    return land(detail(None, known=True), step_none)


def step_none() -> bool:
    page = state["page"]
    rail = page._rail
    check("a detail with stack null hides the rail", not rail.get_visible())
    win = state["win"]
    state["unstacked"] = (page.get_height(), win.get_width(), win.get_height())
    return land(detail(stack_of()), step_back)


def step_back() -> bool:
    page = state["page"]
    rail = page._rail
    check("the stack back shows the rail again",
          rail.get_visible() and numbers(rail) == ["57", "56", "55", "54", "53"], numbers(rail))
    check("…with no +N left over", not rail._above.get_visible() and not rail._below.get_visible())
    win = state["win"]
    sizes = (page.get_height(), win.get_width(), win.get_height())
    check("…the page's height and the window's size as they were without it", sizes == state["unstacked"],
          (sizes, state["unstacked"]))
    # A neighbour's status moves (a pr-status event, absorbed by the mirror,
    # which then emits status-changed).
    nodes = rail.nodes()
    state["marks"] = [n.mark_slot.get_child() for n in nodes]
    state["nodes"] = nodes
    url = f"{BASE_URL}/{NEIGHBOUR}"
    prstatus.absorb_entry(url, {
        "state": "OPEN", "checks": {"passed": 1, "failed": 2, "pending": 0},
        "title": "Stack step 56, renamed", "mergeable": "MERGEABLE",
    })
    HUB.emit("status-changed", url)
    return later(step_status, 150)


def step_status() -> bool:
    rail = state["page"]._rail
    nodes = rail.nodes()
    moved = node_for(rail, NEIGHBOUR)
    index = nodes.index(moved)
    check("a neighbour's pr-status redraws its mark", moved.mark_slot.get_child() is not state["marks"][index]
          and moved.drawn.failed == 2, moved.drawn)
    check("…and its tooltip",
          moved.get_tooltip_text() == "Stack step 56, renamed\n#56 · Open pull request · 1 passed, 2 failed",
          moved.get_tooltip_text())
    check("…leaving every other mark", all(
        n.mark_slot.get_child() is m for i, (n, m) in enumerate(zip(nodes, state["marks"], strict=True))
        if i != index))
    check("…and every node", nodes == state["nodes"])
    # The cache is the rail's one word: the stack says 56 merged while the
    # client's cache still says open.
    return land(detail(stack_of(states={NEIGHBOUR: "MERGED"})), step_cache_word)


def step_cache_word() -> bool:
    rail = state["page"]._rail
    moved = node_for(rail, NEIGHBOUR)
    check("the stack's settled state is not drawn over the cache's",
          moved.drawn.state == "OPEN" and moved.drawn.failed == 2, moved.drawn)
    state["mark_56"] = moved.mark_slot.get_child()
    url = f"{BASE_URL}/{NEIGHBOUR}"
    prstatus.absorb_entry(url, {
        "state": "MERGED", "checks": {"passed": 0, "failed": 0, "pending": 0},
        "title": "Stack step 56, renamed",
    })
    HUB.emit("status-changed", url)
    return later(step_cache_moved, 150)


def step_cache_moved() -> bool:
    rail = state["page"]._rail
    moved = node_for(rail, NEIGHBOUR)
    check("…the cache's pr-status is", moved.drawn.state == "MERGED", moved.drawn)
    check("…its mark swapped", moved.mark_slot.get_child() is not state["mark_56"])
    check("…and its tooltip",
          moved.get_tooltip_text() == "Stack step 56, renamed\n#56 · Merged pull request",
          moved.get_tooltip_text())
    # The popovers. A neighbour's, from the keyboard's Shift+F10 (the menu
    # key's stand-in), as a right-click opens it. The page at the default
    # reading size meanwhile, which a bare page (no settings fan-out) does
    # not take by itself: the popover's step measures against it.
    prview._apply_font_scale(rail.get_display(), 120)
    node_for(rail, 57)._on_key(None, Gdk.KEY_F10, 0, Gdk.ModifierType.SHIFT_MASK)
    return later(step_popover, 300)


def step_popover() -> bool:
    rail = state["page"]._rail
    node = node_for(rail, 57)
    popover = popover_of(node)
    check("Shift+F10 on a node opens its popover", popover is not None and popover.get_visible())
    if popover is not None:
        texts = labels_in(popover)
        check("…with the title, once", texts.count("Stack step 57") == 1, texts)
        check("…and its status line", texts.count("#57 · Open pull request") == 1, texts)
        buttons = buttons_in(popover)
        check("…and both buttons", buttons == {"Open": True, "Open on GitHub": True}, buttons)
        check("…and, with no gh stack extension, the line that says so",
              texts.count("Stack actions need the gh stack extension.") == 1, texts)
        # The page reads at pr_font_scale and its buttons and popovers
        # take the inverse, once: a popover on a button, and a button in
        # it, used to take it again each.
        app_px = font_px(state["page"].get_root())
        sizes = {
            "page": font_px(state["page"]),
            "popover": font_px(popover),
            "button": font_px(button_in(popover, "Open on GitHub")),
        }
        check("…at the app's font size, its buttons too, on a page that reads larger",
              sizes["page"] > app_px and sizes["popover"] == app_px and sizes["button"] == app_px,
              (app_px, sizes))
        prview._apply_font_scale(popover.get_display(), 100)
        popover.popdown()
    # The page's own node: a primary click opens its popover, without "Open".
    node_for(rail, PR_NUMBER).emit("clicked")
    return later(step_own_popover, 300)


def step_own_popover() -> bool:
    page = state["page"]
    rail = page._rail
    popover = popover_of(node_for(rail, PR_NUMBER))
    check("the page's own node opens its popover on a click", popover is not None and popover.get_visible())
    if popover is not None:
        buttons = buttons_in(popover)
        check("…with no Open, the page being its own",
              buttons == {"Open": False, "Open on GitHub": True}, buttons)
        popover.popdown()
    check("…and opens no page", len(pr_pages()) == 1, len(pr_pages()))
    page._stack.set_visible_child_name("files")
    return later(step_files, 200)


def step_files() -> bool:
    page = state["page"]
    check("the rail stays beside the Files view", page._rail.get_mapped())
    page._stack.set_visible_child_name("conversation")
    return step_actions_off()


# -- the stack's actions -------------------------------------------------------------


def step_actions_off() -> bool:
    """Without the extension: no action anywhere, and today's header."""
    page = state["page"]
    check("without the extension no popover offers an action",
          all(offers(page, n) == {"Open": n != PR_NUMBER, "Open on GitHub": True} for n in NUMBERS),
          [offers(page, n) for n in NUMBERS])
    check("…and the header's button is today's",
          header_keys(page) == plain_keys(page) and practions.STACK_MERGE not in header_keys(page),
          (header_keys(page), plain_keys(page)))
    return land(detail(stack_of(extension=True)), step_actions_on)


def step_actions_on() -> bool:
    page = state["page"]
    rail = page._rail
    bar = page._actions
    check("with the extension the header reads Merge stack", header_keys(page) == [practions.STACK_MERGE],
          header_keys(page))
    button = bar._buttons[practions.STACK_MERGE]
    check("…in those words, wearing the merge green",
          button._word.get_label() == "Merge stack" and button.has_css_class("pr-merge-action"),
          button._word.get_label())
    check("…today's button one right-click away",
          [a.key for a in bar._alternates][:1] == plain_keys(page)
          and "Right-click" in (button.get_tooltip_text() or ""),
          ([a.key for a in bar._alternates], button.get_tooltip_text()))
    check("…and every popover offers the merge up to its PR, and the rebase",
          all(offers(page, n).get(f"Merge up to {n}") for n in NUMBERS)
          and all(offers(page, n).get("Rebase stack") for n in NUMBERS),
          [offers(page, n) for n in NUMBERS])
    node = node_for(rail, 57)
    popover = page._stack_popover(node.entry, node.index)
    check("…with no line about a missing extension",
          "Stack actions need the gh stack extension." not in labels_in(popover), labels_in(popover))
    rebase = button_in(popover, "Rebase stack")
    check("Rebase stack is pressable while the session takes a prompt",
          rebase is not None and rebase.get_sensitive())
    if rebase is not None:
        rebase.emit("clicked")
    check("…and sends the stack's rebase prompt, naming the popover's PR",
          state.get("prompts") == [practions.STACK_REBASE_PROMPT.format(number=57)], state.get("prompts"))
    # A session that cannot take a prompt: greyed, with the reason on it.
    state["block"] = "This session is busy."
    popover = page._stack_popover(node.entry, node.index)
    rebase = button_in(popover, "Rebase stack")
    tip = (rebase.get_parent().get_tooltip_text() or "") if rebase is not None else ""
    check("…greyed with the reason while it cannot",
          rebase is not None and not rebase.get_sensitive() and "This session is busy." in tip, tip)
    if rebase is not None:
        rebase.emit("clicked")
    check("…sending nothing", len(state.get("prompts") or []) == 1, state.get("prompts"))
    state["block"] = ""
    # 53 merged and 56 a draft: a merge can run up to 54 and up to 55 only.
    mixed = stack_of(extension=True, states={53: "MERGED", 56: "DRAFT"})
    return land(detail(mixed), step_actions_mixed)


def step_actions_mixed() -> bool:
    page = state["page"]
    merges = {n: f"Merge up to {n}" in offers(page, n) for n in NUMBERS}
    check("Merge up to is offered only where a stack merge could run",
          merges == {53: False, 54: True, 55: True, 56: False, 57: False}, merges)
    check("…Rebase stack on every node", all(offers(page, n).get("Rebase stack") for n in NUMBERS))
    check("…and the header still Merge stack, an open PR sitting below",
          header_keys(page) == [practions.STACK_MERGE], header_keys(page))
    # The same open entries with three members hidden below the rail.
    return land(detail(stack_of(size=9, hidden_below=3, extension=True)), step_actions_hidden)


def step_actions_hidden() -> bool:
    """Members hidden below do not stand in the way of a stack merge."""
    page = state["page"]
    rail = page._rail
    bar = page._actions
    check("under members hidden below, every popover still offers the merge up to its PR",
          all(offers(page, n).get(f"Merge up to {n}") for n in NUMBERS),
          [offers(page, n) for n in NUMBERS])
    check("…and Rebase stack", all(offers(page, n).get("Rebase stack") for n in NUMBERS))
    check("…the header reads Merge stack", header_keys(page) == [practions.STACK_MERGE],
          header_keys(page))
    check("…today's button, and no archive without a session to archive, behind its right-click",
          [a.key for a in bar._alternates] == [*plain_keys(page), practions.CLOSE],
          [a.key for a in bar._alternates])
    rail.open_popover(node_for(rail, 54))
    return later(step_hidden_press, 300)


def step_hidden_press() -> bool:
    rail = state["page"]._rail
    popover = popover_of(node_for(rail, 54))
    button = button_in(popover, "Merge up to 54") if popover is not None else None
    check("…Merge up to 54 there to press", button is not None and popover.get_visible())
    if button is None:
        return done()
    button.emit("clicked")
    return later(step_hidden_ask, 400)


def step_hidden_ask() -> bool:
    dialog = state["win"].get_visible_dialog()
    check("a merge over hidden members asks first", isinstance(dialog, Adw.AlertDialog), dialog)
    if not isinstance(dialog, Adw.AlertDialog):
        return done()
    body = dialog.get_body()
    check("…under a heading that counts nothing", dialog.get_heading() == "Merge the stack up to #54?",
          dialog.get_heading())
    check("…naming the shown span, and that more may land than it can name",
          body.startswith("Merges #53, #54 and every open pull request lower in the stack into main ")
          and "3 more pull requests sit below the ones this page shows; it cannot name them." in body,
          body)
    check("…with no number it was not given", sorted(set(re.findall(r"#\d+", body))) == ["#53", "#54"],
          body)
    dialog.set_close_response("cancel")
    dialog.close()
    return later(step_hidden_cancelled, 300)


def step_hidden_cancelled() -> bool:
    page = state["page"]
    check("…and, cancelled, runs nothing",
          calls_of("pr_action") == [] and not page._actions.running and page._rail.get_sensitive(),
          calls_of("pr_action"))
    return land(detail(stack_of(extension=True)), step_merge_open)


def step_merge_open() -> bool:
    """A merge pressed in a popover: up to 56, from the page of 55."""
    page = state["page"]
    rail = page._rail
    bar = page._actions
    # What the bar tells the page while a stack merge runs, with what was
    # true at that moment: the header button spinning, and how many reads
    # of the page the service had answered.
    state["busy_log"] = log = []
    tell = bar._on_stack_busy

    def on_stack_busy(busy: bool) -> None:
        tell(busy)
        spinning = bar._buttons[practions.STACK_MERGE]._stack.get_visible_child_name() == "busy"
        log.append((busy, rail.get_sensitive(), spinning, len(calls_of("pr_detail"))))

    bar._on_stack_busy = on_stack_busy
    # And which PRs the page marks due afterwards: the stack's live ones,
    # its own among them, in one request (every `invalidate` goes through
    # `invalidate_all`, so a second request would be a second entry).
    state["invalidated"] = invalidated = []
    real_invalidate_all = remoteprs.invalidate_all

    def invalidate_all(urls) -> None:
        urls = list(urls)
        invalidated.append(urls)
        real_invalidate_all(urls)

    remoteprs.invalidate_all = invalidate_all
    rail.open_popover(node_for(rail, 56))
    return later(step_merge_press, 300)


def step_merge_press() -> bool:
    rail = state["page"]._rail
    popover = popover_of(node_for(rail, 56))
    button = button_in(popover, "Merge up to 56") if popover is not None else None
    check("the popover's Merge up to 56 is there to press", button is not None and popover.get_visible())
    if button is None:
        return done()
    state["merge_popover"] = popover
    # With another of the page's actions in flight the bar would drop this
    # one: the press is not swallowed behind a closed popover.
    bar = state["page"]._actions
    bar._running = True
    button.emit("clicked")
    check("pressed while another action runs, the popover stays and nothing is asked",
          popover.get_visible() and state["win"].get_visible_dialog() is None
          and calls_of("pr_action") == [] and state["busy_log"] == [],
          (popover.get_visible(), state["win"].get_visible_dialog(), state["busy_log"]))
    bar._running = False
    button.emit("clicked")
    return later(step_merge_ask, 400)


def step_merge_ask() -> bool:
    page = state["page"]
    dialog = state["win"].get_visible_dialog()
    check("pressing it closes the popover and asks first",
          isinstance(dialog, Adw.AlertDialog) and not state["merge_popover"].get_visible(), dialog)
    if not isinstance(dialog, Adw.AlertDialog):
        return done()
    check("…naming the pull requests the merge lands, and where",
          dialog.get_heading() == "Merge 4 pull requests?"
          and "#53, #54, #55, #56 into main" in dialog.get_body(),
          (dialog.get_heading(), dialog.get_body()))
    check("…as a merge: its button Merge, in the merge green",
          dialog.get_response_label("confirm") == "Merge" and dialog.has_css_class("pr-merge-confirm"))
    check("…with nothing run yet, and the rail still live",
          calls_of("pr_action") == [] and page._rail.get_sensitive(), calls_of("pr_action"))
    dialog.set_close_response("confirm")
    dialog.close()
    return wait_for(lambda: [entry[0] for entry in state["busy_log"]] == [True, False], step_merge_done)


def wait_for(predicate, then, tries: int = 100) -> bool:
    """Run *then* once *predicate* holds (or after *tries* 50 ms waits: the
    step's own checks then say what is missing)."""
    if predicate() or tries <= 0:
        return later(then, 100)
    return later(lambda: wait_for(predicate, then, tries - 1), 50)


def step_merge_done() -> bool:
    page = state["page"]
    log = state["busy_log"]
    check("confirming reaches the service's perform, for the popover's PR",
          calls_of("pr_action") == [[practions.STACK_MERGE, f"{BASE_URL}/56"]], calls_of("pr_action"))
    check("…the rail insensitive and the header's button spinning while it ran",
          log[:1] and log[0][:3] == (True, False, True), log)
    check("…both held until the page had been read again",
          len(log) == 2 and log[1][:2] == (False, True) and log[1][3] > log[0][3], log)
    check("…every live PR of the stack marked due, the page's own with them, in one request",
          state["invalidated"] == [[f"{BASE_URL}/{n}" for n in NUMBERS]]
          and PR_URL in state["invalidated"][0],
          state["invalidated"])
    check("…and no dialog for a merge that worked", state["win"].get_visible_dialog() is None)
    check("…the bar and the rail live again",
          page._actions.get_sensitive() and page._rail.get_sensitive() and not page._actions._running)
    # A refused one, pressed on the header this time.
    e2e_service.update_stubs(pr_action=REFUSAL)
    state["reads_before"] = len(calls_of("pr_detail"))
    page._actions._buttons[practions.STACK_MERGE].emit("clicked")
    return later(step_refused_ask, 400)


def step_refused_ask() -> bool:
    dialog = state["win"].get_visible_dialog()
    check("the header's Merge stack asks first too",
          isinstance(dialog, Adw.AlertDialog) and dialog.get_heading() == "Merge 3 pull requests?"
          and "#53, #54, #55 into main" in dialog.get_body(),
          (dialog.get_heading(), dialog.get_body()) if isinstance(dialog, Adw.AlertDialog) else dialog)
    if not isinstance(dialog, Adw.AlertDialog):
        return done()
    dialog.set_close_response("confirm")
    dialog.close()

    def failed() -> bool:
        shown = state["win"].get_visible_dialog()
        return (
            isinstance(shown, Adw.AlertDialog)
            and shown is not dialog
            and len(calls_of("pr_detail")) > state["reads_before"]
            and not state["page"]._fetching
        )

    return wait_for(failed, step_refused)


def step_refused() -> bool:
    page = state["page"]
    log = state["busy_log"]
    dialog = state["win"].get_visible_dialog()
    check("a refused stack merge says so in gh's own words",
          isinstance(dialog, Adw.AlertDialog) and dialog.get_heading() == "Merge stack failed"
          and dialog.get_body() == REFUSAL,
          (dialog.get_heading(), dialog.get_body()) if isinstance(dialog, Adw.AlertDialog) else dialog)
    check("…having reached perform for the page's own PR",
          calls_of("pr_action")[1:] == [[practions.STACK_MERGE, PR_URL]], calls_of("pr_action"))
    check("…the rail let go at the landing, before any re-read",
          len(log) == 4 and log[2][:3] == (True, False, True) and log[3][:2] == (False, True)
          and log[3][3] == log[2][3], log)
    stubs = [call["stub"] for call in e2e_service.stub_calls()]
    last_action = len(stubs) - 1 - stubs[::-1].index("pr_action") if "pr_action" in stubs else -1
    check("…and the page read again all the same, after the failure",
          last_action >= 0 and "pr_detail" in stubs[last_action + 1:], stubs[-6:])
    check("…its live PRs marked due again",
          state["invalidated"][1:] == [[f"{BASE_URL}/{n}" for n in NUMBERS]], state["invalidated"])
    check("…the bar and the rail live under the dialog's page",
          page._actions.get_sensitive() and page._rail.get_sensitive() and not page._actions._running)
    if isinstance(dialog, Adw.AlertDialog):
        dialog.close()
    e2e_service.update_stubs(pr_action=None)
    return later(step_archive_host, 300)


# -- merge the stack, and archive the session --------------------------------------


def step_archive_host() -> bool:
    """The same page beside a session it can archive, its PR the top of a
    stack seen from the upper window: the right-click's merge and archive
    is the stack's."""
    state["archived"] = archived = []

    def archive() -> None:
        # What was true when the host was asked: the bar still holding for
        # the page's re-read (the merge landed), the rail still held.
        bar = state["page"]._actions
        archived.append((bar._holding, state["page"]._rail.get_sensitive()))

    HOST.archive = archive
    return land(
        detail(stack_of(TIP, size=6, hidden_below=3, extension=True)), step_archive_menu
    )


def alternate_menu(bar, key: str = practions.STACK_MERGE) -> Gtk.Popover | None:
    """The menu a right-click on the header's button opens, opened here the
    way the gesture does: the popover `_open_menu` built just now, on the box
    around the button. One opened earlier stays there until a turn after it
    closed, so the new one is told from it by not having been there before.
    It pops up on the next turn of the main loop: that turn is run here."""
    button = bar._buttons[key]
    host = contextmenu._host_of(button)
    before = [w for w in walk(host) if isinstance(w, Gtk.Popover)]
    bar._open_menu(button)
    menu = next(
        (w for w in walk(host) if isinstance(w, Gtk.Popover) and w not in before), None
    )
    deadline = time.monotonic() + 2
    while menu is not None and not menu.get_visible() and time.monotonic() < deadline:
        GLib.MainContext.default().iteration(True)
    return menu


def row_in(popover: Gtk.Popover, label: str) -> Gtk.Button | None:
    """The row of a PR menu reading *label* (prmenu.action_button: a button
    whose child holds the label)."""
    for widget in walk(popover):
        if isinstance(widget, Gtk.Label) and widget.get_label() == label:
            return widget.get_ancestor(Gtk.Button)
    return None


def step_archive_menu() -> bool:
    page = state["page"]
    bar = page._actions
    check("with a session to archive the header is still Merge stack",
          header_keys(page) == [practions.STACK_MERGE], header_keys(page))
    labels = [a.label for a in bar._alternates]
    check("…its right-click offering Merge stack and archive session",
          [a.key for a in bar._alternates]
          == [*plain_keys(page), practions.STACK_MERGE_ARCHIVE, practions.CLOSE]
          and "Merge stack and archive session" in labels,
          labels)
    check("…and the plain Merge and archive session gone from it",
          "Merge and archive session" not in labels
          and practions.MERGE_ARCHIVE not in [a.key for a in bar._alternates], labels)
    e2e_service.update_stubs(pr_action=REFUSAL)
    state["reads_before"] = len(calls_of("pr_detail"))
    menu = alternate_menu(bar)
    row = row_in(menu, "Merge stack and archive session") if menu is not None else None
    check("…a row of the menu the right-click opens", row is not None and menu.get_visible())
    if row is None:
        return done()
    check("…and no row there reading Merge and archive session",
          "Merge and archive session" not in labels_in(menu), labels_in(menu))
    row.emit("clicked")
    return later(step_archive_refused_ask, 400)


def step_archive_refused_ask() -> bool:
    dialog = state["win"].get_visible_dialog()
    check("Merge stack and archive session asks first", isinstance(dialog, Adw.AlertDialog), dialog)
    if not isinstance(dialog, Adw.AlertDialog):
        return done()
    body = dialog.get_body()
    check("…the stack merge's question, with the archive in it",
          dialog.get_heading() == "Merge the stack up to #55 and archive this session?"
          and body.startswith("Merges #53, #54, #55 and every open pull request lower in the stack ")
          and "3 more pull requests sit below" in body
          and "The session is archived once the merge lands" in body,
          (dialog.get_heading(), body))
    check("…as a merge: its button Merge & archive, in the merge green",
          dialog.get_response_label("confirm") == "Merge & archive"
          and dialog.has_css_class("pr-merge-confirm"))
    dialog.set_close_response("confirm")
    dialog.close()

    def failed() -> bool:
        shown = state["win"].get_visible_dialog()
        return (
            isinstance(shown, Adw.AlertDialog)
            and shown is not dialog
            and len(calls_of("pr_detail")) > state["reads_before"]
            and not state["page"]._fetching
        )

    return wait_for(failed, step_archive_refused)


def step_archive_refused() -> bool:
    log = state["busy_log"]
    dialog = state["win"].get_visible_dialog()
    check("a refused one says so in gh's own words",
          isinstance(dialog, Adw.AlertDialog)
          and dialog.get_heading() == "Merge stack and archive session failed"
          and dialog.get_body() == REFUSAL,
          (dialog.get_heading(), dialog.get_body()) if isinstance(dialog, Adw.AlertDialog) else dialog)
    check("…having reached perform as the archive merge, for the page's own PR",
          calls_of("pr_action")[2:] == [[practions.STACK_MERGE_ARCHIVE, PR_URL]], calls_of("pr_action"))
    check("…the rail held while it ran, as for any stack merge, and let go at the landing",
          len(log) == 6 and log[4][:3] == (True, False, True) and log[5][:2] == (False, True), log)
    check("…the page read again, as after any failed stack merge",
          len(calls_of("pr_detail")) > state["reads_before"])
    check("…and the session not archived", state["archived"] == [], state["archived"])
    if isinstance(dialog, Adw.AlertDialog):
        dialog.close()
    e2e_service.update_stubs(pr_action=None)
    return later(step_archive_again, 300)


def step_archive_again() -> bool:
    menu = alternate_menu(state["page"]._actions)
    row = row_in(menu, "Merge stack and archive session") if menu is not None else None
    check("the row is there again after the refusal, in a menu of its own",
          row is not None and menu.get_visible())
    if row is None:
        return done()
    row.emit("clicked")
    return later(step_archive_ask, 400)


def step_archive_ask() -> bool:
    dialog = state["win"].get_visible_dialog()
    check("…and asks again", isinstance(dialog, Adw.AlertDialog), dialog)
    if not isinstance(dialog, Adw.AlertDialog):
        return done()
    check("…nothing archived on the asking", state["archived"] == [], state["archived"])
    dialog.set_close_response("confirm")
    dialog.close()
    log = state["busy_log"]
    return wait_for(lambda: len(log) >= 8 and log[-1][0] is False, step_archive_done)


def step_archive_done() -> bool:
    page = state["page"]
    log = state["busy_log"]
    check("a stack merge that lands reaches perform as the archive merge",
          calls_of("pr_action")[3:] == [[practions.STACK_MERGE_ARCHIVE, PR_URL]], calls_of("pr_action"))
    check("…and then archives the session, once",
          len(state["archived"]) == 1, state["archived"])
    check("…after the landing, the bar and the rail still held for the page's re-read",
          state["archived"] == [(True, False)], state["archived"])
    check("…the rail held from the press until that re-read",
          len(log) == 8 and log[6][:3] == (True, False, True) and log[7][:2] == (False, True)
          and log[7][3] > log[6][3], log)
    check("…every live PR of the stack marked due again",
          state["invalidated"][-1] == [f"{BASE_URL}/{n}" for n in TIP], state["invalidated"])
    check("…and no dialog for a merge that worked", state["win"].get_visible_dialog() is None)
    check("…the bar and the rail live again",
          page._actions.get_sensitive() and page._rail.get_sensitive() and not page._actions._running)
    return land(detail(stack_of(extension=True)), step_middle_menu)


# -- the same, from a pull request that is not the top of its stack -----------------

WARNING_BODY = (
    "#56, #57 above it stay open after this merge. The session is archived with "
    "the rest of the stack unmerged. Merges #53, #54, #55 into main in one "
    "all-or-nothing operation, using the repository's merge method. GitHub applies "
    "branch protection when the merge runs. The session is archived once the merge "
    "lands — you can bring it back with Undo, or from “Show archived”."
)


def press_archive_row(then) -> bool:
    menu = alternate_menu(state["page"]._actions)
    row = row_in(menu, "Merge stack and archive session") if menu is not None else None
    check("Merge stack and archive session is a row of the right-click from the middle too",
          row is not None and menu.get_visible())
    if row is None:
        return done()
    row.emit("clicked")
    return later(then, 400)


def middle_warning(label: str) -> Adw.AlertDialog | None:
    """The dialog showing, held to the from-the-middle warning."""
    dialog = state["win"].get_visible_dialog()
    check(label, isinstance(dialog, Adw.AlertDialog), dialog)
    if not isinstance(dialog, Adw.AlertDialog):
        return None
    check("…a warning that the PR is not the top of its stack",
          dialog.get_heading() == "#55 is not the top of its stack", dialog.get_heading())
    check("…naming the pull requests that stay open above, then the merge and the archive",
          dialog.get_body() == WARNING_BODY, dialog.get_body())
    check("…its button Merge & archive anyway, in the merge green",
          dialog.get_response_label("confirm") == "Merge & archive anyway"
          and dialog.has_css_class("pr-merge-confirm"),
          dialog.get_response_label("confirm"))
    return dialog


def step_middle_menu() -> bool:
    """55 of 53..57, with 56 and 57 open above it."""
    page = state["page"]
    check("in the middle of its stack the header is Merge stack, the archive behind it",
          header_keys(page) == [practions.STACK_MERGE]
          and practions.STACK_MERGE_ARCHIVE in [a.key for a in page._actions._alternates],
          [a.key for a in page._actions._alternates])
    state["actions_before"] = len(calls_of("pr_action"))
    state["archived_before"] = len(state["archived"])
    return press_archive_row(step_middle_ask)


def step_middle_ask() -> bool:
    dialog = middle_warning("pressed on a middle PR, Merge stack and archive session asks")
    if dialog is None:
        return done()
    dialog.set_close_response("cancel")
    dialog.close()
    return later(step_middle_cancelled, 300)


def step_middle_cancelled() -> bool:
    page = state["page"]
    check("…and, cancelled, merges nothing and archives nothing",
          len(calls_of("pr_action")) == state["actions_before"]
          and len(state["archived"]) == state["archived_before"]
          and not page._actions.running and page._rail.get_sensitive()
          and len(state["busy_log"]) == 8,
          (calls_of("pr_action"), state["archived"], state["busy_log"]))
    # With the merges' dialog turned off the warning is still asked.
    state["confirm_merges"] = False
    return press_archive_row(step_middle_ask_unasked)


def step_middle_ask_unasked() -> bool:
    dialog = middle_warning("with merge confirmations off it asks all the same")
    if dialog is None:
        return done()
    check("…nothing run on the asking",
          len(calls_of("pr_action")) == state["actions_before"]
          and len(state["archived"]) == state["archived_before"],
          (calls_of("pr_action"), state["archived"]))
    dialog.set_close_response("confirm")
    dialog.close()
    log = state["busy_log"]
    return wait_for(lambda: len(log) >= 10 and log[-1][0] is False, step_middle_done)


def step_middle_done() -> bool:
    page = state["page"]
    log = state["busy_log"]
    state["confirm_merges"] = True
    check("accepted, it reaches perform as the archive merge",
          calls_of("pr_action")[state["actions_before"]:] == [[practions.STACK_MERGE_ARCHIVE, PR_URL]],
          calls_of("pr_action"))
    check("…and then archives the session, once, after the landing",
          state["archived"][state["archived_before"]:] == [(True, False)], state["archived"])
    check("…the rail held from the press until the page's re-read",
          len(log) == 10 and log[8][:3] == (True, False, True) and log[9][:2] == (False, True)
          and log[9][3] > log[8][3], log)
    check("…and no dialog for a merge that worked", state["win"].get_visible_dialog() is None)
    check("…the bar and the rail live again",
          page._actions.get_sensitive() and page._rail.get_sensitive() and not page._actions._running)
    # The bottom of a stack: the header keeps the plain merge there.
    return land(detail(stack_of(BOTTOM, extension=True), passed=3), step_bottom_menu)


# -- the plain merge and archive, from the bottom of a stack ------------------------

PLAIN_WARNING_BODY = (
    "#56, #57 above it stay open after this merge. The session is archived with "
    "the rest of the stack unmerged. Its checks have passed. This merges the pull "
    "request on GitHub now. The session is archived once the merge lands — you can "
    "bring it back with Undo, or from “Show archived”."
)


def press_plain_archive(then) -> bool:
    menu = alternate_menu(state["page"]._actions, practions.MERGE)
    row = row_in(menu, "Merge and archive session") if menu is not None else None
    check("Merge and archive session is a row of the bottom PR's right-click",
          row is not None and menu.get_visible())
    if row is None:
        return done()
    row.emit("clicked")
    return later(then, 400)


def plain_warning(label: str) -> Adw.AlertDialog | None:
    dialog = state["win"].get_visible_dialog()
    check(label, isinstance(dialog, Adw.AlertDialog), dialog)
    if not isinstance(dialog, Adw.AlertDialog):
        return None
    check("…the same warning, then the plain merge's own question",
          dialog.get_heading() == "#55 is not the top of its stack"
          and dialog.get_body() == PLAIN_WARNING_BODY
          and dialog.get_response_label("confirm") == "Merge & archive anyway"
          and dialog.has_css_class("pr-merge-confirm"),
          (dialog.get_heading(), dialog.get_body(), dialog.get_response_label("confirm")))
    return dialog


def step_bottom_menu() -> bool:
    """55 at the bottom of 55..57: nothing open below, two open above."""
    page = state["page"]
    check("at the bottom of its stack the header is the plain Merge",
          header_keys(page) == [practions.MERGE], header_keys(page))
    check("…with the plain Merge and archive session behind it",
          [a.key for a in page._actions._alternates] == [practions.MERGE_ARCHIVE, practions.CLOSE],
          [a.key for a in page._actions._alternates])
    state["actions_before"] = len(calls_of("pr_action"))
    state["archived_before"] = len(state["archived"])
    return press_plain_archive(step_bottom_ask)


def step_bottom_ask() -> bool:
    dialog = plain_warning("pressed on the bottom PR of a stack, it asks")
    if dialog is None:
        return done()
    dialog.set_close_response("cancel")
    dialog.close()
    return later(step_bottom_cancelled, 300)


def step_bottom_cancelled() -> bool:
    check("…and, cancelled, merges nothing and archives nothing",
          len(calls_of("pr_action")) == state["actions_before"]
          and len(state["archived"]) == state["archived_before"]
          and not state["page"]._actions.running,
          (calls_of("pr_action"), state["archived"]))
    state["confirm_merges"] = False
    return press_plain_archive(step_bottom_ask_unasked)


def step_bottom_ask_unasked() -> bool:
    dialog = plain_warning("with merge confirmations off it asks all the same")
    if dialog is None:
        return done()
    dialog.set_close_response("confirm")
    dialog.close()
    return wait_for(lambda: len(state["archived"]) > state["archived_before"], step_bottom_done)


def step_bottom_done() -> bool:
    page = state["page"]
    state["confirm_merges"] = True
    check("accepted, it reaches perform as the plain merge and archive",
          calls_of("pr_action")[state["actions_before"]:] == [[practions.MERGE_ARCHIVE, PR_URL]],
          calls_of("pr_action"))
    check("…and then archives the session, once",
          len(state["archived"]) == state["archived_before"] + 1, state["archived"])
    check("…no stack merge having held the rail", len(state["busy_log"]) == 10, state["busy_log"])
    check("…and no dialog for a merge that worked", state["win"].get_visible_dialog() is None)
    # A draft in the stack, beside the same session to archive.
    return wait_for(
        lambda: not page._fetching and not page._actions.running,
        lambda: land(
            detail(stack_of(states={PR_NUMBER: "DRAFT"}, extension=True), state="DRAFT", passed=3),
            step_stacked_draft,
        ),
    )


# -- a draft in a stack ------------------------------------------------------------

READY_ARCHIVE_LABEL = "Mark ready, merge & archive session"


def step_stacked_draft() -> bool:
    page = state["page"]
    bar = page._actions
    check("a draft in a stack reads Ready", header_keys(page) == [practions.READY], header_keys(page))
    check("…with Mark ready & merge behind it, and no ready, merge & archive",
          [a.key for a in bar._alternates] == [practions.READY_MERGE, practions.CLOSE],
          [a.key for a in bar._alternates])
    menu = alternate_menu(bar, practions.READY)
    labels = labels_in(menu) if menu is not None else []
    check("…its right-click's menu with no such row",
          menu is not None and menu.get_visible()
          and "Mark ready & merge" in labels and READY_ARCHIVE_LABEL not in labels, labels)
    if menu is not None:
        menu.popdown()
    return land(detail(None, known=True, state="DRAFT", passed=3), step_plain_draft)


def step_plain_draft() -> bool:
    page = state["page"]
    bar = page._actions
    check("a draft in no stack keeps Mark ready, merge & archive session",
          [a.key for a in bar._alternates]
          == [practions.READY_MERGE, practions.READY_MERGE_ARCHIVE, practions.CLOSE]
          and READY_ARCHIVE_LABEL in [a.label for a in bar._alternates],
          [a.key for a in bar._alternates])
    del HOST.archive  # the class's None again
    return land(detail(stack_of(size=9, hidden_below=3, extension=True)), step_narrow)


def step_narrow() -> bool:
    """The 320 px [verify]: a page at its own minimum width with the rail
    shown lays out with no GTK warning. In a short window, with the page's
    own PR near the bottom of a long stack, its node is scrolled into view."""
    # The page first loads in no stack, so the window's height is read as
    # this display realizes the size the step asks for (Xvfb's X11 window
    # comes out 10 px short of it, a Wayland one exactly), then the stack
    # lands on the same page.
    e2e_service.update_stubs(pr_detail=prdetail.detail_record(detail(None, known=True, url=MIXED_URL)))
    remoteprs.forget_details()  # or it would draw what the page before it read
    state["capture"] = capture_start()
    # libadwaita's windows are 360 px at the least: a fixed 40 px strut
    # beside the page leaves it exactly its own 320.
    win = Adw.ApplicationWindow(application=app, default_width=NARROW_WINDOW, default_height=NARROW_HEIGHT)
    page = make_page(PullRequest(number=PR_NUMBER, url=PR_URL, repository=REPO))
    page.set_hexpand(True)
    strut = Gtk.Box()
    strut.set_size_request(NARROW_WINDOW - NARROW_PAGE, -1)
    row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
    row.append(strut)
    row.append(page)
    win.set_content(row)
    win.present()
    state["narrow"] = (win, page)
    return later(step_narrow_unstacked, 800)


def step_narrow_unstacked() -> bool:
    win, page = state["narrow"]
    if page._detail is None and state.setdefault("narrow_waits", 0) < 20:
        state["narrow_waits"] += 1
        return later(step_narrow_unstacked, 250)
    state["narrow_height"] = win.get_height()
    print(f"  ..  the narrow window asked for {NARROW_HEIGHT} px tall and is {win.get_height()} px")
    long = tuple(range(100, 120))  # 20 PRs; the page's is the second from the bottom
    numbers_ = (100, PR_NUMBER, *long[2:])
    return land(detail(stack_of(numbers_), url=MIXED_URL), step_narrow_loaded, page=page)


def step_narrow_loaded() -> bool:
    win, page = state["narrow"]
    warnings = capture_stop(state["capture"])
    rail = page._rail
    minimum = page.measure(Gtk.Orientation.HORIZONTAL, -1)[0]
    content = page._rail.get_parent().measure(Gtk.Orientation.HORIZONTAL, -1)[0]
    print(f"  ..  the page's minimum width {minimum} px, the rail and views' {content} px")
    check("the narrow page shows the rail", rail.get_visible() and len(rail.nodes()) == 20)
    check("…a page with the rail asks for no more than 320 px", minimum <= NARROW_PAGE, minimum)
    check("…and is laid out 320 px wide", page.get_width() == NARROW_PAGE,
          (page.get_width(), win.get_width()))
    check("…with no GTK warning", warnings == [], warnings)
    check("…the window as tall as the step made it, before the stack",
          win.get_height() == state["narrow_height"], (win.get_height(), state["narrow_height"]))
    natural = rail.measure(Gtk.Orientation.VERTICAL, -1)[1]
    check("…shorter than the rail's natural height", natural > win.get_height(), (natural, win.get_height()))
    base_gap = rail.get_height() - bottom_of(rail._base, rail)
    check("…the base label at the rail's foot", 0 <= base_gap <= 8, (base_gap, rail.get_height()))
    check("…the rail's vertical minimum the five-node rail's",
          rail.measure(Gtk.Orientation.VERTICAL, -1)[0] == state["rail_minimum"],
          (rail.measure(Gtk.Orientation.VERTICAL, -1)[0], state["rail_minimum"]))
    node = node_for(rail, PR_NUMBER)
    adj = rail._scroller.get_vadjustment()
    top = top_of(node, rail._scroller)
    ok, bounds = node.compute_bounds(rail._scroller)
    check("…the rail scrolls in a short window", adj.get_upper() > adj.get_page_size(),
          (adj.get_upper(), adj.get_page_size()))
    check("…with the page's own node scrolled into view",
          ok and top >= 0 and top + bounds.get_height() <= adj.get_page_size() + 0.5,
          (top, adj.get_value(), adj.get_page_size()))
    # The page's URL is written in another case than the stack's entries.
    check("…its URL in another case than the stack's", page.pr_url == MIXED_URL, page.pr_url)
    check("…its own node still the current one", current(rail) == [str(PR_NUMBER)], current(rail))
    popover = page._stack_popover(node.entry, node.index)
    check("…whose popover offers no Open", buttons_in(popover) == {"Open": False, "Open on GitHub": True},
          buttons_in(popover))
    prstatus.absorb_entry(MIXED_URL, {"state": "OPEN", "checks": {"passed": 0, "failed": 3, "pending": 0}})
    HUB.emit("status-changed", MIXED_URL)
    check("…and whose mark follows the page's own status", node.drawn.failed == 3, node.drawn)
    win.destroy()
    # The page opened again, as a switch back to its session does: the stack
    # comes from the kept detail, drawn as the page is mapped.
    win = Adw.ApplicationWindow(application=app, default_width=NARROW_WINDOW, default_height=NARROW_HEIGHT)
    page = make_page(PullRequest(number=PR_NUMBER, url=PR_URL, repository=REPO))
    # After the page's own handler, on the same turn: nothing was fetched yet.
    page.connect("map", lambda page: state.setdefault("kept_nodes", len(page._rail.nodes())))
    win.set_content(page)
    win.present()
    state["narrow"] = (win, page)
    return later(step_reopened, 800)


def step_reopened() -> bool:
    win, page = state["narrow"]
    rail = page._rail
    check("a page opened again has its rail at once", state.get("kept_nodes") == 20, state.get("kept_nodes"))
    node = node_for(rail, PR_NUMBER)
    adj = rail._scroller.get_vadjustment()
    top = top_of(node, rail._scroller)
    check("…scrolled to its own node", adj.get_value() > 0 and 0 <= top < adj.get_page_size(),
          (top, adj.get_value(), adj.get_page_size()))
    win.destroy()
    # The click: a neighbour's page opens beside this one, in the dock. Its
    # own fetch answers nothing (the stub answers every URL alike), so it
    # keeps the URL it was opened for.
    e2e_service.update_stubs(pr_detail=None)
    state["capture"] = capture_start()
    rail = state["page"]._rail
    node_for(rail, CLICKED).emit("clicked")
    return later(step_opened, 1200)


def pr_pages() -> list:
    return [p for p in state["dock"].pages() if getattr(p, "page_kind", None) == "pr"]


def step_opened() -> bool:
    warnings = capture_stop(state["capture"])
    pages = pr_pages()
    check("clicking a neighbour opens a second PR page in the dock", len(pages) == 2, len(pages))
    check("…that neighbour's", [p.pr_url for p in pages[1:]] == [f"{BASE_URL}/{CLICKED}"],
          [p.pr_url for p in pages])
    check("…with no GTK warning", warnings == [], warnings)
    check("…and the first page keeps its rail", state["page"]._rail.get_visible()
          and len(state["page"]._rail.nodes()) == 5)
    return done()


def done() -> bool:
    global exit_code
    print(f"\n{PASSED} passed, {FAILED} failed")
    exit_code = 0 if FAILED == 0 else 1
    app.quit()
    return GLib.SOURCE_REMOVE


def deadline() -> bool:
    print("FAIL  the check ran past its deadline", file=sys.stderr)
    e2e_service._stop_all()
    os._exit(1)


GLib.timeout_add_seconds(120, deadline)
app.connect("activate", on_activate)
app.run([])
sys.exit(exit_code)
