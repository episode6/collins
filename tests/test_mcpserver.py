"""SessionToolService, exercised over a real Unix socket.

The service lives on the GLib main loop, so each test runs the loop on the
main thread (with a hard timeout guard — a hung loop must fail the test, not
pytest) while a raw client speaks the wire protocol from a worker thread,
exactly as a shim would. Only Gio/GLib are touched: CI has those without the
GTK stack (see conftest.py).
"""

import json
import os
import select
import socket
import threading

import pytest
from gi.repository import GLib

from collins import mcptools
from collins.mcpserver import SessionToolService

_TIMEOUT_S = 5


def _default_dispatch(pid, tool, args):
    return True, f"pid={pid} tool={tool} args={json.dumps(args)}"


def run_with_client(tmp_path, client_fn, list_tools=None, dispatch=None, instructions=None):
    """Start a service, run *client_fn(sock_path, service)* in a thread while
    the main loop serves it, and return what it returned."""
    sock_path = str(tmp_path / "mcp.sock")
    service = SessionToolService(
        sock_path,
        list_tools=list_tools or (lambda _pid: mcptools.TOOLS),
        dispatch=dispatch or _default_dispatch,
        instructions=instructions,
    )
    service.start()
    loop = GLib.MainLoop()
    outcome = {}

    def worker():
        try:
            outcome["value"] = client_fn(sock_path, service)
        except BaseException as exc:  # surface client bugs as test failures
            outcome["error"] = exc
        finally:
            GLib.idle_add(loop.quit)

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    guard = GLib.timeout_add_seconds(_TIMEOUT_S, loop.quit)
    loop.run()
    GLib.source_remove(guard)
    service.stop()
    thread.join(timeout=1)
    if "error" in outcome:
        raise outcome["error"]
    assert "value" in outcome, "main loop timed out before the client finished"
    return outcome["value"]


class Client:
    """A shim's-eye view of the socket: blocking line-at-a-time JSON."""

    def __init__(self, sock_path):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(_TIMEOUT_S)
        self.sock.connect(sock_path)
        self.reader = self.sock.makefile("rb")

    def send(self, message: dict) -> None:
        self.sock.sendall(json.dumps(message).encode("utf-8") + b"\n")

    def send_raw(self, data: bytes) -> None:
        self.sock.sendall(data)

    def read(self) -> dict | None:
        """The next reply, or None when the service closed the connection."""
        line = self.reader.readline()
        return json.loads(line) if line else None

    def hello(self, pid: int | None = None) -> None:
        # The service acts on SO_PEERCRED, not the declared pid; an honest
        # hello still carries this process's own pid, as the shim does.
        self.send({"op": "hello", "pid": os.getpid() if pid is None else pid, "v": 1})


# ---- the protocol ------------------------------------------------------------


def test_list_returns_the_injected_tool_table(tmp_path):
    def client(sock_path, _service):
        c = Client(sock_path)
        c.hello()
        c.send({"op": "list", "id": 1})
        return c.read()

    reply = run_with_client(tmp_path, client, list_tools=lambda _pid: [{"name": "t"}])
    assert reply == {"id": 1, "ok": True, "tools": [{"name": "t"}]}


def test_list_is_asked_for_the_peer_the_kernel_names(tmp_path):
    """A sandboxed session is offered a list of its own, so the list is
    asked for by pid — the kernel's, never the one the hello declares."""
    asked = []

    def client(path, _service):
        c = Client(path)
        c.send({"op": "hello", "pid": 1})  # somebody else's
        c.send({"op": "list", "id": 1})
        return c.read()

    def list_tools(pid):
        asked.append(pid)
        return []

    reply = run_with_client(tmp_path, client, list_tools=list_tools)
    assert reply == {"id": 1, "ok": True, "tools": []}
    assert asked == [os.getpid()]


