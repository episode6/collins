"""The browser opener sessions' shells run (collins/browser_shim.py) and the
scripts and environment that put it there (mcptools.write_browser_bin,
browser_environment)."""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import threading

import pytest

from collins import browser_shim, mcptools


class FakeCollins:
    """The MCP socket's side of one connection: reads the hello and the
    call, answers *reply*, records what it read."""

    def __init__(self, path, reply):
        self.path = str(path)
        self.reply = reply
        self.frames = []
        self._server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self._server.bind(self.path)
        self._server.listen(1)
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self):
        conn, _ = self._server.accept()
        with conn, conn.makefile("rb") as reader:
            for line in reader:
                frame = json.loads(line)
                self.frames.append(frame)
                if frame.get("op") == "call":
                    conn.sendall(json.dumps(dict(self.reply, id=frame["id"])).encode() + b"\n")
                    return

    def close(self):
        self._thread.join(5)
        self._server.close()


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://github.com/episode6/collins/pull/1", True),
        ("http://example.com", True),
        ("HTTPS://Example.com/", True),
        ("http://localhost:5173/", False),
        ("http://app.localhost/", False),
        ("http://127.0.0.1:8080/callback", False),
        ("http://[::1]:9/", False),
        ("http://0.0.0.0:3000/", False),
        ("http://[::]:3000/", False),
        ("http://ip6-localhost/", False),
        ("http://[::ffff:127.0.0.1]:8000/", False),
        # An OAuth page whose callback listens on this machine stays here.
        (
            "https://claude.ai/oauth/authorize?client_id=x"
            "&redirect_uri=http%3A%2F%2Flocalhost%3A54545%2Fcallback",
            False,
        ),
        ("https://github.com/login/oauth?callback=http://127.0.0.1:9/cb", False),
        ("https://example.com/search?q=localhost&next=https://example.com/", True),
        ("file:///etc/passwd", False),
        ("mailto:a@example.com", False),
        ("/home/me/report.pdf", False),
        ("https://", False),
        ("http://[bad", False),
    ],
)
def test_only_a_non_loopback_web_address_is_redirected(url, expected):
    assert browser_shim.redirectable(url) is expected


def test_the_environment_round_trips_through_the_fallback():
    original = {"PATH": "/usr/local/bin:/usr/bin", "BROWSER": "firefox", "HOME": "/home/me"}
    redirected = mcptools.browser_environment(original, "/data/collins/browser-bin")
    assert redirected["PATH"] == "/data/collins/browser-bin:/usr/local/bin:/usr/bin"
    assert redirected["BROWSER"] == "/data/collins/browser-bin/collins-open-url"
    # Applied twice (a shell started from a redirected shell), nothing doubles.
    again = mcptools.browser_environment(redirected, "/data/collins/browser-bin")
    assert again == redirected
    back = browser_shim.fallback_environment(redirected)
    assert back.pop(browser_shim.REDIRECTED_ENV) == "1"
    assert back == original


def _opener_dir(path):
    path.mkdir()
    (path / "collins-open-url").write_text("#!/bin/sh\n")
    (path / "xdg-open").write_text("#!/bin/sh\n")
    return str(path)


def test_a_service_started_from_a_redirected_shell_never_falls_back_to_an_opener(tmp_path):
    """The review of PR 674: one instance's service started from another's
    redirected shell. Its redirect replaces the outer one, and the fallback
    finds neither's xdg-open nor either's BROWSER."""
    outer, inner = _opener_dir(tmp_path / "outer"), _opener_dir(tmp_path / "inner")
    shell = {"PATH": "/usr/bin", "BROWSER": "firefox"}
    outer_env = mcptools.browser_environment(shell, outer)
    inner_env = mcptools.browser_environment(outer_env, inner)
    assert inner_env["PATH"] == f"{inner}:/usr/bin"
    assert inner_env["COLLINS_BROWSER_FALLBACK"] == "firefox"
    back = browser_shim.fallback_environment(inner_env)
    assert back["PATH"] == "/usr/bin" and back["BROWSER"] == "firefox"
    # Even an environment that kept the outer directory on PATH and its
    # opener as the record (an older build's) falls back past both.
    stacked = dict(inner_env, PATH=f"{inner}:{outer}:/usr/bin")
    stacked["COLLINS_BROWSER_FALLBACK"] = f"{outer}/collins-open-url"
    back = browser_shim.fallback_environment(stacked)
    assert back["PATH"] == "/usr/bin" and "BROWSER" not in back


def test_a_shell_with_no_browser_falls_back_to_none():
    redirected = mcptools.browser_environment({"PATH": "/usr/bin"}, "/b")
    back = browser_shim.fallback_environment(redirected)
    assert "BROWSER" not in back and back["PATH"] == "/usr/bin"


