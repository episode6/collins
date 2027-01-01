# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""`collins-service`'s entry point (collins.service.main, spec §3.20): the
login-shell capture and its merge, `sd_notify`, `--check`, `--print-socket`
against a live socket, a stale socket unlinked and a live one respected
by `ApiServer.listen`."""

import errno
import io
import os
import socket
import subprocess
import threading
import time
from types import SimpleNamespace

import pytest

from collins import state as state_mod
from collins.api import server as api_server
from collins.service import main as service_main
from collins.service import reach

# -- the environment ---------------------------------------------------------------


def test_the_login_shell_capture_parses_nul_pairs(tmp_path):
    shell = tmp_path / "sh"
    shell.write_text("#!/bin/sh\nprintf 'FOO=bar\\0PATH=/opt/bin:/usr/bin\\0BROKEN\\0=nokey\\0'\n")
    shell.chmod(0o755)
    env = service_main.login_shell_environment(str(shell))
    assert env == {"FOO": "bar", "PATH": "/opt/bin:/usr/bin"}


def test_the_capture_fails_soft(tmp_path):
    assert service_main.login_shell_environment(str(tmp_path / "missing")) == {}
    slow = tmp_path / "slow"
    slow.write_text("#!/bin/sh\nsleep 5\n")
    slow.chmod(0o755)
    assert service_main.login_shell_environment(str(slow), timeout=0.2) == {}


def _rounds(capture):
    """The parts of a capture a test compares: what it found and which
    rounds counted."""
    return capture.environment, capture.login, capture.interactive


def _fake_shell(tmp_path, name, body):
    shell = tmp_path / name
    shell.write_text("#!/bin/sh\n" + body)
    shell.chmod(0o755)
    return str(shell)


def test_a_round_with_no_path_counts_as_nothing(tmp_path):
    greeting = _fake_shell(tmp_path, "greeter", "printf 'hello there\\n'\n")
    assert _rounds(service_main.capture_login_shell(greeting)) == ({}, False, False)
    # A round that exits 1 with no output (auto-tmux refusing) is the same.
    refused = _fake_shell(tmp_path, "refuser", "exit 1\n")
    assert _rounds(service_main.capture_login_shell(refused)) == ({}, False, False)
    # Only the interactive round answers: it counts, the login round does not.
    mixed = _fake_shell(
        tmp_path, "mixed", 'case "$1" in -lic) printf "PATH=/x/bin\\0A=1\\0";; *) echo hi;; esac\n'
    )
    assert _rounds(service_main.capture_login_shell(mixed)) == ({"PATH": "/x/bin", "A": "1"}, False, True)


def test_a_greeting_before_env_does_not_take_the_first_variable(tmp_path):
    shell = _fake_shell(tmp_path, "greeter2", "printf 'hello\\nPATH=/x\\0A=1\\0'\n")
    assert _rounds(service_main.capture_login_shell(shell)) == ({"PATH": "/x", "A": "1"}, True, True)
    two_lines = _fake_shell(tmp_path, "greeter3", "printf 'hi\\nthere\\nSHELL=/bin/x\\0PATH=/y\\0'\n")
    assert service_main.capture_login_shell(two_lines).environment == {"SHELL": "/bin/x", "PATH": "/y"}


def test_the_interactive_round_overlays_the_login_round_path_included(tmp_path):
    shell = _fake_shell(
        tmp_path,
        "twin",
        'case "$1" in -lic) printf "PATH=/i/bin\\0B=i\\0";; *) printf "PATH=/l/bin\\0A=l\\0B=l\\0";; esac\n',
    )
    capture = service_main.capture_login_shell(shell)
    assert _rounds(capture) == ({"PATH": "/i/bin", "A": "l", "B": "i"}, True, True)


def test_a_slow_round_beside_a_fast_one_returns_within_one_timeout(tmp_path):
    fast_lc = _fake_shell(
        tmp_path, "fast_lc", 'case "$1" in -lic) exec sleep 10;; *) printf "PATH=/l/bin\\0";; esac\n'
    )
    started = time.monotonic()
    capture = service_main.capture_login_shell(fast_lc, timeout=1.0)
    assert _rounds(capture) == ({"PATH": "/l/bin"}, True, False)
    assert time.monotonic() - started < 1.8
    slow_lc = _fake_shell(
        tmp_path, "slow_lc", 'case "$1" in -lc) exec sleep 10;; *) printf "PATH=/i/bin\\0";; esac\n'
    )
    started = time.monotonic()
    capture = service_main.capture_login_shell(slow_lc, timeout=1.0)
    assert _rounds(capture) == ({"PATH": "/i/bin"}, False, True)
    assert time.monotonic() - started < 1.8


def test_two_slow_rounds_share_one_deadline(tmp_path):
    slow = _fake_shell(tmp_path, "slow2", "exec sleep 10\n")
    started = time.monotonic()
    assert _rounds(service_main.capture_login_shell(slow, timeout=1.0)) == ({}, False, False)
    assert time.monotonic() - started < 1.8  # one timeout, not two


def test_a_grandchild_in_a_session_of_its_own_does_not_hold_the_deadline(tmp_path):
    """`setsid cmd &` in an rc leaves the killed group and keeps the pipe
    open; the drain after the kill must not wait for it."""
    shell = _fake_shell(
        tmp_path,
        "daemonizer",
        'case "$1" in -lic) setsid sleep 3 & printf "PATH=/x\\0";; *) printf "PATH=/l/bin\\0";; esac\n',
    )
    started = time.monotonic()
    capture = service_main.capture_login_shell(shell, timeout=0.5)
    assert time.monotonic() - started < 1.3
    assert capture.login and not capture.interactive


def _login_shell_home(tmp_path, *, path_only_interactive: bool, handover: bool):
    """A scratch HOME for a real bash: a bin dir, a .bash_profile that sets
    the login PATH (with or without that dir) and sources .bashrc, and a
    .bashrc guarded the Debian way (returns for a non-interactive shell)
    that then adds the dir (when the PATH is interactive-only) and/or hands
    the shell on with `exec sh` (standing for `exec zsh` / `exec fish` /
    auto-tmux). Returns (home, env, bin_dir)."""
    home = tmp_path / "home"
    home.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    login_path = "/usr/bin:/bin" if path_only_interactive else f"{bin_dir}:/usr/bin:/bin"
    (home / ".bash_profile").write_text(f'export PATH="{login_path}"\n[ -f ~/.bashrc ] && . ~/.bashrc\n')
    rc = ["case $- in *i*) ;; *) return;; esac"]
    if path_only_interactive:
        rc.append(f'export PATH="{bin_dir}:$PATH"')
    if handover:
        rc.append("exec sh")
    (home / ".bashrc").write_text("\n".join(rc) + "\n")
    env = {"HOME": str(home), "SHELL": "/usr/bin/bash", "PATH": "/usr/bin:/bin", "LANG": "C"}
    return home, env, bin_dir


needs_bash = pytest.mark.skipif(not os.path.exists("/usr/bin/bash"), reason="needs bash")


@needs_bash
def test_a_path_in_the_login_profile_is_found_by_both_rounds(tmp_path):
    _, env, bin_dir = _login_shell_home(tmp_path, path_only_interactive=False, handover=False)
    capture = service_main.capture_login_shell("/usr/bin/bash", timeout=20.0, env=env)
    assert capture.login and capture.interactive
    assert capture.environment["PATH"].split(":")[0] == str(bin_dir)


@needs_bash
def test_a_path_only_in_the_guarded_rc_is_found_by_the_interactive_round(tmp_path):
    _, env, bin_dir = _login_shell_home(tmp_path, path_only_interactive=True, handover=False)
    login_only = subprocess.run(
        ["/usr/bin/bash", "-lc", "env -0"],
        env=env, stdin=subprocess.DEVNULL, capture_output=True, check=False,
    )
    assert str(bin_dir) not in service_main._parse_env0(login_only.stdout)["PATH"]  # the login round lacks it
    capture = service_main.capture_login_shell("/usr/bin/bash", timeout=20.0, env=env)
    assert capture.login and capture.interactive
    assert capture.environment["PATH"].split(":")[0] == str(bin_dir)  # the overlay holds it


@needs_bash
def test_an_rc_that_hands_the_shell_on_costs_only_the_interactive_round(tmp_path):
    _, env, bin_dir = _login_shell_home(tmp_path, path_only_interactive=False, handover=True)
    capture = service_main.capture_login_shell("/usr/bin/bash", timeout=20.0, env=env)
    assert capture.login and not capture.interactive
    assert capture.environment["PATH"].split(":")[0] == str(bin_dir)  # the login PATH kept


@needs_bash
def test_a_path_only_in_a_rc_that_hands_the_shell_on_is_not_seen(tmp_path):
    _, env, bin_dir = _login_shell_home(tmp_path, path_only_interactive=True, handover=True)
    capture = service_main.capture_login_shell("/usr/bin/bash", timeout=20.0, env=env)
    assert capture.login and not capture.interactive
    assert str(bin_dir) not in capture.environment["PATH"]


def test_the_login_shell_overlays_the_service_but_not_what_is_protected():
    service = {
        "PATH": "/scratch/bin:/usr/bin", "COLLINS_APP_ID": "x", "XDG_CONFIG_HOME": "/s", "HOME": "/h",
        "EDITOR": "nano", "PYTHONPATH": "/wt",
    }
    captured = {
        "PATH": "/home/u/.local/bin:/usr/bin:/opt/bin", "COLLINS_APP_ID": "real", "XDG_CONFIG_HOME": "/u",
        "EDITOR": "vi", "PYTHONPATH": "/theirs", "GOPATH": "/go",
    }
    merged = service_main.merge_environment(service, captured)
    assert merged["COLLINS_APP_ID"] == "x" and merged["XDG_CONFIG_HOME"] == "/s"  # protected
    assert merged["PYTHONPATH"] == "/wt" and merged["HOME"] == "/h"
    assert merged["EDITOR"] == "vi" and merged["GOPATH"] == "/go"  # the shell's win
    # The shell's PATH order, with what the service had in front put back first.
    assert merged["PATH"] == "/scratch/bin:/home/u/.local/bin:/usr/bin:/opt/bin"


# -- sd_notify --------------------------------------------------------------------


def test_sd_notify_sends_a_datagram(tmp_path, monkeypatch):
    path = str(tmp_path / "notify.sock")
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.bind(path)
        sock.settimeout(2)
        monkeypatch.setenv("NOTIFY_SOCKET", path)
        assert service_main.sd_notify("READY=1") is True
        assert sock.recv(64) == b"READY=1"


def test_sd_notify_takes_the_address_the_service_kept(tmp_path, monkeypatch):
    """Nit 7 of PR 604's review: `start` pops NOTIFY_SOCKET right after
    READY=1, so STOPPING=1 read from the environment never went. The
    `Service` keeps the address and hands it to both."""
    import socket

    path = str(tmp_path / "n.sock")
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
        sock.bind(path)
        sock.settimeout(2)
        monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
        assert service_main.sd_notify("STOPPING=1", path) is True
        assert sock.recv(64) == b"STOPPING=1"
        assert service_main.sd_notify("STOPPING=1", "") is False
        assert service_main.sd_notify("STOPPING=1") is False  # None: the environment, which has none


def test_sd_notify_without_a_socket_is_false(monkeypatch):
    monkeypatch.delenv("NOTIFY_SOCKET", raising=False)
    assert service_main.sd_notify() is False
    monkeypatch.setenv("NOTIFY_SOCKET", "/nonexistent/notify.sock")
    assert service_main.sd_notify() is False


# -- the socket -------------------------------------------------------------------


@pytest.fixture
def runtime(short_runtime):
    return short_runtime


def _live_socket(path: str):
    """A plain listener standing in for a service: `probe_socket` says
    live while it is accepting."""
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(path)
    listener.listen(1)

    def accept():
        try:
            while True:
                conn, _ = listener.accept()
                conn.close()
        except OSError:
            pass

    thread = threading.Thread(target=accept, daemon=True)
    thread.start()
    return listener


def test_probe_socket_tells_none_stale_and_live(runtime):
    path = api_server.socket_path("com.example.Probe")
    assert api_server.probe_socket(path) == "none"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    stale.bind(path)
    stale.close()  # the file stays, nobody listens
    assert api_server.probe_socket(path) == "stale"
    os.unlink(path)
    listener = _live_socket(path)
    try:
        assert api_server.probe_socket(path) == "live"
    finally:
        listener.close()


def test_print_socket_prints_a_live_services_path(runtime, monkeypatch):
    app_id = "com.example.Print"
    path = api_server.socket_path(app_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    listener = _live_socket(path)
    spawned = []
    monkeypatch.setattr("collins.connection.spawn_service", lambda *a, **k: spawned.append(a))
    out = io.StringIO()
    try:
        assert service_main.print_socket(app_id, out=out) == 0
    finally:
        listener.close()
    assert out.getvalue().strip() == path
    assert spawned == []  # a live service is not started again


def test_print_socket_starts_one_and_waits(runtime, monkeypatch):
    app_id = "com.example.Start"
    path = api_server.socket_path(app_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    holder = {}

    def fake_spawn(app_id_, env=None):
        holder["listener"] = _live_socket(path)
        return 4242

    monkeypatch.setattr("collins.connection.spawn_service", fake_spawn)
    out = io.StringIO()
    try:
        assert service_main.print_socket(app_id, out=out, wait_s=5) == 0
    finally:
        holder["listener"].close()
    assert out.getvalue().strip() == path


def _systemd_box(monkeypatch, path, states, *, queued=True):
    """A default-id start: systemctl queues the unit's start (or cannot),
    reports *states* one ask at a time, and a spawn brings a socket up."""
    from collins import connection

    os.makedirs(os.path.dirname(path), exist_ok=True)
    calls, holder = [], {}
    monkeypatch.setattr(service_main, "UNIT_POLL_S", 0.0)
    monkeypatch.setattr(connection, "systemctl_start", lambda app_id: calls.append("systemd") or queued)
    monkeypatch.setattr(connection, "unit_state", lambda app_id: calls.append("ask") or states.pop(0))

    def spawn(app_id, env=None):
        calls.append("spawn")
        holder["listener"] = _live_socket(path)
        return 4242

    monkeypatch.setattr(connection, "spawn_service", spawn)
    return calls, holder


def test_print_socket_starts_the_default_through_its_unit(runtime, monkeypatch):
    path = api_server.socket_path(service_main.APP_ID)
    calls, holder = _systemd_box(monkeypatch, path, ["activating", "activating"])
    from collins import connection

    def bring_up(app_id):
        calls.append("ask")
        holder.setdefault("listener", _live_socket(path))
        return "activating"

    monkeypatch.setattr(connection, "unit_state", bring_up)
    out = io.StringIO()
    try:
        assert service_main.print_socket(service_main.APP_ID, out=out, wait_s=5) == 0
    finally:
        holder["listener"].close()
    assert out.getvalue().strip() == path
    assert "spawn" not in calls and calls[0] == "systemd"


def test_print_socket_spawns_when_the_unit_fails_or_is_missing(runtime, monkeypatch):
    path = api_server.socket_path(service_main.APP_ID)
    calls, holder = _systemd_box(monkeypatch, path, ["activating", "failed"])
    try:
        assert service_main.print_socket(service_main.APP_ID, out=io.StringIO(), wait_s=5) == 0
    finally:
        holder["listener"].close()
    assert calls == ["systemd", "ask", "ask", "spawn"]
    os.unlink(path)
    # No unit (or no user manager): systemctl queues nothing, so a spawn at once.
    calls, holder = _systemd_box(monkeypatch, path, [], queued=False)
    try:
        assert service_main.print_socket(service_main.APP_ID, out=io.StringIO(), wait_s=5) == 0
    finally:
        holder["listener"].close()
    assert calls == ["systemd", "spawn"]


def test_print_socket_gives_up_when_nothing_comes_up(runtime, monkeypatch, capsys):
    monkeypatch.setattr("collins.connection.spawn_service", lambda *a, **k: 1)
    assert service_main.print_socket("com.example.Never", wait_s=0.3) == 1


class _Core:
    """What `ApiServer` reads of a core at listen time."""

    state = None
    ptys = None

    def client_connected(self, client):
        pass

    def client_gone(self, client):
        pass


def test_listen_unlinks_a_stale_socket_and_writes_the_proof(runtime):
    app_id = "com.example.Stale"
    path = api_server.socket_path(app_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    stale.bind(path)
    stale.close()
    server = api_server.ApiServer(_Core(), app_id)
    try:
        assert server.listen() == path
        assert api_server.probe_socket(path) == "live"
        assert oct(os.stat(path).st_mode & 0o777) == "0o600"
        proof = api_server.proof_path(app_id)
        assert oct(os.stat(proof).st_mode & 0o777) == "0o600"
        assert len(open(proof, "rb").read()) == 32
    finally:
        server.stop()
    assert not os.path.exists(path) and not os.path.exists(api_server.proof_path(app_id))


def test_listen_respects_a_live_socket(runtime):
    app_id = "com.example.Live"
    path = api_server.socket_path(app_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    listener = _live_socket(path)
    try:
        with pytest.raises(OSError):
            api_server.ApiServer(_Core(), app_id).listen()
        assert api_server.probe_socket(path) == "live"  # untouched
    finally:
        listener.close()


# -- --check ----------------------------------------------------------------------


@pytest.fixture(autouse=True)
def state_file(monkeypatch, tmp_path):
    """The state.json `--check` reads the setting of, never the person's own."""
    path = tmp_path / "config" / "state.json"
    monkeypatch.setattr(state_mod, "_STATE_FILE", path)
    return path


