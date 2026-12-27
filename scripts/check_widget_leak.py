#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""End-to-end check that what the window drops is freed.

A real App on a real `collins-service`, sessions of a stand-in `claude`. Each
scenario is one way a widget tree goes (a git page closed, the hunks a reload
replaces, a sidebar rebuild, a panel page closed, a session put away), run once
to warm up and then three times. Every widget of the tree and every controller
on one is followed as a **GObject**, by `GObject.weak_ref`: in PyGObject a
wrapper no Python object holds goes while its GObject lives on, so a Python
weak reference (or a count of `gc.get_objects()`) says "freed" of a widget that
leaks.

There are two readings, the collector off from before the closing gesture:

- **by count**, before any collection: a scenario's named classes (`TOPS`) must
  be gone already. What dies by its reference count dies on the main thread, in
  the close itself; what waits for the collector may die on a worker;
- **after full collections**: everything has to be gone, each on the main
  thread.

What is still to be converted is in `PENDING`: run and printed, and its leak
fails nothing. (What a scenario asserts of its behaviour, a moved page that
works or a shell that runs on, always counts.) **A pending scenario that is green
fails the check**, "take it out of PENDING": green is all of what it would be
held to outside, both readings and its own assertions, in every round. Anything
short of that stays pending, and what it lacks is printed.

`weakly_live` holds `collins/weakly.py` itself to a real PyGObject: the shapes
that would leak are freed through it, and a handler runs though nothing in
Python holds its widget. Beside it, three more that close nothing of the
window's and are never pending:

- `gutter_live`: a `GtkSource.View` whose gutter was drawn is freed with
  `collins/sourcegutter.py`, and comes back whole from a move. Without it the
  library may leak it: a control says whether this one does;
- `collector_free`: a widget the collector frees, with a handler on a signal it
  sends about itself then. A plain Python function there can crash; ours does not;
- `menu_open`: a menu open while a reload, a switch of the layout or a close
  takes away what it was opened on. GTK can hang there.

The last two run in processes of their own, which may crash or hang.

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
# Leaks known and not fixed yet. A scenario leaves this set in the PR that
# converts what it closes, and never comes back.
PENDING = {
    "pr_close",
    "shell_close",
    "composer_close",
    "attachments_close",
    "editor_switch",
    "session_switch",
}
# The classes that are gone by reference count alone, per scenario.
_GIT = {"GitPage", "DiffView", "GitSidebar", "_HunkSection"}
TOPS = {
    "sidebar_rebuild": {
        "SessionRow", "GroupHeaderRow", "PlaceholderRow", "NewThreadRow", "LentMark", "ShellMark",
    },
    "git_close": _GIT,
    "git_reload": {"_HunkSection"},
    "git_move": _GIT,
    "pr_close": {"PrViewPage"},
    "shell_close": {"PanelTerminal"},
    "composer_close": {"ComposerPage"},
    "attachments_close": {"AttachmentsPage"},
    "editor_switch": {"EditorPane"},
    "session_switch": {"TerminalTab", "PanelDock", "EditorPane"},
}
ALONE = ("weakly_live", "gutter_live", "collector_free", "menu_open")  # no rounds, never in PENDING

parser = argparse.ArgumentParser()
parser.add_argument("--strict", action="store_true", help="no scenario is pending")
parser.add_argument("--inside", choices=["menu_open"], help=argparse.SUPPRESS)  # what a child process runs
parser.add_argument("only", nargs="*", metavar="SCENARIO")
ARGS = parser.parse_args()
if unknown := set(ARGS.only) - TOPS.keys() - set(ALONE):
    parser.error(f"no such scenario: {', '.join(sorted(unknown))}")
if ARGS.strict:
    PENDING = set()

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
from gi.repository import Adw, Gdk, Gio, GLib, GObject, Gtk, GtkSource  # noqa: E402

from collins import (  # noqa: E402
    apilink,
    diffmodel,
    diffview,
    i18n,
    paneldnd,
    prdetail,
    prmenu,
    sourcegutter,
    trust,
    weakly,
)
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


i18n.init(AppState().get_setting("language"))
trust.trust_dir(REPO)
e2e_service.start_service(stubs={"pr_detail": a_pull_request()})
app = App()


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


def open_git(win):
    tab = tab_of(win, A)
    check_quietly(tab.open_git_page("unstaged"), "the git page opens")
    page = tab.git_page
    yield from until(lambda: page.opened and page.settled() and len(page.diff_view.files) == 1)
    yield from until(lambda: len(hunks_of(page)) == HUNKS)
    yield 300


def check_quietly(ok: object, label: str) -> None:
    """An assertion a round makes as it goes along: said only when it fails."""
    if not ok:
        check(label, False)


def hunks_of(page) -> list:
    return [hunk for section in page.diff_view._sections() for hunk in section.hunks]


def track_hunks(tracked: Tracked, page) -> None:
    for hunk in hunks_of(page):
        tracked.track_tree(hunk)
        for view in hunk.views:
            tracked.track_plain(view)


