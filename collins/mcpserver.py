"""The in-app socket service the MCP shim relays session tool calls through.

One `SessionToolService` listens on the per-instance Unix socket named in the
`--mcp-config` file Collins writes (see `mcptools`); every session's shim
(`mcp_shim.py`) connects here. The wire is newline-delimited JSON, framed and
bounded by `mcptools`; the protocol is four ops — a `hello` carrying the
shim's pid (the only session identity there is), then `list`, `call` and
`instructions` round-trips correlated by id.

The service knows no tools and no widgets: it takes injected `list_tools(pid)`
and `dispatch(pid, tool, args)` callables, so the whole connection machinery
is testable headless — CI has Gio/GLib but no GTK stack (tests/conftest.py).
Everything runs on the GLib main loop; Gio's async socket API means no
threads, and per connection the loop is strictly read → reply → read, so a
peer that stops reading its replies stalls only itself, never this process.
A dispatcher that can't answer at once (`mcptools.DeferredResult` — a
`show_image` downloading a URL) just makes that reply late: the connection
goes quiet until it lands, which is the same invariant, held longer.

The socket sits in a user-private directory, but any local process of the
user's can still connect — treat every frame as untrusted input: a peer
whose first line isn't a well-formed hello, or that breaks framing in any
way, is disconnected rather than guessed at. The pid a connection acts as
is load-bearing for authorization (the dispatcher walks /proc ancestry from
it to decide which tab a call may act on), so it is never taken on faith:
it is the peer's kernel-verified pid (SO_PEERCRED), whatever the hello
declared — a shim in a PID namespace can only declare its local pid — and a
peer the kernel won't vouch for is dropped.
Argument validation against the tool schemas is the dispatcher's job
(`mcptools.validate_args`), not ours.
"""

from __future__ import annotations

import errno
import logging
import os
import socket
from collections.abc import Callable

from gi.repository import Gio, GLib

from . import mcptools

log = logging.getLogger(__name__)

# `_reply_for`'s third answer, beside a frame and a drop: the dispatcher took
# the call but hasn't finished it (`mcptools.DeferredResult`), so this
# connection simply goes quiet until it does.
_PENDING = object()


def _result_frame(rid, ok: bool, text: str) -> dict:
    """One call's reply: the success message, or the error string."""
    if ok:
        return {"id": rid, "ok": True, "message": text}
    return {"id": rid, "ok": False, "error": text}


def listen_on(path: str) -> Gio.SocketService:
    """A socket service bound to the Unix socket *path*, its directory made
    (0700) when it is missing. Raises when it can't be bound.

    A leftover socket file is unlinked first when nobody answers on it
    (the residue of a SIGKILL); one that answers is another service's
    for this app id, and starting over it would take its sessions'
    connections away, so that raises instead (the service is a plain
    process since PR-1.12b: nothing keeps two of one id apart but this).
    The reach socket is bound here too (service.reachserver).
    """
    # sun_path is 108 bytes including the NUL. Gio doesn't check: it
    # silently truncates, "listening" on a path no shim will ever dial —
    # the one failure shape the caller couldn't see. Raise instead so
    # startup logs it and skips the feature. Real paths live under
    # $XDG_RUNTIME_DIR and sit far below the limit.
    if len(os.fsencode(path)) > 107:
        raise OSError(f"socket path too long for AF_UNIX: {path}")
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    if os.path.exists(path):
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        probe.settimeout(1.0)
        try:
            probe.connect(path)
        except OSError as exc:
            if exc.errno not in (errno.ECONNREFUSED, errno.ENOENT):
                raise OSError(f"another listener may hold {path}: {exc}") from exc
        else:
            raise OSError(f"another Collins service is listening on {path}")
        finally:
            probe.close()
        try:
            os.unlink(path)
        except OSError:
            pass
    service = Gio.SocketService.new()
    service.add_address(
        Gio.UnixSocketAddress.new(path),
        Gio.SocketType.STREAM,
        Gio.SocketProtocol.DEFAULT,
        None,
    )
    return service


def peer_pid(connection: Gio.SocketConnection) -> int | None:
    """The kernel's answer (SO_PEERCRED) for who holds the other end of
    *connection*, or None when it won't say. A caller drops such a peer:
    this is Linux-only code already (whoever is called with the pid reads
    /proc), so credentials being unavailable means something is wrong, not
    that the peer's own claim should be trusted instead. The pid is in
    this process's PID namespace whatever the peer's (`_greet`)."""
    try:
        return connection.get_socket().get_credentials().get_unix_pid()
    except GLib.Error:
        return None


class _Client:
    """One connected shim: its streams, and the pid its hello declared."""

    def __init__(self, connection: Gio.SocketConnection) -> None:
        self.connection = connection
        self.input = Gio.DataInputStream.new(connection.get_input_stream())
        self.output = connection.get_output_stream()
        self.pid: int | None = None  # set by the hello; None = not greeted yet


