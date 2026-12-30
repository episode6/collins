# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""No converted module hands out something that holds `self`.

`tests/weak_handlers.py` is the walker and says what it looks for;
`collins/weakly.py` is what to use instead. This keeps the obvious from coming
back. The gate is `scripts/check_widget_leak*.py`, which look at what is freed.
"""

import textwrap

import pytest
import weak_handlers

# The modules whose handlers all go through `weakly`: each of the widget leak's
# PRs adds the ones it converts.
CONVERTED = (
    "tabguard.py",
    "sidebar.py",
    "gitpage.py",
    "gitsidebar.py",
    "diffview.py",
    "commitcard.py",
    "gitoperation.py",
    "imagediff.py",
    "keyedslots.py",
    "sourcegutter.py",
    "contextmenu.py",
    "paneldock.py",
    "panelstrip.py",
    "paneldnd.py",
    "panedsizer.py",
    "ptyclient.py",
    "localterminal.py",
    "prview.py",
    "prstackrail.py",
    "prmenu.py",
    "mdwidgets.py",
    "bodyimages.py",
    "pictures.py",
    "copylabel.py",
    "composer.py",
    "growbox.py",
    "attachpanel.py",
    "editor.py",
    "editorwindow.py",
    "filetree.py",
    "quickopen.py",
    "mdpreview.py",
    "sandboxchip.py",
    "reachchip.py",
    "modelmenu.py",
    "newchatview.py",
    "remotefiles.py",
    "terminal.py",
)

# A strong site that is right, with the reason: (module, function, what) as the
# failing test prints it. For an owner that lives as long as the window, or for
# something the walker takes for a handler and is none.
STRONG_OK: dict[tuple[str, str, str], str] = {
    ("sidebar.py", "SessionSidebar.__init__", "set_filter_func"):
        "asked for every row; the sidebar is the window's, and no window is freed yet: "
        "goes with the PR that frees a closed one",
}
# How many calls the list covers. A second one in a function that has one is an
# edit here.
STRONG_OK_CALLS = 1

# A `set_parent` that is right: a custom container's own children. A popover is
# never one of these, it goes through `contextmenu`.
SET_PARENT_OK: dict[tuple[str, str, str], str] = {
    ("diffview.py", "_SplitPane.__init__", "set_parent"): "its two sides, unparented when it is disposed of",
    ("ptyclient.py", "PinBox.__init__", "set_parent"): "its one child, unparented when it is disposed of",
    ("prview.py", "_WrapRow.append", "set_parent"): "its buttons, unparented when it is disposed of",
    ("terminal.py", "PrChipRow.set_chips", "set_parent"): "its chips, unparented when it is disposed of",
    ("contextmenu.py", "popup_at", "set_parent"): "the popover, on its box: this is the one place",
    ("contextmenu.py", "popup_from", "set_parent"): "the popover, on its box: this is the one place",
}
SET_PARENT_OK_CALLS = 7


def test_no_strong_handler_in_a_converted_module():
    outside = [tuple(site) for site in weak_handlers.strong_sites(CONVERTED) if tuple(site) not in STRONG_OK]
    assert not outside, (
        "these hold `self` from something a widget holds: use weakly.connect / connect_fn / callback / fn "
        f"(or weakly.ref for weakref), or list it in STRONG_OK with its reason: {outside}"
    )


def test_the_allowlist_is_pinned_and_nothing_on_it_is_stale():
    sites = [tuple(site) for site in weak_handlers.strong_sites(CONVERTED)]
    assert set(STRONG_OK) <= set(sites)
    assert sum(site in STRONG_OK for site in sites) == STRONG_OK_CALLS
    assert all(reason.strip() for reason in STRONG_OK.values())


def test_no_converted_module_listens_to_a_widgets_own_end():
    """There is no list of exceptions: what must run at the end goes in the
    widget's explicit end, and what holds a resource gives it back there."""
    sites = [tuple(site) for site in weak_handlers.destroy_sites(CONVERTED)]
    assert not sites, f"a handler on `destroy` crashes when the collector frees its widget: {sites}"


def test_no_converted_module_listens_to_a_breakpoint():
    """No list of exceptions either: the bin says the same, and is freed."""
    sites = [tuple(site) for site in weak_handlers.breakpoint_sites(CONVERTED)]
    assert not sites, f"libadwaita never frees one: hear its bin's notify::current-breakpoint: {sites}"


