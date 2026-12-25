#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""End-to-end check for a session's environment: the dialog, the two rows of
Preferences, and what the session and its terminals really start with.

A window on a real service, with a session of a stand-in `claude` that writes
down its own environment as it starts:

- **the menus**: the row's and the tab's *Environment…*;
- **the dialog**: a line that is no variable is shown under the box, which
  stays open on what was typed; the good ones are saved; opened again it holds
  what was kept, comment and all, and says the session's port once there is one;
- **a terminal** opened after the save has the variables, `{port}` and
  `{session}` replaced, and `collins-client` first on a `PATH` of the
  session's; one opened before has none; a second one has the same port;
- **the session** itself has none of it until it is stopped and opened again;
- **Preferences**: a list with an entry that is no variable marks the row and
  changes nothing; a good one is stored, and reaches the next terminal under
  the session's own; the list for sessions with a client's network does not,
  and one whose value the row's line can't show is not editable there.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_session_env.py
"""

import atexit
import json
import os
import shutil
import sys
import tempfile
import threading
import time

E2E = tempfile.mkdtemp(prefix="collins-sessionenv-")
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())
atexit.register(shutil.rmtree, E2E, True)

os.environ["SHELL"] = "/bin/bash"
os.environ["COLLINS_DEBUG_API"] = "1"
os.environ["COLLINS_APP_ID"] = f"com.episode6.Collins.E2E.{RUN}"
os.environ["COLLINS_PROJECTS_DIR"] = f"{E2E}/projects"
os.environ["COLLINS_CLAUDE_CONFIG"] = f"{E2E}/claude.json"
os.environ["COLLINS_CHATS_DIR"] = f"{E2E}/chats"
os.environ["COLLINS_USAGE_FIXTURE"] = f"{E2E}/usage.json"
os.environ["COLLINS_PTY_STATE_DIR"] = f"{E2E}/pty"
os.environ["COLLINS_UPLOADS_DIR"] = f"{E2E}/uploads"
os.environ["XDG_CONFIG_HOME"] = f"{E2E}/config"
os.environ["XDG_STATE_HOME"] = f"{E2E}/state"
os.environ["XDG_CACHE_HOME"] = f"{E2E}/cache"
os.environ["LANG"] = "C"  # the check reads English text
os.environ["E2E_ROOT"] = E2E

PROJECT = f"{E2E}/dev/alpha"
SID = "11111111-2222-4333-8444-555555555555"
for path in (f"{E2E}/chats", f"{E2E}/bin", f"{E2E}/config/collins", PROJECT):
    os.makedirs(path, exist_ok=True)
with open(f"{E2E}/claude.json", "w", encoding="utf-8") as fh:
    fh.write("{}")
with open(os.environ["COLLINS_USAGE_FIXTURE"], "w", encoding="utf-8") as fh:
    json.dump({"limits": [], "extra_usage": {"is_enabled": False}}, fh)
folder = f"{E2E}/projects/" + "".join(c if c.isalnum() else "-" for c in PROJECT)
os.makedirs(folder)
with open(f"{folder}/{SID}.jsonl", "w", encoding="utf-8") as fh:
    fh.write(
        json.dumps(
            {
                "type": "user", "cwd": PROJECT, "sessionId": SID, "timestamp": "2026-12-01T10:00:00.000Z",
                "message": {"role": "user", "content": "a session"},
            }
        )
        + "\n"
    )  # fmt: skip
with open(f"{E2E}/config/collins/state.json", "w", encoding="utf-8") as fh:
    settings = {
        "welcome_seen": True, "gh_welcome_dismissed": True, "title_model": "none", "show_usage_panel": False,
    }  # fmt: skip
    json.dump({"settings": settings}, fh)

_SHIM = r"""#!/usr/bin/env python3
import json, os, sys, time, tty
if "--help" in sys.argv or "--version" in sys.argv or "-p" in sys.argv:
    sys.exit(0)
if sys.argv[1:2] == ["agents"]:
    print("[]")
    sys.exit(0)
with open(os.path.join(os.environ["E2E_ROOT"], "agents.jsonl"), "a") as fh:
    fh.write(json.dumps(dict(os.environ)) + "\n")
tty.setraw(0)
while True:
    sys.stdout.write("\r\x1b[K\u276f\u00a0")
    sys.stdout.flush()
    chunk = os.read(0, 4096)
    if not chunk or b"\x03" in chunk:
        break
