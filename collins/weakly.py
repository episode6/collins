# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""Handlers, callbacks and back-references that do not keep their owner alive.

**Nothing a widget holds may hold the widget.** Python's collector cannot see
into GTK: a widget something in C holds keeps its instance dictionary and its
signal closures alive from where the collector does not look, so a strong path
from a child, a controller, an action or a buffer of a widget back to that
widget is a cycle nobody ever frees (the sharp-edges skill has the shapes).
What a widget hands down therefore goes through here:

- `connect` / `connect_fn` for a signal handler,
- `callback` / `fn` for any other callable (a draw function, a filter, an
  `on_closed=`),
- `ref` for a child that needs its owner,
- `keep` for a plain helper that only its own handlers kept alive,
- `landing` for the opposite: work a person started that has to finish, whatever
  closes meanwhile.

**Why not `weakref`.** In PyGObject a wrapper no Python object holds is dropped
while its GObject lives, and made again when Python next sees the object: its
attributes come back, its identity does not. A Python weak reference to a
widget that only its parent holds is therefore dead while the widget is on
screen, and a handler behind a `weakref.WeakMethod` silently stops running.
`GObject.Object.weak_ref()` follows the GObject instead, and hands out a
wrapper for as long as it lives.

**Nothing runs when an owner dies**: the collector runs on any thread, and GTK
is touched from the main loop only. A handler whose owner is gone disconnects
itself at the next emission, on the thread that emits.

