# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""`collins.sshagent`: the logged-in session's ssh agent, found for the
service's ptys and its own git runs, against real Unix sockets."""

import os
import socket
import struct
import subprocess
import threading

import pytest

from collins import sshagent


class FakeAgent:
    """A listening socket answering REQUEST_IDENTITIES with *keys*."""

    def __init__(self, path, keys=1):
        self.path = str(path)
        self.keys = keys
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(self.path)
        self.sock.listen(8)
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                try:
                    if conn.recv(5) == struct.pack(">IB", 1, 11):
                        conn.sendall(struct.pack(">IBI", 5, 12, self.keys))
                except OSError:
                    pass

    def close(self):
        self.sock.close()


@pytest.fixture
def short_dir():
    # A Unix socket path is bounded (~108 bytes); pytest's tmp_path can be
    # longer than that.
    import tempfile

    with tempfile.TemporaryDirectory(prefix="sa", dir="/tmp") as d:
        yield d


def test_usable_wants_a_live_socket_of_ours(short_dir):
    live = FakeAgent(os.path.join(short_dir, "live"))
    assert sshagent.usable(live.path)
    # A socket nobody listens on any more (an agent that died) is stale.
    dead = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    dead_path = os.path.join(short_dir, "dead")
    dead.bind(dead_path)
    dead.close()
    assert sshagent.owned_socket(dead_path)
    assert not sshagent.usable(dead_path)
    plain = os.path.join(short_dir, "file")
    open(plain, "w").close()
    assert not sshagent.usable(plain)
    assert not sshagent.usable(os.path.join(short_dir, "missing"))
    assert not sshagent.usable("relative/sock")
    assert not sshagent.usable("")
    assert not sshagent.usable(None)
    assert not sshagent.usable("/x\0y")
    # A symlink to one is judged by its target (~/.ssh/agent.sock setups).
    link = os.path.join(short_dir, "link")
    os.symlink(live.path, link)
    assert sshagent.usable(link)
    live.close()


def test_identities_asks_the_agent(short_dir):
    two = FakeAgent(os.path.join(short_dir, "two"), keys=2)
    none = FakeAgent(os.path.join(short_dir, "none"), keys=0)
    assert sshagent.identities(two.path) == 2
    assert sshagent.identities(none.path) == 0
    assert sshagent.identities(os.path.join(short_dir, "missing")) is None
    two.close()
    none.close()


def test_choose_prefers_an_agent_with_keys():
    usable = {"/a", "/b", "/c"}
    keys = {"/a": 0, "/b": 3, "/c": 1}
    pick = lambda c: sshagent.choose(c, usable.__contains__, keys.get)  # noqa: E731
    assert pick(["/dead", "/a", "/b", "/c"]) == "/b"
    assert pick(["/a", "/dead"]) == "/a"  # no keys anywhere: the first live one
    assert pick(["/dead", None, ""]) is None
    assert pick([]) is None


def test_manager_value_reads_show_environment():
    def run(out, code=0):
        return lambda *a, **k: subprocess.CompletedProcess(a, code, stdout=out, stderr="")

    text = "HOME=/home/u\nSSH_AUTH_SOCK=/run/user/1000/gcr/ssh\nX=1\n"
    assert sshagent.manager_value(run(text)) == "/run/user/1000/gcr/ssh"
    assert sshagent.manager_value(run("HOME=/home/u\n")) is None
    assert sshagent.manager_value(run(text, code=1)) is None
    assert sshagent.manager_value(run("SSH_AUTH_SOCK=$'/a\\nb'\n")) is None

    def boom(*a, **k):
        raise FileNotFoundError("systemctl")

    assert sshagent.manager_value(boom) is None