class SessionToolService:
    """Owns the listening socket and every live shim connection.

    `list_tools(pid)` returns the MCP tool table to serve the peer at *pid*
    — a sandboxed session is offered a list of its own, and who is asking
    is the kernel's word (`SO_PEERCRED`), as it is for a call;
    `dispatch(pid, tool,
    args)` runs one call and returns `(ok, text)` — the success message or the
    error string — or a `mcptools.DeferredResult` it will resolve with that
    pair later. `instructions(pid)`, when given, is the MCP `instructions`
    text for that peer ("" for none), which its shim asks for once, during
    the CLI's handshake. All are invoked on the GLib main loop.
    """

    def __init__(
        self,
        socket_path: str,
        list_tools: Callable[[int], list],
        dispatch: Callable[[int, str, object], mcptools.ToolResult],
        instructions: Callable[[int], str] | None = None,
    ) -> None:
        self._path = socket_path
        self._list_tools = list_tools
        self._dispatch = dispatch
        self._instructions = instructions
        self._service: Gio.SocketService | None = None
        self._clients: set[_Client] = set()

    def start(self) -> None:
        """Bind the socket (`listen_on`) and start accepting. Raises on
        failure."""
        service = listen_on(self._path)
        service.connect("incoming", self._on_incoming)
        self._service = service

    def stop(self) -> None:
        """Stop accepting, drop every connection, remove the socket file."""
        if self._service is not None:
            self._service.stop()
            self._service.close()
            self._service = None
        for client in list(self._clients):
            self._close(client)
        try:
            os.unlink(self._path)
        except OSError:
            pass

    # -- connection handling -------------------------------------------------

    def _on_incoming(self, _service, connection: Gio.SocketConnection, _source) -> bool:
        # Holding the client in the set is what keeps the connection alive —
        # Gio drops its own reference when this handler returns.
        client = _Client(connection)
        self._clients.add(client)
        self._read_next(client)
        return True

    def _read_next(self, client: _Client) -> None:
        client.input.read_line_async(GLib.PRIORITY_DEFAULT, None, self._on_line, client)

    def _on_line(self, stream: Gio.DataInputStream, result, client: _Client) -> None:
        try:
            line, _length = stream.read_line_finish(result)
        except GLib.Error:
            self._close(client)
            return
        if line is None:  # EOF: the session (or its shim) went away
            self._close(client)
            return
        try:
            message = mcptools.decode_message(line)
        except ValueError:
            self._close(client)
            return
        if client.pid is None:
            self._greet(client, message)
            return
        reply = self._reply_for(client, message)
        if reply is _PENDING:
            return  # a deferred call: _send happens when it resolves
        if reply is None:
            self._close(client)
            return
        self._send(client, reply)

    def _greet(self, client: _Client, message: dict) -> None:
        """The connection's first frame must be a well-formed hello.

        The pid that authorizes a call to act on a specific tab is the peer's
        real pid as the kernel reports it (SO_PEERCRED), never the declared
        one: any local process of the user's can open this socket, so a
        client claiming another process's pid — say, a tab's actual `claude`
        — is bound to itself, not believed. The declared pid still has to be
        shaped like one, but it is allowed to differ: a shim inside a
        sandbox with its own PID namespace (bubblewrap's `--unshare-pid`)
        can only report its namespace-local pid, while SO_PEERCRED is
        translated into Collins' namespace — the two disagree by
        construction, and the kernel's answer is the one the /proc walk in
        the dispatcher needs.
        """
        pid = message.get("pid")
        if (
            message.get("op") != "hello"
            or not isinstance(pid, int)
            or isinstance(pid, bool)
            or pid <= 0
        ):
            self._close(client)
            return
        peer = peer_pid(client.connection)
        if peer is None or peer <= 0:
            self._close(client)
            return
        client.pid = peer
        self._read_next(client)

    def _reply_for(self, client: _Client, message: dict) -> dict | object | None:
        """The reply frame for one request, `_PENDING` when the answer comes
        later, or None for a peer worth dropping."""
        rid = message.get("id")
        if rid is None:
            return None
        op = message.get("op")
        if op == "list":
            return {"id": rid, "ok": True, "tools": self._list_tools(client.pid)}
        if op == "call":
            tool = message.get("tool")
            if not isinstance(tool, str) or not tool:
                return {"id": rid, "ok": False, "error": "Missing tool name"}
            result = self._dispatch(client.pid, tool, message.get("args"))
            if isinstance(result, mcptools.DeferredResult):
                # Nothing is read from this client until the reply goes out,
                # so a slow call stalls its own session and no other.
                result.watch(
                    lambda ok, text: self._send(client, _result_frame(rid, ok, text))
                )
                return _PENDING
            return _result_frame(rid, *result)
        if op == "instructions":
            text: object = ""
            if self._instructions is not None:
                try:
                    text = self._instructions(client.pid)
                except Exception:  # never cost a session its tools over a hint
                    log.exception("session instructions failed")
                    text = ""
            return {"id": rid, "ok": True, "instructions": text if isinstance(text, str) else ""}
        return None

    def _send(self, client: _Client, reply: dict) -> None:
        if client not in self._clients:
            return  # a deferred reply that outlived its connection
        try:
            data = mcptools.encode_message(reply)
        except ValueError:
            self._close(client)
            return
        client.output.write_all_async(
            data, GLib.PRIORITY_DEFAULT, None, self._on_sent, client
        )

    def _on_sent(self, stream, result, client: _Client) -> None:
        try:
            stream.write_all_finish(result)
        except GLib.Error:
            self._close(client)
            return
        # Only now ask for the next request: read → reply → read is what lets
        # a peer that floods requests without reading replies stall itself
        # instead of queueing unbounded work here.
        self._read_next(client)

    def _close(self, client: _Client) -> None:
        if client not in self._clients:
            return  # an async callback racing a stop(); already closed
        self._clients.discard(client)
        try:
            client.connection.close(None)
        except GLib.Error:
            pass