Standard library only, with no `gi` import: a GObject is told by its
`weak_ref` method.
"""

from __future__ import annotations

import itertools
import logging
import types
import weakref
from collections import Counter
from collections.abc import Callable

log = logging.getLogger(__name__)

# Handlers called after their owner was gone, by the handler's qualified name
# and whether the emitter was still in a window. A closed page's handler on
# something that outlives it is one of these once, and is right. One on a
# widget that is still shown says that its owner died early: a plain helper
# nobody holds any more (`keep`).
dead_calls: Counter = Counter()

# `landing`'s functions, until each has run its once.
_landings: dict[int, Callable] = {}
_tokens = itertools.count(1)

_REF = "_weakly_ref"
_KEPT = "_weakly_kept"


def ref(obj) -> Callable[[], object | None]:
    """A callable that answers *obj* while it lives and None after. For a
    GObject that is the life of the object and not of its wrapper. What cannot
    be referenced weakly (a `str`, an `int`) is a `TypeError`: nothing here
    falls back to a strong reference."""
    weak_ref = getattr(obj, "weak_ref", None)
    if not callable(weak_ref):
        return weakref.ref(obj)
    # One is enough for an owner of many handlers; the instance dictionary
    # follows the GObject.
    held = getattr(obj, "__dict__", None)
    if held is None:
        return weak_ref()
    made = held.get(_REF)
    if made is None:
        made = held[_REF] = weak_ref()
    return made


def _is_or_binds(value, owner) -> bool:
    """Whether *value* is *owner* or a bound method of it."""
    return value is owner or getattr(value, "__self__", None) is owner


def _check_args(owner, args) -> None:
    if any(_is_or_binds(arg, owner) for arg in args):
        raise ValueError("weakly: an argument is the owner (or a method of it) and would keep it alive")


def _check_function(owner, function) -> None:
    """One level only: what a function reaches further down is for
    `scripts/check_widget_leak*.py` to find."""
    held = [getattr(function, "__self__", None)]
    held += getattr(function, "__defaults__", None) or ()
    held += (getattr(function, "__kwdefaults__", None) or {}).values()
    for cell in getattr(function, "__closure__", None) or ():
        try:
            held.append(cell.cell_contents)
        except ValueError:  # not bound yet
            continue
    if any(_is_or_binds(value, owner) for value in held):
        raise ValueError(f"weakly: {_name(function)} holds its owner; take it as the first parameter")


def _split(method) -> tuple:
    """The owner of a bound method, and its function."""
    if not isinstance(method, types.MethodType):
        raise TypeError(f"weakly: a bound method is needed, not {method!r}")
    return method.__self__, method.__func__


def _name(function) -> str:
    return getattr(function, "__qualname__", None) or repr(function)


def _callback(owner, function, args: tuple, drop: bool, dead) -> Callable:
    _check_args(owner, (*args, dead))
    owner_ref = ref(owner)

    def call(*emitted, **named):
        owner = owner_ref()
        if owner is None:
            return dead
        return function(owner, *args) if drop else function(owner, *emitted, *args, **named)

    return call


def landing(function: Callable) -> Callable:
    """*function*, with all it holds, kept until the one call of what this
    answers: for a write in flight (a comment being posted, a file being
    uploaded), whose widget has work to do when the answer lands even if its
    page has closed. The worker thread is handed the callable and posts it to
    the main loop; it holds a number, so the last reference to a widget is never
    dropped on that thread. Ask for it, and call it, on the main thread. One
    that is never called keeps its widget for good."""
    token = next(_tokens)
    _landings[token] = function

    def land(*args):
        run = _landings.pop(token, None)
        return run(*args) if run is not None else None

    return land


def callback(method, *args, drop: bool = False, dead=None) -> Callable:
    """*method*, a bound method, without its owner being held. Called with what
    the caller passes, by keyword too, and then *args* (*args* alone with
    *drop*). With the owner gone it answers *dead*: 0 for a sort function, False
    for a filter; a GLib source that gets None is removed. *args* are held
    strongly."""
    owner, function = _split(method)
    return _callback(owner, function, args, drop, dead)


def fn(owner, function, *args, drop: bool = False, dead=None) -> Callable:
    """`callback` for a lambda, which gets *owner* as its first parameter and
    must not capture it."""
    _check_function(owner, function)
    return _callback(owner, function, args, drop, dead)


def _rooted(source) -> bool:
    """Whether *source* is a widget in a window, or a controller on one."""
    get_widget = getattr(source, "get_widget", None)
    widget = get_widget() if callable(get_widget) else source
    get_root = getattr(widget, "get_root", None)
    return callable(get_root) and get_root() is not None


class _Handler:
    """What `connect` hands to the signal.

    An object and not a nested function, for the signals a widget still sends
    while it is freed (its `destroy`, a list box's `row-selected`): when it is
    the collector that frees it, what is connected there may have been cleared
    first. Python crashes calling a function it has cleared. This finds its
    slots gone and answers None: `dead` went with them, so a signal that wants
    a number of it prints a TypeError, once."""

    __slots__ = ("signal", "owner_ref", "function", "args", "drop", "dead", "connected")

    def __init__(self, signal: str, owner_ref, function, args: tuple, drop: bool, dead) -> None:
        self.signal, self.owner_ref, self.function = signal, owner_ref, function
        self.args, self.drop, self.dead = args, drop, dead
        self.connected: int | None = None

    def __call__(self, source, *emitted):
        try:
            owner_ref, function, args, drop = self.owner_ref, self.function, self.args, self.drop
            dead, connected = self.dead, self.connected
        except AttributeError:
            return None
        owner = owner_ref()
        if owner is not None:
            return function(owner, *args) if drop else function(owner, source, *emitted, *args)
        name, rooted = _name(function), _rooted(source)
        dead_calls[name, rooted] += 1
        log.debug("%s of %r: the owner of %s is gone (rooted: %s)", self.signal, source, name, rooted)
        if connected is not None:
            self.connected = None
            source.disconnect(connected)
        return dead


def _connect(emitter, signal: str, owner, function, args: tuple, drop: bool, after: bool, dead) -> int:
    _check_args(owner, (*args, dead))
    handler = _Handler(signal, ref(owner), function, args, drop, dead)
    handler.connected = (emitter.connect_after if after else emitter.connect)(signal, handler)
    return handler.connected


def connect(emitter, signal: str, method, *args, drop: bool = False, after: bool = False, dead=None) -> int:
    """`emitter.connect(signal, method, *args)` without the owner of *method*
    being held; `connect_after` with *after*. With *drop* the method gets
    *args* alone, which is `lambda *_: self.method(arg)`. The id returned is
    any handler id, and the one way to block or disconnect it: the `_by_func`
    calls do not know the method. *args* are held strongly: one that leads
    back to the emitter's own tree is a leak.

    With the owner gone the signal gets *dead*, once. None is right for a void
    signal and reads as False for a boolean one. For one that returns a number,
    an enum or flags pass a value of that type (`dead=Gdk.DragAction(0)` for a
    drop target's `motion`): PyGObject makes 0 of a None there and prints a
    TypeError. Nothing here can tell that it was needed."""
    owner, function = _split(method)
    return _connect(emitter, signal, owner, function, args, drop, after, dead)


def connect_fn(
    emitter, signal: str, owner, function, *args, drop: bool = False, after: bool = False, dead=None
) -> int:
    """`connect` for a lambda, which gets *owner* as its first parameter, the
    emitter as its second, and must not capture the owner."""
    _check_function(owner, function)
    return _connect(emitter, signal, owner, function, args, drop, after, dead)


def keep(holder, obj):
    """Have *holder* keep *obj*, and answer it: for a plain helper on a widget
    whose handlers, once weak, no longer keep it. What is kept must refer to
    its holder, and to anything above it, weakly."""
    holder.__dict__.setdefault(_KEPT, []).append(obj)
    return obj