def test_the_resolver_order_and_its_sources(short_dir):
    run = os.path.join(short_dir, "run")
    os.makedirs(os.path.join(run, "gcr"))
    gcr = FakeAgent(os.path.join(run, "gcr", "ssh"), keys=1)
    empty = FakeAgent(os.path.join(run, "openssh_agent"), keys=0)
    rc = FakeAgent(os.path.join(short_dir, "rc"), keys=1)
    manager = [empty.path]

    # The service was started over ssh with nothing forwarded: the
    # manager's agent with no keys is passed over for the gcr one.
    resolver = sshagent.AgentResolver(inherited=None, runtime_dir=run, manager=lambda: manager[0])
    assert resolver.resolve() == gcr.path
    assert resolver.source == "runtime dir"
    manager[0] = gcr.path
    assert resolver.resolve() == gcr.path and resolver.source == "systemd"

    # What the rc set itself wins; a value the shell only passed through
    # (the inherited one) is no choice of the rc's.
    chosen = sshagent.AgentResolver(inherited=None, shell_set=rc.path, runtime_dir=run, manager=lambda: None)
    assert chosen.resolve() == rc.path and chosen.source == "shell"
    passed = sshagent.AgentResolver(
        inherited=rc.path, shell_set=rc.path, runtime_dir=run, manager=lambda: None
    )
    assert passed.shell_set is None
    assert passed.resolve() == rc.path and passed.source == "inherited"

    # Nothing live anywhere: none.
    nowhere = os.path.join(short_dir, "nowhere")
    lone = sshagent.AgentResolver(inherited="/gone", runtime_dir=nowhere, manager=lambda: None)
    assert lone.resolve() is None and lone.source == ""
    for agent in (gcr, empty, rc):
        agent.close()


def test_current_keeps_a_live_choice_and_looks_again_when_it_went(short_dir):
    first = FakeAgent(os.path.join(short_dir, "first"))
    looks = []
    target = [first.path]

    def manager():
        looks.append(1)
        return target[0]

    resolver = sshagent.AgentResolver(inherited=None, runtime_dir="", manager=manager)
    assert resolver.current() == first.path
    assert resolver.current() == first.path
    assert len(looks) == 1  # a live choice is not looked for again
    # The agent restarted elsewhere (a new login): the old path is gone.
    # `current` never blocks to look (it runs on the main loop): none
    # until a refresh, which finds the new one.
    first.close()
    os.unlink(first.path)
    second = FakeAgent(os.path.join(short_dir, "second"))
    target[0] = second.path
    assert resolver.current() is None
    assert len(looks) == 1
    assert resolver.resolve(only_on_change=True) == second.path
    assert resolver.current() == second.path
    second.close()


def test_a_refresh_probes_only_when_something_moved(short_dir, monkeypatch):
    agent = FakeAgent(os.path.join(short_dir, "a"))
    target = [agent.path]
    probes = []

    def probe(path):
        probes.append(path)
        return sshagent.usable(path)

    resolver = sshagent.AgentResolver(
        inherited=None, runtime_dir="", manager=lambda: target[0], is_usable=probe
    )
    assert resolver.resolve() == agent.path
    assert len(probes) == 1
    # Same candidates, a live choice: kept with no probe (a socket-activated
    # agent is not woken every tick).
    assert resolver.resolve(only_on_change=True) == agent.path
    assert len(probes) == 1
    # ... until FULL_PROBE_S has passed.
    monkeypatch.setattr(sshagent, "FULL_PROBE_S", 0.0)
    assert resolver.resolve(only_on_change=True) == agent.path
    assert len(probes) == 2
    monkeypatch.setattr(sshagent, "FULL_PROBE_S", 600.0)
    # The manager's value moved: probed again.
    other = FakeAgent(os.path.join(short_dir, "b"))
    target[0] = other.path
    assert resolver.resolve(only_on_change=True) == other.path
    assert len(probes) == 3
    # No choice at all: always probed (a socket may have appeared).
    none = sshagent.AgentResolver(inherited=None, runtime_dir="", manager=lambda: None, is_usable=probe)
    none.resolve()
    assert none.resolve(only_on_change=True) is None
    agent.close()
    other.close()