def track_git(tracked: Tracked, page) -> None:
    tracked.track_tree(page)
    track_hunks(tracked, page)


# -- the scenarios -----------------------------------------------------------
# Each builds, says what goes (`tracked`), stops the collector, makes the
# gesture and yields DROPPED with no name of its own left on what it closed.


def pr_menu_button(root, icon: str):
    """The button of a PR menu whose mark is *icon*."""
    todo = [root]
    while todo:
        widget = todo.pop(0)
        if isinstance(widget, Gtk.Image) and widget.get_icon_name() == icon:
            return widget.get_ancestor(Gtk.Button)
        child = widget.get_first_child()
        while child is not None:
            todo.append(child)
            child = child.get_next_sibling()
    return None


def sidebar_rebuild(win, tracked, _round):
    """Every kind of row there is, two of them with a PR menu that was read:
    the actions of a single PR, and a list's, by way of its rows and back."""
    sidebar = win.sidebar
    sidebar._arriving_sessions.add(BACK_AGAIN)
    sidebar.add_placeholder("draft-leak", REPO, "")
    yield 500
    for sid in (ONE_PR, TWO_PRS):
        row = sidebar._rows[sid]
        fetches = row._pr_fetches.last
        row._pr_btn.popup()
        yield from until(row._pr_menu.get_mapped)
        yield 300  # the fetch behind the menu lands in it
        check_quietly(row._pr_fetches.last > fetches, "sidebar: opening a PR mark's menu fetches")
        if sid == TWO_PRS:
            for wants, icon in ((True, "open"), (False, "back"), (True, "open")):
                menu = row._pr_menu.get_child()
                button = (
                    pr_menu_button(menu, "go-previous-symbolic") if icon == "back"
                    else menu.get_child().get_child().get_first_child()
                )
                button.emit("clicked")
                yield 50
                check_quietly(prmenu.showing_actions(row._pr_menu) is wants, f"sidebar: a PR list's {icon}")
        row._pr_btn.popdown()
        yield from until(lambda: not row._pr_menu.get_mapped())
        yield 200
    row = menu = button = None
    row = sidebar.list.get_first_child()
    while row is not None:
        tracked.track_tree(row)
        row = row.get_next_sibling()
    gc.disable()
    sidebar._rebuild_rows()
    yield DROPPED
    sidebar.remove_placeholder("draft-leak")


def git_close(win, tracked, n):
    """With a note on a hunk, written in its card and saved; and once with a git
    operation under way, which the page stays for and then goes."""
    yield from open_git(win)
    tab = tab_of(win, A)
    diff = tab.git_page.diff_view
    diff.request_note(hunks_of(tab.git_page)[1])
    check_quietly(diff.editing(), "git: a note's editor opens")
    yield 100
    check_quietly(diff.set_note_editor_text("A note") and diff.commit_note(), "git: the note is saved")
    yield 100
    check_quietly([note.summary for note in diff.notes()] == ["A note"], "git: the note is there")
    diff = None
    track_git(tracked, tab.git_page)
    gc.disable()
    if n < ROUNDS:
        tab._dock.close_page(tab.git_page)
        yield DROPPED
        return
    git_runs, landed = threading.Event(), []

    def done(answer, page=tab.git_page) -> None:
        landed.append((answer, page.get_root()))

    check_quietly(tab.git_page.sidebar.run_mutation(lambda: git_runs.wait(10), done), "git: an operation starts")
    done = None
    tab._dock.close_page(tab.git_page)
    yield 200
    collect()
    check_quietly(not landed and not tracked.gone()["GitPage"], "git: a page closed over a running operation is still there")
    git_runs.set()
    yield from until(lambda: landed)
    check("git: an operation under way when its page closes still lands", landed == [(True, None)], landed)
    yield DROPPED


def git_reload(win, tracked, n):
    """The hunks of a file whose every hunk changed, and the views a switch of
    the layout replaces in the hunks that stay."""
    if tab_of(win, A).git_page is None:
        yield from open_git(win)
    page = tab_of(win, A).git_page
    track_hunks(tracked, page)
    gc.disable()
    word = f"new{n}"
    write_source(word)
    yield from until(lambda: page.settled() and all(
        any(f"'{word}'" in line.text for line in hunk.hunk.lines) for hunk in hunks_of(page)
    ))
    yield 400
    track_hunks(tracked, page)
    views = [hunk.views[0].view.weak_ref() for hunk in hunks_of(page)]
    page._write_option("git_layout", "split" if n % 2 else "stack")
    yield from until(lambda: all(len(hunk.views) == 1 + n % 2 for hunk in hunks_of(page)))
    yield 300
    if n:  # the first one can ask for the layout the page has
        check_quietly(all(ref() is None or ref().get_root() is None for ref in views),
                      f"a switch of the layout replaces the views, round {n}")
    tracked.forget_kept(page)
    page = None
    yield DROPPED
    if n == ROUNDS:
        tab = tab_of(win, A)
        tab._dock.close_page(tab.git_page)
        write_source("new")
        yield 300


