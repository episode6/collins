# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The walker behind `test_weak_handlers.py`: where a converted module hands
GTK, or a class of its own, something that holds `self`.

Nothing a widget holds may hold the widget (`collins/weakly.py`). In a module
that was converted to that rule every handler goes through `weakly`, and
`strong_sites` finds the spellings that do not:

- `x.connect(signal, handler, ...)` and `connect_after` whose handler, or any
  argument after it, names `self`;
- a function setter (`FUNC_SETTERS`: `set_draw_func`, `bind_model`,
  `Gtk.CallbackAction.new`, a transform of `bind_property`, ...) given
  something that names `self`;
- a class of a converted module called with a handler of ours
  (`Child(on_closed=self._on_closed)`, a lambda that names `self`). The walker
  cannot tell a method from a data attribute, so it goes by the name: `_on_*`
  and `on_*`;
- `weakref.ref` and `weakref.WeakMethod`, which die while the widget is on
  screen.

Three more are wrong whatever they name, and have lists of their own:

- `destroy_sites`: a handler of any kind, `weakly`'s too, on the signal
  `"destroy"`. A widget sends it as it is freed, and a Python function there
  that the collector has cleared crashes the process;
- `breakpoint_sites`: a handler of any kind on `"apply"` or `"unapply"`, an
  `Adw.Breakpoint`'s. libadwaita never frees one that was added to a bin, nor
  therefore what listens to it: hear the bin's `notify::current-breakpoint`;
- `set_parent_sites`: `x.set_parent(...)`. A popover parented by hand on the
  wrong widget hangs the process when that is freed: `contextmenu` parents
  them.

**Names `self`** means: the name itself anywhere in the expression, a lambda
or a function of the enclosing function whose body names it (one that takes a
parameter `self` of its own does not), but nothing inside a call of `weakly.*`.

The walker reads spellings, not objects. What it is known to miss is a table in
the test; `scripts/check_widget_leak*.py` are what finds a leak. GLib sources
(`idle_add`, `timeout_add`) are not looked at: a one-shot holds its owner until
it fires.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import NamedTuple

import collins

ROOT = Path(collins.__file__).resolve().parent

# A function setter's name -> its first argument that can be the callable (a
# list box's model and a binding's target are data, and `self._model` is fine).
FUNC_SETTERS = {
    "set_draw_func": 0,
    "add_tick_callback": 0,
    "set_filter_func": 0,
    "set_sort_func": 0,
    "set_header_func": 0,
    "set_create_widget_func": 0,
    "set_create_popup_func": 0,
    "bind_model": 1,
    "bind_property": 4,
}
CALLABLE_CLASSES = ("CallbackAction", "CustomFilter", "CustomSorter")  # `.new(callable)`
PYTHON_REFS = ("ref", "WeakMethod")

_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


class Site(NamedTuple):
    module: str  # "gitpage.py"
    function: str  # "GitPage.__init__", "<module>"
    what: str  # "connect:clicked", "set_draw_func", "Child(on_closed)", "weakref.ref"


def _parameters(node) -> set[str]:
    spec = node.args
    named = [*spec.posonlyargs, *spec.args, *spec.kwonlyargs, spec.vararg, spec.kwarg]
    return {arg.arg for arg in named if arg is not None}


def _function_names_self(node) -> bool:
    """Whether a lambda or a nested function holds `self`: in its body, unless
    that is its own parameter, or in a default."""
    defaults = [*node.args.defaults, *(d for d in node.args.kw_defaults if d is not None)]
    body = node.body if isinstance(node.body, list) else [node.body]
    inside = [] if "self" in _parameters(node) else body
    return any(_names_self(part, {}) for part in (*defaults, *inside))


def _is_weakly(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "weakly"
    )


def _names_self(node: ast.AST, local: dict[str, ast.AST]) -> bool:
    if isinstance(node, ast.Name):
        return node.id == "self" or (node.id in local and _function_names_self(local[node.id]))
    if isinstance(node, (ast.Lambda, *_FUNCTIONS)):
        return _function_names_self(node)
    if _is_weakly(node):
        return False
    return any(_names_self(child, local) for child in ast.iter_child_nodes(node))


def _own_nodes(function: ast.AST) -> Iterator[ast.AST]:
    """The nodes of a function without those of the functions inside it."""
    for child in ast.iter_child_nodes(function):
        yield child
        if not isinstance(child, (*_FUNCTIONS, ast.ClassDef)):
            yield from _own_nodes(child)


def _local_functions(function: ast.AST) -> dict[str, ast.AST]:
    """What a function defines under a name: a nested `def`, a named lambda."""
    found: dict[str, ast.AST] = {}
    for node in _own_nodes(function):
        if isinstance(node, _FUNCTIONS):
            found[node.name] = node
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Lambda):
            found.update({t.id: node.value for t in node.targets if isinstance(t, ast.Name)})
    return found