def test_the_rcs_choice_wins_while_it_answers(short_dir):
    keyed = FakeAgent(os.path.join(short_dir, "keyed"), keys=2)
    locked = FakeAgent(os.path.join(short_dir, "locked"), keys=0)
    resolver = sshagent.AgentResolver(
        inherited=None, shell_set=locked.path, runtime_dir="", manager=lambda: keyed.path
    )
    assert resolver.resolve() == locked.path and resolver.source == "shell"
    locked.close()
    os.unlink(locked.path)
    assert resolver.resolve() == keyed.path and resolver.source == "systemd"
    keyed.close()


def test_masks_are_the_live_candidates(short_dir):
    a = FakeAgent(os.path.join(short_dir, "a"))
    b = FakeAgent(os.path.join(short_dir, "b"))
    resolver = sshagent.AgentResolver(inherited=b.path, runtime_dir="", manager=lambda: a.path)
    assert resolver.masks() == ()  # nothing looked at yet
    resolver.resolve()
    assert resolver.masks() == (a.path, b.path)
    b.close()
    os.unlink(b.path)
    assert resolver.masks() == (a.path,)
    a.close()


def test_refresh_posts_only_a_change(short_dir):
    agent = FakeAgent(os.path.join(short_dir, "a"))
    target = [agent.path]
    resolver = sshagent.AgentResolver(inherited=None, runtime_dir="", manager=lambda: target[0])
    posted = []
    done = threading.Event()

    def post(fn):
        fn()
        done.set()

    resolver.refresh(post, posted.append)
    assert done.wait(5)
    assert posted == [agent.path]
    done.clear()
    resolver.refresh(post, posted.append)
    for thread in threading.enumerate():
        if thread.name == "ssh-agent-refresh":
            thread.join(5)
    assert posted == [agent.path] and not done.is_set()
    agent.close()


def test_current_socket_asks_the_services_resolver(short_dir, monkeypatch):
    agent = FakeAgent(os.path.join(short_dir, "a"))
    monkeypatch.setattr(sshagent, "_current", None)
    # No service in this process: its own variable, while it is ours.
    monkeypatch.setenv("SSH_AUTH_SOCK", agent.path)
    assert sshagent.current_socket() == agent.path
    monkeypatch.setenv("SSH_AUTH_SOCK", os.path.join(short_dir, "missing"))
    assert sshagent.current_socket() is None
    monkeypatch.setattr(sshagent, "INHERITED", agent.path)
    assert sshagent.mask_sockets() == (agent.path,)
    sshagent.set_current(lambda: "/from/the/resolver", lambda: ("/m",))
    assert sshagent.current_socket() == "/from/the/resolver"
    assert sshagent.mask_sockets() == ("/m",)
    sshagent.set_current(None)
    agent.close()


def test_the_services_agent_upkeep(monkeypatch):
    """`Service._agent_socket` (every unsandboxed spawn): the resolver's
    current choice, os.environ kept in step for the service's own git and
    gh runs, and a refresh kicked; `_agent_changed` lands a moved choice."""
    import types

    from collins.service import main

    kicked = []
    fake = types.SimpleNamespace(
        agent=types.SimpleNamespace(current=lambda: "/run/user/1000/gcr/ssh"),
        _set_process_agent=main.Service._set_process_agent,
        _refresh_agent=lambda: kicked.append(1),
    )
    monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
    assert main.Service._agent_socket(fake) == "/run/user/1000/gcr/ssh"
    assert os.environ["SSH_AUTH_SOCK"] == "/run/user/1000/gcr/ssh" and kicked == [1]
    main.Service._agent_changed(fake, None)
    assert "SSH_AUTH_SOCK" not in os.environ
    main.Service._agent_changed(fake, "/run/user/1000/keyring/ssh")
    assert os.environ["SSH_AUTH_SOCK"] == "/run/user/1000/keyring/ssh"


def test_apply_sets_or_takes_out():
    assert sshagent.apply({"A": "1"}, "/s") == {"A": "1", "SSH_AUTH_SOCK": "/s"}
    assert sshagent.apply({"SSH_AUTH_SOCK": "/dead"}, None) == {}