@pytest.fixture(autouse=True)
def machine_asked(monkeypatch):
    """`--check`'s question to this machine about client reach, answered
    here: asked for real it starts pasta."""
    asked = []

    def probe(env):
        asked.append(env)
        tools = {"pasta": "/usr/bin/pasta", "nft": "/usr/sbin/nft"}
        return reach.Probed("available", tools, ("--config-net",))

    monkeypatch.setattr(service_main.reach, "probe", probe)
    return asked


def test_check_says_whether_sessions_can_use_a_clients_network(runtime, monkeypatch, machine_asked):
    monkeypatch.setattr(service_main, "capture_login_shell", lambda: service_main.LoginCapture())
    monkeypatch.setattr(service_main.shutil, "which", lambda name, path=None: f"/usr/bin/{name}")

    def line():
        out = io.StringIO()
        assert service_main.check("com.example.Check", out=out) == 0  # never a requirement
        return next(line for line in out.getvalue().splitlines() if line.startswith("reach:"))

    monkeypatch.setattr(service_main.reachserver, "pins_callers", lambda: True)
    assert line() == "reach:        available; pasta /usr/bin/pasta [--config-net]; nft /usr/sbin/nft"
    assert machine_asked[0]["PATH"]
    monkeypatch.setattr(service_main.reachserver, "pins_callers", lambda: False)
    assert line().startswith("reach:        it needs Linux 6.5 or later; pasta /usr/bin/pasta")
    monkeypatch.setattr(service_main.reachserver, "pins_callers", lambda: True)
    monkeypatch.setattr(service_main.reach, "probe", lambda env: reach.Probed("pasta is not installed"))
    assert line() == "reach:        pasta is not installed; pasta none; nft none"