def split_rows(page) -> list:
    """Each hunk's two sides: their gutters' widths, and the line heights and
    tops that make the rows of one face those of the other."""
    def of(view) -> tuple:
        buffer, tops = view.view.get_buffer(), []
        for line in range(buffer.get_line_count()):
            tops.append(tuple(view.view.get_line_yrange(buffer.get_iter_at_line(line)[1])))
        return view.view.get_gutter(Gtk.TextWindowType.LEFT).get_width(), tops
    return [tuple(of(view) for view in hunk.views) for hunk in hunks_of(page)]


def split_move(tab):
    """A split page moved to another strip and back: the rows of the two sides
    still face each other, beside gutters as wide as they were."""
    page, dock = tab.git_page, tab._dock
    page._write_option("git_layout", "split")
    yield from until(lambda: all(len(hunk.views) == 2 for hunk in hunks_of(page)))
    yield 300
    was, home = split_rows(page), dock._strip_of(page)
    with stderr_of() as said:
        for edge in ("left", "right"):
            dock._on_zone_drop(paneldnd.PageDrag(dock._strip_of(page), page), dock._terminal, edge, 0, 0)
            yield 400
            now = split_rows(page)
            check(f"a split page moved to a strip at the {edge}: its gutters are back and its rows line up",
                  all(old[0] > 0 and new[0] > 0 and old[1] == new[1] for old, new in now)
                  and [[side[0] for side in hunk] for hunk in now] == [[side[0] for side in hunk] for hunk in was],
                  (was[:1], now[:1]))
    check("...and it moved twice", dock._strip_of(page) is not home)
    # GTK says this of every page that leaves a pane, moved or closed, whatever is in it.
    news = [line for line in said[0].splitlines() if line.strip() and "Error finding last focus widget" not in line]
    check("...with nothing said on stderr", not news, news[:3])
    page._write_option("git_layout", "stack")
    yield from until(lambda: all(len(hunk.views) == 1 for hunk in hunks_of(page)))
    yield 300


def git_move(win, tracked, n):
    """A page moved to another strip has lost nothing and works; then closed."""
    yield from open_git(win)
    tab = tab_of(win, A)
    page, dock = tab.git_page, tab._dock
    if n == 1:
        yield from split_move(tab)
    track_git(tracked, page)
    strip = dock._strip_of(page)
    dock._on_zone_drop(paneldnd.PageDrag(strip, page), dock._terminal, "left", 0, 0)
    yield 400

    def works(label: str, ok: object, detail: object = "") -> None:
        if n == 1:
            check(f"a git page moved to another strip: {label}", ok, detail)
        elif not ok:
            check(f"a git page moved to another strip, round {n}: {label}", False, detail)

    collect()
    works("is in it", dock._strip_of(page) not in (None, strip))
    freed = tracked.gone()
    freed.pop("GtkBuiltinIcon", None)  # a menu item's mark, which GTK makes anew
    works("nothing of it was freed", not freed, freed)
    view = page.diff_view
    generation = view._gen
    page._refresh_button.emit("clicked")
    yield from until(lambda: view._gen > generation and page.settled())
    yield 200
    works("its refresh button reloads", view._gen > generation, (generation, view._gen))
    target = 7 if page.sidebar._selected_hunk != 7 else 4
    hunks_of(page)[target].views[0].view.grab_focus()  # as a click in it does
    # Read here and now: once the scroll settles, the file at the top is the
    # sidebar's again.
    works("the hunk the keyboard is put in is the sidebar's", page.sidebar._selected_hunk == target,
          (page.sidebar._selected_hunk, target))
    yield 100
    was = page.sidebar.get_visible()
    for wanted in (not was, was):
        page._sidebar_toggle.set_active(wanted)
        yield 50
        works(f"its toggle {'shows' if wanted else 'hides'} the sidebar", page.sidebar.get_visible() is wanted)
    page._find_toggle.set_active(True)
    page._search_entry.set_text("changed_")
    found = []
    for step in range(2):
        if step:
            page._search_entry.emit("activate")
        yield from until(lambda: page._search_label.get_text() not in ("", *found))  # noqa: B023
        found.append(page._search_label.get_text())
    works("the find bar steps", len(set(found)) == 2, found)
    page._find_toggle.set_active(False)
    yield 100
    view = strip = None
    gc.disable()
    dock.close_page(page)
    page = None
    yield DROPPED


def pr_close(win, tracked, _round):
    tab = tab_of(win, A)
    tab.open_pr_page_url(PR_URL)
    yield from until(lambda: tab._find_pr_page(PR_URL) is not None and tab._find_pr_page(PR_URL)._thread_cards)
    yield 300
    page = tab._find_pr_page(PR_URL)
    tracked.track_tree(page)
    tracked.track_tree(tab._dock._strip_of(page))
    gc.disable()
    tab._dock.close_page(page)
    page = None
    yield DROPPED


