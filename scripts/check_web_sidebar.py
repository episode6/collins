#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""End-to-end check that a phone is shown the list the window's sidebar shows.

A real App on a real `collins-service`, its web interface switched on, and a
paired `web_client.Phone`. The store is staged with one of everything the
sidebar groups: favorites, a project of nothing else, chats, projects put in
an order, a session in a worktree, an archived one, an archived project, a
project whose sessions are all archived and a folder with no session yet. The
rows are read off the sidebar's own widgets, and the phone's off its pages:

- the same groups in the same order, each with the same sessions in the same
  order, under the same titles and times; again after a rename, a favorite and a
  dragged project;
- *Show archived sessions* draws more in the window, and nothing more on the
  phone;
- a session that runs has its running row in the window, and on the phone its
  chip and the Open in Claude button, with the link its transcript has; every
  other one has Resume.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_web_sidebar.py

Run it behind the headless wrapper, or a window opens on the user's screen.
"""

import json
import os
import re
import signal
import socket
import sys
import tempfile
import time
import uuid
from html import unescape

E2E = tempfile.mkdtemp(prefix="collins-websb-")
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())

# Isolation first: every one of these is read at import time somewhere below.
os.environ["COLLINS_DEBUG_API"] = "1"  # the e2e probe (debug.*): served only with this set
os.environ["COLLINS_APP_ID"] = f"com.episode6.Collins.E2E.{RUN}"
os.environ["COLLINS_PROJECTS_DIR"] = f"{E2E}/projects"
os.environ["COLLINS_CLAUDE_CONFIG"] = f"{E2E}/claude.json"
os.environ["COLLINS_CLAUDE_CREDENTIALS"] = f"{E2E}/credentials.json"  # there is none
os.environ["COLLINS_CHATS_DIR"] = f"{E2E}/chats"
os.environ["COLLINS_UPLOADS_DIR"] = f"{E2E}/uploads"
os.environ["COLLINS_WEB_DIR"] = f"{E2E}/web"
os.environ["XDG_CONFIG_HOME"] = f"{E2E}/config"
os.environ["XDG_STATE_HOME"] = f"{E2E}/state"

BRIDGE = "0123456789abcdef"
LINK = f"https://claude.ai/code/session_{BRIDGE}"
WORK = f"{E2E}/w"
IDS: dict[str, str] = {}
PR = {"number": 55, "url": "https://github.com/o/r/pull/55", "repository": "o/r",
      "title": "A PR", "state": "MERGED"}


def stage(name: str, cwd: str, hour: int, active: int | None = None) -> None:
    session_id = IDS[name] = str(uuid.uuid4())
    folder = f"{E2E}/projects/" + "".join(c if c.isalnum() else "-" for c in cwd)
    for path in (folder, cwd):
        os.makedirs(path, exist_ok=True)
    record = {
        "type": "user", "cwd": cwd, "sessionId": session_id, "timestamp": f"2026-12-01T{hour:02d}:00:00.000Z",
        "message": {"role": "user", "content": name},
    }  # fmt: skip
    path = f"{folder}/{session_id}.jsonl"
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")
    when = time.time() - 3600 * (24 - (hour if active is None else active))  # each its own "ago"
    os.utime(path, (when, when))


stage("newest", f"{WORK}/alpha", 9)
stage("oldest", f"{WORK}/alpha", 7)
stage("put away", f"{WORK}/alpha", 8)
stage("in the repo", f"{WORK}/be ta", 5)
stage("in a worktree", f"{WORK}/be ta/.claude/worktrees/wt", 6)
stage("a favorite", f"{WORK}/be ta", 4)
stage("all there is of gamma", f"{WORK}/gamma", 3, active=11)  # older than the favorite, busy since
stage("archived, all of delta", f"{WORK}/delta", 2)
stage("of an archived project", f"{WORK}/epsilon", 1)
stage("a <b>chat</b>", f"{E2E}/chats/one", 10)
os.makedirs(f"{WORK}/zeta")

for path in (f"{E2E}/bin", f"{E2E}/config/collins"):
    os.makedirs(path, exist_ok=True)
with open(f"{E2E}/claude.json", "w", encoding="utf-8") as fh:
    fh.write("{}")
with open(f"{E2E}/config/collins/state.json", "w", encoding="utf-8") as fh:
    json.dump({"settings": {"welcome_seen": True, "gh_welcome_dismissed": True, "title_model": "none"},
               "session_prs": {IDS["oldest"]: [PR]}}, fh)

# The stub CLI: on a resume it says it is under Remote Control, as the CLI
# records it, and sits at its prompt.
_SHIM = f"""#!/usr/bin/env python3
import glob, json, sys, time
if "--resume" not in sys.argv:
    print("[]" if "agents" in sys.argv else "")
    sys.exit(0)