def test_a_popover_is_parented_by_contextmenu_alone():
    sites = [tuple(site) for site in weak_handlers.set_parent_sites(CONVERTED)]
    outside = [site for site in sites if site not in SET_PARENT_OK]
    assert not outside, (
        "a popover goes through contextmenu.popup_at / popup_from; a container's own child is listed in "
        f"SET_PARENT_OK with its reason: {outside}"
    )
    assert set(SET_PARENT_OK) <= set(sites) and len(sites) == SET_PARENT_OK_CALLS
    assert all(reason.strip() for reason in SET_PARENT_OK.values())


def walked(body: str):
    """The walk of *body*, the inside of a method of a widget whose module also
    has a class `Child`."""
    source = "import weakref\nfrom weakref import WeakMethod as WM\nclass Child: pass\n"
    source += "class W:\n    def m(self, b):\n" + textwrap.indent(body, " " * 8)
    return weak_handlers.walk(source)


def found(body: str) -> list[str]:
    return [site.what for site in walked(body).found]


CATCHES = {
    'b.connect("clicked", self._go)': ["connect:clicked"],
    'b.connect_after("clicked", self._go)': ["connect_after:clicked"],
    'b.connect(f"notify::{b}", self._go)': ["connect:f'notify::{b}'"],
    'self.connect("map", self._go)': ["connect:map"],
    'b.connect("clicked", lambda *_: self._go(1))': ["connect:clicked"],
    'b.connect("clicked", print, self)': ["connect:clicked"],
    'b.connect("clicked", print, self._view)': ["connect:clicked"],
    'b.connect("clicked", partial(self._go, 1))': ["connect:clicked"],
    'b.connect("clicked", lambda *_, me=self: me.x)': ["connect:clicked"],
    'def go(*_):\n    self.x()\nb.connect("clicked", go)': ["connect:clicked"],
    'go = lambda *_: self.x()\nb.connect("clicked", go)': ["connect:clicked"],
    "b.set_draw_func(self._draw)": ["set_draw_func"],
    "b.add_tick_callback(self._tick)": ["add_tick_callback"],
    "b.set_filter_func(self._filter)": ["set_filter_func"],
    "b.set_sort_func(lambda a, c: self.order(a, c))": ["set_sort_func"],
    "b.set_header_func(self._header)": ["set_header_func"],
    "b.set_create_widget_func(self._make)": ["set_create_widget_func"],
    "b.set_create_popup_func(self._fill)": ["set_create_popup_func"],
    "b.bind_model(self._model, self._row)": ["bind_model"],
    "Gtk.CallbackAction.new(self._go)": ["CallbackAction.new"],
    "Gtk.CustomFilter.new(self._match, None)": ["CustomFilter.new"],
    "Gtk.CustomSorter.new(self._order)": ["CustomSorter.new"],
    'self.bind_property("a", b, "c", 0, lambda _b, v: self.x(v))': ["bind_property"],
    "Child(on_closed=self._on_closed)": ["Child(on_closed)"],
    "Child(b, self.on_closed)": ["Child(1)"],
    "mod.Child(done=lambda: self.x())": ["Child(done)"],
    "def go():\n    self.x()\nChild(go)": ["Child(0)"],
    "weakref.ref(b)": ["weakref.ref"],
    "weakref.WeakMethod(self._go)": ["weakref.WeakMethod"],
    "WM(self._go)": ["weakref.WeakMethod"],
}

# Leaks (but for the last), or can be, and the walker says nothing: the e2e check's to find.
MISSES = {
    "a name bound to a bound method": 'go = self._go\nb.connect("clicked", go)',
    "a default bound to one": 'go = self._go\nb.connect("clicked", lambda *_, run=go: run())',
    "another name for self": 'me = self\nb.connect("clicked", lambda *_: me.x())',
    "an argument that reaches the widget": 'b.connect("clicked", print, b.get_parent())',
    "a widget its own controller's handler captures": 'k.connect("pressed", lambda *_: b.get_name())',
    "a function that calls one that names self":
        'def a():\n    self.x()\ndef c(*_):\n    a()\nb.connect("clicked", c)',
    "a helper that connects for us": "wire(b, self._go)",
    "a child given its owner": "Child(self)",
    "a method not named like a handler": "Child(self._draw)",
    "a stored reference": "b.owner = self",
    "a class that is not converted": "Stranger(on_closed=self._on_closed)",
    "a source that runs on": "GLib.timeout_add(1000, self._tick)",
    # No leak, a TypeError on stderr once the owner has gone (`weakly.connect`).
    "a weakly.connect to a signal that returns flags, an enum or an integer with no `dead=`":
        'weakly.connect(b, "motion", self._on_motion)',
}