def shell_close(win, tracked, _round):
    tab = tab_of(win, A)
    shell = tab.open_panel_shell()
    yield from until(lambda: shell.pty_id is not None)
    pty = shell.pty_id
    yield 400
    strip = tab._dock._strip_of(shell)
    tracked.track_tree(strip)
    strip._close_ok.add(strip._find_page(shell))  # no question about what it runs
    gc.disable()
    tab._dock.close_page(shell)
    shell = strip = None
    yield DROPPED
    yield from until(lambda: not runs_in_shell(pty))


def composer_close(win, tracked, _round):
    """The page and its strip: the composer itself goes back over the
    terminal."""
    tab = tab_of(win, A)
    tab.dock_composer()
    yield 400
    page = tab._composer_page
    tracked.track_tree(tab._dock._strip_of(page), without=tab._composer)
    gc.disable()
    tab._dock.close_page(page)
    page = None
    yield DROPPED


def attachments_close(win, tracked, _round):
    """The same of the attachments."""
    tab = tab_of(win, A)
    tab.dock_attachments()
    yield 400
    page = tab._attachments_page
    tracked.track_tree(tab._dock._strip_of(page), without=page.get_child())
    gc.disable()
    tab._dock.close_page(page)
    page = None
    yield DROPPED


def editor_switch(win, tracked, _round):
    """The editor of a tab that goes, with a file open in it."""
    yield from open_editor(win)
    tracked.track_tree(tab_of(win, A)._editor)
    gc.disable()
    yield from go(win, B)
    yield DROPPED
    yield from go(win, A)


def open_editor(win):
    tab = tab_of(win, A)
    tab.open_in_editor(SOURCE)
    yield from until(lambda: tab._editor.open_paths() == [SOURCE])
    yield 300


def session_switch(win, tracked, n):
    """A tab put away by the one that takes its place, and the session shown
    again: the same agent, and the same shell in the panel."""
    yield from open_editor(win)
    tab = tab_of(win, A)
    if not tab.panel_shells():
        shell = tab.open_panel_shell()
        yield from until(lambda: shell.pty_id is not None)
        shell.run_command("sleep 86473")
        shell = None
    agent, shell_pty = tab.pty_id, tab.panel_shells()[0].pty_id
    yield from until(lambda: runs_in_shell(shell_pty))
    tracked.track_tree(tab)
    tab = None
    gc.disable()
    yield from go(win, B)
    yield DROPPED
    alive = runs_in_shell(shell_pty)
    yield from go(win, A)
    yield from until(lambda: tab_of(win, A).panel_shells())
    back = tab_of(win, A).pty_id, [shell.pty_id for shell in tab_of(win, A).panel_shells()]
    if n == 1:
        check("a session put away: its panel shell runs on", alive)
        check("...and is shown again with the same agent", back == (agent, [shell_pty]), (back, agent, shell_pty))
    else:
        check_quietly(alive and back == (agent, [shell_pty]), f"the session and its shell are back, round {n}")


SCENARIOS = {fn.__name__: fn for fn in (
    sidebar_rebuild, git_close, git_reload, git_move, pr_close, shell_close, composer_close, attachments_close,
    editor_switch, session_switch,
)}


# -- the helper itself, with real widgets ------------------------------------


class Owner(Gtk.Box):
    hits: list = []

    def go(self, *_args):
        Owner.hits.append(self)
        return False

    def order(self, *_args):
        return 0


class Hub(GObject.Object):
    __gsignals__ = {"changed": (GObject.SignalFlags.RUN_FIRST, None, ())}


class Helper:
    """A plain object with a handler, as the diff's `_HunkView` is one."""

    def __init__(self, owner) -> None:
        self.owner = weakly.ref(owner)
        self.hits = 0

    def go(self, *_args) -> None:
        self.hits += 1


HUB = Hub()
OTHER_HUB = Hub()


def shape_own_signal(owner):
    weakly.connect(owner, "map", owner.go)


def shape_controller(owner):
    keys = Gtk.EventControllerKey()
    weakly.connect(keys, "key-pressed", owner.go)
    owner.add_controller(keys)


def shape_child(owner):
    button = Gtk.Button()
    weakly.connect(button, "clicked", owner.go)
    owner.append(button)


def shape_child_function(owner):
    button = Gtk.Button()
    weakly.connect_fn(button, "clicked", owner, lambda self, *_: self.go())
    owner.append(button)


def shape_two_levels_down(owner):
    middle, label, click = Gtk.Box(), Gtk.Label(), Gtk.GestureClick()
    weakly.connect(click, "pressed", owner.go, 1, drop=True)
    label.add_controller(click)
    middle.append(label)
    owner.append(middle)
    owner.middle = middle


def shape_back_reference(owner):
    child = Gtk.Box()
    child.owner_ref = weakly.ref(owner)
    owner.append(child)


def shape_action(owner):
    group, action = Gio.SimpleActionGroup(), Gio.SimpleAction.new("x", None)
    weakly.connect(action, "activate", owner.go)
    group.add_action(action)
    owner.insert_action_group("g", group)