def test_call_reaches_dispatch_with_the_hello_pid(tmp_path):
    seen = {}

    def dispatch(pid, tool, args):
        seen.update(pid=pid, tool=tool, args=args)
        return True, "Renamed."

    def client(sock_path, _service):
        c = Client(sock_path)
        c.hello()
        c.send({"op": "call", "id": 7, "tool": "set_session_title", "args": {"title": "hi"}})
        return c.read()

    reply = run_with_client(tmp_path, client, dispatch=dispatch)
    assert reply == {"id": 7, "ok": True, "message": "Renamed."}
    assert seen == {"pid": os.getpid(), "tool": "set_session_title", "args": {"title": "hi"}}


def test_dispatch_failure_becomes_an_error_reply(tmp_path):
    def dispatch(pid, tool, args):
        return False, "no such session"

    def client(sock_path, _service):
        c = Client(sock_path)
        c.hello()
        c.send({"op": "call", "id": 2, "tool": "set_session_title", "args": {}})
        return c.read()

    reply = run_with_client(tmp_path, client, dispatch=dispatch)
    assert reply == {"id": 2, "ok": False, "error": "no such session"}


def test_requests_are_answered_in_order_on_one_connection(tmp_path):
    def client(sock_path, _service):
        c = Client(sock_path)
        c.hello()
        c.send({"op": "list", "id": 1})
        c.send({"op": "call", "id": 2, "tool": "t", "args": {}})
        return c.read(), c.read()

    first, second = run_with_client(tmp_path, client)
    assert first["id"] == 1
    assert second["id"] == 2


def test_a_deferred_call_is_answered_when_it_resolves(tmp_path):
    """A dispatcher that needs a worker (show_image fetching a URL) hands
    back a promise; the connection stays silent until it lands, then carries
    the same frame a direct answer would have."""
    pending = mcptools.DeferredResult()

    def dispatch(pid, tool, args):
        return pending

    def client(sock_path, _service):
        c = Client(sock_path)
        c.hello()
        c.send({"op": "call", "id": 4, "tool": "show_image", "args": {}})
        # Nothing on the wire yet: the call is still out. Peeked with select
        # rather than a timed read — a timeout leaves the buffered reader
        # unusable for the read that matters.
        assert not select.select([c.sock], [], [], 0.2)[0]
        GLib.idle_add(pending.resolve, True, "Image shown.")
        return c.read()

    reply = run_with_client(tmp_path, client, dispatch=dispatch)
    assert reply == {"id": 4, "ok": True, "message": "Image shown."}


def test_a_deferred_failure_becomes_an_error_reply(tmp_path):
    pending = mcptools.DeferredResult()

    def client(sock_path, _service):
        c = Client(sock_path)
        c.hello()
        c.send({"op": "call", "id": 5, "tool": "show_image", "args": {}})
        GLib.idle_add(pending.resolve, False, "The server answered 404")
        return c.read()

    reply = run_with_client(tmp_path, client, dispatch=lambda *_a: pending)
    assert reply == {"id": 5, "ok": False, "error": "The server answered 404"}


def test_a_deferred_call_survives_the_session_hanging_up(tmp_path):
    """The shim gives a call 15s; a fetch that outlives it comes back to a
    connection that's gone. Resolving must land nowhere, not raise — and the
    service must keep serving everyone else."""
    pending = mcptools.DeferredResult()

    def client(sock_path, _service):
        first = Client(sock_path)
        first.hello()
        first.send({"op": "call", "id": 6, "tool": "show_image", "args": {}})
        first.sock.close()
        # Nothing is being read from that connection while its call is out,
        # so the hangup only surfaces when the late reply is written to it.
        done = threading.Event()

        def answer():
            pending.resolve(True, "Image shown.")
            done.set()
            return GLib.SOURCE_REMOVE

        GLib.timeout_add(50, answer)
        assert done.wait(_TIMEOUT_S)
        second = Client(sock_path)
        second.hello()
        second.send({"op": "list", "id": 7})
        return second.read()

    reply = run_with_client(tmp_path, client, dispatch=lambda *_a: pending)
    assert reply["id"] == 7 and reply["ok"] is True