def test_check_reports_and_exits_one_on_a_missing_requirement(runtime, monkeypatch):
    monkeypatch.setattr(service_main, "lingering", lambda: False)
    monkeypatch.setattr(service_main, "capture_login_shell", lambda: service_main.LoginCapture())
    monkeypatch.setattr(service_main.shutil, "which", lambda name, path=None: None)
    out = io.StringIO()
    assert service_main.check("com.example.Check", out=out) == 1
    text = out.getvalue()
    assert "lingering:    off" in text and "claude:       not on" in text and "(none)" in text
    monkeypatch.setattr(
        service_main.shutil, "which", lambda name, path=None: f"/usr/bin/{name}" if name == "claude" else None
    )
    out = io.StringIO()
    assert service_main.check("com.example.Check", out=out) == 0
    assert "/usr/bin/claude" in out.getvalue()


def _lingering_line(monkeypatch, linger, which=lambda name, path=None: f"/usr/bin/{name}") -> tuple[int, str]:
    monkeypatch.setattr(service_main, "lingering", lambda: linger)
    monkeypatch.setattr(service_main, "capture_login_shell", lambda: service_main.LoginCapture())
    monkeypatch.setattr(service_main.shutil, "which", which)
    out = io.StringIO()
    code = service_main.check("com.example.Check", out=out)
    return code, next(line for line in out.getvalue().splitlines() if line.startswith("lingering:"))


def test_check_says_how_to_turn_lingering_on_and_still_passes(runtime, monkeypatch):
    # PR-3.7: the off case names the command, for this user; lingering is a
    # headless-box note, not a requirement (D52), so the exit stays 0.
    monkeypatch.setattr(service_main, "linger_user", lambda: "alice")
    code, line = _lingering_line(monkeypatch, False)
    assert code == 0
    assert line.startswith("lingering:    off (")
    assert "end at the last logout" in line and line.endswith("loginctl enable-linger alice)")


def test_check_says_why_lingering_is_unknown(runtime, monkeypatch):
    assert _lingering_line(monkeypatch, True)[1] == "lingering:    on"
    no_loginctl = lambda name, path=None: None if name == "loginctl" else f"/usr/bin/{name}"  # noqa: E731
    assert _lingering_line(monkeypatch, None, no_loginctl)[1] == "lingering:    unknown (no loginctl)"
    assert _lingering_line(monkeypatch, None)[1] == "lingering:    unknown (loginctl did not say)"


