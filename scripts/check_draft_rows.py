#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""End-to-end check that typing a new chat's draft leaves the sidebar alone.

A rebuild of the sidebar's rows holds up the main loop, and so the typing. The
draft is saved after each pause (window._NEW_CHAT_SAVE_MS); its row follows once
the typing has rested (sidebar._DRAFT_REST_MS). A real App with two windows on a
real `collins-service`, every `SessionSidebar._rebuild_rows` counted in both:

- pauses that leave the first line as it was: no rebuild, then or later;
- pauses that change it: none while they last, each saved all the same, and one
  in each window after the rest;
- a draft that comes, is sent, is discarded or whose tab closes: at once, in
  both windows, and nothing is left waiting;
- one written elsewhere: its row comes and goes at once and follows its text;
- a window closed in the wait: nothing lands in it, and the other window's row
  still follows.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_draft_rows.py

Run it behind the headless wrapper, or a window opens on the user's screen.
"""

import json
import os
import signal
import sys
import tempfile

E2E = tempfile.mkdtemp(prefix="collins-drafts-")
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

PROJECT = f"{E2E}/dev/alpha"
STATE_FILE = f"{E2E}/config/collins/state.json"
for path in (f"{E2E}/projects", f"{E2E}/chats", f"{E2E}/bin", f"{E2E}/config/collins", PROJECT):
    os.makedirs(path, exist_ok=True)
with open(f"{E2E}/claude.json", "w", encoding="utf-8") as fh:
    fh.write("{}")
with open(STATE_FILE, "w", encoding="utf-8") as fh:
    json.dump({"settings": {"welcome_seen": True, "gh_welcome_dismissed": True, "title_model": "none"}}, fh)

# The stub CLI sits at its prompt and writes no transcript: no row of a session
# comes to rebuild the list on its own account.
with open(f"{E2E}/bin/claude", "w", encoding="utf-8") as fh:
    fh.write("""#!/usr/bin/env python3
import sys, time
if "--help" in sys.argv or "agents" in sys.argv:
    print("[]" if "agents" in sys.argv else "")
    sys.exit(0)
sys.stdout.write("\\r\\x1b[K\\u276f\\u00a0")
sys.stdout.flush()
time.sleep(600)
""")
os.chmod(f"{E2E}/bin/claude", 0o755)
os.environ["PATH"] = f"{E2E}/bin:{os.environ['PATH']}"

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Vte", "3.91")
import e2e_service  # noqa: E402
from gi.repository import GLib  # noqa: E402

from collins import apilink, i18n, trust  # noqa: E402
from collins.app import App  # noqa: E402
from collins.sidebar import SessionSidebar  # noqa: E402
from collins.state import AppState  # noqa: E402

PASSED = 0
FAILED = 0
DEADLINE_S = 100  # run_e2e's per-check budget is 120 s
STEP_MS = 50
REST_MS = 2300  # past the rest, counted from the last save


def check(label: str, ok: bool, detail: object = "") -> None:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"  ok  {label}", flush=True)
    else:
        FAILED += 1
        print(f"FAIL  {label}  {detail!r}", flush=True)


REBUILT: list[SessionSidebar] = []  # the sidebar of every rebuild
_rebuild_rows = SessionSidebar._rebuild_rows


def _counted(self) -> None:
    REBUILT.append(self)
    _rebuild_rows(self)


SessionSidebar._rebuild_rows = _counted

i18n.init(AppState().get_setting("language"))
trust.trust_dir(PROJECT)
service = e2e_service.start_service()
app = App()


def until(predicate, seconds: float = 15):
    """Step the script's generator until *predicate* holds; whether it did."""
    for _ in range(int(seconds * 1000 / STEP_MS)):
        if predicate():
            return True
        yield STEP_MS
    return bool(predicate())


def saved(draft_id: str) -> str | None:
    """A draft's text as the service has it on disk."""
    try:
        with open(STATE_FILE, encoding="utf-8") as fh:
            return json.load(fh).get("new_chat_drafts", {}).get(draft_id, {}).get("text")
    except (OSError, json.JSONDecodeError):
        return None