def shape_buffer(owner):
    view = GtkSource.View()
    weakly.connect(view.get_buffer(), "changed", owner.go)
    owner.append(view)


def shape_adjustment(owner):
    scroller = Gtk.ScrolledWindow()
    weakly.connect(scroller.get_vadjustment(), "value-changed", owner.go)
    owner.append(scroller)


def shape_draw_function(owner):
    area = Gtk.DrawingArea()
    area.set_draw_func(weakly.callback(owner.go))
    owner.append(area)


def shape_tick_callback(owner):
    owner.add_tick_callback(weakly.callback(owner.go))


def shape_list_functions(owner):
    rows = Gtk.ListBox()
    rows.set_filter_func(weakly.callback(owner.go, dead=False))
    rows.set_sort_func(weakly.callback(owner.order, dead=0))
    owner.append(rows)


def shape_shortcut(owner):
    chords = Gtk.ShortcutController()
    trigger = Gtk.ShortcutTrigger.parse_string("<Control>k")
    chords.add_shortcut(Gtk.Shortcut.new(trigger, Gtk.CallbackAction.new(weakly.callback(owner.go))))
    owner.add_controller(chords)


def shape_binding(owner):
    button = Gtk.Button()
    owner.append(button)
    owner.bind_property(
        "visible", button, "sensitive", GObject.BindingFlags.DEFAULT, weakly.fn(owner, lambda self, _b, v: v)
    )


def shape_popover(owner):
    popover, button = Gtk.Popover(), Gtk.Button()
    weakly.connect(button, "clicked", owner.go)
    popover.set_child(button)
    popover.set_parent(owner)


def shape_long_lived_emitters(owner):
    weakly.connect(HUB, "changed", owner.go)
    owner.style_id = weakly.connect(Adw.StyleManager.get_default(), "notify::dark", owner.go)


def shape_pending_timeout(owner):
    TIMEOUTS.append(GLib.timeout_add(600_000, weakly.callback(owner.go)))


def shape_helper_that_is_kept(owner):
    button = Gtk.Button()
    helper = weakly.keep(button, Helper(owner))
    weakly.connect(button, "clicked", helper.go)
    owner.append(button)


def shape_a_widget_as_its_own_owner(owner):
    """A helper function's wiring of a plain widget, with no class of ours."""
    label, click = Gtk.Label(), Gtk.GestureClick()
    weakly.connect_fn(click, "pressed", label, lambda self, *_: self.get_name())
    label.add_controller(click)
    owner.append(label)
    TRACKED_TOO.append(label.weak_ref())


TIMEOUTS: list[int] = []
TRACKED_TOO: list = []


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


def weakly_live() -> None:
    for name, shape in [(n, f) for n, f in globals().items() if n.startswith("shape_")]:
        tracked = Tracked()
        owner = Owner()
        shape(owner)
        tracked.track_tree(owner)
        gc.disable()
        del owner
        by_count = tracked.freed
        gc.enable()
        collect()
        check(f"weakly: {name[6:].replace('_', ' ')} is freed, by its count alone",
              by_count == tracked.freed == len(tracked) and not tracked.off_main(),
              (by_count, tracked.freed, len(tracked), tracked.left()))
    check("weakly: ...and the plain widget with it", all(ref() is None for ref in TRACKED_TOO))
    for source in TIMEOUTS:
        GLib.source_remove(source)

    # A widget only its parent holds: Python has let go of the wrapper.
    window, box = Gtk.Window(), Gtk.Box()
    window.set_child(box)
    row = Owner()
    shape_child(row)
    shape_controller(row)
    row.name_of_mine = "row"
    box.append(row)
    wrapper, held = weakref.ref(row), weakly.ref(row)
    del row
    collect()
    print(f"      (a wrapper only C holds: {'dropped' if wrapper() is None else 'kept'} by this PyGObject)")
    Owner.hits.clear()
    box.get_first_child().get_first_child().emit("clicked")
    check("weakly: the handler of a widget only its parent holds runs",
          [row.name_of_mine for row in Owner.hits] == ["row"], Owner.hits)
    check("weakly: ...and its reference still answers the widget",
          held() is not None and held() is box.get_first_child())
    Owner.hits.clear()

    # Two wrappers of one widget, one after the other, are equal: what the tab
    # guard's comparisons rest on.
    seen = hash(box.get_first_child())
    collect()
    check("weakly: a wrapper made again is the same to == and hash",
          hash(box.get_first_child()) == seen and box.get_first_child() == held())

    # The emitter outlives the owner: the handler goes at the next emission.
    weakly.dead_calls.clear()
    button, owner, helper = Gtk.Button(), Owner(), Helper(box)
    box.append(button)
    ids = [weakly.connect(button, "clicked", owner.go), weakly.connect(button, "clicked", helper.go)]
    hub_id = weakly.connect(OTHER_HUB, "changed", owner.go)
    del owner, helper
    button.emit("clicked")
    OTHER_HUB.emit("changed")
    check("weakly: a dead owner's handlers are disconnected by the next emission",
          not any(GObject.signal_handler_is_connected(button, i) for i in ids)
          and not GObject.signal_handler_is_connected(OTHER_HUB, hub_id))
    check("weakly: ...and counted, with whether the emitter was in a window",
          dict(weakly.dead_calls)
          == {("Owner.go", True): 1, ("Helper.go", True): 1, ("Owner.go", False): 1}, weakly.dead_calls)
    keys, owner = Gtk.EventControllerKey(), Owner()
    weakly.connect(keys, "key-pressed", owner.go)
    del owner
    answer = keys.emit("key-pressed", 65, 0, 0)
    check("weakly: a boolean signal has False for an answer then", answer is False, answer)
    drop, owner = Gtk.DropTarget(actions=Gdk.DragAction.COPY), Owner()
    weakly.connect(drop, "motion", owner.go, dead=Gdk.DragAction(0))
    del owner
    with stderr_of() as said:
        answer = drop.emit("motion", 1.0, 1.0)
    check("weakly: one that returns flags has the `dead=` it was connected with, and says nothing",
          answer == Gdk.DragAction(0) and not said[0], (answer, said))
    window.destroy()
    weakly.dead_calls.clear()  # from here on the app's own