@pytest.fixture
def autostarts(monkeypatch):
    """The machine's two answers, and what `autostart` and `--check` make of
    them for the default app id."""

    def asked(enabled, linger, missing=(), app_id=service_main.APP_ID):
        monkeypatch.setattr(service_main.units, "is_enabled", lambda: enabled)
        monkeypatch.setattr(service_main, "lingering", lambda: linger)
        monkeypatch.setattr(service_main, "linger_user", lambda: "alice")
        monkeypatch.setattr(
            service_main.shutil, "which",
            lambda name, path=None: None if name in missing else f"/usr/bin/{name}",
        )
        return service_main.autostart(app_id)[0], service_main.autostart_line(app_id)

    return asked


def test_when_the_service_starts_by_itself(autostarts):
    enable = "systemctl --user enable collins-service.service"
    no = f"no (enable it: {enable}; without a login at boot also: loginctl enable-linger alice)"
    assert autostarts(True, True) == ("boot", "yes")
    assert autostarts(True, False) == ("login", "at login (the unit is enabled; lingering is off)")
    assert autostarts(False, True) == autostarts(False, False) == autostarts(False, None) == ("window", no)


def test_why_it_cannot_be_told_when_the_service_starts(autostarts):
    assert autostarts(None, True) == ("", "unknown (systemctl did not say)")
    assert autostarts(None, True, missing=["systemctl"]) == ("", "unknown (no systemctl)")
    assert autostarts(True, None) == ("", "unknown (loginctl did not say)")
    assert autostarts(True, None, missing=["loginctl"]) == ("", "unknown (no loginctl)")
    word, line = autostarts(True, True, app_id="com.example.Check")
    assert word == "" and line == "unknown (the units are for com.episode6.Collins)"


def _check_lines(monkeypatch) -> list[str]:
    monkeypatch.setattr(service_main, "capture_login_shell", lambda: service_main.LoginCapture())
    monkeypatch.setattr(service_main.shutil, "which", lambda name, path=None: f"/usr/bin/{name}")
    out = io.StringIO()
    assert service_main.check("com.example.Check", out=out) == 0
    return out.getvalue().splitlines()


def test_check_says_whether_it_starts_at_boot_and_what_it_resumes(runtime, monkeypatch, state_file):
    monkeypatch.setattr(service_main, "lingering", lambda: True)
    monkeypatch.setattr(service_main, "autostart_line", lambda app_id: f"what {app_id} does")
    lines = _check_lines(monkeypatch)
    assert lines[1:4] == [
        "lingering:    on", "start at boot: what com.example.Check does", "resume:       reopen",
    ]
    assert not state_file.parent.exists()  # read, and nothing made


@pytest.mark.parametrize("stored, said", [
    ('{"settings": {"resume_interrupted_sessions": "off"}}', "off"),
    ('{"settings": {"resume_interrupted_sessions": "continue"}}', "continue"),
    ('{"settings": {"resume_interrupted_sessions": ["off"]}}', "reopen"),
    ('{"settings": {}}', "reopen"),
    ('{"settings": 4}', "reopen"),
    ("[]", "reopen"),
    ("{", "reopen"),
])
def test_check_reads_the_setting_and_leaves_the_file_alone(runtime, monkeypatch, state_file, stored, said):
    state_file.parent.mkdir()
    state_file.write_text(stored)
    assert f"resume:       {said}" in _check_lines(monkeypatch)
    assert state_file.read_text() == stored and list(state_file.parent.iterdir()) == [state_file]


@pytest.mark.parametrize("answer, status", [
    (lambda app_id: ("login", ""), "login"),
    (lambda app_id: ("", "no systemctl"), None),
    (lambda app_id: 1 / 0, None),
])
def test_the_service_asks_once_off_the_main_loop(monkeypatch, answer, status):
    from gi.repository import GLib

    asked = []

    def ask(app_id):
        asked.append((app_id, threading.current_thread() is threading.main_thread()))
        return answer(app_id)

    monkeypatch.setattr(service_main, "autostart", ask)
    service = service_main.Service.__new__(service_main.Service)
    service.app_id, service.core = "com.example.Ask", SimpleNamespace(autostart=None)
    service._ask_autostart()
    for thread in [t for t in threading.enumerate() if t.name == "autostart"]:
        thread.join(5)
    assert service.core.autostart is None  # not from the thread
    context = GLib.MainContext.default()
    while context.pending():
        context.iteration(False)
    assert service.core.autostart == status and asked == [("com.example.Ask", False)]


def test_the_linger_user_is_the_uid_s_name_or_the_shell_variable(monkeypatch):
    class _Entry:
        pw_name = "bob"

    monkeypatch.setattr(service_main.pwd, "getpwuid", lambda uid: _Entry())
    assert service_main.linger_user() == "bob"

    def _missing(uid):
        raise KeyError(uid)

    monkeypatch.setattr(service_main.pwd, "getpwuid", _missing)
    assert service_main.linger_user() == "$USER"


def test_parse_args_defaults_the_app_id_from_the_environment(monkeypatch):
    monkeypatch.setenv("COLLINS_APP_ID", "com.example.Env")
    assert service_main.parse_args([]).app_id == "com.example.Env"
    assert service_main.parse_args(["--app-id", "x", "--check"]).check is True
    monkeypatch.delenv("COLLINS_APP_ID")
    assert service_main.parse_args([]).app_id == "com.episode6.Collins"


def test_the_descriptor_limit_is_raised_to_the_hard_limit_at_most_the_ceiling(monkeypatch):
    """Nit 1 of the 2026-10-18 review of PR 613: two descriptors per level
    of a tree copy against systemd's 1024 soft limit. The soft limit goes
    up to the hard one (at most the ceiling), never down, and a refused
    `setrlimit` is None, not a crash."""
    import resource

    calls: list[tuple[int, int]] = []

    def getrlimit(which):
        return (1024, 524288)

    def setrlimit(which, limits):
        calls.append(limits)

    monkeypatch.setattr(resource, "getrlimit", getrlimit)
    monkeypatch.setattr(resource, "setrlimit", setrlimit)
    assert service_main.raise_descriptor_limit() == 65536 and calls == [(65536, 524288)]
    calls.clear()
    monkeypatch.setattr(resource, "getrlimit", lambda which: (1024, 4096))
    assert service_main.raise_descriptor_limit() == 4096 and calls == [(4096, 4096)]
    calls.clear()
    monkeypatch.setattr(resource, "getrlimit", lambda which: (100000, 524288))
    assert service_main.raise_descriptor_limit() == 100000 and calls == []  # never lowered
    monkeypatch.setattr(resource, "getrlimit", lambda which: (1024, resource.RLIM_INFINITY))
    assert service_main.raise_descriptor_limit() == 65536 and calls == [(65536, resource.RLIM_INFINITY)]
    calls.clear()

    def refuse(which, limits):
        raise ValueError("not allowed")

    monkeypatch.setattr(resource, "getrlimit", lambda which: (1024, 524288))
    monkeypatch.setattr(resource, "setrlimit", refuse)
    assert service_main.raise_descriptor_limit() is None


def test_the_entry_point_is_registered():
    from pathlib import Path

    import tomllib

    root = Path(__file__).resolve().parent.parent
    scripts = tomllib.loads((root / "pyproject.toml").read_text())["project"]["scripts"]
    assert scripts["collins-service"] == "collins.service.main:main"
    assert subprocess.run  # the module is importable with its subprocess use


