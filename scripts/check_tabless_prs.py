#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""End-to-end check that a session with no tab keeps its pull requests, and
that the ones it picked up open their pages when it is opened.

A real App on a real `collins-service`, with two sessions of a stand-in
`claude` and a `gh` that always fails:

- a PR a detached session links to reaches its saved list and its sidebar
  row's mark, beside one its transcript never names;
- opening the session opens that PR's page, once and without the keyboard;
  closed, it stays closed through a switch away and back;
- a page the session's saved layout already has is not opened a second time,
  and closed after it came back that way, it stays closed;
- with *Open new pull requests automatically* off nothing opens, and turning
  it on later opens nothing for what came in meanwhile;
- a sweep of every session's PRs that lands after a new one was saved, or a
  row's own refresh whose row was rebuilt meanwhile, neither drops it nor has
  it announced again;
- nor does one that lands before the window has heard of the PR the service
  just saved;
- a service restart under a detached session (a real adoption from the keeper,
  a real reconnect) loses no PR, announces none again, owes no page for an old
  one, and the adopted session's next PR is saved and its page owed;
- the pages of several PRs open one after another, in order, and a session
  put away part-way through has the rest dropped;
- a fork starts with its origin's PRs on its footer and opens no page for
  them, as they are announced or handed over as owed; one it picks up itself
  opens its page and is not its origin's.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_tabless_prs.py
"""

import dataclasses
import json
import os
import sys
import tempfile
import threading
import time

E2E = tempfile.mkdtemp(prefix="collins-tabprs-")
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())

# Isolation first: every one of these is read at import time somewhere below.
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
PULL = "https://github.com/o/r/pull/%d"

for path in (PROJECT, f"{E2E}/chats", f"{E2E}/bin", f"{E2E}/config/collins", REPO):
    os.makedirs(path, exist_ok=True)
with open(f"{E2E}/claude.json", "w", encoding="utf-8") as fh:
    fh.write("{}")
with open(f"{E2E}/config/collins/state.json", "w", encoding="utf-8") as fh:
    json.dump({"settings": {"welcome_seen": True, "gh_welcome_dismissed": True, "title_model": "none"},
               "names": {A: "Session A", B: "Session B"},
               # Attached by hand in an earlier run: no transcript names it.
               "session_prs": {A: [{"number": 7, "url": PULL % 7, "title": "By hand", "state": "MERGED"}]}}, fh)
for minute, sid in enumerate((A, B)):
    with open(f"{PROJECT}/{sid}.jsonl", "w", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "user", "cwd": REPO, "sessionId": sid,
                             "timestamp": f"2026-12-01T10:0{minute}:00.000Z",
                             "message": {"role": "user", "content": f"session {minute}"}}) + "\n")

# The stand-in shows the CLI's box and leaves on Ctrl+C; a fork copies its
# origin's transcript under its own id at the first Return. Nothing here reaches
# the real gh.
_SHIM = r"""#!/usr/bin/env python3
import os, sys, tty
if sys.argv[1:2] == ["agents"]:
    print("[]")
    sys.exit(0)
if "--help" in sys.argv:
    print("  --session-id <uuid>")
    sys.exit(0)
if "-p" in sys.argv or "--version" in sys.argv:
    sys.exit(0)
named = {flag: sys.argv[sys.argv.index(flag) + 1] for flag in ("--resume", "--session-id") if flag in sys.argv}
owed = "--fork-session" in sys.argv
tty.setraw(0)
sys.stdout.write("\r\x1b[K\u276f\u00a0")
sys.stdout.flush()
while b"\x03" not in (chunk := os.read(0, 4096) or b"\x03"):
    if owed and b"\r" in chunk:
        owed, origin, fork = False, named["--resume"], named["--session-id"]
        with open("@PROJECT@/" + origin + ".jsonl") as fh:
            said = fh.read().replace(origin, fork)
        with open("@PROJECT@/" + fork + ".jsonl", "w") as fh:
            fh.write(said)