# -- a source view's gutter --------------------------------------------------

LEFT = Gtk.TextWindowType.LEFT
LINES = int(GtkSource.ViewGutterPosition.LINES)


def numbered_view() -> GtkSource.View:
    view = GtkSource.View(show_line_numbers=True)
    view.get_buffer().set_text("one\ntwo\nthree")
    return view


def drawn(view):
    """Wait until *view* was drawn where it is."""
    yield from until(lambda: view.get_mapped() and view.get_gutter(LEFT).get_width() > 0)
    clock = view.get_frame_clock()
    seen = clock.get_frame_counter()

    def two_frames() -> bool:
        view.queue_draw()
        return clock.get_frame_counter() >= seen + 2

    yield from until(two_frames)


def gutter_of(tracked: Tracked, view) -> None:
    gutter = view.get_gutter(LEFT)
    for part in (view, gutter, *gutter):
        tracked.track(part)


def gutter_live():
    """The library's leak and the cut, with no page of ours around them."""
    version = (GtkSource.get_major_version(), GtkSource.get_minor_version(), GtkSource.get_micro_version())
    print(f"\nGtkSourceView {'.'.join(map(str, version))}")
    window, here, there = Gtk.Window(default_width=400, default_height=300), Gtk.Box(), Gtk.Box()
    both = Gtk.Box()
    both.append(here)
    both.append(there)
    window.set_child(both)
    window.present()

    def dropped(widget, helper=None):
        widget.get_parent().remove(widget)
        widget = helper = None  # noqa: F841 (a hunk's section, too, lets go of the helper last)
        yield 100
        collect()
        yield 100

    control = Tracked()
    view = numbered_view()
    gutter_of(control, view)
    here.append(view)
    yield from drawn(view)
    going, view = dropped(view), None
    yield from going
    leaks = bool(control.left())
    print(f"      gutter leak: {'present' if leaks else 'absent'}")
    if not leaks:
        print("      the cut is not what frees these here")

    for moved in (False, True):
        tracked = Tracked()
        view = numbered_view()
        sourcegutter.adopt(view, first=LINES)
        gutter_of(tracked, view)
        here.append(view)
        yield from drawn(view)
        if moved:
            gutter = view.get_gutter(LEFT)
            width = gutter.get_width()
            here.remove(view)
            there.append(view)
            yield from drawn(view)
            check("gutter: a view that moved has the gutter it had",
                  gutter.get_width() == width and len(list(gutter)) == 1,
                  (width, gutter.get_width(), len(list(gutter))))
            view.set_show_line_numbers(False)
            yield from until(lambda: gutter.get_width() == 0)  # noqa: B023
            view.set_show_line_numbers(True)
            yield from until(lambda: gutter.get_width() == width)  # noqa: B023
            yield from drawn(view)
            gutter = None
        going, view = dropped(view), None
        yield from going
        check(f"gutter: a view{' that moved' if moved else ''} is freed with its gutter and its renderer",
              len(tracked) == 3 and not tracked.left(), tracked.left())

    def selection_moved(widget, view):
        """The selection of *view* before and after *widget*, which holds it, moves."""
        buffer = view.get_buffer()
        there.remove(widget)
        here.append(widget)
        yield from drawn(view)
        buffer.select_range(buffer.get_iter_at_offset(3), buffer.get_iter_at_offset(9))
        yield from drawn(view)
        was = [at.get_offset() for at in buffer.get_selection_bounds()]
        here.remove(widget)
        there.append(widget)
        yield from drawn(view)
        return was, [at.get_offset() for at in buffer.get_selection_bounds()]

    plain = numbered_view()
    there.append(plain)
    gtk = yield from selection_moved(plain, plain)
    there.remove(plain)
    plain = None

    tracked = Tracked()
    hunk = diffview._HunkView(
        None, None, diffmodel.palette(None, None, None, False), ("old", "new"), True, True, False
    )
    kinds = (diffmodel.CONTEXT, diffmodel.DEL, diffmodel.ADD) * 2
    hunk.set_rows([diffview._Row(kind, f"line {i}", i + 1, i + 1, i) for i, kind in enumerate(kinds)])
    gutter_of(tracked, hunk.view)
    here.append(hunk.scroller)
    yield from drawn(hunk.view)

    def looks() -> tuple:
        gutter = hunk.view.get_gutter(LEFT)
        return gutter.get_width(), [type(renderer).__name__ for renderer in gutter]

    was = looks()
    here.remove(hunk.scroller)
    there.append(hunk.scroller)
    yield from drawn(hunk.view)
    check("gutter: a hunk's view that moved has its four renderers and their width",
          looks() == was and len(was[1]) == 4, (was, looks()))
    # GTK's own view loses its selection to a move, and to a headless Wayland before that.
    ours = yield from selection_moved(hunk.scroller, hunk.view)
    check("gutter: ...and what a view that was not cut has of its selection", ours == gtk, (ours, gtk))
    going, hunk, looks = dropped(hunk.scroller, hunk), None, None
    yield from going
    check("gutter: ...and is freed with them", len(tracked) == 6 and not tracked.left(), tracked.left())
    window.destroy()


