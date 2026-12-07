#!/usr/bin/env python3
"""End-to-end check for the connecting dialog of a launch on a remote:
while the first connect reaches the box, a dialog with a spinner names it;
when ssh fails, the "Could not connect" question takes its place over the
same bare window; *Retry* brings the connecting dialog back at once; and
closing the window mid-connect quits straight away, without waiting out
the ssh run.

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \
        python3 scripts/check_remote_connecting.py

`ssh` is a stub first on the PATH that waits SSH_DELAY_S and fails as an
unreachable host does (exit 255), so nothing leaves this machine and no
service is ever started: the whole check runs inside `do_startup`, before
any window of the app exists.
"""

import atexit
import json
import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

E2E = tempfile.mkdtemp(prefix="collins-connecting-")
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())
SSH_DELAY_S = 2

os.environ["COLLINS_APP_ID"] = f"com.episode6.Collins.E2E.{RUN}"
os.environ["COLLINS_PROJECTS_DIR"] = f"{E2E}/projects"
os.environ["COLLINS_CLAUDE_CONFIG"] = f"{E2E}/claude.json"
os.environ["COLLINS_CHATS_DIR"] = f"{E2E}/chats"
os.environ["COLLINS_UPLOADS_DIR"] = f"{E2E}/uploads"
os.environ["XDG_CONFIG_HOME"] = f"{E2E}/config"
os.environ["XDG_STATE_HOME"] = f"{E2E}/state"

for path in ("projects", "chats", "bin", "config/collins"):
    os.makedirs(f"{E2E}/{path}", exist_ok=True)
with open(f"{E2E}/claude.json", "w", encoding="utf-8") as fh:
    fh.write("{}")
with open(f"{E2E}/config/collins/state.json", "w", encoding="utf-8") as fh:
    fh.write('{"settings": {"welcome_seen": true, "gh_welcome_dismissed": true, "title_model": "none"}}')
CONNECTION_ID = "0123456789abcdef0123456789abcdef"
with open(f"{E2E}/config/collins/ui-state.json", "w", encoding="utf-8") as fh:
    json.dump({
        "connections": [{"id": CONNECTION_ID, "name": "build box", "kind": "ssh",
                         "target": "collins@build.example.net"}],
        "last_connection": CONNECTION_ID,
    }, fh)
with open(f"{E2E}/bin/ssh", "w", encoding="utf-8") as fh:
    fh.write(
        "#!/bin/sh\n"
        f"sleep {SSH_DELAY_S}\n"
        "echo 'ssh: connect to host build.example.net port 22: Connection timed out' >&2\n"
        "exit 255\n"
    )
os.chmod(f"{E2E}/bin/ssh", 0o755)
os.environ["PATH"] = f"{E2E}/bin:{os.environ['PATH']}"

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import GLib  # noqa: E402

from collins.app import App  # noqa: E402

failures: list[str] = []
passed = {"done": False}


def check(name: str, ok: bool, detail: object = "") -> None:
    print(f"{'ok  ' if ok else 'FAIL'} {name}{f': {detail}' if not ok else ''}", flush=True)
    if not ok:
        failures.append(name)


def report() -> None:
    """The app quits with `sys.exit(0)` from inside its startup when the
    window is closed: the verdict is said on the way out."""
    if not passed["done"]:
        failures.append("the check did not reach its end")
    print("FAILED: " + ", ".join(failures) if failures else "ALL PASS", flush=True)
    os._exit(1 if failures else 0)


atexit.register(report)


def heading(app) -> str:
    host = getattr(app, "_startup_window", None)
    dialog = host.get_visible_dialog() if host is not None else None
    return dialog.get_heading() if dialog is not None else ""


def step(app, steps: list, started: float) -> bool:
    """Run the steps in order, each a (name, ready, act, budget_s) that waits
    until *ready* holds (or its budget runs out, a failure) and then acts."""
    try:
        if not steps:
            return GLib.SOURCE_REMOVE
        name, ready, act, budget = steps[0]
        if ready():
            steps.pop(0)
            act()
            return GLib.SOURCE_CONTINUE
        if time.monotonic() - started > budget:
            check(name, False, f"still {heading(app)!r} after {budget} s")
            report()
    except Exception as exc:  # an exception in a GLib callback is swallowed
        import traceback

        traceback.print_exc()
        failures.append(repr(exc))
        report()
    return GLib.SOURCE_CONTINUE


def drive(app) -> None:
    hosts: list = []
    times: dict = {}
    t0 = time.monotonic()

    def first_dialog() -> None:
        check("the connecting dialog names the remote", heading(app) == "Connecting to build box",
              heading(app))
        hosts.append(app._startup_window)

    def question() -> None:
        check("the question takes the same window", app._startup_window is hosts[0])
        dialog = app._startup_window.get_visible_dialog()
        dialog.set_close_response("retry")  # as a click on Retry: through close, one response
        times["retry"] = time.monotonic()
        dialog.close()

    def again() -> None:
        check("a retry shows the connecting dialog at once",
              time.monotonic() - times["retry"] < 1.0, time.monotonic() - times["retry"])
        check("the retry keeps the same window", app._startup_window is hosts[0])
        passed["done"] = True
        times["close"] = time.monotonic()
        print("closing the window mid-connect: the app should quit now", flush=True)
        app._startup_window.close()

    steps = [
        ("the connecting dialog shows", lambda: heading(app).startswith("Connecting"), first_dialog, 3),
        ("the question follows ssh's failure", lambda: heading(app).startswith("Could not connect"),
         question, SSH_DELAY_S + 8),
        ("the dialog comes back on Retry", lambda: heading(app).startswith("Connecting"), again,
         SSH_DELAY_S + 10),
    ]
    GLib.timeout_add(20, step, app, steps, t0)

    def quit_was_prompt() -> None:
        if "close" in times:
            took = time.monotonic() - times["close"]
            check("closing quits without waiting out ssh", took < SSH_DELAY_S - 0.5, f"{took:.1f} s")

    atexit.register(quit_was_prompt)  # atexit runs last-registered first: before report


def deadline() -> bool:
    print("FAIL deadline", flush=True)
    report()
    return GLib.SOURCE_REMOVE


if __name__ == "__main__":
    application = App()
    # Every timer here fires inside the startup's own loops (the
    # connecting dialog's, then the question's): the app never gets past
    # do_startup in this check.
    GLib.timeout_add_seconds(60, deadline)
    drive(application)
    application.run([])
