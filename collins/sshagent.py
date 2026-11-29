# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""The ssh agent of the user's logged-in session, found for the service.

A service is often started by something that has no agent to hand on: an
ssh login with no forwarding (the window's ``collins-service
--print-socket`` on a remote box), a systemd unit started before the
desktop imported its variables, a detached spawn. Its ptys then had no
``SSH_AUTH_SOCK`` and every ssh-based git operation inside them failed
with "Permission denied (publickey)" while the same remote worked in the
user's own terminal. This module finds the agent that terminal has.

The candidates, in order (`AgentResolver.candidates`):

1. what the user's shell rc set itself (the login-shell capture's
   ``SSH_AUTH_SOCK`` when it differs from the one the service inherited:
   an explicit choice, a 1Password or KeePassXC agent, say);
2. the systemd user manager's ``SSH_AUTH_SOCK`` (``systemctl --user
   show-environment``), read again at every refresh: where GNOME's gcr
   agent, gnome-keyring, ``ssh-agent.socket`` and a desktop's
   ``dbus-update-activation-environment`` put it, and what a new login
   moves;
3. the one the service inherited;
4. the well-known places under ``$XDG_RUNTIME_DIR`` (``gcr/ssh``,
   ``keyring/ssh``, ``openssh_agent``, ``gnupg/S.gpg-agent.ssh``).

A candidate counts only when it is an absolute path to a socket owned by
this uid that accepts a connection (`usable`): a stale path is never
handed on. Among those the first that holds an identity wins (an agent
with no keys, such as an idle ``ssh-agent.socket`` beside gcr's, is
passed over), else the first usable one, else none: the variable is then
left out and nothing else changes.

Standard library only; nothing here imports GTK or GLib.
"""

from __future__ import annotations

import os
import socket
import stat
import struct
import subprocess
import threading
import time
from collections.abc import Callable, Sequence

VAR = "SSH_AUTH_SOCK"

# What the service process was started with, read once at import (before
# the service sets its own copy): the resolver's third candidate.
INHERITED: str | None = os.environ.get(VAR) or None

# The running service's resolver (`set_current`), what `current_socket`
# and `mask_sockets` answer with; None in any other process.
_current: Callable[[], str | None] | None = None
_masks: Callable[[], tuple[str, ...]] | None = None

CONNECT_TIMEOUT_S = 0.5
# A refresh with nothing moved still probes this often: a choice whose
# agent died and left its socket file behind is found out.
FULL_PROBE_S = 600.0
MANAGER_TIMEOUT_S = 2.0
MAX_PATH = 4096

# The agent protocol (draft-miller-ssh-agent): REQUEST_IDENTITIES and its
# answer.
_REQUEST_IDENTITIES = 11
_IDENTITIES_ANSWER = 12

WELL_KNOWN = ("gcr/ssh", "keyring/ssh", "openssh_agent", "gnupg/S.gpg-agent.ssh")


def owned_socket(path: str | None) -> bool:
    """*path* is an absolute path to a socket of this uid (a symlink to
    one counts, judged by its target). No connection is made."""
    if not path or not isinstance(path, str) or len(path) > MAX_PATH or "\0" in path:
        return False
    if not os.path.isabs(path):
        return False
    try:
        st = os.stat(path)
    except (OSError, ValueError):
        return False
    return stat.S_ISSOCK(st.st_mode) and st.st_uid == os.getuid()


def _connect(path: str, timeout: float) -> socket.socket | None:
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        sock.connect(path)
    except OSError:
        sock.close()
        return None
    return sock


def usable(path: str | None, timeout: float = CONNECT_TIMEOUT_S) -> bool:
    """*path* is a socket of this uid that accepts a connection now."""
    if not owned_socket(path):
        return False
    sock = _connect(path, timeout)
    if sock is None:
        return False
    sock.close()
    return True


def _read_exactly(sock: socket.socket, n: int) -> bytes | None:
    data = b""
    while len(data) < n:
        chunk = sock.recv(n - len(data))
        if not chunk:
            return None
        data += chunk
    return data


def identities(path: str, timeout: float = CONNECT_TIMEOUT_S) -> int | None:
    """How many identities the agent at *path* holds; None when it could
    not be asked or answered in a shape that is no agent's."""
    sock = _connect(path, timeout)
    if sock is None:
        return None
    try:
        sock.sendall(struct.pack(">IB", 1, _REQUEST_IDENTITIES))
        head = _read_exactly(sock, 5)
        if head is None:
            return None
        length, kind = struct.unpack(">IB", head)
        if kind != _IDENTITIES_ANSWER or length < 5:
            return None
        count = _read_exactly(sock, 4)
        return None if count is None else struct.unpack(">I", count)[0]
    except OSError:
        return None
    finally:
        sock.close()