"""
for name, text in (("claude", _SHIM.replace("@PROJECT@", PROJECT)), ("gh", "#!/bin/sh\nexit 1\n")):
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
    time.sleep(150)
    print("timed out", file=sys.stderr)
    e2e_service._stop_all()
    os._exit(3)


threading.Thread(target=watchdog, daemon=True).start()

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Vte", "3.91")
from gi.repository import GLib  # noqa: E402

from collins import apilink, i18n, prstatus, remoteprs, sidebar, terminal, trust  # noqa: E402
from collins.app import App  # noqa: E402
from collins.connection import CONNECTED  # noqa: E402
from collins.state import AppState  # noqa: E402
from collins.terminal import _PR_PAGE_SETTLE_MS  # noqa: E402

i18n.init(AppState().get_setting("language"))
trust.trust_dir(REPO)
service = e2e_service.start_service()
app = App()


def until(predicate, seconds: float = 15):
    """Step the script's generator until *predicate* holds; whether it did."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        yield 20
    return bool(predicate())


def link_pr(number: int, sid: str = A) -> None:
    """What the CLI writes when a PR's URL shows up in *sid*'s tool output."""
    with open(f"{PROJECT}/{sid}.jsonl", "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"type": "pr-link", "prNumber": number, "prUrl": PULL % number,
                             "prRepository": "o/r"}) + "\n")


def saved(sid: str = A) -> list[int]:
    return [r["number"] for r in app.store.pr_store.records(sid)]


def on_disk() -> dict[int, str | None]:
    """A's list as the service saved it: each PR's number and title."""
    with open(f"{E2E}/config/collins/state.json", encoding="utf-8") as fh:
        return {r["number"]: r.get("title") for r in json.load(fh)["session_prs"].get(A, [])}


def link_answers() -> bool:
    try:
        apilink.current().call({"t": "service.status"})
        return True
    except apilink.RequestRefused:
        return False


