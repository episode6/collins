#!/usr/bin/env python3
"""The e2e checks' service: one `collins-service` per check (spec §3.20).

The service is its own process since PR-1.12b, so a check that builds an
`App()` (or drives bare widgets that reach the service) starts a service of
its own, after its scratch tree and every `COLLINS_*` / `XDG_*` override
are in the environment and the `claude` shim is on `PATH`, since the
service spawns the shells that run it and inherits the environment it is
started with:

    import e2e_service
    e2e_service.start_service()          # right before App()

`start_service(env)` spawns ``python3 -m collins.service.main --app-id
<the check's id>`` out of this checkout (``PYTHONPATH`` set to the repo
root, so the service never imports a system-installed `collins`) with the
check's environment plus ``COLLINS_DEBUG_API=1`` (the probe, D27), waits
for the socket to answer, and registers an `atexit` that sends SIGTERM and
waits, so a check's exit ends the sessions it started.

A check that drives widgets with no `App` behind them and reaches the
service through `apilink.current()` (a PR page's gh requests, a job) calls
`harness_link()`: a `SocketLink` connected to a service started here and
installed as the current link.
"""

from __future__ import annotations

import atexit
import os
import signal
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

# Every check's runtime directory is a scratch one of its own, made at
# import and removed at exit (a check that dies on its deadline through
# os._exit skips that exit and leaves its `cr-*` directory behind: a
# known, small litter), so nothing of a check lands under the user's own
# `collins/` runtime tree. It is a short subdirectory of the real
# runtime directory, not of the check's scratch tree nor of /tmp: a Unix
# socket path is bounded at 107 bytes (the scratch tree under a long app
# id passes it), and /tmp is inside every sandbox box, where a plan file
# must never be (sandboxplan.plan_dir).
import tempfile  # noqa: E402

# With no runtime directory at all (CI's container) nothing is set: the
# plan files then go under the check's scratch state home and the API
# socket under its bounded fallback, as `sandboxplan.plan_dir` and
# `api.server.runtime_dir` have it, and /tmp is never the plan's home.
_old_runtime = os.environ.get("XDG_RUNTIME_DIR")
RUNTIME_DIR: str | None = None
if _old_runtime:
    RUNTIME_DIR = tempfile.mkdtemp(prefix="cr-", dir=_old_runtime)
    # The headless compositor's socket is named relative to the runtime
    # directory the check was started under: make it absolute first, or
    # GTK finds no display (CI's Xvfb names its display in DISPLAY).
    _wayland = os.environ.get("WAYLAND_DISPLAY")
    if _wayland and not _wayland.startswith("/"):
        os.environ["WAYLAND_DISPLAY"] = os.path.join(_old_runtime, _wayland)
    os.environ["XDG_RUNTIME_DIR"] = RUNTIME_DIR

from collins.api import server as api_server  # noqa: E402

# An account with nothing used and nothing to show.
USAGE_FIXTURE = os.path.join(REPO, "scripts", "e2e_usage.json")
NO_LOGIN = "/nonexistent/collins-e2e/credentials.json"


def leave_the_login_alone(env) -> None:
    """No check asks Anthropic anything with the login of whoever runs it: the
    service reads the usage panel's answer off a fixture (which also keeps a
    dying login from being repaired by a real `claude`) and finds no login for
    the model list or the claude.ai archive, as in CI. A check that names a
    fixture or a login of its own, before it imports this, is about one and
    keeps what it named: `check_welcome.py` runs on an expired login and no
    fixture."""
    if not env.get("COLLINS_CLAUDE_CREDENTIALS"):
        env["COLLINS_CLAUDE_CREDENTIALS"] = NO_LOGIN
        if not env.get("COLLINS_USAGE_FIXTURE"):
            env["COLLINS_USAGE_FIXTURE"] = USAGE_FIXTURE


# Here, for every check and however it is run: by the runner, by hand, under
# the wrapper or not.
leave_the_login_alone(os.environ)

WAIT_S = 20.0
STOP_S = 15.0

_services: list[subprocess.Popen] = []
_keepers: list[subprocess.Popen] = []  # the keepers this harness started (start_keeper)
_keeper_ids: set[str] = set()  # the app ids whose keeper this check's services run on