[path] = glob.glob("{E2E}/projects/*/" + sys.argv[sys.argv.index("--resume") + 1] + ".jsonl")
with open(path, "a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"type": "bridge-session", "bridgeSessionId": "cse_{BRIDGE}"}}) + "\\n")
sys.stdout.write("\\u276f\\u00a0")
sys.stdout.flush()
time.sleep(600)
"""
with open(f"{E2E}/bin/claude", "w", encoding="utf-8") as fh:
    fh.write(_SHIM)
os.chmod(f"{E2E}/bin/claude", 0o755)
with open(f"{E2E}/bin/gh", "w", encoding="utf-8") as fh:
    fh.write("#!/bin/sh\nexit 1\n")  # nobody asks GitHub about PR
os.chmod(f"{E2E}/bin/gh", 0o755)
os.environ["PATH"] = f"{E2E}/bin:{os.environ['PATH']}"

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Vte", "3.91")
import e2e_service  # noqa: E402
import web_client  # noqa: E402
from gi.repository import GLib  # noqa: E402

from collins import apilink, i18n, remotelink, trust  # noqa: E402
from collins.app import App  # noqa: E402
from collins.sidebar import GroupHeaderRow, SessionRow  # noqa: E402
from collins.state import AppState  # noqa: E402

PASSED = 0
FAILED = 0
DEADLINE_S = 100  # run_e2e's per-check budget is 120 s
STEP_MS = 100


def check(label: str, ok: bool, detail: object = "") -> None:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"  ok  {label}", flush=True)
    else:
        FAILED += 1
        print(f"FAIL  {label}  {detail!r}", flush=True)


i18n.init(AppState().get_setting("language"))
trust.trust_dir(WORK)
service = e2e_service.start_service()
app = App()


def until(predicate, seconds: float = 20):
    """Step the script's generator until *predicate* holds; whether it did."""
    for _ in range(int(seconds * 1000 / STEP_MS)):
        if predicate():
            return True
        yield STEP_MS
    return bool(predicate())


def in_the_window(win) -> list:
    """Each header's name, which it draws in capitals, and its sessions, (id,
    title, time), as drawn."""
    groups: list = []
    row = win.sidebar.list.get_first_child()
    while row is not None:
        if isinstance(row, GroupHeaderRow):
            groups.append((row._label.get_text(), []))
        elif isinstance(row, SessionRow):
            item = row.item
            groups[-1][1].append((item.session_id, item.display_name, item.subtitle))
        row = row.get_next_sibling()
    return groups


ROW = re.compile(
    # A group's row has its picture first, and its text in a span of its own.
    r'<li class="item(?: [a-z]+)*"><a class="open(?: pic)?" href="([^"]*)"[^>]*>(?:<img [^>]*>|<svg .*?</svg>)?(?:<span>)?'
    # A session's pull requests are a mark before its title.
    r'(?:<span class="titled"><svg .*?</svg>)?<span class="name">(.*?)</span>(?:</span>)?'
    r'<span class="facts"><span>(.*?)</span>(.*?)</span>(?:</span>)?</a>(.*?)</li>'
)


def rows_of(page: str) -> list[tuple[str, ...]]:
    return [tuple(unescape(part) for part in found) for found in ROW.findall(page)]


def on_the_phone(phone) -> list:
    """The same, off the phone's pages: `/` and each group's."""

    def page(path):
        status, _headers, body = phone.get(path)
        assert status == 200, (path, status)
        return body.decode()

    groups = []
    for href, name, *_facts in rows_of(page("/")):
        rows = rows_of(page(href))
        groups.append((name.upper(), [(row[0].removeprefix("/s/"), row[1], row[2]) for row in rows]))
    return groups


def script():
    yield from until(lambda: app.get_active_window() is not None and app.store.applied)
    win, store = app.get_active_window(), app.store
    yield from until(lambda: len(store.sessions) == len(IDS))
    store.set_favorites([IDS["a favorite"], IDS["all there is of gamma"]], True)
    store.set_archived(IDS["put away"], True)
    store.set_archived(IDS["archived, all of delta"], True)
    store.set_project_archived("epsilon", True)
    store.add_project(f"{WORK}/zeta")
    store.move_project("alpha", None)
    store.move_project("zeta", "alpha")

    link = apilink.current()
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    for setting, value in (("web_bind", "127.0.0.1"), ("web_port", port),
                           ("web_allowed_sources", "127.0.0.1"), ("web_enabled", True)):  # fmt: skip
        app.state.set_setting(setting, value)
    yield from until(lambda: link.call({"t": "web.status"})["listening"])
    phone = web_client.Phone(port, f"{E2E}/web/ca.pem")
    code = link.call({"t": "web.pair"})["code"]
    phone.post("/pair", {"code": code, "name": "Check"}, page=f"/pair?code={code}")

    def names(groups):
        return [(name, [row[1] for row in rows]) for name, rows in groups]

    expected = [
        ("Favorites", ["a favorite", "all there is of gamma"]),
        ("Chats", ["a <b>chat</b>"]),
        ("be ta", ["in a worktree", "in the repo"]),
        ("delta", []),
        ("gamma", []),
        ("zeta", []),
        ("alpha", ["newest", "oldest"]),
    ]

    def settled():
        seen = names(in_the_window(win))
        return [(name, sorted(rows)) for name, rows in seen] == [(n.upper(), sorted(r)) for n, r in expected]

    yield from until(settled)
    check("the sidebar has one of everything", settled(), names(in_the_window(win)))
    window, web = in_the_window(win), on_the_phone(phone)
    check("favorites are newest first by creation", names(window)[0][1] == expected[0][1], window[0])
    check("the phone has the same groups, sessions, titles and times, in the same order", web == window, web)
    if remotelink.on_at_startup() == remotelink.RC_UNSET:  # as here, but for a machine's managed file
        check("and no word on Remote Control, which is not set", "/config" not in phone.get("/")[2].decode())
    yield 1000  # the rate limit

    store.rename(IDS["oldest"], "Renamed & moved up")
    store.set_favorites([IDS["in the repo"]], True)
    store.move_project("alpha", "be ta")
    yield from until(lambda: names(in_the_window(win))[2][0] == "ALPHA")
    yield 300
    window, web = in_the_window(win), on_the_phone(phone)
    alpha = names(web)[2]
    check("and again after a rename, a favorite and a dragged project", web == window, (web, window))
    check("which it follows", alpha == ("ALPHA", ["newest", "Renamed & moved up"]), alpha)
    yield 1000

    store.set_show_archived(True)
    yield from until(lambda: any(name == "EPSILON" for name, _rows in in_the_window(win)))
    check("the window can show the archive", "put away" in str(in_the_window(win)))
    check("which the phone never does", on_the_phone(phone) == web, on_the_phone(phone))
    store.set_show_archived(False)
    yield 1000

    running, other = IDS["oldest"], IDS["newest"]
    win.open_session(store.get_session(running))
    yield from until(lambda: store.get_item(running).running)
    row = win.sidebar._rows[running]
    yield from until(lambda: row.has_css_class("running"), 5)
    check("a session runs, and its row says so", store.get_item(running).running)

    def shown():
        rows = rows_of(phone.get("/p/alpha")[2].decode())
        return {re.search(r"/s/([0-9a-f-]{36})", row[0] + row[4])[1]: row for row in rows}

    yield from until(lambda: shown()[running][0] == LINK, 5)
    here = shown()
    link = f'<a class="open" href="{LINK}" target="_blank" rel="noopener noreferrer" data-opened='
    page = phone.get("/p/alpha")[2].decode()
    card = re.search(rf'<li class="item(?! ended)[^"]*">{re.escape(link)}', page)
    check("the phone has its card", card and "ended" in page, page)
    check("and its row is its link, for a page of its own", link in page, page)
    window = [row[1] for row in dict(in_the_window(win))["ALPHA"]]
    check("in the window's order, not above the others", [row[1] for row in here.values()] == window, here)
    check("which has it below", list(here) == [other, running], here)
    check("whose row alone has a pull request's mark", page.count('class="pr-mark"') == 1, page)
    check("with a button for the form", "/p/alpha?new=1" in page and 'id="new"' not in page, page)
    check("which leads to it", 'id="new"' in phone.get("/p/alpha?new=1")[2].decode())
    check("and Resume for the one that does not run",
          f'action="/s/{other}/resume"' in here[other][4], here)  # fmt: skip
    check("the projects count it", "1 open" in rows_of(phone.get("/")[2].decode())[2][3])
    page = phone.get(f"/s/{running}")[2].decode()
    check("which has its pull request", f'href="{PR["url"]}"' in page and "A PR" in page, page)
    check("and its own page has the link", f'href="{LINK}"' in page and "/resume" not in page, page)

    yield 1000
    tab = store.get_item(running)
    apilink.current().call({"t": "store.flags", "session": running, "unread": True})
    yield from until(lambda: tab.unread, 5)
    page = phone.get("/p/alpha")[2].decode()
    csrf = re.search(rf'data-opened="/s/{running}/opened" data-csrf="([0-9a-f]+)"', page)
    check("a run nobody saw is unread on both", tab.unread and "chip unread" in page and csrf, page)
    status = phone.post(f"/s/{running}/opened", {"csrf": csrf[1]}, page="/p/alpha")[0]
    yield from until(lambda: not tab.unread, 5)
    check("and read on both once the phone opened it in Claude", status == 200 and not tab.unread, status)
    check("which its page says", "chip unread" not in phone.get("/p/alpha")[2].decode())


SCRIPT = script()


def step() -> bool:
    try:
        delay = next(SCRIPT)
    except StopIteration:
        finish()
        return GLib.SOURCE_REMOVE
    except Exception as error:  # a callback's exception would leave the loop running
        check("the script ran to its end", False, error)
        finish()
        return GLib.SOURCE_REMOVE
    GLib.timeout_add(delay, step)
    return GLib.SOURCE_REMOVE


def finish() -> None:
    for win in app.get_windows():
        view = getattr(win, "tab_view", None)
        for i in range(view.get_n_pages() if view is not None else 0):
            probe = getattr(view.get_nth_page(i).get_child(), "probe_call", None)
            pid = probe("child_pid") if probe is not None else None
            if pid:
                try:
                    os.killpg(os.getpgid(pid), signal.SIGKILL)
                except OSError:
                    pass
    app.quit()


def watchdog() -> bool:
    check(f"every step answered within {DEADLINE_S} s", False)
    finish()
    return GLib.SOURCE_REMOVE


GLib.timeout_add(250, step)
GLib.timeout_add_seconds(DEADLINE_S, watchdog)
app.run([])
e2e_service.clear_scratch(E2E)
print(f"\n{PASSED} passed, {FAILED} failed")
sys.exit(1 if FAILED or not PASSED else 0)
