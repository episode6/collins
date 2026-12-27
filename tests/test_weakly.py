# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""Unit tests for the helper that holds nothing (`collins/weakly.py`), on
stand-ins for GObjects. What real ones do is `check_widget_leak.py`'s
`weakly_live`."""

import gc
import weakref

import pytest

from collins import weakly


class Fake:
    """What `weakly` needs of a GObject. `weak_ref` follows the object, not
    the Python wrapper: `die()` ends it while the wrapper is still held."""

    def __init__(self) -> None:
        self.alive = True
        self.refs_made = 0
        self.handlers: dict[int, tuple[str, object, bool]] = {}
        self.disconnected: list[int] = []
        self._ids = 100

    def weak_ref(self):
        self.refs_made += 1
        # As GObject's: the object while it lives, and not kept by asking.
        wrapper = weakref.ref(self)
        return lambda: held if (held := wrapper()) is not None and held.alive else None

    def die(self) -> None:
        self.alive = False

    def connect(self, signal, handler, _after=False) -> int:
        self._ids += 1
        self.handlers[self._ids] = (signal, handler, _after)
        return self._ids

    def connect_after(self, signal, handler) -> int:
        return self.connect(signal, handler, True)

    def disconnect(self, handler_id) -> None:
        self.disconnected.append(handler_id)
        del self.handlers[handler_id]

    def emit(self, signal, *args):
        answer = None
        for name, handler, _after in list(self.handlers.values()):
            if name == signal:
                answer = handler(self, *args)
        return answer


class Owner(Fake):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[tuple] = []

    def hit(self, *args):
        self.calls.append(args)
        return "hit"


class Plain:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    def hit(self, *args):
        self.calls.append(args)
        return "hit"


@pytest.fixture(autouse=True)
def _no_dead_calls():
    weakly.dead_calls.clear()
    yield
    weakly.dead_calls.clear()


# -- ref ---------------------------------------------------------------------


def test_a_gobject_is_followed_by_its_own_weak_reference():
    owner = Owner()
    held = weakly.ref(owner)
    assert held() is owner
    owner.die()  # the GObject, with its wrapper still here
    assert held() is None


def test_a_plain_object_is_followed_by_pythons():
    owner = Plain()
    held = weakly.ref(owner)
    assert held() is owner
    del owner
    gc.collect()
    assert held() is None


@pytest.mark.parametrize("constant", ["session", 7, None, ("dock", 1)])
def test_what_has_no_weak_reference_is_an_error_and_never_held(constant):
    with pytest.raises(TypeError):
        weakly.ref(constant)


def test_one_reference_per_gobject_is_made_and_used_again():
    owner = Owner()
    first = weakly.ref(owner)
    assert weakly.ref(owner) is first
    weakly.callback(owner.hit)
    weakly.connect(Fake(), "x", owner.hit)
    assert owner.refs_made == 1


def test_an_object_with_no_instance_dictionary_is_asked_each_time():
    class Slotted:
        __slots__ = ("made",)

        def __init__(self) -> None:
            self.made = 0

        def weak_ref(self):
            self.made += 1
            return lambda: "it"

    owner = Slotted()
    assert weakly.ref(owner)() == weakly.ref(owner)() == "it"
    assert owner.made == 2


# -- callback and fn ---------------------------------------------------------


def test_a_callback_passes_what_it_is_called_with_and_then_its_own():
    owner = Owner()
    assert weakly.callback(owner.hit, "mine")("theirs", 2) == "hit"
    assert owner.calls == [("theirs", 2, "mine")]


def test_a_callback_that_drops_passes_its_own_alone():
    owner = Owner()
    weakly.callback(owner.hit, "mine", drop=True)("theirs", 2)
    weakly.callback(owner.hit, drop=True)("theirs", 2)
    assert owner.calls == [("mine",), ()]


@pytest.mark.parametrize("kind", [Owner, Plain])
def test_a_callback_does_not_keep_its_owner_and_answers_dead_after(kind):
    owner = kind()
    gone = weakref.ref(owner)
    plain, sort = weakly.callback(owner.hit), weakly.callback(owner.hit, dead=0)
    del owner
    gc.collect()
    assert gone() is None
    assert plain("x") is None
    assert sort("a", "b") == 0


def test_a_function_gets_its_owner_first():
    owner = Owner()
    call = weakly.fn(owner, lambda self, *rest: self.hit("fn", *rest), "mine")
    assert call("theirs") == "hit"
    weakly.fn(owner, lambda self, *rest: self.hit(*rest), "mine", drop=True)("theirs")
    assert owner.calls == [("fn", "theirs", "mine"), ("mine",)]
    owner.die()
    assert call("theirs") is None
    assert weakly.fn(owner, lambda self: True, dead=False)() is False


def test_a_callback_passes_keywords_on():
    said = []

    class Factory(Fake):
        def build(self, *args, sandboxed=False):
            said.append((args, sandboxed))

    factory = Factory()
    weakly.callback(factory.build, 7)("a", sandboxed=True)
    weakly.fn(factory, lambda owner, *args, sandboxed=False: said.append((args, sandboxed)))(sandboxed=True)
    weakly.callback(factory.build, 7, drop=True)("a", sandboxed=True)  # the caller's go, by keyword too
    assert said == [(("a", 7), True), ((), True), ((7,), False)]


def test_a_landing_keeps_what_it_holds_until_its_one_call():
    owner = Owner()
    gone = weakref.ref(owner)
    land = weakly.landing(owner.hit)
    del owner
    gc.collect()
    assert gone() is not None
    assert not any(gone() in (cell.cell_contents for cell in fn.__closure__ or ()) for fn in (land,))
    assert land("ok", 1) == "hit"
    assert gone() is None  # by its count, in the call
    assert land("again") is None


def test_landings_do_not_answer_for_each_other():
    first, second = Owner(), Owner()
    lands = [weakly.landing(owner.hit) for owner in (first, second)]
    lands[1](2)
    lands[0](1)
    assert (first.calls, second.calls) == ([(1,)], [(2,)])


def test_a_landing_that_raises_is_over_too():
    def fails():
        raise ValueError

    land = weakly.landing(fails)
    with pytest.raises(ValueError):
        land()
    assert land() is None


def test_only_a_bound_method_names_its_owner():
    for not_one in (lambda: None, Owner.hit, len, [].append):
        with pytest.raises(TypeError):
            weakly.callback(not_one)
        with pytest.raises(TypeError):
            weakly.connect(Fake(), "x", not_one)


# -- connect and connect_fn --------------------------------------------------


def test_a_handler_gets_the_emitter_what_it_emitted_and_its_own():
    emitter, owner = Fake(), Owner()
    weakly.connect(emitter, "x", owner.hit, "mine")
    assert emitter.emit("x", 1, 2) == "hit"
    assert owner.calls == [(emitter, 1, 2, "mine")]


def test_a_handler_that_drops_gets_its_own_alone():
    emitter, owner = Fake(), Owner()
    weakly.connect(emitter, "x", owner.hit, "mine", drop=True)
    weakly.connect_fn(emitter, "x", owner, lambda self, *rest: self.hit("fn", *rest), 5, drop=True)
    emitter.emit("x", 1, 2)
    assert owner.calls == [("mine",), ("fn", 5)]


def test_a_function_handler_gets_its_owner_before_the_emitter():
    emitter, owner = Fake(), Owner()
    weakly.connect_fn(emitter, "x", owner, lambda self, *rest: self.hit(*rest), "mine")
    emitter.emit("x", 1)
    assert owner.calls == [(emitter, 1, "mine")]


def test_the_id_is_the_emitters_and_after_is_connect_after():
    emitter, owner = Fake(), Owner()
    first = weakly.connect(emitter, "x", owner.hit)
    after = weakly.connect(emitter, "x", owner.hit, after=True)
    fn_after = weakly.connect_fn(emitter, "x", owner, lambda self, *_: None, after=True)
    assert [(i, emitter.handlers[i][2]) for i in emitter.handlers] == [
        (first, False), (after, True), (fn_after, True),
    ]
    emitter.disconnect(first)
    emitter.emit("x")
    assert len(owner.calls) == 1


def test_a_widget_may_be_its_own_emitter():
    owner = Owner()
    weakly.connect(owner, "x", owner.hit)
    gone = weakref.ref(owner)
    owner.emit("x", 1)
    assert owner.calls == [(owner, 1)]
    owner.calls.clear()  # the fake's record holds it, not the handler
    del owner
    assert gone() is None  # by its count: no cycle for the collector to find


@pytest.mark.parametrize("slot", ["owner_ref", "function", "args", "drop", "dead", "connected"])
def test_a_handler_the_collector_cleared_answers_nothing(slot):
    """A widget freed by the collector sends its last signals to handlers that
    may have been cleared before it."""
    emitter, owner = Fake(), Owner()
    handler = emitter.handlers[weakly.connect(emitter, "x", owner.hit, dead=7)][1]
    delattr(handler, slot)
    counted = dict(weakly.dead_calls)
    assert emitter.emit("x") is None
    assert owner.calls == [] and emitter.disconnected == [] and dict(weakly.dead_calls) == counted


def test_a_dead_owners_handler_goes_at_the_next_emission_and_not_before():
    emitter, owner = Fake(), Owner()
    handler_id = weakly.connect(emitter, "x", owner.hit)
    handler = emitter.handlers[handler_id][1]
    owner.die()
    assert handler_id in emitter.handlers and emitter.disconnected == []
    assert emitter.emit("x") is None
    assert emitter.disconnected == [handler_id]
    assert handler(emitter) is None  # an emission still under way
    assert emitter.disconnected == [handler_id]
    assert owner.calls == []


def test_it_disconnects_from_whoever_emitted():
    emitter, owner = Fake(), Owner()
    weakly.connect_fn(emitter, "x", owner, lambda self, *_: self.hit())
    owner.die()
    emitter.emit("x")
    assert emitter.handlers == {}


ANSWER = object()  # what `dead=` hands a signal that returns a value


def connected(function: bool, emitter, owner, *args, **kwargs) -> int:
    """`connect`, or `connect_fn` doing the same."""
    if function:
        return weakly.connect_fn(emitter, "x", owner, lambda self, *rest: self.hit(*rest), *args, **kwargs)
    return weakly.connect(emitter, "x", owner.hit, *args, **kwargs)


@pytest.mark.parametrize("function", [False, True])
@pytest.mark.parametrize("how", [{}, {"drop": True}, {"after": True}])
def test_a_dead_owners_handler_answers_dead_once(function, how):
    emitter, owner = Fake(), Owner()
    handler_id = connected(function, emitter, owner, dead=ANSWER, **how)
    handler = emitter.handlers[handler_id][1]
    owner.die()
    assert emitter.emit("x", 1) is ANSWER
    assert emitter.disconnected == [handler_id]
    assert sum(weakly.dead_calls.values()) == 1
    assert handler(emitter, 1) is ANSWER  # an emission still under way
    assert emitter.disconnected == [handler_id]
    assert emitter.emit("x", 1) is None  # nobody is connected
    assert owner.calls == []


@pytest.mark.parametrize("function", [False, True])
def test_a_dead_owners_handler_answers_none_unless_told(function):
    emitter, owner = Fake(), Owner()
    handler = emitter.handlers[connected(function, emitter, owner)][1]
    owner.die()
    assert handler(emitter) is None


@pytest.mark.parametrize("function", [False, True])
def test_a_live_owner_answers_for_itself_and_never_sees_dead(function):
    emitter, owner = Fake(), Owner()
    connected(function, emitter, owner, "mine", dead=ANSWER)
    assert emitter.emit("x", 1) == "hit"
    assert owner.calls == [(emitter, 1, "mine")]
    assert not weakly.dead_calls


@pytest.mark.parametrize("function", [False, True])
def test_a_keyword_that_is_not_weaklys_is_refused(function):
    with pytest.raises(TypeError):
        connected(function, Fake(), Owner(), when_dead=0)


# -- dead_calls --------------------------------------------------------------


class Widget(Fake):
    def __init__(self, root) -> None:
        super().__init__()
        self.root = root

    def get_root(self):
        return self.root


class Controller(Fake):
    def __init__(self, widget) -> None:
        super().__init__()
        self.widget = widget

    def get_widget(self):
        return self.widget


@pytest.mark.parametrize(
    ("emitter", "rooted"),
    [
        (Fake(), False),
        (Widget(None), False),
        (Widget("window"), True),
        (Controller(None), False),
        (Controller(Widget(None)), False),
        (Controller(Widget("window")), True),
    ],
)
def test_a_dead_call_is_counted_with_whether_its_emitter_is_in_a_window(emitter, rooted):
    owner = Owner()
    weakly.connect(emitter, "x", owner.hit)
    emitter.emit("x")
    assert not weakly.dead_calls
    owner.die()
    emitter.emit("x")
    emitter.emit("x")  # disconnected by now
    assert dict(weakly.dead_calls) == {("Owner.hit", rooted): 1}


# -- what would hold the owner after all -------------------------------------


def connects(owner, *args, **kwargs):
    return (
        lambda: weakly.connect(Fake(), "x", owner.hit, *args, **kwargs),
        lambda: weakly.callback(owner.hit, *args, **kwargs),
        lambda: weakly.fn(owner, lambda self, *_: None, *args, **kwargs),
        lambda: weakly.connect_fn(Fake(), "x", owner, lambda self, *_: None, *args, **kwargs),
    )


@pytest.mark.parametrize("which", range(4))
def test_an_argument_that_is_the_owner_or_its_method_is_refused(which):
    owner = Owner()
    for args in ((owner,), ("fine", owner), (owner.hit,)):
        with pytest.raises(ValueError):
            connects(owner, *args)[which]()
    connects(owner, "fine", Owner(), Owner().hit)[which]()


@pytest.mark.parametrize("which", range(4))
def test_an_answer_for_the_dead_that_is_the_owner_or_its_method_is_refused(which):
    owner = Owner()
    for dead in (owner, owner.hit):
        with pytest.raises(ValueError):
            connects(owner, dead=dead)[which]()
    connects(owner, dead=Owner())[which]()


def test_a_function_that_captures_its_owner_is_refused():
    owner, other = Owner(), Owner()
    method = owner.hit

    def by_keyword(self, *, held=owner):
        return held

    captures = (
        lambda self, *_: owner.hit(),  # in a cell
        lambda self, *_: method(),  # a method of it, in a cell
        lambda self, held=owner: held,  # in a default
        by_keyword,
        owner.hit,  # as __self__
    )
    for function in captures:
        with pytest.raises(ValueError):
            weakly.fn(owner, function)
        with pytest.raises(ValueError):
            weakly.connect_fn(Fake(), "x", owner, function)
    weakly.fn(owner, lambda self, *_: other.hit())


def test_a_cell_that_is_not_bound_yet_is_no_owner():
    owner = Owner()

    def early():
        call = weakly.fn(owner, lambda self: later)
        later = "bound"
        return call()

    assert early() == "bound"


# -- keep --------------------------------------------------------------------


def test_what_is_kept_lives_as_long_as_its_holder():
    holder, helper, other = Owner(), Plain(), Plain()
    assert weakly.keep(holder, helper) is helper
    weakly.keep(holder, other)
    weakly.connect(holder, "x", helper.hit)
    kept, seen = weakref.ref(helper), helper.calls
    del helper, other
    gc.collect()
    holder.emit("x")
    assert len(seen) == 1 and kept() is not None
    seen.clear()
    del holder
    gc.collect()
    assert kept() is None