def _weakref_names(tree: ast.Module) -> tuple[set[str], dict[str, str]]:
    """What a module calls `weakref`, and what it calls the two of it."""
    modules, names = set(), {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules |= {alias.asname or alias.name for alias in node.names if alias.name == "weakref"}
        elif isinstance(node, ast.ImportFrom) and node.module == "weakref":
            names |= {a.asname or a.name: a.name for a in node.names if a.name in PYTHON_REFS}
    return modules, names


def _tail(node: ast.AST) -> str | None:
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else None


class _Walker(ast.NodeVisitor):
    def __init__(self, module: str, tree: ast.Module, classes: frozenset[str]) -> None:
        self.module = module
        self.classes = classes
        self.weakref_modules, self.weakref_names = _weakref_names(tree)
        self.scope: list[str] = []
        self.local: dict[str, ast.AST] = {}
        self.found: list[Site] = []
        self.on_destroy: list[Site] = []
        self.on_breakpoint: list[Site] = []
        self.parents: list[Site] = []

    def visit_ClassDef(self, node) -> None:
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()

    def visit_FunctionDef(self, node) -> None:
        outer, self.local = self.local, {**self.local, **_local_functions(node)}
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()
        self.local = outer

    visit_AsyncFunctionDef = visit_FunctionDef

    def _site(self, what: str) -> Site:
        return Site(self.module, ".".join(self.scope) or "<module>", what)

    def _add(self, what: str) -> None:
        self.found.append(self._site(what))

    def _any(self, nodes: Iterable[ast.AST]) -> bool:
        return any(_names_self(node, self.local) for node in nodes)

    def _is_handler_of_ours(self, node: ast.AST) -> bool:
        """`self._on_x`, a lambda that names `self`, or a local function that does."""
        if isinstance(node, ast.Attribute):
            named = isinstance(node.value, ast.Name) and node.value.id == "self"
            return named and node.attr.lstrip("_").startswith("on_")
        return isinstance(node, (ast.Lambda, ast.Name)) and node_is_function(node, self.local)

    def visit_Call(self, node) -> None:
        self.generic_visit(node)
        name = _tail(node.func)
        if isinstance(node.func, ast.Attribute):
            # `weakly`'s take the emitter first.
            signal = node.args[1:2] if _is_weakly(node) else node.args[:1]
            literal = signal and isinstance(signal[0], ast.Constant) and signal[0].value
            connects = name in ("connect", "connect_after", "connect_fn")
            if connects and literal == "destroy":
                self.on_destroy.append(self._site(f"{name}:destroy"))
            elif connects and literal in ("apply", "unapply"):
                self.on_breakpoint.append(self._site(f"{name}:{literal}"))
            elif name == "set_parent":
                self.parents.append(self._site("set_parent"))
        if _is_weakly(node):
            return
        keywords = [keyword.value for keyword in node.keywords]
        if isinstance(node.func, ast.Attribute):
            if name in ("connect", "connect_after") and self._any([*node.args[1:], *keywords]):
                signal = node.args[0]
                said = signal.value if isinstance(signal, ast.Constant) else ast.unparse(signal)
                self._add(f"{name}:{said}")
            elif name in FUNC_SETTERS and self._any([*node.args[FUNC_SETTERS[name]:], *keywords]):
                self._add(name)
            elif name == "new" and _tail(node.func.value) in CALLABLE_CLASSES and self._any(
                [*node.args, *keywords]
            ):
                self._add(f"{_tail(node.func.value)}.new")
            elif name in PYTHON_REFS and _tail(node.func.value) in self.weakref_modules:
                self._add(f"weakref.{name}")
        elif name in self.weakref_names:
            self._add(f"weakref.{self.weakref_names[name]}")
        if name in self.classes:
            for position, argument in enumerate(node.args):
                if self._is_handler_of_ours(argument):
                    self._add(f"{name}({position})")
            for keyword in node.keywords:
                if self._is_handler_of_ours(keyword.value):
                    self._add(f"{name}({keyword.arg or '**'})")


def node_is_function(node: ast.AST, local: dict[str, ast.AST]) -> bool:
    """A lambda, or the name of a local function, that holds `self`. The bare
    name `self` is data here: a child is given its owner, and has to hold it
    weakly itself."""
    if isinstance(node, ast.Name) and node.id not in local:
        return False
    return _names_self(node, local)


def classes_of(tree: ast.Module) -> set[str]:
    return {node.name for node in ast.walk(tree) if isinstance(node, ast.ClassDef)}


def walk(source: str, module: str = "m.py", classes: Iterable[str] = ()) -> _Walker:
    """What the walker has of one module's *source* (`found`, `on_destroy`,
    `on_breakpoint`, `parents`); *classes* are the converted ones it may build beside its own."""
    tree = ast.parse(source)
    walker = _Walker(module, tree, frozenset(classes) | classes_of(tree))
    walker.visit(tree)
    return walker


def sites_in(source: str, module: str = "m.py", classes: Iterable[str] = ()) -> list[Site]:
    """The strong sites of one module's *source*."""
    return walk(source, module, classes).found


def _source(module: str) -> str:
    return (ROOT / module).read_text(encoding="utf-8")


def destroy_sites(modules: Iterable[str]) -> list[Site]:
    """Every handler the *modules* put on a widget's own end."""
    return [site for module in modules for site in walk(_source(module), module).on_destroy]


def breakpoint_sites(modules: Iterable[str]) -> list[Site]:
    """Every handler the *modules* put on an `Adw.Breakpoint`."""
    return [site for module in modules for site in walk(_source(module), module).on_breakpoint]


def set_parent_sites(modules: Iterable[str]) -> list[Site]:
    """Every `set_parent` of the *modules*, one per call."""
    return [site for module in modules for site in walk(_source(module), module).parents]


def strong_sites(modules: Iterable[str]) -> list[Site]:
    """Every strong site of the *modules* (file names under `collins/`), one
    per call."""
    sources = {module: _source(module) for module in modules}
    classes = set().union(*(classes_of(ast.parse(source)) for source in sources.values()))
    return [site for module, source in sources.items() for site in sites_in(source, module, classes)]