def test_an_answer_given_right_before_the_stop_still_arrives(tmp_path):
    """`ServiceCore.stop_mcp`: the calls in flight are answered, then the
    socket goes, with no turn of the main loop in between."""
    pending = mcptools.DeferredResult()

    def client(sock_path, service):
        c = Client(sock_path)
        c.hello()
        c.send({"op": "call", "id": 8, "tool": "start_session", "args": {}})
        assert not select.select([c.sock], [], [], 0.2)[0]

        def stop():
            pending.resolve(False, "Collins is stopping.")
            service.stop()

        GLib.idle_add(stop)
        return c.read()

    reply = run_with_client(tmp_path, client, dispatch=lambda *_a: pending)
    assert reply == {"id": 8, "ok": False, "error": "Collins is stopping."}


def test_missing_tool_name_is_an_error_not_a_disconnect(tmp_path):
    def client(sock_path, _service):
        c = Client(sock_path)
        c.hello()
        c.send({"op": "call", "id": 3})
        return c.read()

    reply = run_with_client(tmp_path, client)
    assert reply["ok"] is False
    assert "tool name" in reply["error"]


# ---- untrusted peers ---------------------------------------------------------
#
# The socket is user-private but any local process of the user's can connect;
# a peer that doesn't open with a well-formed hello, or breaks framing, is
# dropped rather than interpreted.


@pytest.mark.parametrize(
    "first_frame",
    [
        {"op": "list", "id": 1},  # skipped the hello entirely
        {"op": "hello"},  # no pid
        {"op": "hello", "pid": "4242"},  # pid must be an int
        {"op": "hello", "pid": True},  # a bool is not a pid
        {"op": "hello", "pid": -1},
        {"op": "hello", "pid": 0},
    ],
)
def test_a_bad_first_frame_closes_the_connection(tmp_path, first_frame):
    def client(sock_path, _service):
        c = Client(sock_path)
        c.send(first_frame)
        return c.read()

    assert run_with_client(tmp_path, client) is None


def test_a_spoofed_hello_pid_is_bound_to_the_real_peer(tmp_path):
    """The pid that authorizes a call is the peer's real pid per SO_PEERCRED
    (the dispatcher walks /proc ancestry from it to a tab), never the
    declared one: a client claiming some other live process's pid (pid 1
    always exists) acts as itself. The declared pid is allowed to differ
    because a shim inside a PID namespace — a bubblewrap sandbox — can only
    report its namespace-local pid, and the kernel translates SO_PEERCRED
    into ours."""
    seen = {}

    def dispatch(pid, tool, args):
        seen["pid"] = pid
        return True, "ok"

    def client(sock_path, _service):
        c = Client(sock_path)
        c.hello(pid=1)
        c.send({"op": "call", "id": 1, "tool": "set_session_title", "args": {}})
        return c.read()

    assert run_with_client(tmp_path, client, dispatch=dispatch)["ok"] is True
    assert seen["pid"] == os.getpid()


def test_an_honest_hello_pid_is_accepted(tmp_path):
    """The counterpart guard: SO_PEERCRED verification must not reject the
    genuine article (the shim always sends its own os.getpid())."""

    def client(sock_path, _service):
        c = Client(sock_path)
        c.hello(pid=os.getpid())
        c.send({"op": "list", "id": 1})
        return c.read()

    assert run_with_client(tmp_path, client)["ok"] is True


def test_malformed_json_closes_the_connection(tmp_path):
    def client(sock_path, _service):
        c = Client(sock_path)
        c.hello()
        c.send_raw(b"{nope\n")
        return c.read()

    assert run_with_client(tmp_path, client) is None


def test_a_request_without_an_id_closes_the_connection(tmp_path):
    def client(sock_path, _service):
        c = Client(sock_path)
        c.hello()
        c.send({"op": "list"})
        return c.read()

    assert run_with_client(tmp_path, client) is None


def test_an_unknown_op_closes_the_connection(tmp_path):
    def client(sock_path, _service):
        c = Client(sock_path)
        c.hello()
        c.send({"op": "shutdown", "id": 1})
        return c.read()

    assert run_with_client(tmp_path, client) is None


def test_an_oversize_line_closes_the_connection(tmp_path):
    def client(sock_path, _service):
        c = Client(sock_path)
        c.hello()
        c.send_raw(b'{"pad": "' + b"x" * mcptools.MAX_LINE + b'"}\n')
        return c.read()

    assert run_with_client(tmp_path, client) is None