def test_the_socket_path_stays_under_the_kernels_bound(tmp_path, monkeypatch):
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", "/tmp/s")  # short enough: the state directory it is
    short = api_server.socket_path("com.example.Short")
    assert short == "/tmp/s/collins/com.example.Short/api.sock"
    deep = tmp_path / ("deep" * 20)
    monkeypatch.setenv("XDG_STATE_HOME", str(deep))
    long = api_server.socket_path("com.episode6.Collins.E2E.rcollinssandboxpolicyab12cd34ef")
    assert len(long.encode()) <= api_server.SOCKET_PATH_MAX
    assert not long.startswith(str(deep))
    assert long.endswith("/api.sock")
    # The same id resolves to the same place every time.
    assert api_server.socket_path("com.episode6.Collins.E2E.rcollinssandboxpolicyab12cd34ef") == long


# -- the lock, the probe before any side effect, start to SIGTERM ---------------


def test_the_lock_is_held_once(runtime):
    fd = service_main.take_lock("com.example.Lock")
    try:
        with pytest.raises(OSError) as second:
            service_main.take_lock("com.example.Lock")
        assert second.value.errno == errno.EADDRINUSE
    finally:
        os.close(fd)
    os.close(service_main.take_lock("com.example.Lock"))  # free again once released


def test_a_live_socket_stops_the_service_before_any_side_effect(runtime, tmp_path, monkeypatch):
    app_id = "com.example.Probe2"
    path = api_server.socket_path(app_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    listener = _live_socket(path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    try:
        with pytest.raises(OSError) as raised:
            service_main.Service(app_id)
        assert raised.value.errno == errno.EADDRINUSE
    finally:
        listener.close()
    assert not (tmp_path / "config").exists()  # no state file was written


def test_main_exits_zero_only_for_already_running(runtime, monkeypatch, capsys):
    app_id = "com.example.Exit"
    path = api_server.socket_path(app_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    listener = _live_socket(path)
    try:
        assert service_main.main(["--app-id", app_id]) == 0
    finally:
        listener.close()
    assert path in capsys.readouterr().out

    class Broken(service_main.Service):
        def __init__(self, app_id):
            raise OSError(errno.ENAMETOOLONG, "too long")

    monkeypatch.setattr(service_main, "Service", Broken)
    assert service_main.main(["--app-id", "com.example.Broken"]) == 1


# -- what a start finds of the keeper ---------------------------------------------------


class _Keeper:
    """A `KeeperClient` as far as its identity goes: this process."""

    pid = os.getpid()


def _word(monkeypatch, app_id, *, answers, starts=True, before=None, pid_file=None):
    """`find_keeper_at_start`'s word where a keeper is *answers* already, or
    is started if one *starts*."""
    path = api_server.keeper_socket_path(app_id)
    beside = os.path.join(os.path.dirname(path), service_main.keeper_mod.PID_NAME)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if pid_file is not None:
        with open(beside, "w") as fh:
            fh.write(str(pid_file))
    elif os.path.exists(beside):
        os.unlink(beside)
    started = []

    def connect(asked, wait_s=0.0):
        assert asked == path
        return _Keeper() if answers or (started and starts) else None

    def start(app_id, path):
        started.append(path)
        with open(beside, "w") as fh:  # the new one's own, whatever was there
            fh.write(str(os.getpid()))
        return "spawned" if starts else None

    monkeypatch.delenv("COLLINS_KEEPER", raising=False)
    monkeypatch.setattr(service_main, "connect_keeper", connect)
    monkeypatch.setattr(service_main, "start_keeper_process", start)
    client, word = service_main.find_keeper_at_start(app_id, before, service_main.find_or_start_keeper)
    assert (client is None) == (word == "none") and bool(started) == (not answers)
    return word


def test_the_keepers_word_at_a_start(runtime, monkeypatch):
    app_id = "com.example.Word"
    mine = [os.getpid(), service_main.keeper_mod.pid_start(os.getpid())]
    gone = subprocess.Popen(["true"])
    gone.wait()
    assert _word(monkeypatch, app_id, answers=True, before=mine) == "same"
    assert _word(monkeypatch, app_id, answers=True, before=[mine[0], mine[1] - 1]) == "replaced"
    assert _word(monkeypatch, app_id, answers=True, before=None) == "replaced"
    # One that was killed leaves its pid file, naming nothing or, by now,
    # some process that is no keeper.
    assert _word(monkeypatch, app_id, answers=False, before=mine, pid_file=gone.pid) == "started-stale"
    assert _word(monkeypatch, app_id, answers=False, before=mine, pid_file=os.getpid()) == "started-stale"
    assert _word(monkeypatch, app_id, answers=False, before=mine) == "started-clean"
    assert _word(monkeypatch, app_id, answers=False, starts=False, before=mine) == "none"


def test_a_service_that_wants_no_keeper_has_no_word(runtime, monkeypatch):
    monkeypatch.setenv("COLLINS_KEEPER", "none")
    find = service_main.find_or_start_keeper
    assert service_main.find_keeper_at_start("com.example.None", [1, 2], find) == (None, "none")


def test_the_stop_is_recorded_before_anything_else_of_it():
    """The machine may be going down: what is recorded late may never be."""
    said = []

    class Core:
        def __getattr__(self, name):
            return lambda *a, **k: said.append(name)

    service = service_main.Service.__new__(service_main.Service)
    service.core, service.stopping, service.notify_socket = Core(), False, ""
    service.server = SimpleNamespace(
        stop_accepting=lambda: said.append("server"), stop=lambda: said.append("server")
    )
    service._stopped = lambda: None
    service.stop()
    assert said[:2] == ["record_stopping", "stop_resume"] and "stop_web" in said
    service.stop()
    assert said.count("record_stopping") == 1


def test_start_sigterm_records_resume_and_removes_the_socket(tmp_path):
    import shutil
    import signal

    from liveservice import LiveService

    live = LiveService(tmp_path, app_id="com.example.Stop")
    try:
        live.start()
        socket_path = live.socket
        proof = api_server.proof_path(live.app_id)
        assert os.path.exists(proof)
        assert live.stop(signal.SIGTERM) == 0
        assert not os.path.exists(socket_path) and not os.path.exists(proof)
        state = live.state()
        assert state.get("resume_on_start", []) == [] and "service_id" in state
    finally:
        live.stop()
        shutil.rmtree(live.runtime, ignore_errors=True)


def test_a_starting_service_asks_the_cli_for_its_help(tmp_path):
    """On a thread of its own, the CLI taking longer than the start waits."""
    import shutil
    import time

    from liveservice import LiveService

    live = LiveService(tmp_path, app_id="com.example.Ahead")
    programs, asked = tmp_path / "bin", tmp_path / "asked"
    programs.mkdir()
    (programs / "claude").write_text(
        f'#!/bin/sh\necho "$*" >> {asked}\n[ "$1" = --help ] && exec sleep 30\necho "[]"\n'
    )
    (programs / "claude").chmod(0o755)
    live.env["PATH"] = f"{programs}:{live.env['PATH']}"
    try:
        live.start()
        deadline = time.monotonic() + 10
        while "--help" not in (asked.read_text() if asked.exists() else ""):
            assert time.monotonic() < deadline
            time.sleep(0.05)
    finally:
        live.stop()
        shutil.rmtree(live.runtime, ignore_errors=True)


def test_a_sigterm_as_soon_as_the_socket_answers_runs_the_stop_sequence(tmp_path):
    """The socket and the proof are how anyone finds a service, so its
    SIGTERM handling is in place before either exists. The service is held
    just after `listen`, before its main loop, for the signal to land in
    the gap every start has (some 100 microseconds, when the handlers came
    after `listen`: a full suite's run hit it, exit -15)."""
    import shutil
    import signal
    import subprocess
    import sys
    import time

    from liveservice import LiveService

    held = (
        "import sys, time\n"
        "from collins.api import server\n"
        "from collins.service import main\n"
        "listen = server.ApiServer.listen\n"
        "def held(self):\n"
        "    path = listen(self)\n"
        "    time.sleep(1.0)\n"
        "    return path\n"
        "server.ApiServer.listen = held\n"
        "sys.exit(main.main(sys.argv[1:]))\n"
    )
    live = LiveService(tmp_path, app_id="com.example.StopEarly")
    try:
        live.proc = subprocess.Popen(
            [sys.executable, "-c", held, "--app-id", live.app_id],
            env=live.env, cwd=live.env["PYTHONPATH"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )  # fmt: skip
        socket_path = live.socket
        proof = api_server.proof_path(live.app_id)
        deadline = time.monotonic() + 20
        while not os.path.exists(proof):
            assert live.proc.poll() is None and time.monotonic() < deadline
            time.sleep(0.005)
        assert api_server.probe_socket(socket_path) == "live"
        assert live.stop(signal.SIGTERM) == 0
        assert not os.path.exists(socket_path) and not os.path.exists(proof)
    finally:
        live.stop()
        shutil.rmtree(live.runtime, ignore_errors=True)


def test_a_second_service_exits_zero_on_the_lock(tmp_path):
    import shutil
    import subprocess
    import sys

    from liveservice import LiveService

    live = LiveService(tmp_path, app_id="com.example.Second")
    try:
        live.start()
        second = subprocess.run(
            [sys.executable, "-m", "collins.service.main", "--app-id", live.app_id],
            env=live.env, cwd=live.env["PYTHONPATH"], capture_output=True, text=True, timeout=30,
        )
        assert second.returncode == 0 and second.stdout.strip() == live.socket
        assert live.proc.poll() is None  # the first is untouched
    finally:
        live.stop()
        shutil.rmtree(live.runtime, ignore_errors=True)


def test_the_short_runtime_dir_hashes_the_whole_directory_and_checks_its_parent(tmp_path, monkeypatch):
    import stat
    import tempfile

    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setenv("TMPDIR", str(tmp_path / "t"))
    (tmp_path / "t").mkdir()
    tempfile.tempdir = None  # re-read TMPDIR
    try:
        app_id = "com.episode6.Collins.E2E.rcollinssandboxpolicyab12cd34ef"
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / ("a" * 90)))
        one = api_server.socket_path(app_id)
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / ("b" * 90)))
        two = api_server.socket_path(app_id)
        assert one != two  # one app id, two runtime trees: two stand-ins
        parent = os.path.dirname(os.path.dirname(one))
        assert stat.S_IMODE(os.lstat(parent).st_mode) == 0o700
        # A parent somebody else could have made: refused, never used.
        os.chmod(parent, 0o775)
        with pytest.raises(OSError):
            api_server.socket_path(app_id)
    finally:
        tempfile.tempdir = None