def _no_exec(monkeypatch, opener="/usr/bin/xdg-open"):
    ran = []

    def execve(path, argv, env):
        ran.append((path, argv, env))
        raise OSError("not in a test")

    monkeypatch.setattr(browser_shim.os, "execve", execve)
    monkeypatch.setattr(browser_shim.shutil, "which", lambda name, path=None: opener)
    return ran


def test_a_url_collins_takes_opens_nothing_here(tmp_path, monkeypatch):
    ran = _no_exec(monkeypatch)
    monkeypatch.delenv(browser_shim.REDIRECTED_ENV, raising=False)
    collins = FakeCollins(tmp_path / "mcp.sock", {"ok": True, "message": "Opened."})
    try:
        assert browser_shim.run(collins.path, ["https://example.com/a"]) == 0
    finally:
        collins.close()
    assert collins.frames[0]["op"] == "hello" and collins.frames[0]["pid"] == os.getpid()
    assert collins.frames[1]["tool"] == "open_in_browser"
    assert collins.frames[1]["args"] == {"url": "https://example.com/a"}
    assert ran == []


def test_a_refusal_falls_back_to_the_real_opener(tmp_path, monkeypatch):
    ran = _no_exec(monkeypatch)
    monkeypatch.delenv(browser_shim.REDIRECTED_ENV, raising=False)
    monkeypatch.setenv(browser_shim.BIN_ENV, "/b")
    monkeypatch.setenv("PATH", "/b:/usr/bin")
    collins = FakeCollins(tmp_path / "mcp.sock", {"ok": False, "error": "switched off"})
    try:
        assert browser_shim.run(collins.path, ["https://example.com/a"]) == 3
    finally:
        collins.close()
    (path, argv, env), = ran
    assert argv == ["/usr/bin/xdg-open", "https://example.com/a"]
    assert env["PATH"] == "/usr/bin" and env[browser_shim.REDIRECTED_ENV] == "1"


@pytest.mark.parametrize(
    "args", [["http://localhost:3000/cb"], ["report.pdf"], ["https://a.example", "https://b.example"], []]
)
def test_what_collins_does_not_take_is_never_asked(tmp_path, monkeypatch, args):
    ran = _no_exec(monkeypatch)
    monkeypatch.delenv(browser_shim.REDIRECTED_ENV, raising=False)
    browser_shim.run(str(tmp_path / "nobody.sock"), args)
    assert [argv[1:] for _p, argv, _e in ran] == [args]


def test_collins_gone_and_no_opener_prints_the_url(tmp_path, monkeypatch, capsys):
    _no_exec(monkeypatch, opener=None)
    monkeypatch.delenv(browser_shim.REDIRECTED_ENV, raising=False)
    assert browser_shim.run(str(tmp_path / "nobody.sock"), ["https://example.com/"]) == 3
    assert "https://example.com/" in capsys.readouterr().err


def test_an_opener_started_by_the_fallback_never_asks_again(tmp_path, monkeypatch):
    ran = _no_exec(monkeypatch)
    monkeypatch.setenv(browser_shim.REDIRECTED_ENV, "1")
    browser_shim.run(str(tmp_path / "nobody.sock"), ["https://example.com/"])
    assert len(ran) == 1


def test_the_written_script_reaches_collins(tmp_path, monkeypatch):
    """End to end: the script write_browser_bin writes, run as a shell
    would (from another directory, with its own environment), calls the
    socket with the URL and exits 0 on the tool's yes."""
    import tempfile

    runtime = tempfile.mkdtemp(prefix="cb", dir="/tmp")  # a socket path fits 107 bytes
    monkeypatch.setenv("XDG_RUNTIME_DIR", runtime)
    app_id = "com.episode6.Collins.Test.Browser"
    bin_dir = mcptools.write_browser_bin(app_id)
    assert bin_dir is not None
    for name in mcptools.BROWSER_SCRIPTS:
        assert os.access(os.path.join(bin_dir, name), os.X_OK)
    with open(os.path.join(bin_dir, "collins-open-url"), encoding="utf-8") as script:
        assert sys.executable in script.read()
    sock_path = mcptools.socket_path(app_id)
    os.makedirs(os.path.dirname(sock_path), exist_ok=True)
    collins = FakeCollins(sock_path, {"ok": True, "message": "Opened."})
    try:
        shell_env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path)}
        env = mcptools.browser_environment(shell_env, bin_dir)
        result = subprocess.run(
            ["xdg-open", "https://example.com/x"],
            env=env,
            cwd=tmp_path,
            capture_output=True,
            timeout=30,
        )
    finally:
        collins.close()
        shutil.rmtree(runtime, ignore_errors=True)
    assert result.returncode == 0, result.stderr
    assert collins.frames[-1]["args"] == {"url": "https://example.com/x"}