# ---- lifecycle ---------------------------------------------------------------


def test_a_second_connection_is_served_after_the_first_closes(tmp_path):
    def client(sock_path, _service):
        first = Client(sock_path)
        first.hello()
        first.sock.close()
        second = Client(sock_path)
        second.hello()
        second.send({"op": "list", "id": 1})
        return second.read()

    assert run_with_client(tmp_path, client)["ok"] is True


def test_concurrent_connections_are_independent(tmp_path):
    def client(sock_path, _service):
        a, b = Client(sock_path), Client(sock_path)
        a.hello()
        b.hello()
        a.send({"op": "call", "id": 1, "tool": "t", "args": {"who": "a"}})
        b.send({"op": "call", "id": 2, "tool": "t", "args": {"who": "b"}})
        return a.read(), b.read()

    ra, rb = run_with_client(tmp_path, client)
    assert ra["id"] == 1 and '"who": "a"' in ra["message"]
    assert rb["id"] == 2 and '"who": "b"' in rb["message"]


def test_stop_closes_established_connections(tmp_path):
    """A fake Collins that keeps old connections serving after 'stopping'
    is what broke the shim's reconnect test in PR 204 — the real service
    must drop live connections, not only the listener."""

    def client(sock_path, service):
        c = Client(sock_path)
        c.hello()
        c.send({"op": "list", "id": 1})
        assert c.read() is not None
        GLib.idle_add(service.stop)
        return c.read()

    assert run_with_client(tmp_path, client) is None


def test_stop_removes_the_socket_file(tmp_path):
    service = SessionToolService(
        str(tmp_path / "mcp.sock"), lambda: [], _default_dispatch
    )
    service.start()
    assert (tmp_path / "mcp.sock").exists()
    service.stop()
    assert not (tmp_path / "mcp.sock").exists()


def test_start_replaces_a_stale_socket_file(tmp_path):
    """The residue of a SIGKILLed instance must not block the next launch."""
    stale = tmp_path / "mcp.sock"
    stale.parent.mkdir(parents=True, exist_ok=True)
    stale.touch()

    def client(sock_path, _service):
        c = Client(sock_path)
        c.hello()
        c.send({"op": "list", "id": 1})
        return c.read()

    assert run_with_client(tmp_path, client)["ok"] is True


def test_start_refuses_an_overlong_socket_path(tmp_path):
    """Gio silently truncates a path past sun_path's 108 bytes, leaving a
    listener no shim will ever dial — the failure must be loud instead, so
    app startup logs it and skips the feature (observed live: a 108-char
    scratch path 'started' fine while every connection degraded)."""
    service = SessionToolService(
        str(tmp_path / ("x" * 200) / "mcp.sock"), lambda: [], _default_dispatch
    )
    with pytest.raises(OSError):
        service.start()


def test_start_creates_the_runtime_dir(tmp_path):
    service = SessionToolService(
        str(tmp_path / "deep" / "mcp.sock"), lambda: [], _default_dispatch
    )
    service.start()
    try:
        assert (tmp_path / "deep" / "mcp.sock").exists()
    finally:
        service.stop()


# ---- end to end: the real shim against the real service ----------------------
#
# Everything between the agent CLI and the app, live: a shim subprocess (the
# Shim harness from test_mcp_shim, speaking MCP over its stdio exactly as the
# CLI does) relaying through its socket client to this service. The one seam
# neither module's own tests cross.


def test_shim_to_service_end_to_end(tmp_path):
    from test_mcp_shim import Shim

    calls = []

    def dispatch(pid, tool, args):
        calls.append((pid, tool, args))
        return True, "Session renamed."

    def client(sock_path, _service):
        shim = Shim(sock_path)
        try:
            shim.handshake()
            tools = shim.request("tools/list")["result"]["tools"]
            reply = shim.call_tool("set_session_title", {"title": "A better name"})
        finally:
            shim.close()
        return shim.proc.pid, tools, reply["result"]

    shim_pid, tools, result = run_with_client(tmp_path, client, dispatch=dispatch)
    assert [t["name"] for t in tools] == [t["name"] for t in mcptools.TOOLS]
    assert result == {"content": [{"type": "text", "text": "Session renamed."}], "isError": False}
    # The hello's pid is the shim's own — the /proc ancestry walk starts there.
    assert calls == [(shim_pid, "set_session_title", {"title": "A better name"})]