def test_check_names_what_the_shell_rounds_found(runtime, monkeypatch):
    monkeypatch.setattr(service_main, "lingering", lambda: True)
    monkeypatch.setattr(
        service_main.shutil, "which", lambda name, path=None: f"/usr/bin/{name}" if name == "claude" else None
    )
    own = "the service runs on its own environment"
    handed = "login profile read; the interactive rc handed the shell on \u2014 exec zsh, tmux?"
    seen = "so a PATH set only there is not seen: put it in ~/.profile or ~/.zprofile"
    cases = [
        (dict(login=True, interactive=True, started=True), "login profile and interactive rc read"),
        (dict(login=True, started=True), f"{handed} \u2014 {seen}"),
        (
            dict(login=True, started=True, timed_out=True),
            f"{handed}, or did not answer within 5 s \u2014 {seen}",
        ),
        (dict(interactive=True, started=True), "interactive rc read; the login profile did not answer"),
        (dict(started=True, timed_out=True), f"no answer within 5 s: {own}"),
        (dict(timed_out=True), f"no answer within 5 s: {own}"),
        (
            dict(error="No such file or directory"),
            f"/usr/bin/zsh could not be run: No such file or directory; {own}",
        ),
        (dict(started=True), f"no PATH read from either round; {own}"),
    ]
    for flags, wording in cases:
        monkeypatch.setattr(
            service_main,
            "capture_login_shell",
            lambda flags=flags: service_main.LoginCapture(shell="/usr/bin/zsh", **flags),
        )
        out = io.StringIO()
        assert service_main.check("com.example.Check", out=out) == 0  # not counted in `missing`
        lines = out.getvalue().splitlines()
        assert lines[lines.index(next(x for x in lines if x.startswith("socket:"))) + 1] == (
            f"shell:        /usr/bin/zsh ({wording})"
        )


def test_the_capture_says_why_nothing_answered(tmp_path):
    missing = service_main.capture_login_shell(str(tmp_path / "no-such-shell"))
    assert not missing.started and not missing.timed_out
    assert missing.error == "No such file or directory" and missing.shell == str(tmp_path / "no-such-shell")
    greeter = _fake_shell(tmp_path, "greeter4", "printf 'hello\\n'\n")
    quiet = service_main.capture_login_shell(greeter)
    assert quiet.started and not quiet.timed_out and quiet.error == ""
    slow = _fake_shell(tmp_path, "slow3", "exec sleep 10\n")
    late = service_main.capture_login_shell(slow, timeout=0.5)
    assert late.started and late.timed_out
    body = 'case "$1" in -lic) exec sleep 10;; *) printf "PATH=/l\\0";; esac\n'
    fast = _fake_shell(tmp_path, "fast3", body)
    assert service_main.capture_login_shell(fast, timeout=0.5).timed_out


# -- --install-server-units, and --check's units line ----------------------------------


def test_the_unit_options_parse_and_exclude_each_other():
    assert service_main.parse_args(["--install-server-units"]).install_server_units
    assert service_main.parse_args(["--uninstall-server-units"]).uninstall_server_units
    with pytest.raises(SystemExit):
        service_main.parse_args(["--install-server-units", "--uninstall-server-units"])


def _quiet_box(monkeypatch, written, *, loaded=None, shadowed=None, live=False, active=None):
    """`install_server_units`' surroundings, none of them this machine's."""
    monkeypatch.setattr(service_main.units, "install_server_units", lambda: written)
    monkeypatch.setattr(service_main.units, "find_unit", lambda unit: loaded or written[0])
    monkeypatch.setattr(service_main.units, "shadowed", lambda unit: shadowed)
    monkeypatch.setattr(service_main.api_server, "probe_socket", lambda path: "live" if live else "none")
    monkeypatch.setattr(service_main.units, "is_active", lambda unit=None: active)


