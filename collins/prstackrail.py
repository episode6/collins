# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The stack rail: a pull request's GitHub stack down the PR page's left edge.

A PR that is in a stack (``gh stack``, see prstack) shows the whole chain
beside both of its page's views: one node per pull request, the top of the
stack at the top, the branch the stack merges into named at the bottom, and
the page's own PR highlighted. Each node wears the mark every other PR
surface wears (`prmenu.status_icon`), read from the status cache, so a
neighbour's checks going red show here as they show on a chip. A click on a
neighbour opens that PR's own page beside the session; a right-click (or a
click on the page's own node, or the menu key or Shift+F10) opens the node's popover,
which the page builds (`popover_factory`).

The rail never fetches. It renders what the page hands it (`load`, a
`prstack.PrStack` off the page's detail) and re-reads the cache when the
page passes on the hub's news (`sync`). A refetch that describes the same
stack keeps every node's widget, so focus and an open popover survive it;
nodes that moved are reordered in place, new ones built, gone ones dropped.

Members the rail does not show (a stack cut to `prstack.MAX_ENTRIES`, or
one GitHub listed short) are a dim ``+N`` at the end they sit at: above the
nodes for `prstack.hidden_above`, under them for `PrStack.hidden_below`.

Everything is packed from the top and nothing in the rail expands: the
``+N`` below and the base label sit right under the bottom node, and what
is left of the page's height under them is empty rail. A stack taller than
the rail scrolls, and then those rows are at the rail's foot.

A node's tooltip is the title over `prstack.status_line`; the rail draws
the status cache's word for each PR (the stack's state only where the
cache holds none), the cache being put right on the service when the two
disagree (`prdetail._enrich_neighbours`).

Widget code: not unit-tested (tests/conftest.py blocks GTK); exercised by
scripts/check_pr_stack_rail.py.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

import gi

gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, Gdk, Gtk, Pango  # noqa: E402

from . import contextmenu, keyedslots, prmenu, prstack, prstatus, weakly  # noqa: E402
from .i18n import _  # noqa: E402
from .prstatus import PullRequest  # noqa: E402

# The rail's own width, before its 1 px end border (see app.py's CSS).
RAIL_WIDTH = 52
# A node's size: the mark over a five-digit number, with room to click.
NODE_WIDTH = 40
NODE_HEIGHT = 46
# The line drawn between two nodes, and between the nodes and the labels.
LINK_WIDTH = 2
LINK_HEIGHT = 10
# The base branch's label, in characters, before it ellipsizes.
_BASE_CHARS = 6


def _link() -> Gtk.Widget:
    """A connector: the short vertical line between two of the rail's rows."""
    link = Gtk.Box()
    link.add_css_class("pr-stack-link")
    link.set_size_request(LINK_WIDTH, LINK_HEIGHT)
    link.set_halign(Gtk.Align.CENTER)
    return link


def _hidden_label() -> Gtk.Label:
    label = Gtk.Label()
    label.add_css_class("dim-label")
    label.add_css_class("caption")
    label.add_css_class("pr-stack-more")
    label.set_halign(Gtk.Align.CENTER)
    return label


def _set_hidden(label: Gtk.Label, count: int) -> None:
    """Show *count* members not on the rail as ``+N``, or hide *label*."""
    label.set_visible(count > 0)
    if count <= 0:
        return
    label.set_label(f"+{count}")
    if count == 1:
        label.set_tooltip_text(_("1 more pull request on GitHub"))
    else:
        label.set_tooltip_text(_("{n} more pull requests on GitHub").format(n=count))