HONEST = {
    'weakly.connect(b, "clicked", self._go)',
    'weakly.connect_fn(b, "clicked", self, lambda self, *_: self.x())',
    'b.connect("clicked", weakly.callback(self._go))',
    "b.set_draw_func(weakly.callback(self._draw))",
    "b.bind_model(self._model, weakly.callback(self._row))",
    'self.bind_property("a", self._b, "c", 0)',
    'self.bind_property("a", self._b, "c", 0, lambda _b, v: not v)',
    "Child(on_closed=weakly.callback(self._on_closed))",
    "Child(title=self._title, view=self._view)",
    'b.connect("clicked", lambda button: button.get_name())',
    'def go(self):\n    self.x()\nb.connect("clicked", go)',
    "self._owner_ref = weakly.ref(b)",
    "self.link.connect()",
}


ON_DESTROY = {
    'b.connect("destroy", print)': ["connect:destroy"],
    'self.connect("destroy", self._go)': ["connect:destroy"],
    'b.connect_after("destroy", lambda *_: None)': ["connect_after:destroy"],
    'weakly.connect(self, "destroy", self._go)': ["connect:destroy"],
    'weakly.connect_fn(b, "destroy", self, lambda self, *_: self.x())': ["connect_fn:destroy"],
    # Missed: a signal that is no literal, a detail, one with another name that
    # a widget sends at its free too (`weakly`'s handler is safe on those).
    'end = "destroy"\nb.connect(end, print)': [],
    'weakly.connect(b, "row-selected", self._go)': [],
    # Not a widget's own end.
    'weakly.connect(b, "unrealize", self._go)': [],
    'b.emit("destroy")': [],
}

ON_BREAKPOINT = {
    'b.connect("apply", lambda *_: self.x())': ["connect:apply"],
    'b.connect_after("unapply", print)': ["connect_after:unapply"],
    'weakly.connect(b, "apply", self._go, True, drop=True)': ["connect:apply"],
    'weakly.connect_fn(b, "unapply", self, lambda self, *_: self.x())': ["connect_fn:unapply"],
    'said = "apply"\nb.connect(said, print)': [],  # missed
    'weakly.connect(b, "notify::current-breakpoint", self._go, drop=True)': [],
    "b.add_setter(self._paned, 'visible', False)": [],
    'b.emit("apply")': [],
}

PARENTS = {
    "popover.set_parent(b)": ["set_parent"],
    "self._left.set_parent(self)": ["set_parent"],
    "contextmenu.popup_at(popover, b, 1, 2)": [],
    "popover.get_parent()": [],
    "put = popover.set_parent\nput(b)": [],  # missed
}


@pytest.mark.parametrize("spelling", sorted(ON_DESTROY))
def test_a_handler_on_a_widgets_own_end(spelling):
    assert [site.what for site in walked(spelling).on_destroy] == ON_DESTROY[spelling]


@pytest.mark.parametrize("spelling", sorted(ON_BREAKPOINT))
def test_a_handler_on_a_breakpoint(spelling):
    assert [site.what for site in walked(spelling).on_breakpoint] == ON_BREAKPOINT[spelling]


@pytest.mark.parametrize("spelling", sorted(PARENTS))
def test_a_widget_parented_by_hand(spelling):
    assert [site.what for site in walked(spelling).parents] == PARENTS[spelling]


@pytest.mark.parametrize("spelling", sorted(CATCHES))
def test_the_walker_catches(spelling):
    assert found(spelling) == CATCHES[spelling]


@pytest.mark.parametrize("why", sorted(MISSES))
def test_the_walker_is_known_to_miss(why):
    assert found(MISSES[why]) == []


@pytest.mark.parametrize("spelling", sorted(HONEST))
def test_the_walker_lets_through(spelling):
    assert found(spelling) == []


def test_a_site_is_named_by_its_module_its_function_and_what_it_is():
    source = 'class W:\n    def m(self):\n        def inner():\n            b.connect("x", self.go)\n'
    assert weak_handlers.sites_in(source, "w.py") == [("w.py", "W.m.inner", "connect:x")]
    source = "import weakref\nweakref.ref(1)\n"
    assert weak_handlers.sites_in(source, "w.py") == [("w.py", "<module>", "weakref.ref")]


def test_the_walker_reads_the_modules_it_is_named():
    """Of a module nobody has converted yet it has something to say."""
    assert ("window.py", "MainWindow.__init__") in {
        (site.module, site.function) for site in weak_handlers.strong_sites(("window.py",))
    }