"""
SHIM = f"{E2E}/bin/claude"
with open(SHIM, "w", encoding="utf-8") as fh:
    fh.write(_SHIM)
os.chmod(SHIM, 0o755)
os.environ["PATH"] = f"{E2E}/bin:{os.environ['PATH']}"

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

import e2e_service  # noqa: E402

PASSED = 0
FAILED = 0


def check(label: str, ok: object, detail: object = "") -> bool:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"  ok  {label}", flush=True)
    else:
        FAILED += 1
        print(f"FAIL  {label}  {detail!r}", flush=True)
    return bool(ok)


def watchdog() -> None:
    time.sleep(170)
    print("timed out", file=sys.stderr)
    e2e_service._stop_all()
    os._exit(3)


threading.Thread(target=watchdog, daemon=True).start()

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Vte", "3.91")
from gi.repository import Gio, GLib  # noqa: E402

from collins import apilink, envdialog, i18n, trust  # noqa: E402
from collins.app import App  # noqa: E402
from collins.prefs import PreferencesDialog  # noqa: E402
from collins.sidebar import SessionRow  # noqa: E402
from collins.state import AppState  # noqa: E402

i18n.init(AppState().get_setting("language"))
trust.trust_dir(PROJECT)
service = e2e_service.start_service(stubs={"pins_callers": True})  # `collins-client` on any kernel
app = App()


def until(predicate, seconds: float = 15.0) -> bool:
    return e2e_service.wait_until(predicate, timeout_s=seconds)


def actions(model: Gio.MenuModel) -> list[str]:
    found: list[str] = []
    for index in range(model.get_n_items()):
        action = model.get_item_attribute_value(index, "action", GLib.VariantType.new("s"))
        if action is not None:
            found.append(action.get_string())
        for link in ("section", "submenu"):
            linked = model.get_item_link(index, link)
            if linked is not None:
                found.extend(actions(linked))
    return found


def session_row(win):
    index = 0
    while (row := win.sidebar.list.get_row_at_index(index)) is not None:
        if isinstance(row, SessionRow) and row.item.session_id == SID:
            return row
        index += 1
    return None


def agents() -> list[dict]:
    """The environment of each stand-in started so far."""
    try:
        with open(f"{E2E}/agents.jsonl", encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.endswith("\n")]
    except OSError:
        return []


def open_dialog(win, action: str, target: str | None = None) -> envdialog.EnvironmentDialog:
    win.lookup_action(action).activate(GLib.Variant("s", target) if target else None)
    dialog = win.get_visible_dialog()
    check(f"{action} opens the dialog", isinstance(dialog, envdialog.EnvironmentDialog), dialog)
    check("…filled by the service", until(dialog.view.get_sensitive))
    return dialog


def save(dialog, text: str) -> None:
    dialog.view.get_buffer().set_text(text)
    dialog.save_btn.emit("clicked")


def terminal(tab, wanted: int) -> dict[str, str]:
    """A new terminal of the session's, *wanted* of them then: what its shell
    was started with."""
    shell = tab.open_panel_shell()
    until(lambda: shell._view.pty is not None)
    path = f"{E2E}/shell-{wanted}"
    shell.run_command(f"cat /proc/$$/environ > {path}.part; mv {path}.part {path}")
    if not check(f"terminal {wanted} is up", until(lambda: os.path.exists(path))):
        return {}
    with open(path, "rb") as fh:
        data = fh.read().decode()
    return dict(item.split("=", 1) for item in data.split("\0") if "=" in item)


def drive(win) -> None:
    menus: list = []
    win.sidebar._popup_menu = lambda menu, row, x, y, custom_rows=None: menus.append(actions(menu))
    win.sidebar.show_row_menu(session_row(win), 0, 0)
    check("the row's menu has Environment…", "win.session-environment" in menus[-1], menus)

    win.open_session(win.store.get_session(SID))
    page = win._page_for(SID)
    tab = page.get_child()
    check("the session is up", until(tab.takes_prompt) and len(agents()) == 1)
    win.tab_view.emit("setup-menu", page)
    check("the tab's menu has it too", "win.tab-environment" in actions(win._tab_menu))
    before = terminal(tab, 1)
    check("a terminal has none of it yet", before and "E2E_PORT" not in before)

    # -- the dialog
    dialog = open_dialog(win, "session-environment", SID)
    check("a session starts with no lines", dialog.text() == "", dialog.text())
    check("…and no port to name", "port" not in dialog.caption.get_label(), dialog.caption.get_label())
    typed = "# mine\nE2E_PORT={port}\nHOME=/nowhere\nE2E_WHO={session}\nnot a variable"
    save(dialog, typed)
    check("what is not kept is said", until(dialog.problem.get_visible))
    check(
        "…line by line, in the error's colour",
        dialog.problem.get_label().splitlines()[1:] == ["HOME=/nowhere", "not a variable"]
        and dialog.problem.has_css_class("error"),
        dialog.problem.get_label(),
    )
    check("…with the box as it was typed", dialog.text() == typed and dialog.save_btn.get_sensitive())
    lines = ["# mine", "E2E_PORT={port}", "E2E_WHO={session}", "PATH=/e2e/first:/usr/bin:/bin"]
    save(dialog, "\n".join(lines) + "\n\n")
    check("a list that is all good closes it", until(lambda: win.get_visible_dialog() is None))

    # -- what starts with it
    first, second = terminal(tab, 2), terminal(tab, 3)
    port = first.get("E2E_PORT", "")
    check("a terminal opened now has the port", port.isdigit() and 0 < int(port) < 65536, port)
    check("…the next one the same", second.get("E2E_PORT") == port, second.get("E2E_PORT"))
    check("…and the session's id", first.get("E2E_WHO") == SID, first.get("E2E_WHO"))
    path = first.get("PATH", "").split(":")
    check(
        "a PATH of the session's keeps collins-client in front",
        os.path.basename(path[0]) == "reach-bin" and path[-3:] == ["/e2e/first", "/usr/bin", "/bin"],
        path,
    )
    check("the session that runs has none of it", len(agents()) == 1 and "E2E_PORT" not in agents()[0])

    win._menu_page = page
    dialog = open_dialog(win, "tab-environment")
    check("the dialog holds what was kept", dialog.text().splitlines() == lines, dialog.text())
    check("…and names the port", f"({port})" in dialog.caption.get_label(), dialog.caption.get_label())
    dialog.close()
    until(lambda: win.get_visible_dialog() is None)

    # -- Preferences
    prefs = PreferencesDialog(win.state, lambda: None)
    prefs.present(win)
    row = prefs._session_env_row
    row.set_text("E2E_ALL=1; HOME=/nowhere")
    row.emit("apply")
    check("a bad entry marks the row", row.has_css_class("error"))
    check("…and changes nothing", win.state.get_setting("session_env") == [])
    row.set_text("E2E_ALL=a;b; E2E_WHO=every")
    check("typing takes the mark off", not row.has_css_class("error"))
    row.emit("apply")
    prefs._reach_env_row.set_text("E2E_NET=1")
    prefs._reach_env_row.emit("apply")
    check(
        "a good list is stored",
        until(
            lambda: apilink.call({"t": "state.get", "key": "settings"})["value"].get("session_env")
            == ["E2E_ALL=a;b", "E2E_WHO=every"]
        ),
    )
    prefs.force_close()
    until(lambda: win.get_visible_dialog() is None)
    # A value the line can't show, written by somebody else.
    odd = ["E2E_NET=a; b"]
    apilink.call({"t": "state.set", "key": "settings", "entry": "reach_session_env", "value": odd})
    until(lambda: win.state.get_setting("reach_session_env") == odd)
    prefs = PreferencesDialog(win.state, lambda: None)
    prefs.present(win)
    row = prefs._reach_env_row
    check("a list the line can't show can only be read", not row.get_editable() and row.get_text() == odd[0])
    check("…and says why", "can't show" in (row.get_tooltip_text() or ""), row.get_tooltip_text())
    check("…the other as before", prefs._session_env_row.get_editable())
    prefs.force_close()
    until(lambda: win.get_visible_dialog() is None)
    env = terminal(tab, 4)
    everyones = env.get("E2E_ALL")
    check("it reaches the next terminal, under the session's own", everyones == "a;b", everyones)
    check("…which win", env.get("E2E_WHO") == SID, env.get("E2E_WHO"))
    check("a session with no client network has none of that list", "E2E_NET" not in env)

    # -- the session, stopped and opened again
    win._graceful_close(page)
    check("the session ends", until(lambda: win.store.pty_for(SID) is None and win._page_for(SID) is None))
    win.open_session(win.store.get_session(SID))
    check("…and is up again", until(lambda: len(agents()) == 2))
    env = agents()[-1]
    found = (env.get("E2E_WHO"), env.get("E2E_ALL"))
    check("now it has the variables", found == (SID, "a;b"), found)
    check("…and a port", env.get("E2E_PORT", "").isdigit(), env.get("E2E_PORT"))


def go() -> bool:
    win = app.get_active_window()
    if win is None or session_row(win) is None:
        return GLib.SOURCE_CONTINUE
    try:
        drive(win)
    except Exception:
        import traceback

        traceback.print_exc()
        check("the check ran to its end", False)
    print(f"\n{PASSED} passed, {FAILED} failed", flush=True)
    e2e_service._stop_all()
    shutil.rmtree(E2E, True)
    os._exit(1 if FAILED else 0)


app.connect_after("activate", lambda _app: GLib.timeout_add(200, go) and None)
app.run([])