class _Node(Gtk.Button):
    """One pull request of the stack: its mark over its bare number."""

    def __init__(self, rail: StackRail) -> None:
        super().__init__()
        self._rail_ref = weakly.ref(rail)
        self.entry: prstack.StackEntry | None = None
        self.index = -1
        self.current = False
        # The PullRequest the mark was last drawn from: a widget swapped
        # whole, so only for news (the `_marked` idiom of the page's header).
        self.drawn: PullRequest | None = None
        self.add_css_class("flat")
        self.add_css_class("pr-stack-node")
        self.set_size_request(NODE_WIDTH, NODE_HEIGHT)
        self.set_halign(Gtk.Align.CENTER)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.set_halign(Gtk.Align.CENTER)
        box.set_valign(Gtk.Align.CENTER)
        self.mark_slot = Adw.Bin()
        self.mark_slot.set_halign(Gtk.Align.CENTER)
        box.append(self.mark_slot)
        self.number = Gtk.Label()
        self.number.add_css_class("caption")
        self.number.add_css_class("numeric")
        self.number.add_css_class("pr-stack-number")
        self.number.set_ellipsize(Pango.EllipsizeMode.END)
        box.append(self.number)
        self.set_child(box)
        weakly.connect(self, "clicked", self._on_clicked)
        secondary = Gtk.GestureClick(button=Gdk.BUTTON_SECONDARY)
        weakly.connect(secondary, "pressed", self._on_secondary)
        self.add_controller(secondary)
        keys = Gtk.EventControllerKey()
        weakly.connect(keys, "key-pressed", self._on_key)
        self.add_controller(keys)

    @property
    def _rail(self) -> StackRail | None:
        return self._rail_ref()

    def set_entry(self, entry: prstack.StackEntry, index: int, current: bool) -> None:
        self.entry = entry
        self.index = index
        self.number.set_label(str(entry.number))
        if current != self.current:
            self.current = current
            if current:
                self.add_css_class("pr-stack-current")
            else:
                self.remove_css_class("pr-stack-current")

    def draw(self, pr: PullRequest) -> None:
        """Wear *pr*'s mark, tooltip and name — the mark only when it moved."""
        if pr != self.drawn:
            self.mark_slot.set_child(prmenu.status_icon(pr))
            self.drawn = pr
        title = pr.title or (self.entry.title if self.entry else "") or ""
        # Plain text, never markup: a title is the repository's words.
        self.set_tooltip_text((title or _("Pull request")) + "\n" + prstack.status_line(pr))
        self.update_property(
            [Gtk.AccessibleProperty.LABEL],
            [_("Pull request {number}: {title}").format(number=pr.number, title=title)],
        )

    def _on_clicked(self, _button: Gtk.Button) -> None:
        if self.entry is None:
            return
        if self.current:
            self._rail.open_popover(self)
        else:
            self._rail.open_entry(self.entry)

    def _on_secondary(self, gesture: Gtk.GestureClick, _n: int, _x: float, _y: float) -> None:
        gesture.set_state(Gtk.EventSequenceState.CLAIMED)
        self._rail.open_popover(self)

    def _on_key(self, _controller, keyval: int, _keycode: int, state) -> bool:
        # The menu key, or Shift+F10 where a keyboard has none: GTK's own
        # context-menu keys, not one of the app's shortcuts.
        if keyval == Gdk.KEY_Menu or (
            keyval == Gdk.KEY_F10 and state & Gdk.ModifierType.SHIFT_MASK
        ):
            self._rail.open_popover(self)
            return True
        return False


