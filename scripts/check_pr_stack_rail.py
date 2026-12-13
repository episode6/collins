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
the cache's own ``pr-status`` says so; the popovers; the rail beside the Files view; a 320 px page with the
rail shown laying out with no GTK warning (and its current node scrolled
into view in a short window); and a click on a neighbour opening its page
in the dock, with no GTK warning either.

Run it behind the headless wrapper, or a window opens on the user's screen.
"""

import os
import sys
import tempfile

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

from collins import i18n, prdetail, prstack, prstackrail, prstatus, prview  # noqa: E402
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


def stack_of(numbers=NUMBERS, size=None, hidden_below=0, states=None) -> prstack.PrStack:
    states = states or {}
    entries = tuple(entry(n, states.get(n, "OPEN")) for n in numbers)
    return prstack.PrStack(
        number=650,
        base="main",
        entries=entries,
        size=size if size is not None else len(entries),
        extension=False,
        hidden_below=hidden_below,
    )


def detail(stack=None, known: bool = True, url: str = PR_URL) -> prdetail.PullRequestDetail:
    pr = PullRequest(number=PR_NUMBER, url=url, repository=REPO, title="A title", state="OPEN")
    return prdetail.PullRequestDetail(
        summary=pr, body="First paragraph of the description.", author="me",
        created_at="2026-08-16T09:00:00Z", base_ref="stack-54", head_ref="stack-55",
        base_oid="a", head_oid="b", head_repository="", additions=1, deletions=1,
        changed_files=0, labels=(), checks=(), timeline=(), files=(), threads=(),
        viewer_is_author=True, stack=stack, stack_known=known,
    )


e2e_service.harness_link(stubs={"pr_detail": prdetail.detail_record(detail(stack_of()))})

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
        return ""

    @staticmethod
    def confirm_merges() -> bool:
        return True


HOST = Host()


def make_dock() -> PanelDock:
    terminal = Gtk.Label(label="agent", hexpand=True, vexpand=True)
    dock = PanelDock(terminal, None, "bottom")

    def factory():
        strip = PanelStrip(shell_factory=lambda sandboxed=False: None)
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
    return next((w for w in walk(node) if isinstance(w, Gtk.Popover)), None)


def labels_in(widget: Gtk.Widget) -> list[str]:
    return [w.get_label() for w in walk(widget) if isinstance(w, Gtk.Label) and w.get_visible()]


def buttons_in(widget: Gtk.Widget) -> dict[str, bool]:
    return {
        w.get_label(): w.get_visible()
        for w in walk(widget)
        if isinstance(w, Gtk.Button) and w.get_label()
    }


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
    # key's stand-in), as a right-click opens it.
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
    return step_narrow()


def step_narrow() -> bool:
    """The 320 px [verify]: a page at its own minimum width with the rail
    shown lays out with no GTK warning. In a short window, with the page's
    own PR near the bottom of a long stack, its node is scrolled into view."""
    # The page first loads in no stack, so the window's height is read as
    # this display realizes the size the step asks for (Xvfb's X11 window
    # comes out 10 px short of it, a Wayland one exactly), then the stack
    # lands on the same page.
    e2e_service.update_stubs(pr_detail=prdetail.detail_record(detail(None, known=True, url=MIXED_URL)))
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


GLib.timeout_add_seconds(90, deadline)
app.connect("activate", on_activate)
app.run([])
sys.exit(exit_code)