# -- what may crash or hang, in processes of their own -----------------------

_COLLECTOR = r"""
import gc, sys
import gi
gi.require_version("Gtk", "4.0")
from gi.repository import Gtk
from collins import weakly

CASE = sys.argv[1]
Gtk.init()
said = []


class List(Gtk.ListBox):
    def __init__(self):
        super().__init__()
        self.append(Gtk.Label(label="x"))
        self.select_row(self.get_row_at_index(0))
        weakly.connect(self, "row-selected", self.go)

    def go(self, *_args):
        said.append(1)


class Container(Gtk.Widget):
    def __init__(self):
        super().__init__(layout_manager=Gtk.BinLayout())
        child = Gtk.Button()
        child.set_parent(self)
        weakly.connect(child, "destroy", self.go)

    def go(self, *_args):
        said.append(1)

    def do_dispose(self):
        while (child := self.get_first_child()) is not None:
            child.unparent()
        Gtk.Widget.do_dispose(self)


if CASE == "control":
    widget = Gtk.Box()
    widget.connect("destroy", lambda *_: said.append(1))
else:
    widget = {"list": List, "container": Container}[CASE]()
freed = []
widget.weak_ref(lambda: freed.append(1))
box = Gtk.Box()  # its wrapper made again: younger than its handler, as anything C held for a while
box.append(widget)
del widget
widget = box.get_first_child()
box.remove(widget)
ring = [widget]
ring.append(ring)
del ring, widget
gc.collect()
gc.collect()
print("freed" if freed else "left", flush=True)
"""


def ended(process: subprocess.Popen, seconds: float):
    """Wait for *process* on the main loop, and kill what runs on."""
    deadline = time.monotonic() + seconds
    while process.poll() is None and time.monotonic() < deadline:
        yield 50
    if process.poll() is None:
        process.kill()
        process.wait()


def collector_free():
    cases = ("control", "list", "container")
    root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
    children = [subprocess.Popen(
        [sys.executable, "-c", _COLLECTOR, case], env={**os.environ, "PYTHONPATH": root},
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True) for case in cases]
    answers = {}
    for case, child in zip(cases, children, strict=True):
        yield from ended(child, 20)
        answers[case] = child.returncode, child.communicate()[0].strip()
    print()
    print(f"      collector crash: {'absent' if answers['control'] == (0, 'freed') else 'present'}"
          f" {answers['control']}")
    check("collector: a list box with a weak handler of its own row-selected is freed",
          answers["list"] == (0, "freed"), answers["list"])
    check("collector: a container of ours with a weak handler on a child is freed",
          answers["container"] == (0, "freed"), answers["container"])


def menu_open():
    """This script again, for `menu_inside` alone."""
    with tempfile.TemporaryFile() as heard:
        child = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--inside", "menu_open"],
                                 stdout=heard, stderr=subprocess.STDOUT)
        yield from ended(child, 20)
        heard.seek(0)
        said = heard.read(200_000).decode("utf-8", "replace").splitlines()
    print()
    for line in said:
        if line.startswith(("  ok", "FAIL")):
            print(line)
    check("menu: the process with menus open ends by itself, all of it well", child.returncode == 0,
          (child.returncode, said[-5:]))
    left = [line for line in said if "is not a child of" in line or "still has children left" in line]
    check("menu: ...and GTK had nothing to say of a widget freed with one", not left, left[:2])