def manager_value(run=subprocess.run, timeout: float = MANAGER_TIMEOUT_S) -> str | None:
    """The systemd user manager's ``SSH_AUTH_SOCK``; None when there is no
    manager, no ``systemctl`` or no such variable."""
    try:
        result = run(
            ["systemctl", "--user", "show-environment"],
            capture_output=True,
            text=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    if getattr(result, "returncode", 1) != 0:
        return None
    prefix = VAR + "="
    for line in (result.stdout or "").splitlines():
        if line.startswith(prefix):
            value = line[len(prefix):]
            # show-environment quotes a value it cannot print bare ($'...');
            # a socket path that needs it is not one to hand on.
            return value if value and not value.startswith("$'") else None
    return None


def choose(
    candidates: Sequence[str | None],
    is_usable: Callable[[str], bool] = usable,
    count: Callable[[str], int | None] = identities,
) -> str | None:
    """The first usable candidate that holds an identity, else the first
    usable one, else None."""
    first = None
    seen: set[str] = set()
    for path in candidates:
        if not path or path in seen:
            continue
        seen.add(path)
        if not is_usable(path):
            continue
        if (count(path) or 0) > 0:
            return path
        if first is None:
            first = path
    return first


def apply(env: dict[str, str], path: str | None) -> dict[str, str]:
    """*env* with ``SSH_AUTH_SOCK`` set to *path*, or taken out when there
    is none (a dead inherited value is not handed on either)."""
    if path:
        env[VAR] = path
    else:
        env.pop(VAR, None)
    return env


def set_current(
    fn: Callable[[], str | None] | None, masks: Callable[[], tuple[str, ...]] | None = None
) -> None:
    """Make *fn* (the service's `AgentResolver.current`) what
    `current_socket` asks, and *masks* (its `masks`) what `mask_sockets`
    asks."""
    global _current, _masks
    _current, _masks = fn, masks


def mask_sockets() -> tuple[str, ...]:
    """Every agent socket a box must not reach unless it is the one shared:
    the resolver's candidates that are sockets of ours, else (no service
    in this process) the inherited value and this process's own."""
    if _masks is not None:
        return _masks()
    return tuple(dict.fromkeys(p for p in (INHERITED, os.environ.get(VAR)) if owned_socket(p)))


def current_socket() -> str | None:
    """The agent the service hands on now: its resolver's, else (no
    service in this process) this process's own ``SSH_AUTH_SOCK`` while
    it is a socket of this uid. What a sandbox shares when its
    ``sandbox_share_ssh`` is on (`sandboxplan.gather_inputs`)."""
    if _current is not None:
        return _current()
    path = os.environ.get(VAR)
    return path if owned_socket(path) else None


class AgentResolver:
    """The agent socket the service hands on, kept current.

    `resolve` looks (blocking: ``systemctl`` and a probe per candidate);
    the service runs it once at start, then only on a daemon thread
    (`refresh`, at every spawn and on a timer). `current` never blocks
    after that first look: the last choice while it is still a socket of
    this uid (a stat), else none, the refresh correcting it for the next
    reader. A refresh probes the candidates only when their list moved,
    the choice went stale or `FULL_PROBE_S` passed, so a socket-activated agent is not woken (and
    no daemon started) every tick; *on_change* hears a moved choice."""

    def __init__(
        self,
        inherited: str | None = INHERITED,
        shell_set: str | None = None,
        runtime_dir: str | None = None,
        manager: Callable[[], str | None] = manager_value,
        is_usable: Callable[[str], bool] = usable,
        count: Callable[[str], int | None] = identities,
    ) -> None:
        self.inherited = inherited or None
        self.shell_set = shell_set if shell_set and shell_set != inherited else None
        self.runtime_dir = runtime_dir if runtime_dir is not None else os.environ.get("XDG_RUNTIME_DIR")
        self._manager = manager
        self._is_usable = is_usable
        self._count = count
        self._lock = threading.Lock()
        self._refreshing = False
        self._resolved = False
        self._looked: list[tuple[str, str]] | None = None
        self._probed_at = 0.0
        self.path: str | None = None
        self.source = ""

    def candidates(self, manager: str | None) -> list[tuple[str, str]]:
        found = [("shell", self.shell_set), ("systemd", manager), ("inherited", self.inherited)]
        if self.runtime_dir and os.path.isabs(self.runtime_dir):
            found += [("runtime dir", os.path.join(self.runtime_dir, rel)) for rel in WELL_KNOWN]
        return [(name, path) for name, path in found if path]

    def _pick(self, pairs: list[tuple[str, str]]) -> str | None:
        # What the user's rc set is their explicit choice: it wins while it
        # answers, keys or not (a locked agent, a hardware key not inserted).
        if self.shell_set and self._is_usable(self.shell_set):
            return self.shell_set
        return choose([p for _, p in pairs], self._is_usable, self._count)

    def resolve(self, only_on_change: bool = False) -> str | None:
        """Look again and keep what was found. *only_on_change*: keep the
        last choice without probing when the candidates are the ones last
        looked at and the choice is still a socket of ours."""
        pairs = self.candidates(self._manager())
        with self._lock:
            kept = self.path
            same = (
                self._resolved
                and pairs == self._looked
                and kept is not None
                and owned_socket(kept)
                and time.monotonic() - self._probed_at < FULL_PROBE_S
            )
        if only_on_change and same:
            return kept
        path = self._pick(pairs)
        with self._lock:
            self.path = path
            self.source = next((name for name, p in pairs if p == path), "") if path else ""
            self._looked = pairs
            self._resolved = True
            self._probed_at = time.monotonic()
        return path

    def current(self) -> str | None:
        with self._lock:
            path, resolved = self.path, self._resolved
        if not resolved:
            return self.resolve()
        if path and owned_socket(path):
            return path
        return None

    def masks(self) -> tuple[str, ...]:
        """Every agent socket last looked at that is a socket of ours: what
        a box masks when a grant would carry one in and it is not the one
        shared (`sandboxplan.build_plan`)."""
        with self._lock:
            pairs = list(self._looked or [])
        seen: list[str] = []
        for _, path in pairs:
            if path not in seen and owned_socket(path):
                seen.append(path)
        return tuple(seen)

    def refresh(
        self, post: Callable[[Callable[[], None]], None], on_change: Callable[[str | None], None]
    ) -> None:
        """Resolve (`only_on_change`) on a daemon thread; *on_change* is
        posted with the new choice when it differs from the last one. One
        refresh at a time."""
        with self._lock:
            if self._refreshing:
                return
            self._refreshing = True
            before = self.path

        def work() -> None:
            try:
                path = self.resolve(only_on_change=True)
            finally:
                with self._lock:
                    self._refreshing = False
            if path != before:
                post(lambda: on_change(path))

        threading.Thread(target=work, name="ssh-agent-refresh", daemon=True).start()