def script():
    yield from until(lambda: app.get_active_window() is not None and app.store.applied)
    one = app.get_active_window()
    one.state.set_group_expanded("proj:alpha", True)
    app.activate_action("new-window", None)
    yield from until(lambda: len(app.get_windows()) == 2)
    [two] = [win for win in app.get_windows() if win is not one]
    yield 1500

    def rebuilt() -> tuple[int, int]:
        """The rebuilds since the last call, in each window."""
        counts = (REBUILT.count(one.sidebar), REBUILT.count(two.sidebar))
        REBUILT.clear()
        return counts

    def reads(draft_id: str, *windows) -> list:
        """What the draft's row says in each window, None for no row."""
        rows = [win.sidebar._placeholder_rows.get(draft_id) for win in windows or (one, two)]
        return [row and row.get_tooltip_text() for row in rows]

    def pause(view, draft_id: str, text: str):
        """Type up to *text* and stop until it is saved, which is well short
        of the rest."""
        view.set_text(text)
        kept = yield from until(lambda: saved(draft_id) == text, 5)
        check("a pause saves what was typed", kept, saved(draft_id))

    def new_chat(win, text: str):
        win._start_new_session(PROJECT)
        page = win.tab_view.get_selected_page()
        yield 800
        rebuilt()
        page.get_child()._new_chat.set_text(text)
        return page, win._placeholder_pages[page]

    page, draft_id = yield from new_chat(one, "Fix the parser")
    view = page.get_child()._new_chat
    yield from until(lambda: rebuilt() != (0, 0), 3)
    check("a draft that comes is shown at once", reads(draft_id) == ["Fix the parser"] * 2, reads(draft_id))
    yield REST_MS
    rebuilt()

    text = "Fix the parser"
    for line in ("It fails one time in ten.", "Only when the cache is cold.", "Start with the lock."):
        text += "\n" + line
        yield from pause(view, draft_id, text)
    yield REST_MS
    check("pauses past the first line rebuild nothing", (seen := rebuilt()) == (0, 0), seen)

    for end in (" and", " and the", " and the lexer"):
        yield from pause(view, draft_id, "Fix the parser" + end)
    check("and rebuilds nothing while the typing goes on", (seen := rebuilt()) == (0, 0), seen)
    yield from until(lambda: len(REBUILT) >= 2, 10)
    yield 300
    check("after the rest each window rebuilds once", (seen := rebuilt()) == (1, 1), seen)
    check("and the row reads the new line", reads(draft_id) == ["Fix the parser and the lexer"] * 2, reads(draft_id))

    # Typed and changed back within the wait: there is nothing to say.
    yield from pause(view, draft_id, "Something else")
    yield from pause(view, draft_id, "Fix the parser and the lexer")
    yield REST_MS
    check("a line changed and changed back rebuilds nothing", (seen := rebuilt()) == (0, 0), seen)

    # The tab closes in the wait: its window rebuilds for the tab, and the
    # other's wait finds the change as before.
    yield from pause(view, draft_id, "Kept as its tab closes")
    one.tab_view.close_page(page)
    yield from until(lambda: one._placeholder_page(draft_id) is None, 3)
    label = "Kept as its tab closes"
    check("a closed tab's draft reads right at once", reads(draft_id, one) == [label], reads(draft_id, one))
    yield from until(lambda: reads(draft_id) == [label] * 2, 10)
    check("and in the other window after the rest", reads(draft_id) == [label] * 2, reads(draft_id))

    # Discarded in the wait, by its row's button.
    one._open_new_chat_draft(draft_id)
    yield 800
    page = one._placeholder_page(draft_id)
    yield from pause(page.get_child()._new_chat, draft_id, "About to be discarded")
    one._on_sidebar_close_placeholder(None, draft_id)
    yield from until(lambda: one.get_visible_dialog() is not None, 3)
    dialog = one.get_visible_dialog()
    rebuilt()
    dialog.emit("response", "confirm")
    dialog.force_close()
    yield from until(lambda: one._placeholder_page(draft_id) is None, 3)
    check("a discarded draft's row is gone at once", reads(draft_id) == [None, None], reads(draft_id))
    rebuilt()
    yield REST_MS
    check("and nothing was left waiting", (seen := rebuilt()) == (0, 0), seen)

    # Sent in the wait.
    page, draft_id = yield from new_chat(one, "A first line")
    tab = page.get_child()
    yield from pause(tab._new_chat, draft_id, "A first line")
    yield from pause(tab._new_chat, draft_id, "Another first line")
    rebuilt()
    tab._new_chat.composer._send.emit("clicked")
    yield from until(lambda: not tab.is_new_chat, 5)
    fresh = one.sidebar._placeholder_rows.get(draft_id)
    check("Send rebuilds at once, once in each window", (seen := rebuilt()) == (1, 1), seen)
    check("the row reads New Thread", fresh is not None and fresh.get_tooltip_text() != "A first line"
          and draft_id not in one.sidebar._listed_drafts, reads(draft_id))  # fmt: skip
    check("and is gone from the window without the tab", reads(draft_id, two) == [None], reads(draft_id, two))
    check("no window waits on it", [w.sidebar._draft_wait for w in (one, two)] == [None, None])
    yield from until(lambda: one.store.agent_ptys(), 10)

    # A phone's, or another client's.
    away = "draft-from-elsewhere"
    record = {"cwd": PROJECT, "provider": "claude", "text": "From a phone", "created": 5.0}

    def write(value) -> None:
        apilink.current().call({"t": "state.set", "key": "new_chat_drafts", "entry": away, "value": value})

    write(record)
    yield from until(lambda: reads(away) == ["From a phone"] * 2, 1.5)
    check("a draft from elsewhere is shown at once", reads(away) == ["From a phone"] * 2, reads(away))
    yield 500
    rebuilt()
    for end in (" on", " on a", " on a train"):
        write({**record, "text": "From a phone" + end})
        yield 700
    check("typed there, it waits as well", (seen := rebuilt()) == (0, 0), seen)
    yield from until(lambda: len(REBUILT) >= 2, 10)
    yield 300
    check("and follows, once", (rebuilt(), reads(away)) == ((1, 1), ["From a phone on a train"] * 2), reads(away))
    write(None)
    yield from until(lambda: reads(away) == [None, None], 1.5)
    check("deleted there, it goes at once", reads(away) == [None, None], reads(away))

    # A window closed in the wait.
    page, draft_id = yield from new_chat(two, "In the second window")
    view = page.get_child()._new_chat
    yield from pause(view, draft_id, "In the second window")
    yield from pause(view, draft_id, "Closed on this")
    source, closed = two.sidebar._draft_wait, two.sidebar
    check("a row of the second window waits", source is not None)
    two.close()
    yield from until(lambda: len(app.get_windows()) == 1, 5)
    check("its window closed, nothing waits", GLib.MainContext.default().find_source_by_id(source) is None)
    REBUILT.clear()
    write(record)  # one that comes, for every window that is left
    yield REST_MS
    check("and nothing lands in it", closed not in REBUILT, len(REBUILT))
    yield from until(lambda: reads(draft_id, one) == ["Closed on this"], 5)
    check("the other window's row follows", reads(draft_id, one) == ["Closed on this"], reads(draft_id, one))
    check("the text was saved", saved(draft_id) == "Closed on this", saved(draft_id))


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