class StackRail(Gtk.Box):
    """The stack a page's PR is in, as a column of nodes (see the module
    docstring). *open_pr(entry)* opens a neighbour's page;
    *popover_factory(entry, index)* builds a node's popover, or None for
    none. Both are the page's."""

    def __init__(
        self,
        open_pr: Callable[[prstack.StackEntry], None],
        popover_factory: Callable[[prstack.StackEntry, int], Gtk.Popover | None],
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class("pr-stack-rail")
        self.set_size_request(RAIL_WIDTH, -1)
        self._open_pr = open_pr
        self._popover_factory = popover_factory
        self._stack: prstack.PrStack | None = None
        self._current_url = ""
        self._repository: str | None = None
        # The node that was the page's own at the last load: a new one (or a
        # first showing) is scrolled into view (see `_reveal_current`).
        self._current_node: _Node | None = None
        # The popover last opened and the node it points at. It sits on the
        # nodes' box (`contextmenu`), so a node that goes has it closed.
        self._popover_ref: Callable[[], Gtk.Popover | None] | None = None
        self._popover_url = ""
        # `_reveal_current` waiting for a first map: the handler, and the node.
        self._reveal_handler = 0
        self._reveal_ref: Callable[[], _Node | None] | None = None

        self._above = _hidden_label()
        self._above.set_visible(False)
        self.append(self._above)

        self._nodes_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self._nodes_box.set_halign(Gtk.Align.CENTER)
        self._slots = keyedslots.BoxSlots(self._nodes_box)
        # Packed from the top; nothing in the rail expands. The scrolled
        # window takes its natural height, so the rows under it sit right
        # under the bottom node, and a stack taller than the rail scrolls
        # with those rows at the rail's foot.
        self._scroller = Gtk.ScrolledWindow(child=self._nodes_box)
        self._scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._scroller.set_propagate_natural_width(True)
        self._scroller.set_propagate_natural_height(True)
        self.append(self._scroller)

        # Under the nodes: the members hidden below them, then the base.
        self._below_link = _link()
        self._below_link.set_visible(False)
        self.append(self._below_link)
        self._below = _hidden_label()
        self._below.set_visible(False)
        self.append(self._below)

        self._base_link = _link()
        self._base_link.set_visible(False)
        self.append(self._base_link)
        self._base = Gtk.Label()
        self._base.add_css_class("dim-label")
        self._base.add_css_class("caption")
        self._base.add_css_class("pr-stack-base")
        self._base.set_max_width_chars(_BASE_CHARS)
        self._base.set_ellipsize(Pango.EllipsizeMode.END)
        self._base.set_halign(Gtk.Align.CENTER)
        self._base.set_visible(False)
        self.append(self._base)

    # -- what the page asks ---------------------------------------------------

    @property
    def stack(self) -> prstack.PrStack | None:
        """The stack last loaded, or None."""
        return self._stack

    def nodes(self) -> list[_Node]:
        """The node buttons, top of the stack first (the `+N` labels and the
        base are not nodes)."""
        return [w for w in self._slots.widgets if isinstance(w, _Node)]

    def load(self, stack: prstack.PrStack | None, current_url: str, repository: str | None) -> None:
        """Show *stack*, the page's own PR being the one at *current_url*.

        Patched by entry URL: a node whose PR is still in the stack keeps its
        widget, whatever else about it moved. None empties the rail.
        """
        if (
            stack == self._stack
            and current_url == self._current_url
            and repository == self._repository
        ):
            self.sync()
            return
        shown_before = self._stack is not None
        self._stack = stack
        self._current_url = current_url
        self._repository = repository
        if stack is None:
            for node in self.nodes():
                self._close_popover(node)
            self._slots.clear()
            self._current_node = None
            for widget in (self._above, self._below_link, self._below, self._base_link, self._base):
                widget.set_visible(False)
            return
        current_index = prstack.index_of(stack, current_url)
        items: list[tuple[object, object, Callable[[], Gtk.Widget]]] = []
        # Top of the stack first: the reverse of entries.
        for position, entry in enumerate(reversed(stack.entries)):
            if position:
                items.append((("link", entry.url), None, _link))
            items.append((("node", entry.url), None, lambda: _Node(self)))
        plan = self._slots.plan(items)
        for widget in plan.dropped:
            # A node on its way out has its open popover closed first: it
            # would point at nothing.
            self._close_popover(widget)
        plan.commit()
        nodes = self.nodes()
        current_node = None
        for node, index in zip(nodes, range(len(stack.entries) - 1, -1, -1), strict=True):
            entry = stack.entries[index]
            node.set_entry(entry, index, index == current_index)
            if index == current_index:
                current_node = node
        _set_hidden(self._above, prstack.hidden_above(stack))
        _set_hidden(self._below, stack.hidden_below)
        self._below_link.set_visible(stack.hidden_below > 0)
        self._base.set_visible(bool(stack.base))
        self._base_link.set_visible(bool(stack.base))
        if stack.base:
            self._base.set_label(stack.base)
            self._base.set_tooltip_text(_("The stack merges into {base}").format(base=stack.base))
        self.sync()
        if current_node is not None and (not shown_before or current_node is not self._current_node):
            self._reveal_current(current_node)
        self._current_node = current_node

    def set_busy(self, busy: bool) -> None:
        """Hold the rail insensitive while a stack merge the page started
        runs (and until the page has re-read itself after one that
        landed): several seconds in which no node may open a popover that
        offers the merge a second time."""
        self.set_sensitive(not busy)

    def sync(self) -> None:
        """Re-read every node's mark from the status cache (`prstatus.known`,
        a lookup: main-loop safe, and never a fetch)."""
        for node in self.nodes():
            if node.entry is not None:
                node.draw(self.entry_pr(node.entry))

    def entry_pr(self, entry: prstack.StackEntry) -> PullRequest:
        """*entry* as the status cache knows it: what a node draws, and what
        the page's popover and click read too, so the three agree.

        The page's own PR is looked up under the page's URL (the cache's key
        for it), which may differ in case from the stack's copy.
        """
        seed = prstack.entry_pr(entry, self._repository or "")
        stack = self._stack
        if stack is not None:
            current = prstack.index_of(stack, self._current_url)
            if current >= 0 and prstack.index_of(stack, entry.url) == current:
                seed = replace(seed, url=self._current_url)
        pr = prstatus.known(seed)
        if pr.state is None:
            # A cache entry with no state must not blank the stack's own.
            pr = replace(pr, state=entry.state)
        return pr

    # -- what a node asks -----------------------------------------------------

    def open_entry(self, entry: prstack.StackEntry) -> None:
        self._open_pr(entry)

    def open_popover(self, node: _Node) -> None:
        if node.entry is None:
            return
        popover = self._popover_factory(node.entry, node.index)
        if popover is None:
            return
        popover.set_position(Gtk.PositionType.RIGHT)
        self._popover_ref, self._popover_url = weakly.ref(popover), node.entry.url
        contextmenu.popup_from(popover, node)

    def popover_of(self, node: Gtk.Widget) -> Gtk.Popover | None:
        """The popover open at *node*, or None."""
        entry = getattr(node, "entry", None)
        if entry is None or entry.url != self._popover_url or self._popover_ref is None:
            return None
        popover = self._popover_ref()
        return popover if popover is not None and popover.get_parent() is not None else None

    def _close_popover(self, node: Gtk.Widget) -> None:
        contextmenu.close(self.popover_of(node))

    # -- scrolling ------------------------------------------------------------

    def _reveal_current(self, node: _Node) -> None:
        """Bring *node* into the scroller's view once it has been laid out:
        from the frame clock's layout phase, since an idle reads the bounds
        the last frame left (keyedslots.pin_scroll's idiom)."""
        scroller = self._scroller
        node_ref = weakly.ref(node)

        def place(scroller: Gtk.ScrolledWindow) -> None:
            node = node_ref()
            if node is None or node.get_parent() is None:
                return
            ok, bounds = node.compute_bounds(scroller)
            if not ok:
                return
            adj = scroller.get_vadjustment()
            top = bounds.get_y()
            bottom = top + bounds.get_height()
            page = adj.get_page_size()
            target = adj.get_value()
            if top < 0:
                target += top
            elif bottom > page:
                target += bottom - page
            adj.set_value(max(0.0, min(target, adj.get_upper() - page)))

        clock = scroller.get_frame_clock()
        if clock is None:
            # Not on screen yet: the map that puts it there lays it out, and
            # the first frame after it is when the bounds mean anything.
            self._reveal_ref = node_ref
            if not self._reveal_handler:
                self._reveal_handler = weakly.connect(scroller, "map", self._on_first_map)
            return
        layout: list[int] = []

        def on_layout(scroller: Gtk.ScrolledWindow, clock: Gdk.FrameClock) -> None:
            clock.disconnect(layout[0])
            place(scroller)

        # The clock is the window's and does not keep a closed page's rail.
        layout.append(weakly.connect_fn(clock, "layout", scroller, on_layout, after=True))
        clock.request_phase(Gdk.FrameClockPhase.LAYOUT)

    def _on_first_map(self, scroller: Gtk.ScrolledWindow) -> None:
        scroller.disconnect(self._reveal_handler)
        self._reveal_handler = 0
        node = self._reveal_ref() if self._reveal_ref is not None else None
        if node is not None:
            self._reveal_current(node)