def test_shim_degrades_cleanly_after_the_service_stops(tmp_path):
    from test_mcp_shim import Shim

    def client(sock_path, service):
        shim = Shim(sock_path)
        try:
            shim.handshake()
            assert shim.request("tools/list")["result"]["tools"]
            GLib.idle_add(service.stop)
            # The dead connection surfaces on the next round trip, which
            # reconnects, fails, and reports the standard degraded answer.
            reply = shim.call_tool("set_session_title", {"title": "x"})
            while not reply["result"].get("isError"):
                reply = shim.call_tool("set_session_title", {"title": "x"})
            return reply["result"]
        finally:
            shim.close()

    result = run_with_client(tmp_path, client)
    assert result["content"][0]["text"] == "Collins is not running"


def test_a_live_socket_is_refused_not_stolen(tmp_path):
    """PR-1.12b: a socket file somebody answers on belongs to another
    service for this app id; starting over it would take its sessions'
    tool calls away."""
    import socket
    import threading

    from collins.mcpserver import SessionToolService

    path = str(tmp_path / "mcp.sock")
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

    threading.Thread(target=accept, daemon=True).start()
    service = SessionToolService(path, list_tools=lambda pid: [], dispatch=lambda *a: (False, ""))
    try:
        with pytest.raises(OSError):
            service.start()
        assert os.path.exists(path)  # untouched
    finally:
        listener.close()


# ---- the instructions op ----------------------------------------------------------


def _ask_instructions_then_list(path, _service):
    c = Client(path)
    c.send({"op": "hello", "pid": 1})  # somebody else's
    c.send({"op": "instructions", "id": 1})
    first = c.read()
    c.send({"op": "list", "id": 2})
    return first, c.read()


def test_instructions_are_asked_for_the_peer_the_kernel_names(tmp_path):
    asked = []

    def instructions(pid):
        asked.append(pid)
        return "You are inside Collins."

    first, second = run_with_client(
        tmp_path, _ask_instructions_then_list, list_tools=lambda _pid: [], instructions=instructions
    )
    assert first == {"id": 1, "ok": True, "instructions": "You are inside Collins."}
    assert second == {"id": 2, "ok": True, "tools": []}
    assert asked == [os.getpid()]


def test_a_service_given_no_instructions_answers_none(tmp_path):
    first, second = run_with_client(tmp_path, _ask_instructions_then_list, list_tools=lambda _pid: [])
    assert first == {"id": 1, "ok": True, "instructions": ""}
    assert second == {"id": 2, "ok": True, "tools": []}


@pytest.mark.parametrize("answer", [None, 7, ["text"]])
def test_instructions_that_are_not_text_are_answered_as_none(tmp_path, answer):
    first, _second = run_with_client(
        tmp_path, _ask_instructions_then_list, list_tools=lambda _pid: [], instructions=lambda _pid: answer
    )
    assert first == {"id": 1, "ok": True, "instructions": ""}


def test_failing_instructions_never_cost_a_session_its_tools(tmp_path):
    def instructions(_pid):
        raise RuntimeError("boom")

    first, second = run_with_client(
        tmp_path,
        _ask_instructions_then_list,
        list_tools=lambda _pid: [{"name": "t"}],
        instructions=instructions,
    )
    assert first == {"id": 1, "ok": True, "instructions": ""}
    assert second == {"id": 2, "ok": True, "tools": [{"name": "t"}]}


def test_instructions_without_an_id_close_the_connection(tmp_path):
    def client(sock_path, _service):
        c = Client(sock_path)
        c.hello()
        c.send({"op": "instructions"})
        return c.read()

    assert run_with_client(tmp_path, client, instructions=lambda _pid: "x") is None