def _child_of_the_check() -> None:
    """In a service or a keeper before its exec (each in a session of its
    own): SIGTERM when the check goes, however it goes, and a hang-up that
    ends a process again. A check started where SIGHUP is ignored (under
    `nohup`) handed that down to every session, and a hang-up is how a keeper
    ends what a shell runs: the shells went and each fake `claude`, in a
    process group of its own, stayed for good."""
    import ctypes

    signal.signal(signal.SIGHUP, signal.SIG_DFL)
    PR_SET_PDEATHSIG = 1
    try:
        ctypes.CDLL("libc.so.6", use_errno=True).prctl(PR_SET_PDEATHSIG, signal.SIGTERM, 0, 0, 0)
    except (OSError, AttributeError):
        pass


def _stop(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.send_signal(signal.SIGTERM)
        proc.wait(STOP_S)
    except (OSError, subprocess.TimeoutExpired):
        try:
            proc.kill()
            proc.wait(5)
        except (OSError, subprocess.TimeoutExpired):
            pass


def start_keeper(app_id: str, env: dict, wait_s: float = WAIT_S) -> subprocess.Popen | None:
    """The check's keeper (PR-3.6), started by the harness itself, as a
    child of the check with `PR_SET_PDEATHSIG` (S7 of the review of PR
    629): a check killed on its deadline, a segfault or a SIGKILL takes the
    keeper with it (SIGTERM, so it still ends its children) instead of
    leaving it and the check's shims behind, where a keeper the service
    spawns detached would outlive everything. The service then finds it on
    its socket. None when the keeper is off (`COLLINS_KEEPER=none`).
    **Call this from the main thread**: Linux ties `PR_SET_PDEATHSIG` to
    the thread that forked, so a keeper started from a worker thread is
    SIGTERMed, and every session with it, when that thread exits."""
    from collins.service import keeper
    from collins.service import main as service_main

    if not service_main.keeper_wanted():
        return None
    path = api_server.keeper_socket_path(app_id)
    if keeper.read_pid(path) is not None:
        return None  # one runs already (a second service on the same id)
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    proc = subprocess.Popen(
        [sys.executable, "-m", "collins.service.keeper", "--app-id", app_id, "--socket", path],
        env=env,
        cwd=REPO,
        stdin=subprocess.DEVNULL,
        preexec_fn=_child_of_the_check,
        start_new_session=True,
    )
    deadline = time.monotonic() + wait_s
    while keeper.read_pid(path) is None:
        if proc.poll() is not None:
            raise RuntimeError(f"collins-keeper exited {proc.returncode} before listening on {path}")
        if time.monotonic() >= deadline:
            proc.kill()
            raise RuntimeError(f"collins-keeper did not listen on {path} within {wait_s:.0f} s")
        time.sleep(0.05)
    _keepers.append(proc)
    return proc


def _stop_keepers() -> None:
    """The keeper each check's service runs on (PR-3.6): with it present
    a service's SIGTERM leaves every pty running for the next service, so
    the check's shims would outlive the check. SIGTERM to the keeper ends
    its children; it is found by the pid file beside its socket, and
    killed outright after a bounded wait."""
    import signal as _signal

    from collins.service import keeper

    for app_id in list(_keeper_ids):
        pid = keeper.read_pid(api_server.keeper_socket_path(app_id))
        if pid is None:
            continue
        try:
            os.kill(pid, _signal.SIGTERM)
        except ProcessLookupError:
            continue
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and os.path.exists(f"/proc/{pid}"):
            for proc in _keepers:
                proc.poll()  # reaped: one that has exited is a zombie, in /proc, until then
            time.sleep(0.05)
        if os.path.exists(f"/proc/{pid}"):
            try:
                os.kill(pid, _signal.SIGKILL)
            except ProcessLookupError:
                pass
    for proc in list(_keepers):
        _stop(proc)


def _stop_all() -> None:
    """Every service this check started, then the keeper (the `atexit`;
    a check's own deadline handler calls it too before `os._exit`, since
    that exit skips the `atexit` and would leave the keeper and its
    children behind)."""
    for proc in list(_services):
        _stop(proc)
    _stop_keepers()
    if RUNTIME_DIR:
        import shutil

        shutil.rmtree(RUNTIME_DIR, ignore_errors=True)
    if _stubs_data:
        for path in (_stubs_data, _stubs_data + ".calls.jsonl"):
            try:
                os.unlink(path)
            except OSError:
                pass


atexit.register(_stop_all)


def clear_scratch(path: str) -> None:
    """The end of a check: its services and keeper stopped, then its scratch
    tree removed. In that order: the service saves while it stops (a pty's row
    in state.json, its screen model), so a tree removed first made a passing
    check end on the service's `FileNotFoundError` for `state.json.tmp`, or
    came back holding only what was saved last and stayed in /tmp. A check
    that may leave from anywhere registers its removal with `atexit` before it
    imports this module instead: the exits run last registered first, so
    `_stop_all` comes before it."""
    import shutil

    _stop_all()
    shutil.rmtree(path, ignore_errors=True)


def _own_the_service() -> None:
    """A window whose service this harness started never starts one itself.

    `connection.ConnectionManager` looks for its service again a second
    after the link is lost, and spawns one, detached, when nothing answers:
    the installed `collins-service` when there is one, which is not this
    checkout. A check that hit its deadline ran into that every time
    (`_stop_all` on the watchdog's thread, the window's main loop still
    running): the stray service adopted the check's ptys off the keeper
    being stopped, started a keeper of its own for them, and all of it
    outlived the check. A check that restarts its service under the window
    (`stop_service`, `start_service`) was one slow second from the same.
    The refusal is a failed start to the manager: it tries again on its
    backoff and finds the service the check starts."""
    from collins import connection

    def refuse(app_id: str, env: dict | None = None) -> int:
        raise OSError(f"the e2e harness starts the service for {app_id}, not the window")

    connection.spawn_service = refuse


STUBS_MODULE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "e2e_stubs.py")
_stubs_data: str | None = None