def menu_inside(win):
    """What a menu was opened on goes while it is open: a hunk with a reload, its
    view with a switch of the layout, the commits list with its page."""
    yield from go(win, A)
    yield from open_git(win)

    def popover_of(widget):
        child = widget.get_first_child()
        while child is not None and not isinstance(child, Gtk.PopoverMenu):
            child = child.get_next_sibling()
        return child

    for what in ("a reload", "a switch of the layout", "a close"):
        tracked = Tracked()
        page = tab_of(win, A).git_page
        if what == "a close":
            rows = page.sidebar._commit_list
            page.sidebar._on_commits_secondary_click(Gtk.GestureClick(), 1, 20.0, 10.0)
            popover = popover_of(page.sidebar)
            tracked.track_tree(page)
        else:
            hunk = hunks_of(page)[3]
            rows = hunk.views[0].view
            popover = hunk.open_context_menu(hunk.views[0], 1)
        tracked.track(rows)
        tracked.track(popover)
        yield from until(popover.get_mapped)
        yield 100
        hunk = rows = popover = None
        if what == "a reload":
            write_source("again")
            yield from until(lambda: page.settled() and all(  # noqa: B023
                any("'again'" in line.text for line in hunk.hunk.lines) for hunk in hunks_of(page)))  # noqa: B023
        elif what == "a switch of the layout":
            split = page.diff_view.is_split()
            page._write_option("git_layout", "stack" if split else "split")
            yield from until(lambda: all(len(hunk.views) == 1 + (not split) for hunk in hunks_of(page)))  # noqa: B023
        else:
            tab_of(win, A)._dock.close_page(page)
        page = None
        yield 500
        collect()
        yield 100
        check(f"menu: what it was opened on goes with {what}, and so does the menu",
              len(tracked) and not tracked.left(), tracked.left())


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


def judge(name: str, rounds: list[tuple[Tracked, Counter]], own: list[bool]) -> None:
    """Each round's objects with what was left of them before any collection,
    and whether what the scenario asserts itself held in it."""
    last, left_by_count = rounds[-1]
    print(f"\n{name}, {len(rounds)} rounds, left of what each dropped (by count, after full collections): "
          + ", ".join(f"{left.total()} and {t.left().total()} of {len(t)}" for t, left in rounds))
    if last.left():
        print("      left: " + ", ".join(f"{label} {n}" for label, n in last.left().most_common(10)))
    elif left_by_count:
        print("      freed by the collector alone: "
              + ", ".join(f"{label} {n}" for label, n in left_by_count.most_common(10)))
    missing = TOPS[name] - set().union(*(tracked.labels for tracked, _ in rounds))
    check(f"{name}: what it is about was there", not missing, missing)
    freed = [len(tracked) > 0 and not tracked.left() and not tracked.off_main() for tracked, _ in rounds]
    counted = [not TOPS[name] & left.keys() for _tracked, left in rounds]
    if name in PENDING:
        pending(name, freed, counted, [ok and not missing for ok in own],
                max(sum(left[top] for top in TOPS[name]) for _tracked, left in rounds))
        return
    check(f"{name}: everything it drops is freed, on the main thread", all(freed),
          [(t.left().most_common(5), t.off_main()) for t, _left in rounds])
    check(f"{name}: {', '.join(sorted(TOPS[name]))} by reference count alone", all(counted),
          [{k: left[k] for k in TOPS[name] & left.keys()} for _t, left in rounds])


def steps():
    yield from until(lambda: app.get_active_window() is not None)
    win = app.get_active_window()
    yield from until(lambda: all(app.store.get_session(sid) is not None for sid in IDS))
    if ARGS.inside:
        yield from menu_inside(win)
        return
    if not ARGS.only or "weakly_live" in ARGS.only:
        failed = FAILED
        weakly_live()
        if "weakly_live" in PENDING:
            pending("weakly_live", [True], [True], [FAILED == failed], 0)
    for scenario in (gutter_live, collector_free, menu_open):
        if not ARGS.only or scenario.__name__ in ARGS.only:
            started = time.monotonic()
            yield from scenario()
            print(f"      {time.monotonic() - started:.1f} s", flush=True)
    if ARGS.only and not set(ARGS.only) - set(ALONE):
        return
    yield from go(win, A)
    for name, scenario in SCENARIOS.items():
        if ARGS.only and name not in ARGS.only:
            continue
        started = time.monotonic()
        rounds, own = [], []
        for n in range(ROUNDS + 1):  # the first warms up
            tracked, by_count, failed = Tracked(), [], FAILED
            for step in scenario(win, tracked, n):
                if step is not DROPPED:
                    yield step
                elif n:
                    yield from readings(tracked, by_count)
                else:
                    gc.enable()
                    yield 100
            own.append(FAILED == failed)
            if n:
                rounds.append((tracked, by_count[0]))
        judge(name, rounds, [ok and own[0] for ok in own[1:]])
        print(f"      {time.monotonic() - started:.1f} s", flush=True)
    print("\nhandlers called after their owner had gone (name, emitter in a window): "
          f"{dict(weakly.dead_calls) or 'none'}")


def drive() -> None:
    script = steps()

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


drive()
app.run([])
e2e_service.clear_scratch(E2E)
print(f"\n{PASSED} passed, {FAILED} failed", flush=True)
sys.exit(1 if FAILED else 0)