def test_install_server_units_says_what_it_wrote(monkeypatch, tmp_path):
    _quiet_box(monkeypatch, [tmp_path / "a.service"])
    out, err = io.StringIO(), io.StringIO()
    assert service_main.install_server_units(service_main.APP_ID, out=out, err=err) == 0
    assert f"Installed: {tmp_path / 'a.service'}" in out.getvalue()
    assert "Nothing is enabled" in out.getvalue() and err.getvalue() == ""
    # Another app id's service is never the unit's: say so.
    out, err = io.StringIO(), io.StringIO()
    assert service_main.install_server_units("com.example.Other", out=out, err=err) == 0
    assert "the units start the default app id" in err.getvalue()


def test_install_server_units_fails_with_the_reason(monkeypatch):
    def refuse():
        raise FileNotFoundError("no installed collins-service to point collins-service.service at")

    monkeypatch.setattr(service_main.units, "install_server_units", refuse)
    err = io.StringIO()
    assert service_main.install_server_units(service_main.APP_ID, out=io.StringIO(), err=err) == 1
    assert "could not install the units: no installed collins-service" in err.getvalue()


def test_uninstall_server_units_names_a_package_unit_it_left(monkeypatch, tmp_path):
    package = tmp_path / "collins-service.service"
    monkeypatch.setattr(service_main.units, "uninstall_server_units", lambda: [])
    monkeypatch.setattr(service_main.units, "find_unit", lambda unit: package)
    out = io.StringIO()
    assert service_main.uninstall_server_units(out=out, err=io.StringIO()) == 0
    assert "No units under" in out.getvalue()
    assert f"{package} is still installed (not written by this command" in out.getvalue()


def test_check_notes_no_units_and_still_passes(runtime, monkeypatch, tmp_path):
    monkeypatch.setattr(service_main.units, "unit_search_dirs", lambda: [tmp_path / "units"])
    monkeypatch.setattr(service_main, "lingering", lambda: True)
    monkeypatch.setattr(service_main, "capture_login_shell", lambda: service_main.LoginCapture())
    monkeypatch.setattr(service_main.shutil, "which", lambda name, path=None: f"/usr/bin/{name}")
    out = io.StringIO()
    assert service_main.check("com.example.Check", out=out) == 0
    line = next(x for x in out.getvalue().splitlines() if x.startswith("units:"))
    assert line.startswith("units:        none installed (") and "--install-server-units" in line


def test_check_asks_the_running_service_about_the_web_interface(tmp_path):
    from liveservice import LiveService

    live = LiveService(tmp_path, app_id="com.example.WebLine")
    assert service_main.web_verdict(live.socket) == "the service is not running"
    try:
        live.start()
        assert service_main.web_verdict(live.socket) == "off"
    finally:
        live.stop()


def test_main_dispatches_the_unit_options_ahead_of_the_others(monkeypatch):
    calls = []
    monkeypatch.setattr(
        service_main, "install_server_units", lambda app_id: calls.append(("in", app_id)) or 0
    )
    monkeypatch.setattr(service_main, "uninstall_server_units", lambda: calls.append(("un",)) or 0)
    monkeypatch.setattr(service_main, "check", lambda app_id: calls.append(("check",)) or 1)
    monkeypatch.setattr(service_main, "print_socket", lambda app_id: calls.append(("socket",)) or 1)
    monkeypatch.setattr(service_main, "Service", None)  # never reached
    assert service_main.main(["--install-server-units", "--check", "--app-id", "com.example.X"]) == 0
    assert service_main.main(["--uninstall-server-units", "--print-socket"]) == 0
    assert calls == [("in", "com.example.X"), ("un",)]


def _installed(monkeypatch, tmp_path, *, live, active, shadowed=None, loaded=None):
    written = [tmp_path / "a.service"]
    _quiet_box(monkeypatch, written, loaded=loaded, shadowed=shadowed, live=live, active=active)
    err = io.StringIO()
    assert service_main.install_server_units(service_main.APP_ID, out=io.StringIO(), err=err) == 0
    return err.getvalue()


def test_install_server_units_warns_of_a_service_running_outside_systemd(monkeypatch, tmp_path):
    # A window spawned it before the unit existed: it holds the lock, and a
    # unit start would exit 0 at once.
    assert "already running outside systemd" in _installed(monkeypatch, tmp_path, live=True, active=False)
    # The unit's own service, or none at all, or no systemctl to ask: quiet.
    assert _installed(monkeypatch, tmp_path, live=True, active=True) == ""
    assert _installed(monkeypatch, tmp_path, live=False, active=False) == ""
    assert _installed(monkeypatch, tmp_path, live=True, active=None) == ""


def test_install_server_units_says_it_shadows_a_package_s_unit(monkeypatch, tmp_path):
    package = tmp_path / "usr" / "collins-service.service"
    err = _installed(monkeypatch, tmp_path, live=False, active=None, shadowed=package)
    assert f"loaded ahead of {package}" in err and "--uninstall-server-units goes back to it" in err


def test_install_server_units_says_when_a_higher_unit_wins(monkeypatch, tmp_path):
    # The user's own copy under ~/.config (or a mask there) is what systemd loads.
    config = tmp_path / "config" / "collins-service.service"
    err = _installed(monkeypatch, tmp_path, live=False, active=None, loaded=config)
    assert f"systemd loads {config} ahead of these" in err


# -- --web-pair --------------------------------------------------------------------------------

_WEB = {
    "enabled": True,
    "listening": True,
    "url": "https://192.168.1.20:7443/",
    "problem": "",
    "cert_sha256": ":".join(["AB"] * 32),
}
_PAIR = {
    "code": "7K3M-9QXV",
    "url": "https://192.168.1.20:7443/pair?code=7K3M-9QXV",
    "expires": 1.0,
    "paused": 0,
}


class _FakeLink:
    """A `SocketLink` whose service answers *statuses* in turn, then a code."""

    families = frozenset({"web"})

    def __init__(self, *statuses):
        self.statuses = list(statuses)
        self.asked = []
        self.shut = False

    def __call__(self, path, device):
        self.device = device
        return self

    def connect(self, timeout):
        pass

    def call(self, message):
        self.asked.append(message["t"])
        if message["t"] == "web.pair":
            return {**_PAIR, "qr": service_main.qrrender.matrix(_PAIR["url"])}
        if message["t"] == "web.revoke":
            self.revoked = message["device"]
            return {"revoked": 2}
        return self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]

    def shutdown(self):
        self.shut = True