def start_service(
    env: dict | None = None,
    app_id: str | None = None,
    wait_s: float = WAIT_S,
    stubs: dict | None = None,
) -> subprocess.Popen:
    """Spawn a service for *app_id* (default: ``COLLINS_APP_ID``) with
    *env* (default: this process's environment) and wait for its socket.
    *stubs* is what the service's modules answer in place of the network
    and `gh` (see scripts/e2e_stubs.py: ``models``, ``pr_detail``,
    ``pr_threads``, ``gh_json``), applied inside the service process.
    Returns the `Popen`; raises RuntimeError when it does not come up."""
    global _stubs_data
    env = dict(os.environ if env is None else env)
    app_id = app_id or env.get("COLLINS_APP_ID") or os.environ["COLLINS_APP_ID"]
    env["COLLINS_APP_ID"] = app_id
    env["COLLINS_DEBUG_API"] = "1"
    leave_the_login_alone(env)  # one a check put together by itself
    env["PYTHONPATH"] = REPO + (":" + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    if stubs is not None:
        import json
        import tempfile

        fd, _stubs_data = tempfile.mkstemp(prefix="collins-e2e-stubs-", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(stubs, fh)
        env["COLLINS_E2E_STUBS"] = STUBS_MODULE
        env["COLLINS_E2E_STUBS_DATA"] = _stubs_data
    path = api_server.socket_path(app_id)
    _own_the_service()
    _keeper_ids.add(app_id)
    # The keeper first, as the check's own child (S7), so the service finds
    # it rather than spawning one detached.
    start_keeper(app_id, env)
    proc = subprocess.Popen(
        [sys.executable, "-m", "collins.service.main", "--app-id", app_id],
        env=env,
        cwd=REPO,
        stdin=subprocess.DEVNULL,
        # A check that dies on its deadline (os._exit, no atexit) takes
        # its service with it: the kernel sends SIGTERM when the parent
        # goes (PR_SET_PDEATHSIG).
        preexec_fn=_child_of_the_check,
        start_new_session=True,
    )
    _services.append(proc)
    deadline = time.monotonic() + wait_s
    while api_server.probe_socket(path) != "live":
        if proc.poll() is not None:
            raise RuntimeError(f"collins-service exited {proc.returncode} before listening on {path}")
        if time.monotonic() >= deadline:
            _stop(proc)
            raise RuntimeError(f"collins-service did not listen on {path} within {wait_s:.0f} s")
        time.sleep(0.1)
    return proc


def stop_service(proc: subprocess.Popen) -> None:
    """SIGTERM the service and wait (a check that wants it gone before it
    ends). With a keeper (PR-3.6) the service's ptys run on, for the next
    `start_service` on the same app id to adopt; the keeper itself is
    ended at the check's exit."""
    _stop(proc)
    if proc in _services:
        _services.remove(proc)


def keeper_pid(app_id: str | None = None) -> int | None:
    """The pid of the keeper serving *app_id* (default: the check's), None
    with none running."""
    from collins.service import keeper

    return keeper.read_pid(api_server.keeper_socket_path(app_id or os.environ["COLLINS_APP_ID"]))


def harness_link(device: str = "harness", stubs: dict | None = None):
    """Start a service (with *stubs*, see `start_service`) and connect a
    `SocketLink` to it, installed as the current link
    (`apilink.set_current`); for a check with no `App`."""
    from collins import apilink
    from collins.api.client import SocketLink

    app_id = os.environ["COLLINS_APP_ID"]
    start_service(app_id=app_id, stubs=stubs)
    link = SocketLink(api_server.socket_path(app_id), app_id=app_id, device=device)
    link.connect()
    link.prove_local()
    apilink.set_current(link)
    return link


def drop_local(link) -> None:
    """Make *link* what a client over ssh is, at both ends (D60): the
    service stops treating it as local (`debug.local`, served only with
    COLLINS_DEBUG_API=1: its confinement and its blobs answer as they would
    a remote client) and the client stops saying it is (`link.local`, which
    `apilink.is_local()` and `app.local` read). The proof itself is
    untouched, so a reconnect proves again: a check that reconnects calls
    this again before it asserts anything of the remote kind."""
    link.call({"t": "debug.local", "local": False})
    link.local = False


if __name__ == "__main__":
    proc = start_service()
    print(api_server.socket_path(os.environ["COLLINS_APP_ID"]))
    try:
        proc.wait()
    except KeyboardInterrupt:
        stop_service(proc)


def core_call(name: str, *args):
    """A method of the service's core by name (the probe, D27), over the
    current link."""
    from collins import apilink

    message = {"t": "debug.sandbox", "target": "core", "name": name, "args": list(args)}
    return apilink.call(message)["value"]


def call_tool(pid: int, tool: str, args: dict, sandboxed: bool | None = None):
    """One tool call for the session whose shell is *pid*, on the service:
    through every gate as the MCP socket hands it over, or, with
    *sandboxed* given, the handler alone with that reading of the caller.
    ``(ok, text)`` when it answered at once, else the id of a deferred
    reply for `tool_result`."""
    if sandboxed is None:
        got = core_call("debug_tools_dispatch", int(pid), tool, args)
    else:
        got = core_call("debug_tools_handle", int(pid), tool, args, bool(sandboxed))
    if isinstance(got, dict):
        return got.get("deferred")
    return tuple(got)


def tool_result(call_id: str):
    """A deferred tool call's ``(ok, text)``, None while it waits."""
    got = core_call("debug_tools_result", call_id)
    return None if got is None else tuple(got)


def wait_until(predicate, timeout_s: float = 5.0, step_s: float = 0.02) -> bool:
    """Pump the main loop until *predicate* is true or *timeout_s* passes;
    returns the predicate's last word. What the loopback answered inside
    a call (a write's reply, the service's save, an event's landing) the
    socket answers a few milliseconds later, on the main loop: a check
    that reads the outcome off disk or off a mirror waits for it here
    before asserting what it always asserted."""
    from gi.repository import GLib

    context = GLib.MainContext.default()
    deadline = time.monotonic() + timeout_s
    while True:
        if predicate():
            return True
        if time.monotonic() >= deadline:
            return bool(predicate())
        while context.pending():
            context.iteration(False)
        time.sleep(step_s)


def update_stubs(**changes) -> None:
    """Rewrite the stubs' data with *changes* merged in (the service's
    stubs read it again on every call)."""
    import json

    if not _stubs_data:
        raise RuntimeError("the service was started without stubs")
    with open(_stubs_data, encoding="utf-8") as fh:
        data = json.load(fh)
    data.update(changes)
    tmp = _stubs_data + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    os.replace(tmp, _stubs_data)


def stub_calls() -> list[dict]:
    """Every call the service's stubs took so far, oldest first:
    ``{"stub": name, "args": [...]}`` each (see scripts/e2e_stubs.py)."""
    import json

    if not _stubs_data:
        return []
    try:
        with open(_stubs_data + ".calls.jsonl", encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]
    except OSError:
        return []


def settle(ms: int | None = None) -> None:
    """Pump the main loop for *ms*, then until nothing is pending: long
    enough for a write's reply and the service's save, or an event the
    reply implies, to land over the socket (what the loopback did inside
    the call)."""
    from gi.repository import GLib

    if ms is None:
        ms = int(os.environ.get("COLLINS_E2E_SETTLE_MS") or 100)
    wait_until(lambda: False, timeout_s=ms / 1000)
    context = GLib.MainContext.default()
    for _ in range(100):
        if not context.pending():
            break
        context.iteration(False)