def steps():
    global service
    yield from until(lambda: app.get_active_window() is not None)
    win = app.get_active_window()
    store = app.store
    yield from until(lambda: store.get_session(A) is not None and store.get_session(B) is not None)
    attached: list[str] = []  # every PR announced as new to A
    store.pr_store.connect("pr-attached", lambda _h, sid, url: attached.append(url) if sid == A else None)

    def tab_of(sid: str):
        page = win._page_for(sid)
        return page.get_child() if page is not None else None

    def go(sid: str):
        """*sid* in the window's one tab, its CLI at its box and its PRs on
        the footer."""
        win.open_session(store.get_session(sid))
        yield from until(lambda: tab_of(sid) is not None and tab_of(sid).takes_prompt()
                         and win.tab_view.get_n_pages() == 1)
        if sid == A:
            yield from until(lambda: [pr.number for pr in tab_of(A)._footer_prs] == saved())
        return tab_of(sid)

    def pages(tab) -> list[int]:
        return [int(p.pr_url.rsplit("/", 1)[1]) for p in tab._dock.pages() if p.page_kind == "pr"]

    def beat():
        """Long enough for a page that is going to open by itself to be up."""
        yield 3 * _PR_PAGE_SETTLE_MS

    # -- a PR with no tab --
    tab = yield from go(A)
    yield from beat()
    check("a resume opens no page for a PR it already had", pages(tab) == [] and saved() == [7], (pages(tab), saved()))
    yield from go(B)
    pty = store.pty_for(A)
    check("A runs on with no tab", tab_of(A) is None and store.get_item(A).running and pty is not None)
    link_pr(1)
    yield from until(lambda: saved() == [7, 1])
    check("a PR it links to is saved beside the one its transcript never names", saved() == [7, 1], saved())
    record = store.pr_store.records(A)[0]
    check("...which keeps its title and state", (record.get("title"), record.get("state")) == ("By hand", "MERGED"),
          record)
    row = win.sidebar._rows.get(A)
    yield from until(lambda: row is not None and [pr.number for pr in row._prs] == [7, 1], 5)
    check("...and is on the session's row", row is not None and [pr.number for pr in row._prs] == [7, 1]
          and row._pr_btn.get_visible())
    check("...announced once", attached == [PULL % 1], attached)

    # -- the first look --
    focused: list = []  # everything the keyboard went to
    watch = win.connect("notify::focus-widget", lambda *_a: focused.append(win.get_focus()))
    tab = yield from go(A)
    yield from until(lambda: pages(tab) == [1])
    yield from beat()
    check("opening the session opens that PR's page", pages(tab) == [1], pages(tab))
    win.disconnect(watch)
    page = tab._find_pr_page(PULL % 1)
    took = [w for w in focused if w is not None and page is not None and (w is page or w.is_ancestor(page))]
    check("...without the keyboard", page is not None and not took and tab.is_ancestor(win)
          and win.get_focus() is tab.terminal, (took, win.get_focus()))
    if page is not None:
        tab._dock.close_page(page)
    yield from until(lambda: pages(tab) == [])
    yield from go(B)
    tab = yield from go(A)
    yield from beat()
    check("closed, it stays closed through a switch away and back", pages(tab) == [], pages(tab))

    # -- a page the layout has already --
    tab.open_pr_page_url(PULL % 2)
    yield from until(lambda: pages(tab) == [2])
    yield from go(B)
    link_pr(2)
    yield from until(lambda: saved() == [7, 1, 2])
    check("a PR whose page is in the saved layout is news too", PULL % 2 in attached, attached)
    tab = yield from go(A)
    yield from until(lambda: pages(tab))
    yield from beat()
    check("...and its page is there once", pages(tab) == [2], pages(tab))
    # It came back with the session: closed now, it is off the saved layout,
    # and every step from here on opens a session with no page of its own.
    tab._dock.close_page(tab._find_pr_page(PULL % 2))
    yield from until(lambda: pages(tab) == [])

    # -- the setting off --
    yield from go(B)
    win.state.set_setting("open_pr_panel_on_attach", False)
    link_pr(3)
    yield from until(lambda: saved() == [7, 1, 2, 3])
    win.state.set_setting("open_pr_panel_on_attach", True)
    tab = yield from go(A)
    yield from beat()
    check("what came in with the setting off opens nothing once it is on",
          pages(tab) == [] and PULL % 3 in attached, pages(tab))
    yield from go(B)
    link_pr(4)
    yield from until(lambda: saved() == [7, 1, 2, 3, 4])
    win.state.set_setting("open_pr_panel_on_attach", False)
    tab = yield from go(A)
    yield from beat()
    check("off as the session is opened, a page owed before is not opened", pages(tab) == [], pages(tab))
    win.state.set_setting("open_pr_panel_on_attach", True)
    yield from go(B)
    tab = yield from go(A)
    yield from beat()
    check("...nor at a later look", pages(tab) == [], pages(tab))

    # -- a sweep that took longer than a PR --
    # The launch's own sweep does this by itself on a slow machine: it asks
    # about the list as it was, and lands after the list has moved. Held
    # here until PR 12 is saved, with PR 4's page closed long since.
    yield from go(B)
    yield from until(lambda: win._launch_sweep_done and not win.sidebar._pr_sweep)
    asked, let_go = threading.Event(), threading.Event()
    real_sweep, real_resync = remoteprs.sweep, remoteprs.resync

    def held(real):
        """*real*, holding its answer back until it is let go."""
        def fetch(arg):
            asked.set()
            let_go.wait(20)
            return real(arg)
        return fetch

    news = len(attached)
    remoteprs.sweep = held(real_sweep)
    win.sidebar.refresh_pull_requests()
    yield from until(asked.is_set)
    check("a sweep is held back", asked.is_set() and win.sidebar._pr_sweep)
    link_pr(12)
    yield from until(lambda: saved() == [7, 1, 2, 3, 4, 12])
    lists: list[list[int]] = []  # every list A's was, from here on
    watching = store.pr_store.connect("session-changed", lambda _h, sid: lists.append(saved()) if sid == A else None)
    let_go.set()
    yield from until(lambda: not win.sidebar._pr_sweep)
    remoteprs.sweep = real_sweep
    yield 1500  # a read of A's transcript, which would bring a dropped PR back
    check("a PR that came in during a sweep stays on the list",
          saved() == [7, 1, 2, 3, 4, 12] and all(12 in now for now in lists), (saved(), lists))

    # A row's menu asks too. A row in the list drops its answer once the list
    # has moved, but one a rebuild took out no longer hears that it did: it is
    # freed, and what it asked for lands without it.
    asked.clear()
    let_go.clear()
    row = None  # the one looked at above, which this would hold
    gone, landed = win.sidebar._rows[A].weak_ref(), []
    land = sidebar._prs_fetched
    sidebar._prs_fetched = lambda *args: (land(*args), landed.append(True))[0]
    remoteprs.resync = held(real_resync)
    win.sidebar._rows[A]._refresh_prs()
    yield from until(asked.is_set)
    win.sidebar._rebuild_rows()
    check("a row's own refresh is held back, the row rebuilt and freed meanwhile",
          asked.is_set() and not landed and A in win.sidebar._rows and gone() is None, gone())
    link_pr(13)
    yield from until(lambda: saved() == [7, 1, 2, 3, 4, 12, 13])
    lists.clear()
    let_go.set()
    yield from until(lambda: landed)
    remoteprs.resync = real_resync
    sidebar._prs_fetched = land
    yield 1500
    store.pr_store.disconnect(watching)
    check("a PR that came in during it stays on the list",
          landed and saved() == [7, 1, 2, 3, 4, 12, 13] and all(13 in now for now in lists), (saved(), lists))
    check("...and both were announced once", attached[news:] == [PULL % 12, PULL % 13], attached[news:])

    # A landing can also cross the news on its way here: the service has saved
    # a PR, and its event is still in the socket. The main loop is what takes
    # events in, so nothing yields from the link to the write's answer.
    yield from until(lambda: win._launch_sweep_done and not win.sidebar._pr_sweep)
    was = prstatus.from_records(store.pr_store.records(A))
    answer = [dataclasses.replace(was[0], title="Renamed"), *was[1:]]
    news = len(attached)
    link_pr(14)
    deadline = time.monotonic() + 10
    while 14 not in on_disk() and time.monotonic() < deadline:
        time.sleep(0.02)
    check("the service saved a PR the window has not heard of", 14 in on_disk() and 14 not in saved(),
          (on_disk(), saved()))
    win.sidebar._prs_swept({A: was}, {A: answer})  # returns with its pr.set answered
    check("a sweep that lands then does not take it off the list",
          14 in on_disk() and on_disk().get(was[0].number) == "Renamed", on_disk())
    yield from until(lambda: saved()[-1:] == [14])
    yield 1500  # a read of A's transcript
    check("...the window hears of it, once", saved() == [7, 1, 2, 3, 4, 12, 13, 14]
          and attached[news:] == [PULL % 14], (saved(), attached[news:]))
    tab = yield from go(A)
    yield from until(lambda: len(pages(tab)) == 3)
    yield from beat()
    check("...their pages the ones that open", sorted(pages(tab)) == [12, 13, 14], pages(tab))
    for number in pages(tab):
        tab._dock.close_page(tab._find_pr_page(PULL % number))
    yield from until(lambda: pages(tab) == [])

    # -- a service restart, with no tab on A --
    yield from go(B)
    link_pr(5)
    yield from until(lambda: saved() == [7, 1, 2, 3, 4, 12, 13, 14, 5])
    before = len(attached)
    e2e_service.stop_service(service)
    yield from until(lambda: app._connection.state != CONNECTED)
    service = e2e_service.start_service()
    yield from until(lambda: app._connection.state == CONNECTED and link_answers(), 30)
    yield from until(lambda: store.pty_for(A) == pty and store.get_item(A).running)
    check("the restarted service runs A still, with no tab", store.pty_for(A) == pty and tab_of(A) is None)
    check("...with every PR it had", saved() == [7, 1, 2, 3, 4, 12, 13, 14, 5], saved())
    link_pr(6)
    yield from until(lambda: saved()[-1:] == [6])
    check("...and the next one it links to joins them", saved() == [7, 1, 2, 3, 4, 12, 13, 14, 5, 6], saved())
    check("nothing that was there is announced again", attached[before:] == [PULL % 6], attached[before:])
    tab = yield from go(A)
    yield from until(lambda: pages(tab))
    yield from beat()
    check("the first look opens the new one's page, and none from before the restart", pages(tab) == [6], pages(tab))
    tab._dock.close_page(tab._find_pr_page(PULL % 6))
    yield from until(lambda: pages(tab) == [])

    # -- several at once --
    def open_watched(after=lambda: None):
        """A opened, and what its tab opens by itself as it does: (PR number,
        when, in ms). *after* runs as each page is up."""
        win.open_session(store.get_session(A))
        tab = tab_of(A)
        opened, plain = [], tab.open_pr_page_url

        def watched(url, **kwargs):
            opened.append((int(url.rsplit("/", 1)[1]), time.monotonic() * 1000))
            plain(url, **kwargs)
            after()

        tab.open_pr_page_url = watched
        return tab, opened

    yield from go(B)
    for number in (8, 9):
        link_pr(number)
        yield from until(lambda n=number: saved()[-1:] == [n])
    tab, opened = open_watched()
    yield from until(lambda: len(opened) == 2)
    yield from beat()
    check("two PRs picked up open two pages, in the order they came", [n for n, _at in opened] == [8, 9], opened)
    gap = opened[-1][1] - opened[0][1]
    check("...a beat apart", gap >= _PR_PAGE_SETTLE_MS * 0.9, gap)
    for number in (8, 9):
        tab._dock.close_page(tab._find_pr_page(PULL % number))
    yield from until(lambda: pages(tab) == [])

    # The second page's beat is made long enough to put the session away in.
    yield from go(B)
    for number in (10, 11):
        link_pr(number)
        yield from until(lambda n=number: saved()[-1:] == [n])
    held = 5000

    def hold() -> None:
        terminal._PR_PAGE_SETTLE_MS = held

    tab, opened = open_watched(hold)
    yield from until(lambda: opened)
    terminal._PR_PAGE_SETTLE_MS = _PR_PAGE_SETTLE_MS
    due = time.monotonic() + held / 1000
    yield from go(B)
    check("put away with one page up", tab_of(A) is None and [n for n, _at in opened] == [10]
          and time.monotonic() < due, opened)
    yield from until(lambda: time.monotonic() > due + 0.5)
    check("...it opens no other", [n for n, _at in opened] == [10], opened)
    tab = yield from go(A)
    yield from beat()
    check("...nor at the next look: the one that was up is there", pages(tab) == [10], pages(tab))

    # -- a fork --
    tab = yield from go(B)
    link_pr(20, B)
    yield from until(lambda: pages(tab) == [20])
    check("a PR a session links to with its tab in front opens its page", pages(tab) == [20], pages(tab))
    news: list[tuple[str, str]] = []
    listening = store.pr_store.connect("pr-attached", lambda _h, sid, url: news.append((sid, url)))
    win.open_session(store.get_session(B), fork=True)
    tab = win.tab_view.get_selected_page().get_child()
    yield from until(tab.takes_prompt)
    tab.feed_child_text("go\r")
    yield from until(lambda: tab.session_id and [pr.number for pr in tab._footer_prs] == [20])
    fork = tab.session_id
    yield from until(lambda: saved(fork) == [20])
    yield from beat()
    check("a fork starts with its origin's PR on its footer", fork not in (None, A, B)
          and [pr.number for pr in tab._footer_prs] == [20] and tab._pr_group.get_mapped(),
          (fork, tab._footer_prs))
    check("...and its saved list, where it is new", saved(fork) == [20] and news == [(fork, PULL % 20)],
          (saved(fork), news))
    check("...and opens no page for it", pages(tab) == [], pages(tab))
    link_pr(21, fork)
    yield from until(lambda: pages(tab))
    yield from beat()
    check("one it links to itself opens its page", pages(tab) == [21] and saved(fork) == [20, 21],
          (pages(tab), saved(fork)))
    check("...and is not its origin's", saved(B) == [20], saved(B))
    tab.open_owed_pr_pages([PULL % 20, PULL % 22])
    yield from until(lambda: len(pages(tab)) == 2)
    yield from beat()
    check("nor is its origin's opened as a page owed, unlike another", sorted(pages(tab)) == [21, 22], pages(tab))
    store.pr_store.disconnect(listening)


gen = steps()


def step() -> bool:
    try:
        delay = next(gen)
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
    e2e_service.settle()
    for pty in list(app.store.agent_ptys()):
        apilink.current().call({"t": "close", "pty": pty, "mode": "kill"})
    app.quit()


GLib.timeout_add(250, step)
app.run([])
e2e_service.clear_scratch(E2E)
print(f"\n{PASSED} passed, {FAILED} failed")
sys.exit(1 if FAILED or not PASSED else 0)
