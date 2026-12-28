# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""What the `check_widget_leak*.py` checks share: the app they run in, how a
widget is followed, how a round is judged and what is still known to leak.

A check imports this first, before anything of `collins` (the isolation is made
here, at import), writes its scenarios and ends with `run`:

    from widgetleak import DROPPED, Tracked, check, ..., run
    ...
    run(SCENARIOS, TOPS)

It gets a real App on a real `collins-service`, sessions of a stand-in
`claude`. Each scenario is one way a widget tree goes, run once to warm up and
then three times. Every widget of the tree and every controller on one is
followed as a **GObject**, by `GObject.weak_ref`: in PyGObject a wrapper no
Python object holds goes while its GObject lives on, so a Python weak reference
(or a count of `gc.get_objects()`) says "freed" of a widget that leaks.

There are two readings, the collector off from before the closing gesture:

- **by count**, before any collection: a scenario's named classes (`TOPS`) must
  be gone already. What dies by its reference count dies on the main thread, in
  the close itself; what waits for the collector may die on a worker;
- **after full collections**: everything has to be gone, each on the main
  thread.

And a third, of what no widget shows: the handlers of `weakly.connect` that are
left, after the same collections, over the last round that ended alike. One stays when what it
is on is never freed (an `Adw.Breakpoint`, a `GtkSource.View`'s adjustments).
It is printed for every scenario and fails those in `NO_HANDLERS_LEFT`.

`PENDING`, the scenarios whose leak is known and not fixed, is empty and asserted
so. One may be in it within a stack of changes that ends by taking it out: it is
run and printed, and its leak fails nothing. (What it asserts of its behaviour, a
moved page that works or a shell that runs on, always counts.) **A pending
scenario that is green fails the check**, "take it out of PENDING": green is all
of what it would be held to outside, both readings and its own assertions, in
every round. Anything short of that stays pending, and what it lacks is printed.

There are several checks because one would run past the runner's 120 s. A file
that reads over 75 s in CI is split again.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_widget_leak.py [--strict] [SCENARIO ...]

`--strict` empties PENDING; SCENARIOs run alone.
"""

import argparse
import contextlib
import gc
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import weakref
from collections import Counter

ROUNDS = 3
# Leaks known and not fixed yet: none, and `run` says so. A new scenario may
# wait in here within one stack of changes for the one that fixes it.
PENDING: set[str] = set()
# The scenarios that may not leave a single `weakly.connect` behind.
NO_HANDLERS_LEFT = {"pr_close", "git_close", "git_reload", "editor_file", "editor_switch", "session_switch"}
# How many rounds apart a scenario leaves the same things on screen, where that
# is not one: `git_reload` leaves its page split every other time.
ALIKE = {"git_reload": 2}

E2E = tempfile.mkdtemp(prefix="collins-leak-")
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())

# Isolation first: every one of these is read at import time somewhere below.
os.environ.update({
    "SHELL": "/bin/bash",
    "COLLINS_DEBUG_API": "1",
    "COLLINS_APP_ID": f"com.episode6.Collins.E2E.{RUN}",
    "COLLINS_PROJECTS_DIR": f"{E2E}/projects",
    "COLLINS_CLAUDE_CONFIG": f"{E2E}/claude.json",
    "COLLINS_CHATS_DIR": f"{E2E}/chats",
    "COLLINS_UPLOADS_DIR": f"{E2E}/uploads",
    "COLLINS_PTY_STATE_DIR": f"{E2E}/pty",
    "XDG_CONFIG_HOME": f"{E2E}/config",
    "XDG_STATE_HOME": f"{E2E}/state",
    "XDG_CACHE_HOME": f"{E2E}/cache",
    "XDG_DATA_HOME": f"{E2E}/data",
    "HOME": f"{E2E}/home",
    "GIT_CONFIG_GLOBAL": "/dev/null",
})

HUNKS = 10
SESSIONS = 20
REPO = f"{E2E}/repo"
SOURCE = f"{REPO}/big.py"
PROJECT = f"{E2E}/projects/" + "".join(c if c.isalnum() else "-" for c in REPO)
A = "11111111-aaaa-4aaa-8aaa-111111111111"
B = "22222222-bbbb-4bbb-8bbb-222222222222"
IDS = [A, B] + [f"33333333-cccc-4ccc-8ccc-{n:012d}" for n in range(SESSIONS - 2)]
PR_URL = "https://github.com/octo/demo/pull/7"
ONE_PR, TWO_PRS, BACK_AGAIN = IDS[3:6]  # what the sidebar's rows stand for: their PR marks, an Undo


def pr_record(number: int) -> dict:
    return {"number": number, "url": f"https://github.com/octo/demo/pull/{number}", "title": f"PR {number}",
            "state": "OPEN"}


for path in (PROJECT, REPO, *(f"{E2E}/{name}" for name in ("chats", "bin", "config/collins", "home", "data"))):
    os.makedirs(path, exist_ok=True)
with open(f"{E2E}/claude.json", "w", encoding="utf-8") as fh:
    fh.write("{}")
with open(f"{E2E}/config/collins/state.json", "w", encoding="utf-8") as fh:
    json.dump({"settings": {"welcome_seen": True, "gh_welcome_dismissed": True, "title_model": "none"},
               "names": {A: "Session A", B: "Session B"}, "favorites": [IDS[2]],
               "session_prs": {ONE_PR: [pr_record(11)], TWO_PRS: [pr_record(12), pr_record(13)]}}, fh)
for n, sid in enumerate(IDS):
    with open(f"{PROJECT}/{sid}.jsonl", "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "user", "cwd": REPO, "sessionId": sid,
                             "timestamp": f"2026-12-01T10:{n:02d}:00.000Z",
                             "message": {"role": "user", "content": f"session {n}"}}) + "\n")


def write_source(word: str) -> None:
    """The file under git: HUNKS places that say *word*, far enough apart to
    be a hunk each."""
    with open(SOURCE, "w", encoding="utf-8") as fh:
        for hunk in range(HUNKS):
            fh.writelines(f"value_{hunk}_{i} = {i}\n" for i in range(12))
            fh.write(f"changed_{hunk} = {word!r}\n")


write_source("old")
for command in (["init", "-q", "-b", "main"], ["add", "."],
                ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "first"]):
    subprocess.run(["git", *command], cwd=REPO, check=True)
write_source("new")

# The stand-in: the CLI's box and what is typed into it, and Ctrl+C to leave by.
_CLAUDE = r"""#!/usr/bin/env python3
import os, re, sys, tty
if "--help" in sys.argv:
    print("  --session-id <uuid>")
    sys.exit(0)
if sys.argv[1:2] == ["agents"]:
    print("[]")
    sys.exit(0)
if "-p" in sys.argv or "--version" in sys.argv:
    sys.exit(0)
tty.setraw(0)
text = ""
while True:
    sys.stdout.write("\r\x1b[K\u276f\u00a0" + text)
    sys.stdout.flush()
    chunk = os.read(0, 4096)
    if not chunk or b"\x03" in chunk:
        break
    chunk = re.sub(rb"\x1b\[(?:[IO]|20[01]~)", b"", chunk)
    for char in chunk.decode("utf-8", "replace"):
        text = text[:-1] if char == "\x7f" else "" if char == "\r" else text + char
"""
for name, text in (("claude", _CLAUDE), ("gh", "#!/bin/sh\necho '{}'\n")):
    with open(f"{E2E}/bin/{name}", "w", encoding="utf-8") as fh:
        fh.write(text)
    os.chmod(f"{E2E}/bin/{name}", 0o755)
os.environ["PATH"] = f"{E2E}/bin:{os.environ['PATH']}"

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import e2e_service  # noqa: E402

PASSED = 0
FAILED = 0


def check(label: str, ok: object, detail: object = "") -> None:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"  ok  {label}", flush=True)
    else:
        FAILED += 1
        print(f"FAIL  {label}  {detail!r}", flush=True)


def watchdog() -> None:
    time.sleep(112)  # CI's run_e2e.py gives a check 120
    print("timed out", file=sys.stderr)
    e2e_service._stop_all()
    os._exit(3)


threading.Thread(target=watchdog, daemon=True).start()

import gi  # noqa: E402

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Vte", "3.91")
gi.require_version("GtkSource", "5")
from gi.repository import GLib  # noqa: E402

from collins import apilink, i18n, prdetail, trust, weakly  # noqa: E402
from collins.app import App  # noqa: E402
from collins.prstatus import PullRequest  # noqa: E402
from collins.state import AppState  # noqa: E402


def a_pull_request() -> dict:
    said = prdetail.PrComment(author="reviewer", created_at="2026-12-01T09:00:00Z", body="Is this right?", url="")
    thread = prdetail.PrThread(
        id="PRRT_t1", path="big.py", line=1, is_resolved=False, is_outdated=False, comments=(said,)
    )
    return prdetail.detail_record(prdetail.PullRequestDetail(
        summary=PullRequest(number=7, url=PR_URL, repository="octo/demo", title="A title", state="OPEN"),
        body="What it does.", author="me", created_at="2026-12-01T09:00:00Z", base_ref="main", head_ref="topic",
        base_oid="a", head_oid="b", head_repository="", additions=1, deletions=1, changed_files=0, labels=(),
        checks=(), timeline=(thread,), files=(), threads=(thread,), viewer_is_author=True,
    ))


ARGS = argparse.Namespace(strict=False, inside=None, only=[])  # `run` reads them
app = None  # `run` makes it


# -- what is followed --------------------------------------------------------


class Tracked:
    """The objects one round drops, each with the thread that finalized it.
    Nothing in here holds one."""

    def __init__(self) -> None:
        self._labels: dict[int, str] = {}
        self._freed: dict[int, str] = {}  # number -> thread
        self._numbers: dict[int, int] = {}  # a GObject's address -> its number
        self._refs: list = []

    def _add(self, label: str) -> int:
        number = len(self._labels)
        self._labels[number] = label
        return number

    def track(self, obj) -> None:
        known = self._numbers.get(hash(obj))  # by its address, which a freed one's successor can have
        if known is not None and known not in self._freed:
            return
        number = self._numbers[hash(obj)] = self._add(type(obj).__name__)
        freed = self._freed
        obj.weak_ref(lambda: freed.__setitem__(number, threading.current_thread().name))

    def track_plain(self, obj) -> None:
        """A helper that is no GObject: Python's own reference is right for it."""
        number, freed = self._add(type(obj).__name__), self._freed
        self._refs.append(
            weakref.ref(obj, lambda _r: freed.__setitem__(number, threading.current_thread().name))
        )

    def track_tree(self, root, without=None) -> None:
        """*root* and every widget under it, each with its controllers; not
        what is under *without*."""
        todo = [root]
        while todo:
            widget = todo.pop()
            if widget is without:
                continue
            self.track(widget)
            controllers = widget.observe_controllers()
            for i in range(controllers.get_n_items()):
                self.track(controllers.get_item(i))
            child = widget.get_first_child()
            while child is not None:
                todo.append(child)
                child = child.get_next_sibling()

    def forget_kept(self, root) -> None:
        """What the gesture kept in the tree of *root* was not dropped."""
        shown = Tracked()
        shown.track_tree(root)
        for address in shown._numbers.keys() & self._numbers.keys():
            number = self._numbers[address]
            if number not in self._freed:
                self._labels.pop(number, None)

    def __len__(self) -> int:
        return len(self._labels)

    @property
    def labels(self) -> set[str]:
        return set(self._labels.values())

    @property
    def freed(self) -> int:
        return sum(self.gone().values())

    def gone(self) -> Counter:
        return Counter(label for number, label in self._labels.items() if number in self._freed)

    def left(self) -> Counter:
        return Counter(label for number, label in self._labels.items() if number not in self._freed)

    def off_main(self) -> Counter:
        return Counter(
            f"{self._labels[number]} on {thread}"
            for number, thread in self._freed.items()
            if number in self._labels and thread != threading.main_thread().name
        )


def collect() -> None:
    for _ in range(3):
        gc.collect()


# -- the steps ---------------------------------------------------------------

def live_handlers() -> int:
    """How many handlers of `weakly.connect` some signal still holds."""
    return sum(1 for obj in gc.get_objects() if type(obj) is weakly._Handler)


DROPPED = object()  # what a scenario yields once its gesture is over: the readings


def until(predicate, seconds: float = 10):
    """Step the script's generator until *predicate* holds. One that never
    does fails the check, by its line."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return
        yield 20
    if not predicate():
        check(f"the wait at line {sys._getframe(1).f_lineno} came true", False)


def tabs(win) -> list:
    return [win.tab_view.get_nth_page(i).get_child() for i in range(win.tab_view.get_n_pages())]


def tab_of(win, sid: str):
    page = win._page_for(sid)
    return page.get_child() if page is not None else None


def go(win, sid: str):
    """Open *sid*, whose tab is then the window's one."""
    win.open_session(app.store.get_session(sid))
    yield from until(lambda: tab_of(win, sid) is not None and tab_of(win, sid).pty_id is not None)
    yield from until(lambda: [tab.session_id for tab in tabs(win)] == [sid])
    yield 500  # past the beat after which a page opens unbidden


def runs_in_shell(pty: int) -> bool:
    """Whether a command runs on panel shell *pty*, asked of the service."""
    try:
        return bool(apilink.current().call({"t": "pty.info", "pty": pty}).get("running_command"))
    except apilink.RequestRefused:
        return False


def check_quietly(ok: object, label: str) -> None:
    """An assertion a round makes as it goes along: said only when it fails."""
    if not ok:
        check(label, False)


def ended(process: subprocess.Popen, seconds: float):
    """Wait for *process* on the main loop, and kill what runs on."""
    deadline = time.monotonic() + seconds
    while process.poll() is None and time.monotonic() < deadline:
        yield 50
    if process.poll() is None:
        process.kill()
        process.wait()


def in_a_process(name: str, word: str):
    """The check that runs, once more, for its `inside` function *name* alone,
    whose assertions are printed here: for what may hang."""
    with tempfile.TemporaryFile() as heard:
        child = subprocess.Popen([sys.executable, os.path.abspath(sys.argv[0]), "--inside", name],
                                 stdout=heard, stderr=subprocess.STDOUT)
        yield from ended(child, 20)
        heard.seek(0)
        said = heard.read(200_000).decode("utf-8", "replace").splitlines()
    print()
    for line in said:
        if line.startswith(("  ok", "FAIL")):
            print(line)
    check(f"{word}: the process with menus open ends by itself, all of it well", child.returncode == 0,
          (child.returncode, said[-5:]))
    left = [line for line in said if "is not a child of" in line or "still has children left" in line]
    check(f"{word}: ...and GTK had nothing to say of a widget freed with one", not left, left[:2])


@contextlib.contextmanager
def stderr_of():
    """What is written to stderr meanwhile, by C too: a list, filled at the end."""
    said, kept = [], os.dup(2)
    sys.stderr.flush()
    with tempfile.TemporaryFile() as heard:
        os.dup2(heard.fileno(), 2)
        try:
            yield said
        finally:
            sys.stderr.flush()
            os.dup2(kept, 2)
            os.close(kept)
            heard.seek(0)
            said.append(heard.read().decode("utf-8", "replace"))


# -- the run -----------------------------------------------------------------


def readings(tracked: Tracked, by_count: list):
    """The two of them, after a scenario's gesture."""
    yield 500
    by_count.append(tracked.left())
    gc.enable()
    collect()
    yield 300


def pending(name: str, gate: list[bool], bar: list[bool], own: list[bool], needing: int) -> None:
    """A scenario in PENDING, by what each of its rounds passes: everything is
    gone after collections, its `TOPS` are by their count, what it asserts
    itself. Green in all of it, it does not belong there."""
    green = [all(told) for told in zip(gate, bar, own, strict=True)]
    if all(green):
        check(f"{name} is green: take it out of PENDING", False)
        return
    if any(green):
        lacks = f"green in {sum(green)} of {len(green)} rounds"
    elif all(gate) and not all(bar):
        lacks = f"freed after collections; {needing} named objects still need the collector"
    elif all(gate) and all(bar):
        lacks = "freed, by reference count too; an assertion of its own fails"
    elif all(bar):
        lacks = "its named objects are freed by reference count; others are left after collections"
    else:
        lacks = "NOT freed"
    print(f"pend  {name}: pending, {lacks}")


def judge(name: str, tops: set[str], rounds: list[tuple[Tracked, Counter]], own: list[bool],
          handlers: list[int]) -> None:
    """Each round's objects with what was left of them before any collection,
    and whether what the scenario asserts itself held in it; *handlers* is how
    many of `weakly.connect` there were after each, the warm-up first."""
    last, left_by_count = rounds[-1]
    print(f"\n{name}, {len(rounds)} rounds, left of what each dropped (by count, after full collections): "
          + ", ".join(f"{left.total()} and {t.left().total()} of {len(t)}" for t, left in rounds))
    if last.left():
        print("      left: " + ", ".join(f"{label} {n}" for label, n in last.left().most_common(10)))
    elif left_by_count:
        print("      freed by the collector alone: "
              + ", ".join(f"{label} {n}" for label, n in left_by_count.most_common(10)))
    apart = ALIKE.get(name, 1)
    more = [after - before for before, after in zip(handlers, handlers[apart:], strict=False)]
    print(f"      handlers left, {'a round' if apart == 1 else f'{apart} rounds'}: {', '.join(map(str, more))}")
    if name in NO_HANDLERS_LEFT:
        check(f"{name}: no handler of weakly.connect is left on anything", not any(n > 0 for n in more), more)
    missing = tops - set().union(*(tracked.labels for tracked, _ in rounds))
    check(f"{name}: what it is about was there", not missing, missing)
    freed = [len(tracked) > 0 and not tracked.left() and not tracked.off_main() for tracked, _ in rounds]
    counted = [not tops & left.keys() for _tracked, left in rounds]
    if name in PENDING:
        pending(name, freed, counted, [ok and not missing for ok in own],
                max(sum(left[top] for top in tops) for _tracked, left in rounds))
        return
    check(f"{name}: everything it drops is freed, on the main thread", all(freed),
          [(t.left().most_common(5), t.off_main()) for t, _left in rounds])
    check(f"{name}: {', '.join(sorted(tops))} by reference count alone", all(counted),
          [{k: left[k] for k in tops & left.keys()} for _t, left in rounds])


def steps(scenarios: dict, tops: dict, alone: dict, inside: dict):
    yield from until(lambda: app.get_active_window() is not None)
    win = app.get_active_window()
    yield from until(lambda: all(app.store.get_session(sid) is not None for sid in IDS))
    if ARGS.inside:
        yield from inside[ARGS.inside](win)
        return
    for name, scenario in alone.items():
        if ARGS.only and name not in ARGS.only:
            continue
        started, failed = time.monotonic(), FAILED
        yield from scenario() or ()  # one that waits for nothing is no generator
        if name in PENDING:
            pending(name, [True], [True], [FAILED == failed], 0)
        print(f"      {time.monotonic() - started:.1f} s", flush=True)
    if ARGS.only and not set(ARGS.only) - alone.keys():
        return
    yield from go(win, A)
    for name, scenario in scenarios.items():
        if ARGS.only and name not in ARGS.only:
            continue
        started = time.monotonic()
        rounds, own, handlers = [], [], []
        for n in range(ROUNDS + 1):  # the first warms up
            tracked, by_count, failed = Tracked(), [], FAILED
            for step in scenario(win, tracked, n):
                if step is not DROPPED:
                    yield step
                else:
                    yield from readings(tracked, by_count)
                    handlers.append(live_handlers())
            own.append(FAILED == failed)
            if n:
                rounds.append((tracked, by_count[0]))
        judge(name, tops[name], rounds, [ok and own[0] for ok in own[1:]], handlers)
        print(f"      {time.monotonic() - started:.1f} s", flush=True)
    # Each of them keeps its widget until it has run, on purpose.
    check("no landing is left that was handed out and never called", not weakly._landings,
          [getattr(run, "__qualname__", run) for run in weakly._landings.values()])
    print("\nhandlers called after their owner had gone (name, emitter in a window): "
          f"{dict(weakly.dead_calls) or 'none'}")


def drive(script) -> None:
    def step() -> bool:
        try:
            delay = next(script)
        except StopIteration:
            finish()
            return GLib.SOURCE_REMOVE
        except Exception as exc:
            import traceback

            traceback.print_exc()
            check("the script ran to its end", False, exc)
            finish()
            return GLib.SOURCE_REMOVE
        GLib.timeout_add(delay, step)
        return GLib.SOURCE_REMOVE

    def finish() -> None:
        gc.enable()
        e2e_service.settle()
        for pty in list(app.store.agent_ptys()):
            with contextlib.suppress(apilink.RequestRefused, ValueError):
                apilink.current().call({"t": "close", "pty": pty, "mode": "kill"})
        app.quit()

    GLib.timeout_add(250, step)


def run(scenarios: dict, tops: dict[str, set[str]], alone: dict | None = None, inside: dict | None = None) -> None:
    """Run a check and end the process with its verdict. *scenarios* are its
    generators, `name(win, tracked, n)`, by their name, and *tops* the classes
    each of them drops that are gone by reference count alone. *alone* are
    those that close nothing of the window's: no rounds, never in PENDING.
    *inside* is what `in_a_process` runs."""
    global ARGS, PENDING, app
    alone, inside = alone or {}, inside or {}
    check("no leak is waiting to be fixed", not PENDING, PENDING)
    parser = argparse.ArgumentParser()
    parser.add_argument("--strict", action="store_true", help="no scenario is pending")
    parser.add_argument("--inside", choices=list(inside), help=argparse.SUPPRESS)  # what a child process runs
    parser.add_argument("only", nargs="*", metavar="SCENARIO")
    try:
        ARGS = parser.parse_args()
        if unknown := set(ARGS.only) - scenarios.keys() - alone.keys():
            parser.error(f"no such scenario: {', '.join(sorted(unknown))}")
    except SystemExit:
        e2e_service.clear_scratch(E2E)
        raise
    if ARGS.strict:
        PENDING = set()
    i18n.init(AppState().get_setting("language"))
    trust.trust_dir(REPO)
    e2e_service.start_service(stubs={"pr_detail": a_pull_request()})
    app = App()
    drive(steps(scenarios, tops, alone, inside))
    app.run([])
    e2e_service.clear_scratch(E2E)
    print(f"\n{PASSED} passed, {FAILED} failed", flush=True)
    sys.exit(1 if FAILED else 0)