@pytest.fixture
def web_pair(monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setattr(service_main, "print_socket", lambda app_id, out: 0)

    def run(link, out=None, wait_s=5.0):
        monkeypatch.setattr(service_main.api_client, "SocketLink", link)
        out, err = out or io.StringIO(), io.StringIO()
        code = service_main.web_pair("com.example.Pair", out=out, err=err, wait_s=wait_s)
        assert link.shut
        return code, out.getvalue(), err.getvalue()

    return run


class _Terminal(io.StringIO):
    def isatty(self):
        return True


def test_web_pair_prints_the_same_with_and_without_a_terminal(web_pair, monkeypatch):
    link = _FakeLink({**_WEB, "listening": False}, _WEB)  # openssl was still at it
    code, text, err = web_pair(link)
    assert (code, err) == (0, "") and link.asked == ["web.status", "web.status", "web.pair"]
    for part in (_PAIR["url"], f"{_PAIR['code']} (good once, for 10 minutes)", _WEB["cert_sha256"]):
        assert part in text
    assert "https://192.168.1.20:7443/cert says" in text
    assert text.endswith(service_main.qrrender.ansi_blocks(service_main.qrrender.matrix(_PAIR["url"])) + "\n")
    assert "\x1b[" in text and "paused" not in text and "replaced" not in text and "problem" not in text
    assert web_pair(_FakeLink(_WEB), out=_Terminal())[1] == text
    monkeypatch.setenv("NO_COLOR", "")
    assert web_pair(_FakeLink(_WEB))[1] == text


def test_web_pair_under_no_color(web_pair, monkeypatch):
    monkeypatch.setenv("NO_COLOR", "1")
    code, text, _err = web_pair(_FakeLink(_WEB))
    matrix = service_main.qrrender.matrix(_PAIR["url"])
    assert code == 0 and "\x1b" not in text
    assert text.endswith(
        service_main.qrrender.half_blocks(matrix, invert=True)
        + "\nDrawn for a dark terminal background. On a light one, type the address and the code.\n"
    )
    assert web_pair(_FakeLink(_WEB), out=_Terminal())[1] == text


@pytest.mark.parametrize("seconds, line", [
    (600, "for 10 more minutes:"), (61, "for 2 more minutes:"), (60, "for 1 more minute:"),
])  # fmt: skip
def test_web_pair_says_what_a_phone_would_run_into(seconds, line):
    status = {**_WEB, "problem": "no-sources", "cert_replaced": 0}
    pair = {**_PAIR, "paused": seconds, "qr": ["1"]}
    text = "\n".join(service_main.pairing_lines(status, pair, plain=True))
    assert f"pairing is paused {line} wrong codes were tried" in text
    assert "it replaced another: every phone has to trust this one" in text
    assert "Refusing everybody: no source is allowed yet" in text


def test_web_pair_with_nothing_listening_exits_1(web_pair, monkeypatch, capsys):
    off = {"enabled": False, "listening": False, "url": "", "problem": ""}
    assert web_pair(_FakeLink(off)) == (1, "", "web interface: off\n")
    taken = {**off, "enabled": True, "problem": "listen", "detail": "in use"}
    code, out, err = web_pair(_FakeLink(taken))
    assert (code, out) == (1, "") and "(in use)" in err
    slow = _FakeLink({**off, "enabled": True})
    assert web_pair(slow, wait_s=0.0) == (1, "", "web interface: starting\n")
    old = _FakeLink(off)
    old.families = frozenset()
    code, out, err = web_pair(old)
    assert (code, out, old.asked) == (1, "", []) and "restart the service" in err

    def lost(_message):
        raise service_main.api_client.ConnectionLost("gone")

    broken = _FakeLink(off)
    broken.call = lost
    assert web_pair(broken)[0] == 1
    monkeypatch.setattr(service_main, "print_socket", lambda app_id, out: 1)
    assert service_main.web_pair("com.example.Pair") == 1


@pytest.mark.parametrize("error, msgid, details, said", [
    ("unknown", "{type}: not served here", {"type": "web.pair"}, "older version: restart the service"),
    ("refused", "x", {"reason": "not-listening", "problem": "listen"}, "just stopped listening"),
    ("refused", "Not {what}", {"what": "today"}, "the service refused: Not today"),
])  # fmt: skip
def test_web_pair_says_why_it_was_refused(web_pair, error, msgid, details, said):
    link = _FakeLink(_WEB)
    ask = link.call

    def call(message):
        if message["t"] == "web.pair":
            raise service_main.apilink.RequestRefused(error, msgid, details)
        return ask(message)

    link.call = call
    code, out, err = web_pair(link)
    assert (code, out) == (1, "") and said in err and "did not answer" not in err


@pytest.fixture
def web_cli(monkeypatch):
    monkeypatch.setattr(service_main, "print_socket", lambda app_id, out: 0)

    def run(link, do, *args):
        monkeypatch.setattr(service_main.api_client, "SocketLink", link)
        out, err = io.StringIO(), io.StringIO()
        code = do("com.example.Web", *args, out=out, err=err)
        assert link.shut
        return code, out.getvalue(), err.getvalue()

    return run


def test_web_devices_lists_them_with_nothing_a_terminal_acts_on(web_cli):
    def device(key, name, seen):
        row = {"id": key, "name": name, "created": 1_700_000_000, "last_seen": seen}
        return {**row, "source": "192.168.1.31"}

    off = {"enabled": False, "listening": False, "url": "", "problem": ""}
    rows = [device("aa", "Old", 1_700_000_000), device("bb", "x\x1b[2J\u202ey'z\u2066\u00ad", 1_700_090_000)]
    code, text, err = web_cli(_FakeLink({**off, "devices": rows}), service_main.web_devices)
    paired = service_main.webstatus.when(1_700_000_000)
    seen = service_main.webstatus.when(1_700_090_000)
    assert (code, err) == (0, "") and text.splitlines() == [
        f"bb  \"x[2Jy'z\"  paired {paired}  last seen {seen}  from 192.168.1.31",
        f"aa  'Old'  paired {paired}  last seen {paired}  from 192.168.1.31",
    ]
    code, text, _err = web_cli(_FakeLink({**off, "devices": []}), service_main.web_devices)
    assert (code, text) == (0, "no phone is paired\n")
    unsaved = _FakeLink({**off, "devices": [], "devices_unsaved": True})
    code, text, _err = web_cli(unsaved, service_main.web_devices)
    assert (code, text) == (0, "no phone is paired\nA revoke is not saved yet\n")


def test_web_unpair(web_cli):
    link = _FakeLink({})
    assert web_cli(link, service_main.web_unpair, "aa") == (0, "unpaired: 2\n", "")
    assert (link.asked, link.revoked) == (["web.revoke"], "aa")

    def nobody(_message):
        raise service_main.apilink.RequestRefused("invalid", "No such device is paired", {})

    link.call = nobody
    code, out, err = web_cli(link, service_main.web_unpair, "aa")
    assert (code, out, err) == (1, "", "collins-service: the service refused: No such device is paired\n")

    def full(_message):
        raise service_main.apilink.RequestRefused("failed", "Out, not saved ({error})", {"error": "full"})

    link.call = full
    code, out, err = web_cli(link, service_main.web_unpair, "aa")
    assert (code, out, err) == (1, "", "collins-service: Out, not saved (full)\n")
    old = _FakeLink({})
    old.families = frozenset()
    code, _out, err = web_cli(old, service_main.web_unpair, "all")
    assert code == 1 and "restart the service" in err and old.asked == []


def test_main_dispatches_the_devices(monkeypatch):
    monkeypatch.setattr(service_main, "web_devices", lambda app_id: 7)
    monkeypatch.setattr(service_main, "web_unpair", lambda app_id, device: (app_id, device))
    assert service_main.main(["--web-devices", "--app-id", "com.example.X"]) == 7
    assert service_main.main(["--web-unpair", "all", "--app-id", "com.example.X"]) == ("com.example.X", "all")


def test_main_dispatches_web_pair(monkeypatch):
    monkeypatch.setattr(service_main, "web_pair", lambda app_id: 7 if app_id == "com.example.X" else 0)
    assert service_main.main(["--web-pair", "--app-id", "com.example.X"]) == 7
