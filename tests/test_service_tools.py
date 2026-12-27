# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""The session tools on the service (collins.service.tools, spec §3.7,
PR-1.11): identity by pid, the switches and what a sandboxed session is
offered (unchanged from App._mcp_tool_offered: §5's third rule), each tool
with the session's tab on a client (a `tool` event to that client and a
reply that settles it, at once or at the bound) and with none (§3.7's last
column). Which client the core picks: tests/test_core.py, over real ptys."""

import json
from types import SimpleNamespace

import pytest

from collins import mcptools, notifycenter, proctree
from collins.api import protocol
from collins.service import tools as tools_mod
from collins.service.notifications import ServiceNotifications
from collins.service.tools import SessionTools


class Timers:
    def __init__(self):
        self.due = {}
        self.next = 1
        self.now = 100.0  # the dispatcher's clock (`SessionTools`' clock)
        self.at = {}

    def add(self, ms, fn, *args):
        source = self.next
        self.next += 1
        self.due[source] = (ms, fn, args)
        self.at[source] = self.now + ms / 1000
        return source

    def pass_time(self, seconds):
        """The clock moved on, and what was due by then fired, in order."""
        end = self.now + seconds
        while soon := [source for source in self.due if self.at[source] <= end]:
            source = min(soon, key=self.at.get)
            self.now = max(self.now, self.at[source])
            _ms, fn, args = self.due.pop(source)
            fn(*args)
        self.now = end

    def remove(self, source):
        self.due.pop(source, None)

    def fire_all(self):
        for source, (_ms, fn, args) in list(self.due.items()):
            self.due.pop(source, None)
            fn(*args)


class FakeSession:
    def __init__(self, session_id="sid-1", sandboxed=False, box="", pids=(4242,), cwd="/tmp"):
        self.session_id = session_id
        self.handle = f"h-{session_id}"
        self.sandboxed = sandboxed
        self.sandbox_box = box
        self.sandbox_plan_path = "/plans/p.json" if sandboxed else None
        self._pids = set(pids)
        self.cwd = cwd
        self.attached = []

    def owns_pid_ancestors(self, ancestors):
        return bool(self._pids & set(ancestors))

    def current_agent_cwd(self):
        return self.cwd

    def attach_pr(self, pr):
        if pr.url in self.attached:
            return False
        self.attached.append(pr.url)
        return True


class FakeHost:
    """A SandboxHost's tool switches: the box's own over the defaults."""

    def __init__(self, overrides=None, defaults=None):
        self.overrides = overrides or {}
        self.defaults = defaults or {}

    def tool_enabled(self, box, name):
        return mcptools.sandbox_tool_enabled(
            name, self.defaults.get(name, name in mcptools.SANDBOX_DEFAULT_TOOLS), self.overrides.get(box, {})
        )


class FakeStore:
    def __init__(self):
        self.renamed = []
        self.unread = []

    def rename(self, session_id, name):
        self.renamed.append((session_id, name))

    def set_unread(self, session_id, flag):
        self.unread.append((session_id, flag))

    def get_item(self, session_id):
        return None


class FakeState:
    def __init__(self):
        self.settings = {}
        self.attachments = {}
        self.pending = {}
        self.notifications = []
        self.saves = 0

    def get_setting(self, key):
        return self.settings.get(key, True if key.startswith("mcp_tool_") else None)

    def get_session_attachments(self, sid):
        return list(self.attachments.get(sid, []))

    def set_session_attachments(self, sid, records):
        self.attachments[sid] = list(records)

    def get_pending_diffs(self):
        return {k: dict(v) for k, v in self.pending.items()}

    def set_pending_diff(self, sid, args):
        if args:
            self.pending[sid] = dict(args)
        else:
            self.pending.pop(sid, None)

    def get_notifications(self):
        return list(self.notifications)

    def set_notifications(self, records):
        self.notifications = list(records)

    def save(self):
        self.saves += 1


class Client:
    """A client that answers each tool event with what *answer* says
    (None: it holds the call unanswered)."""

    def __init__(self, tools=None, answer=lambda event: (True, "done")):
        self.tools = tools
        self.answer = answer
        self.events = []

    def take(self, event):
        assert isinstance(protocol.validate(dict(event), protocol.SERVICE), protocol.Message)
        self.events.append(event)
        result = self.answer(event)
        if result is not None:
            self.tools.reply(event["call"], *result, client=self)


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setattr(proctree, "ancestor_pids", lambda pid: {pid, 1})
    state, store, timers = FakeState(), FakeStore(), Timers()
    sessions = [FakeSession()]
    # "client" has the session's tab; "screen" is a client showing something
    # else, which only a tool that needs no tab may reach.
    holder = {"client": None, "screen": None, "host": None, "reach": {}, "serves": True}

    def send_tool(session, event, tab):
        client = holder["client"] if tab else holder["client"] or holder["screen"]
        if client is None:
            return None
        client.take(event)
        return client

    typed = []

    def shells_of(session):
        """`ServiceCore._tool_shells` over the fakes: the shells filed under the
        session's id, and those of a session that has none by whose they are."""
        ptys = tools.ptys.ptys.values() if tools.ptys is not None else ()
        return [pty for pty in ptys if pty.kind == "shell" and pty.history == session.session_id]

    tools = SessionTools(
        get_setting=state.get_setting,
        sessions=lambda: list(sessions),
        sandbox_host=lambda: holder["host"],
        send_tool=send_tool,
        tab_client=lambda session: holder["client"],
        store=store,
        state=state,
        notifications=ServiceNotifications(state),
        timeout_add=timers.add,
        source_remove=timers.remove,
        clock=lambda: timers.now,
        shells_of=shells_of,
        shell_typed=typed.append,
        reach_of=lambda session: holder["reach"].get(session.session_id, {}),
        serves_commands=lambda: holder["serves"],
    )
    return {
        "tools": tools,
        "state": state,
        "store": store,
        "timers": timers,
        "sessions": sessions,
        "typed": typed,
        **{"holder": holder},
    }


def attach(world, answer=lambda event: (True, "done")):
    client = Client(world["tools"], answer)
    world["holder"]["client"] = client
    return client


def open_elsewhere(world, answer=lambda event: (True, "done")):
    """A window that is open and does not show the session."""
    client = Client(world["tools"], answer)
    world["holder"]["screen"] = client
    return client


# -- identity and the policy (unchanged) -------------------------------------------


def test_a_call_binds_to_the_session_whose_terminal_spawned_the_shim(world):
    assert world["tools"].find(4242) is world["sessions"][0]
    assert world["tools"].find(99) is None
    assert world["tools"].dispatch(99, "set_session_title", {"title": "x"}) == (
        False,
        mcptools.NOT_FROM_TAB_ERROR,
    )


def _old_offered(session, name, host, get_setting):
    """App._mcp_tool_offered as it read before the move, over a tab."""
    if not session.sandboxed:
        return True
    if host is None:
        return mcptools.sandbox_tool_enabled(name, get_setting(mcptools.sandbox_tool_setting_key(name)), {})
    return host.tool_enabled(session.sandbox_box, name)


@pytest.mark.parametrize("hosted", [False, True])
@pytest.mark.parametrize("sandboxed", [False, True])
def test_what_a_session_is_offered_is_what_it_was_before_the_move(world, hosted, sandboxed):
    """§5: nothing a sandboxed session is offered or refused changes."""
    session = FakeSession(sandboxed=sandboxed, box="box-1")
    host = FakeHost(overrides={"box-1": {"run_in_terminal": True, "attach_pr": False}}) if hosted else None
    world["holder"]["host"] = host
    world["state"].settings["sandbox_tool_show_image"] = False
    for name in mcptools.tool_names():
        assert world["tools"].tool_offered(session, name) == _old_offered(
            session, name, host, world["state"].get_setting
        ), name


def test_a_sandboxed_session_is_listed_and_refused_by_its_box(world):
    world["sessions"][0] = FakeSession(sandboxed=True, box="box-1")
    world["holder"]["host"] = FakeHost()
    listed = [tool["name"] for tool in world["tools"].list_tools(4242)]
    assert listed == list(mcptools.SANDBOX_DEFAULT_TOOLS)
    assert world["tools"].dispatch(4242, "run_in_terminal", {"command": "ls"}) == (
        False,
        mcptools.sandbox_disabled_error("run_in_terminal"),
    )


def test_a_switched_off_tool_is_refused_before_identity(world):
    world["state"].settings["mcp_tool_notify_user"] = False
    assert world["tools"].dispatch(99, "notify_user", {"message": "hi"}) == (
        False,
        mcptools.disabled_error("notify_user"),
    )
    assert "notify_user" not in [t["name"] for t in world["tools"].list_tools(4242)]


# -- the MCP instructions: only for a tool the session is offered ----------------


def test_a_session_offered_start_session_is_told_what_a_new_session_means(world):
    text = world["tools"].instructions(4242)
    assert text == mcptools.session_instructions(lambda _name: True)
    assert "mcp__collins__start_session" in text


def test_a_switched_off_tool_takes_its_part_of_the_instructions_with_it(world):
    world["state"].settings["mcp_tool_start_session"] = False
    text = world["tools"].instructions(4242)
    assert "start_session" not in text
    assert "mcp__collins__attach_pr" in text
    world["state"].settings["mcp_tool_attach_pr"] = False
    world["state"].settings["mcp_tool_client_access"] = False
    assert world["tools"].instructions(4242) == ""  # nothing left to point at


def test_a_sandboxed_session_is_told_only_about_what_its_box_offers(world):
    world["sessions"][0] = FakeSession(sandboxed=True, box="box-1")
    world["holder"]["host"] = FakeHost()
    # The defaults inside a box offer these two and not start_session.
    text = world["tools"].instructions(4242)
    assert "mcp__collins__attach_pr" in text
    assert "mcp__collins__client_access" in text
    assert "start_session" not in text
    world["holder"]["host"] = FakeHost(overrides={"box-1": {"start_session": True}})
    assert "mcp__collins__start_session" in world["tools"].instructions(4242)
    world["holder"]["host"] = FakeHost(overrides={"box-1": {"attach_pr": False, "client_access": False}})
    assert world["tools"].instructions(4242) == ""
    # The switch for every session wins inside a box too.
    world["holder"]["host"] = FakeHost(overrides={"box-1": {"start_session": True}})
    world["state"].settings["mcp_tool_start_session"] = False
    assert "start_session" not in world["tools"].instructions(4242)


def test_a_caller_no_session_owns_is_told_nothing(world):
    assert world["tools"].instructions(99) == ""


# -- client_access: the relay's word, whoever is attached (the real relay's:
# tests/test_reach_core.py) ---------------------------------------------------------

NOTHING_LENT = {"network": False, "ready": False, "routes": [], "commands": False, "device": ""}


@pytest.mark.parametrize("sandboxed", [False, True])
@pytest.mark.parametrize("client", [False, True])
def test_client_access_is_what_the_relay_says_of_the_caller(world, client, sandboxed):
    if sandboxed:  # it reads, so a box is offered it by default
        world["sessions"][0] = FakeSession(sandboxed=True, box="box-1")
        world["holder"]["host"] = FakeHost()
    attached = attach(world) if client else None
    assert "client_access" in [tool["name"] for tool in world["tools"].list_tools(4242)]
    ok, text = world["tools"].dispatch(4242, "client_access", {})
    assert ok and json.loads(text) == NOTHING_LENT
    world["holder"]["reach"] = {
        "sid-1": {"net": False, "ready": False, "exec": True, "device": "laptop", "routes": []},
        "sid-2": {"net": True, "ready": True, "exec": False, "device": "other", "routes": ["10.0.0.0/8"]},
    }
    ok, text = world["tools"].dispatch(4242, "client_access", {})
    assert ok and json.loads(text) == {**NOTHING_LENT, "commands": True, "device": "laptop"}
    assert attached is None or attached.events == []  # nobody's screen is asked


def test_client_access_has_a_switch_like_any_tool(world):
    world["state"].settings["mcp_tool_client_access"] = False
    assert "client_access" not in [tool["name"] for tool in world["tools"].list_tools(4242)]
    assert world["tools"].dispatch(4242, "client_access", {}) == (
        False,
        mcptools.disabled_error("client_access"),
    )
    assert world["tools"].dispatch(99, "client_access", {})[0] is False


def test_where_no_session_has_collins_client_none_is_told_to_run_it(world):
    """An old kernel, or a socket that was not bound. The tool stays, and
    says no command can run whatever a window offers."""
    world["holder"]["reach"] = {"sid-1": {"exec": True, "device": "laptop"}}
    world["holder"]["serves"] = False
    text = world["tools"].instructions(4242)
    assert "collins-client" not in text and "mcp__collins__start_session" in text
    assert "client_access" in [tool["name"] for tool in world["tools"].list_tools(4242)]
    ok, text = world["tools"].dispatch(4242, "client_access", {})
    assert ok and json.loads(text) == {**NOTHING_LENT, "device": "laptop"}
    # Served, a session is told with commands switched off too: that can
    # change under a conversation, which is told once.
    world["holder"]["serves"] = True
    world["state"].settings["reach_exec"] = False
    assert "collins-client" in world["tools"].instructions(4242)


# -- the session's own data, with or without a client -----------------------------


@pytest.mark.parametrize("client", [False, True])
def test_set_session_title_renames_on_the_service(world, client):
    if client:
        attached = attach(world)
    assert world["tools"].dispatch(4242, "set_session_title", {"title": "New"}) == (True, "Session renamed.")
    assert world["store"].renamed == [("sid-1", "New")]
    if client:
        assert attached.events == []  # nothing for the client to do


def test_an_unresolved_session_cannot_be_renamed(world):
    world["sessions"][0].session_id = None
    assert world["tools"].dispatch(4242, "set_session_title", {"title": "x"}) == (
        False,
        tools_mod.NOT_RESOLVED,
    )


@pytest.mark.parametrize("client", [False, True])
def test_attach_pr_lands_on_the_session(world, client):
    if client:
        attach(world)
    url = "https://github.com/o/r/pull/7"
    assert world["tools"].dispatch(4242, "attach_pr", {"url": url}) == (
        True,
        "Attached o/r#7 to this session.",
    )
    assert (
        world["tools"]
        .dispatch(4242, "attach_pr", {"url": url})[1]
        .endswith("already attached to this session.")
    )
    assert world["sessions"][0].attached == [url]


# -- a UI-bound tool with the session's tab on a client ---------------------------


def test_a_ui_tool_is_an_event_to_the_tabs_client_settled_by_its_reply(world):
    client = attach(world, answer=lambda event: (True, "Opened in the editor."))
    got = world["tools"].dispatch(4242, "open_in_editor", {"path": "a.py"})
    assert got == (True, "Opened in the editor.")  # answered inside the event: settled at once
    (event,) = client.events
    assert event["name"] == "open_in_editor" and event["handle"] == "h-sid-1"
    assert event["session"] == "sid-1" and event["sandboxed"] is False
    assert world["timers"].due == {}


def test_a_held_call_resolves_on_the_late_reply(world):
    client = attach(world, answer=lambda event: None)
    got = world["tools"].dispatch(4242, "show_diff", {"what": "staged"})
    assert isinstance(got, mcptools.DeferredResult) and not got.resolved
    seen = []
    got.watch(lambda ok, text: seen.append((ok, text)))
    other = Client(world["tools"])
    assert not world["tools"].reply(client.events[0]["call"], True, "spoof", client=other)
    assert world["tools"].reply(client.events[0]["call"], True, "Shown.", client=client)
    assert seen == [(True, "Shown.")] and world["timers"].due == {}


def test_a_call_nobody_answers_ends_at_the_bound(world):
    attach(world, answer=lambda event: None)
    got = world["tools"].dispatch(4242, "open_in_editor", {"path": "a.py"})
    ((ms, _fn, _args),) = world["timers"].due.values()
    assert ms == int(tools_mod.TOOL_BOUND_S * 1000) < 15_000  # under the shim's call timeout
    world["timers"].fire_all()
    assert got.resolved and got.result() == (False, tools_mod.NO_ANSWER)


def test_a_client_that_goes_away_answers_its_calls(world):
    client = attach(world, answer=lambda event: None)
    got = world["tools"].dispatch(4242, "read_terminal", {})
    world["tools"].client_gone(client)
    assert got.resolved and got.result()[0] is False and world["timers"].due == {}


def test_the_sandbox_reading_travels_with_the_event(world):
    world["sessions"][0] = FakeSession(sandboxed=True, box="box-1")
    world["holder"]["host"] = FakeHost(overrides={"box-1": {"run_in_terminal": True}})
    client = attach(world, answer=lambda event: (True, "Running in Sandboxed shell 1."))
    assert world["tools"].dispatch(4242, "run_in_terminal", {"command": "ls"}) == (
        True,
        "Running in Sandboxed shell 1.",
    )
    assert client.events[0]["sandboxed"] is True


# -- with no tab on any client (§3.7's table) -------------------------------------


@pytest.mark.parametrize("name", [n for n in mcptools.tool_names() if n not in tools_mod.SERVICE_TOOLS])
def test_only_open_in_browser_goes_to_a_window_without_the_sessions_tab(world, tmp_path, name):
    """A window open on another session is handed no call for this one: the
    service answers, as it does with no window at all. A browser needs the
    user's machine and not the tab."""
    (tmp_path / "shot.png").write_bytes(b"\x89PNG")
    args = {
        "open_in_editor": {"path": "a.py"},
        "show_diff": {"what": "staged"},
        "annotate_diff": {"notes": [{"file": "a", "line": 1, "summary": "s"}]},
        "highlight_diff": {"marks": [{"file": "a", "line": 1, "start": 0, "end": 1}]},
        "show_image": {"path": str(tmp_path / "shot.png")},
        "notify_user": {"message": "hi"},
        "run_in_terminal": {"command": "ls"},
        "open_in_browser": {"url": "https://example.com/"},
    }.get(name, {})
    world["tools"].ptys = FakePtys([])
    alone = world["tools"].dispatch(4242, name, args)
    window = open_elsewhere(world, answer=lambda event: (False, mcptools.NOT_FROM_TAB_ERROR))
    beside = world["tools"].dispatch(4242, name, args)
    if name == "open_in_browser":
        assert alone == (False, mcptools.BROWSER_NEEDS_CLIENT)
        assert [e["name"] for e in window.events] == ["open_in_browser"]
        return
    assert window.events == []
    if isinstance(alone, mcptools.DeferredResult):  # show_diff: queued, both times
        world["timers"].fire_all()
        alone, beside = alone.result(), beside.result()
        assert alone[1].startswith("Queued")
    assert beside == alone
    assert mcptools.NOT_FROM_TAB_ERROR not in beside[1]


def test_open_in_editor_says_no_client(world):
    assert world["tools"].dispatch(4242, "open_in_editor", {"path": "a.py"}) == (False, tools_mod.NO_CLIENT)


def test_open_in_browser_needs_a_client(world):
    got = world["tools"].dispatch(4242, "open_in_browser", {"url": "https://example.com/"})
    assert got == (False, mcptools.BROWSER_NEEDS_CLIENT)


@pytest.mark.parametrize("url", ["file:///etc/passwd", "javascript:alert(1)", "https://a b/", "http:///x"])
def test_open_in_browser_refuses_a_bad_url_before_any_client_sees_it(world, url):
    client = attach(world)
    ok, text = world["tools"].dispatch(4242, "open_in_browser", {"url": url})
    assert ok is False and text == mcptools.browser_url_refusal(url)
    assert client.events == []


def test_open_in_browser_is_forwarded_to_the_client(world):
    client = attach(world, answer=lambda event: (True, "Opened in the user's browser."))
    got = world["tools"].dispatch(4242, "open_in_browser", {"url": "https://example.com/pr/1"})
    assert got == (True, "Opened in the user's browser.")
    (event,) = client.events
    assert event["name"] == "open_in_browser"
    assert event["arguments"] == {"url": "https://example.com/pr/1"}


def test_start_session_is_the_services_own_whoever_is_attached(world):
    """The service starts the sibling itself (service.startsession): no
    `tool` event goes to a client for it. A dispatcher built with no
    starter has nothing to spawn one with."""
    tools = world["tools"]
    assert tools.dispatch(4242, "start_session", {"prompt": "go"}) == (
        False,
        tools_mod.START_UNAVAILABLE,
    )
    calls = []

    def starter(session, args, sandboxed):
        calls.append((session, args, sandboxed))
        return True, "Started session abc in /tmp."

    tools._start_session = starter
    assert tools.dispatch(4242, "start_session", {"prompt": "go"}) == (
        True,
        "Started session abc in /tmp.",
    )
    assert calls == [(world["sessions"][0], {"prompt": "go"}, False)]
    # A client attached changes nothing: the call is never forwarded.
    client = attach(world)
    assert tools.dispatch(4242, "start_session", {"prompt": "go"}) == (
        True,
        "Started session abc in /tmp.",
    )
    assert len(calls) == 2 and client.events == []


def test_notify_user_is_recorded_unread_and_flags_the_row(world):
    got = world["tools"].dispatch(4242, "notify_user", {"message": "Done {soon}"})
    assert got == (True, tools_mod.NOTIFY_RECORDED)
    (record,) = world["state"].notifications
    assert record["kind"] == notifycenter.KIND_MESSAGE and record["msgid"] == "Done {soon}"
    assert record["read"] is False and "args" not in record
    assert world["store"].unread == [("sid-1", True)]


def test_show_image_is_recorded_as_an_attachment(world, tmp_path):
    image = tmp_path / "shot.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\n")
    got = world["tools"].dispatch(4242, "show_image", {"path": str(image), "caption": "Look"})
    assert got == (True, tools_mod.SHOW_IMAGE_RECORDED)
    (record,) = world["state"].attachments["sid-1"]
    assert record["key"] == str(image)
    assert world["tools"].dispatch(4242, "show_image", {"path": str(tmp_path / "nope.png")})[0] is False


def test_show_diff_is_queued_then_applied_when_a_client_attaches(world):
    got = world["tools"].dispatch(4242, "show_diff", {"what": "staged"})
    assert isinstance(got, mcptools.DeferredResult) and not got.resolved
    assert world["state"].pending == {"sid-1": {"what": "staged"}}
    ((ms, _fn, _a),) = world["timers"].due.values()
    assert ms == int(tools_mod.PENDING_DIFF_WAIT_S * 1000)
    # A client with no tab of the session's subscribes: nothing to hand it.
    window = open_elsewhere(world)
    assert world["tools"].apply_pending_diffs(window) == 0
    assert window.events == [] and world["state"].pending == {"sid-1": {"what": "staged"}}
    client = attach(world, answer=lambda event: (True, "Shows the staged diff."))
    assert world["tools"].apply_pending_diffs(client, "sid-1") == 1
    assert client.events[0]["name"] == "show_diff" and client.events[0]["arguments"] == {"what": "staged"}
    assert got.resolved and got.result() == (True, "Shows the staged diff.")
    assert world["state"].pending == {} and world["timers"].due == {}


def test_an_attach_applies_its_own_sessions_pending_diff_and_no_other(world):
    world["sessions"].append(FakeSession("sid-2", pids=(4343,)))
    first = world["tools"].dispatch(4242, "show_diff", {"what": "staged"})
    second = world["tools"].dispatch(4343, "show_diff", {"what": "branch"})
    client = attach(world)
    assert world["tools"].apply_pending_diffs(client, "sid-2") == 1
    assert [e["session"] for e in client.events] == ["sid-2"]
    assert second.resolved and not first.resolved
    assert world["state"].pending == {"sid-1": {"what": "staged"}}
    assert world["tools"].apply_pending_diffs(client, "sid-2") == 0  # once
    # With no session named (a subscribe), every one a client is attached to.
    assert world["tools"].apply_pending_diffs(client) == 1
    assert first.resolved and world["state"].pending == {}


STAGED = {"what": "staged"}


def _queued(world, args=STAGED):
    """A show_diff asked for with no tab, then a tab that holds its calls
    unanswered attached: the waiting call and the client."""
    got = world["tools"].dispatch(4242, "show_diff", dict(args))
    return got, attach(world, answer=lambda event: None)


def _hand_over(world, client) -> str:
    """The attach's half: the pending diff handed to *client*, its call."""
    before = len(client.events)
    assert world["tools"].apply_pending_diffs(client, "sid-1") == 1
    assert len(client.events) == before + 1
    return client.events[-1]["call"]


def test_a_pending_diff_is_cleared_when_the_tab_shows_it(world):
    got, client = _queued(world)
    call = _hand_over(world, client)
    assert world["state"].pending == {"sid-1": STAGED} and not got.resolved
    saves = world["state"].saves
    assert world["tools"].reply(call, True, "Shows the staged diff.", client)
    assert world["state"].pending == {} and world["state"].saves == saves + 1
    assert got.result() == (True, "Shows the staged diff.")
    assert world["timers"].due == {} and world["tools"]._handovers == {}


def test_a_pending_diff_the_open_tab_refuses_is_not_retried(world):
    got, client = _queued(world)
    world["tools"].reply(_hand_over(world, client), False, "No commit named nope in /r", client)
    assert world["state"].pending == {} and got.result() == (False, "No commit named nope in /r")
    assert world["tools"].apply_pending_diffs(client, "sid-1") == 0 and len(client.events) == 1


def test_a_pending_diff_whose_tab_closed_first_goes_to_the_next_attach(world):
    got, client = _queued(world)
    call = _hand_over(world, client)
    world["holder"]["client"] = None  # its detach, processed before its answer
    world["tools"].reply(call, False, mcptools.NOT_FROM_TAB_ERROR, client)
    assert world["state"].pending == {"sid-1": STAGED}
    assert got.result() == (True, tools_mod.DIFF_QUEUED)
    again = attach(world, answer=lambda event: None)
    world["tools"].reply(_hand_over(world, again), True, "shown", again)
    assert again.events[0]["arguments"] == STAGED and world["state"].pending == {}


def test_a_pending_diff_survives_the_client_that_was_handed_it(world):
    got, client = _queued(world)
    _hand_over(world, client)
    world["holder"]["client"] = None  # core.client_gone: no subscriber before the tools hear of it
    world["tools"].client_gone(client)
    assert world["state"].pending == {"sid-1": STAGED}
    assert got.result() == (True, tools_mod.DIFF_QUEUED) and world["tools"]._handovers == {}


@pytest.mark.parametrize("still_open", [True, False])
def test_a_pending_diff_nobody_answers_for_is_cleared_only_with_its_tab_open(world, still_open):
    _got, client = _queued(world)
    call = _hand_over(world, client)
    if not still_open:
        world["holder"]["client"] = None
    world["tools"]._on_bound(call)
    assert world["state"].pending == ({} if still_open else {"sid-1": STAGED})


def test_a_newer_pending_diff_survives_the_older_ones_answer(world):
    got, client = _queued(world)
    call = _hand_over(world, client)
    world["holder"]["client"] = None
    newer = world["tools"].dispatch(4242, "show_diff", {"what": "branch"})
    world["tools"].reply(call, True, "Shows the staged diff.", client)
    assert world["state"].pending == {"sid-1": {"what": "branch"}}
    assert got.result() == (True, "Shows the staged diff.") and not newer.resolved


def test_a_second_attach_is_handed_the_diff_while_the_first_is_unanswered(world):
    _got, first = _queued(world)
    one = _hand_over(world, first)
    second = attach(world, answer=lambda event: None)
    two = _hand_over(world, second)
    world["tools"].reply(one, False, "The git page closed before the diff loaded", first)
    assert world["state"].pending == {"sid-1": STAGED}
    world["tools"].reply(two, False, "The git page couldn't load", second)
    assert world["state"].pending == {} and world["tools"]._handovers == {}


def test_a_waiting_diff_whose_own_wait_ran_out_first_keeps_its_answer(world):
    """Handed over late and answered later still: the call was told it is
    queued at its own bound, and its spent timer is not removed again."""
    got, client = _queued(world)
    call = _hand_over(world, client)
    ((source, (_ms, fn, args)),) = [
        (s, due) for s, due in world["timers"].due.items() if due[0] == tools_mod.PENDING_DIFF_WAIT_S * 1000
    ]
    world["timers"].due.pop(source)
    fn(*args)
    assert got.result() == (True, tools_mod.DIFF_QUEUED)
    removed = []
    world["tools"]._source_remove = removed.append
    world["tools"].reply(call, True, "shown", client)
    assert source not in removed and world["state"].pending == {}


def test_a_show_diff_a_tab_takes_drops_the_queued_one(world):
    _got, client = _queued(world)
    world["tools"].dispatch(4242, "show_diff", {"what": "branch"})
    assert [e["arguments"] for e in client.events] == [{"what": "branch"}]
    assert world["state"].pending == {} and world["state"].saves == 2
    assert world["tools"].apply_pending_diffs(client, "sid-1") == 0


def test_a_pending_diff_the_protocol_cannot_carry_is_dropped(world, monkeypatch):
    got, client = _queued(world)
    monkeypatch.setattr(
        protocol, "validate", lambda event, side: protocol.Refusal(0, "invalid", "too long", {})
    )
    assert world["tools"].apply_pending_diffs(client, "sid-1") == 1
    assert world["state"].pending == {} and client.events == []
    assert got.result() == (False, tools_mod.ARGS_DONT_FIT)


def test_show_diff_with_nobody_coming_answers_queued(world):
    got = world["tools"].dispatch(4242, "show_diff", {"what": "branch"})
    world["timers"].fire_all()
    assert got.resolved and got.result()[0] is True and got.result()[1].startswith("Queued")
    assert world["state"].pending == {"sid-1": {"what": "branch"}}  # still applied on attach


def test_a_diff_tools_file_reaches_the_client_resolved(world, tmp_path):
    """PR-3.0 item 5: the service resolves a show_diff `file` (the agent's
    cwd, a `~`) before the `tool` event: the client is handed the path."""
    repo = tmp_path / "repo"
    (repo / "pkg").mkdir(parents=True)
    import subprocess

    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "pkg" / "a.py").write_text("x")
    world["sessions"][0].cwd = str(repo / "pkg")
    client = attach(world, answer=lambda event: (True, "shown"))
    got = world["tools"].dispatch(4242, "show_diff", {"what": "unstaged", "file": "a.py"})
    assert got == (True, "shown")
    assert client.events[0]["arguments"]["file"] == str(repo / "pkg" / "a.py")


def test_the_diff_tools_without_a_store_say_no_client(world):
    for name, args in (
        ("diff_context", {}),
        ("annotate_diff", {"notes": [{"file": "a", "line": 1, "summary": "s"}]}),
        ("clear_diff_marks", {}),
    ):
        assert world["tools"].dispatch(4242, name, args) == (False, tools_mod.NO_CLIENT), name


class FakePty:
    def __init__(self, pty_id, history, text="", busy=False, box=None, plan=None, reach=None):
        self.id = pty_id
        self.kind = "shell"
        self.history = history
        self.box = box
        self.plan = plan
        self.reach = {"pty": 1, "pid": 4242, "start": 7} if reach else None  # "joined" | "ended" | None
        self.reach_ended = reach == "ended"
        self.busy = busy
        self.pending = False
        self.screen = type("S", (), {"capture_contents": lambda _self: text})()
        self.written = []

    def has_running_command(self):
        return self.busy

    def input_pending(self):
        return self.pending


class FakePtys:
    def __init__(self, ptys):
        self.ptys = {p.id: p for p in ptys}

    def get(self, pty_id):
        return self.ptys[pty_id]

    def write(self, pty_id, data):
        self.ptys[pty_id].written.append(data)


def test_the_terminal_tools_reach_the_sessions_service_ptys(world):
    shells = FakePtys(
        [FakePty(3, "sid-1", "one$ make"), FakePty(5, "other"), FakePty(8, "sid-1", "two$", busy=True)]
    )
    world["tools"].ptys = shells
    ok, text = world["tools"].dispatch(4242, "read_terminal", {})
    assert ok and "one$ make" in text and "two$" in text
    got = world["tools"].dispatch(4242, "run_in_terminal", {"command": "ls"})
    assert got == (True, "Running in Terminal 1." + mcptools.RAN_UNSEEN)
    assert shells.ptys[3].written and b"ls" in shells.ptys[3].written[0]
    got = world["tools"].dispatch(4242, "run_in_terminal", {"command": "ls", "terminal": 2})
    assert got[0] is False and "busy" in got[1]


def test_run_in_terminal_opens_a_shell_on_the_service_when_none_is_idle(world):
    shells = FakePtys([FakePty(3, "sid-1", busy=True)])
    world["tools"].ptys = shells

    def spawn(session, sandboxed):
        shells.ptys[9] = FakePty(9, session.session_id)
        return 9

    world["tools"]._spawn_shell = spawn
    assert world["tools"].dispatch(4242, "run_in_terminal", {"command": "ls"}) == (
        True,
        "Running in new Terminal 2." + mcptools.RAN_UNSEEN,
    )


def test_run_in_terminal_picks_no_shell_whose_network_is_over(world):
    """It has no network at all, so a command would fail there for no reason the
    agent can see. Named by its number it is typed into, and called what it is."""
    ended, plain = FakePty(3, "sid-1", reach="ended"), FakePty(5, "sid-1")
    world["tools"].ptys = shells = FakePtys([ended, plain])
    spawned = []

    def spawn(session, sandboxed):
        spawned.append(9)
        shells.ptys[9] = FakePty(9, session.session_id)
        return 9

    world["tools"]._spawn_shell = spawn

    def run(**args):
        world["timers"].pass_time(1)  # what was typed last is over
        return world["tools"].dispatch(4242, "run_in_terminal", {"command": "ls", **args})

    assert run() == (True, "Running in Terminal 2." + mcptools.RAN_UNSEEN)
    assert ended.written == [] and plain.written
    assert run(terminal=1) == (True, "Running in Ended network terminal 1." + mcptools.RAN_UNSEEN)
    assert ended.written
    ended.busy = True
    assert run(terminal=1)[1].startswith("Ended network terminal 1 is busy running a command")
    ended.busy, plain.busy, ended.written = False, True, []
    assert run() == (True, "Running in new Terminal 3." + mcptools.RAN_UNSEEN)
    assert spawned == [9] and ended.written == []
    # One whose network is there is the agent's own network: as good as any.
    world["tools"].ptys = FakePtys([FakePty(3, "sid-1", reach="joined"), FakePty(5, "sid-1")])
    assert run() == (True, "Running in Network terminal 1." + mcptools.RAN_UNSEEN)
    assert run(terminal=7) == (False, "No terminal numbered 7 — open: 1, 2")


def test_a_sandboxed_session_reads_only_its_boxs_shells(world):
    world["sessions"][0] = FakeSession(sandboxed=True, box="box-1")
    world["holder"]["host"] = FakeHost(overrides={"box-1": {"read_terminal": True}})
    world["tools"].ptys = FakePtys(
        [FakePty(3, "sid-1", "host$"), FakePty(4, "sid-1", "boxed$", box="box-1", plan="/plans/p.json")]
    )
    ok, text = world["tools"].dispatch(4242, "read_terminal", {})
    assert ok and "boxed$" in text and "host$" not in text


def test_a_shell_in_the_sessions_network_is_read_as_any_other_and_not_from_a_box(world):
    """A box's own shells alone: one in the client's network is outside it."""
    joined = FakePty(4, "sid-1", "adb$ devices", reach="joined")
    ended = FakePty(6, "sid-1", "left$", reach="ended")
    world["tools"].ptys = FakePtys([FakePty(3, "sid-1", "one$ make"), joined, ended])
    ok, text = world["tools"].dispatch(4242, "read_terminal", {})
    assert ok and [word in text for word in ("one$ make", "adb$ devices", "left$")] == [True] * 3
    heads = [line for line in text.splitlines() if line.startswith("── ")]
    assert heads == ["── Terminal 1 (idle) ──", "── Network terminal 2 (idle) ──",
                     "── Ended network terminal 3 (idle) ──"]
    world["sessions"][0] = FakeSession(sandboxed=True, box="box-1")
    world["holder"]["host"] = FakeHost(overrides={"box-1": {"read_terminal": True}})
    got = world["tools"].dispatch(4242, "read_terminal", {})
    assert got == (True, "No sandboxed shells are open in this session.")


class _ShellPty(FakePty):
    def __init__(self, pty_id, history, pid, owner=None):
        super().__init__(pty_id, history)
        self._pid = pid
        self.owner = owner

    def child_pid(self):
        return self._pid


def test_a_panel_shells_program_opens_a_browser_as_its_session(world, monkeypatch):
    """The browser opener (browser_shim.py) run in a panel shell: found by
    the agent pty that owns the shell, for open_in_browser alone."""
    chains = {
        700: {700, 600, 1},
        701: {701, 1},  # in no shell
        702: {702, 602, 1},  # a shell filed under the session's id, unowned
        703: {703, 603, 1},  # a shell whose owner is no live pty
        704: {704, 600, 604, 1},  # a shell inside another session's shell
        705: {705, 600, 602, 1},  # an unowned shell around an owned one
        706: {706, 600, 606, 1},  # two of the same session's
    }
    monkeypatch.setattr(proctree, "ancestor_pids", lambda pid: chains.get(pid, {pid, 1}))
    session, other = world["sessions"][0], FakeSession()
    tools = world["tools"]
    tools.ptys = FakePtys(
        [
            _ShellPty(3, None, 600, owner=1),  # a fork's, say: filed under no key
            _ShellPty(4, "sid-1", 602),
            _ShellPty(5, "sid-1", 603, owner=99),
            _ShellPty(6, "sid-1", 604, owner=2),
            _ShellPty(7, "sid-1", 606, owner=1),
        ]
    )
    tools._session_of_pty = {1: session, 2: other}.get
    client = attach(world, answer=lambda event: (True, "Opened."))
    assert tools.find(700) is None  # not the agent's
    assert tools.find_shell_owner(700) is session and tools.find_shell_owner(706) is session
    assert tools.dispatch(700, "open_in_browser", {"url": "https://example.com/"}) == (True, "Opened.")
    assert client.events[-1]["handle"] == session.handle
    # Every other tool stays the agent's own.
    assert tools.dispatch(700, "set_session_title", {"title": "x"}) == (False, mcptools.NOT_FROM_TAB_ERROR)
    # And a program in no shell, or in one the service cannot place, is refused.
    for pid in (701, 702, 703, 704, 705):
        assert tools.find_shell_owner(pid) is None, pid
        assert tools.dispatch(pid, "open_in_browser", {"url": "https://example.com/"}) == (
            False,
            mcptools.NOT_FROM_TAB_ERROR,
        )
    assert len(client.events) == 1


def test_a_sandboxed_sessions_panel_shell_keeps_its_box_policy(world, monkeypatch):
    monkeypatch.setattr(proctree, "ancestor_pids", lambda pid: {pid, 600, 1})
    world["sessions"][0] = FakeSession(sandboxed=True, box="box-1")
    world["holder"]["host"] = FakeHost(overrides={})
    world["tools"].ptys = FakePtys([_ShellPty(3, "sid-1", 600, owner=1)])
    world["tools"]._session_of_pty = {1: world["sessions"][0]}.get
    attach(world)
    ok, text = world["tools"].dispatch(700, "open_in_browser", {"url": "https://example.com/"})
    assert ok is False  # off in a box unless its switches say otherwise
    assert text != mcptools.NOT_FROM_TAB_ERROR  # found, and held to the policy


# -- through the core and the loopback ------------------------------------------------


def test_a_tool_event_crosses_the_loopback_and_its_reply_settles_the_call(tmp_path, monkeypatch):
    """The whole path: the core picks the client with the session's tab, the
    event is validated on its way out, the client's tool-reply comes back as
    an event and settles the call the dispatcher returned."""
    import inproc as loopback

    from collins.service.core import ServiceCore

    monkeypatch.setattr(proctree, "ancestor_pids", lambda pid: {pid, 1})
    core = ServiceCore(state_dir=tmp_path / "pty", get_setting=lambda key: True)
    session = FakeSession()
    tools = core.start_tools(sessions=lambda: [session])
    server = loopback.LoopbackServer(core)
    seen = []

    def on_event(event):
        seen.append(event)
        if event["t"] == "tool":
            client.send_event({"t": "tool-reply", "call": event["call"], "ok": True, "text": "Opened."})

    client = server.connect(lambda *_a: None, on_event, device="laptop")
    try:
        assert tools.dispatch(4242, "open_in_editor", {"path": "a.py"}) == (False, tools_mod.NO_CLIENT)
        core._subscribers.append(client)  # what a subscribe does
        # Subscribed is not attached: the session has no tab yet.
        assert tools.dispatch(4242, "open_in_editor", {"path": "a.py"}) == (False, tools_mod.NO_CLIENT)
        assert seen == []
        # What an attach leaves behind (tests/test_core.py does it for real).
        pty = SimpleNamespace(id=1, active=7, attachments={7: SimpleNamespace(attached=1)})
        monkeypatch.setattr(core, "sessions", {1: SimpleNamespace(session=session, pty=lambda: pty)})
        monkeypatch.setattr(core, "_reach_sinks", {1: {7: (object(), client)}})
        assert tools.dispatch(4242, "open_in_editor", {"path": "a.py"}) == (True, "Opened.")
        assert [e["t"] for e in seen] == ["tool"] and seen[0]["handle"] == session.handle
    finally:
        monkeypatch.undo()  # the stand-in session is nothing a shutdown can end
        server.shutdown()


# -- the review's fixes ------------------------------------------------------------


@pytest.mark.parametrize("client", [False, True])
def test_a_call_the_protocol_cannot_carry_is_refused_not_answered_headless(world, client):
    """An argument past a protocol bound is refused, attached or not: never
    taken for "no client" (notify_user recorded unread, show_diff queued)."""
    if client:
        attached = attach(world)
    session = world["sessions"][0]
    huge = "x" * (protocol.TEXT_MAX + 1)
    for name, args in (("notify_user", {"message": huge}), ("show_diff", {"what": huge})):
        got = world["tools"]._handler(name)(session, args, False)
        assert got == (False, tools_mod.ARGS_DONT_FIT), name
    assert world["state"].notifications == [] and world["state"].pending == {}
    assert world["store"].unread == []
    if client:
        assert attached.events == []


def run_headless(world, command="ls", **args):
    return world["tools"].dispatch(4242, "run_in_terminal", {"command": command, **args})


def spawning(world, ptys=(), box=None, plan=None):
    """The session's shells are *ptys*, and run_in_terminal can open more, each
    filed as the session is: (the ptys, the ids spawned)."""
    shells, spawned = FakePtys(ptys), []

    def spawn(session, sandboxed):
        pty_id = 20 + len(spawned)
        spawned.append(pty_id)
        shells.ptys[pty_id] = FakePty(pty_id, session.session_id, box=box, plan=plan)
        return pty_id

    world["tools"].ptys, world["tools"]._spawn_shell = shells, spawn
    return shells, spawned


def test_with_every_shell_busy_another_is_opened_up_to_the_cap(world):
    assert tools_mod.TOOL_SHELLS_MAX == 8
    shells, spawned = spawning(world)
    for n in range(1, 9):
        assert run_headless(world) == (True, f"Running in new Terminal {n}.{mcptools.RAN_UNSEEN}")
        shells.ptys[spawned[-1]].busy = True
    assert run_headless(world) == (
        False,
        "This session has 8 terminals open and every one is busy running a command — wait for one, "
        "or name an idle one with 'terminal'",
    )
    assert len(spawned) == 8 and world["typed"] == [shells.ptys[n] for n in spawned]
    # One that is idle again is used again, and nothing is opened.
    shells.ptys[22].busy = False
    world["timers"].pass_time(1)
    assert run_headless(world) == (True, "Running in Terminal 3." + mcptools.RAN_UNSEEN)
    assert len(spawned) == 8 and world["typed"][-1] is shells.ptys[22]


def test_the_cap_counts_the_shells_a_person_opened_too(world):
    _shells, spawned = spawning(world, [FakePty(n, "sid-1", busy=True) for n in range(1, 9)])
    assert run_headless(world)[0] is False and spawned == [] and world["typed"] == []


def sandboxed(world):
    world["sessions"][0] = FakeSession(sandboxed=True, box="box-1")
    world["holder"]["host"] = FakeHost(overrides={"box-1": {"run_in_terminal": True}})


def boxed(first, count, plan="/plans/p.json", busy=True):
    return [FakePty(n, "sid-1", busy=busy, box="box-1", plan=plan) for n in range(first, first + count)]


def test_a_sandboxed_sessions_cap_with_every_shell_its_own(world):
    sandboxed(world)
    shells, spawned = spawning(world, box="box-1", plan="/plans/p.json")
    for n in range(1, 9):
        assert run_headless(world) == (True, f"Running in new Sandboxed shell {n}.{mcptools.RAN_UNSEEN}")
        shells.ptys[spawned[-1]].busy = True
    ok, text = run_headless(world)
    assert not ok and text.startswith("This session has 8 sandboxed shells open and every one is busy")


@pytest.mark.parametrize("earlier, own", [(8, 0), (3, 5)])
def test_a_sandboxed_sessions_cap_counts_the_shells_out_of_its_reach(world, earlier, own):
    """Each launch has a plan of its own, so those of the launch before are out
    of reach (idle or not), and there is no end to the launches."""
    sandboxed(world)
    left = boxed(1, earlier, plan="/plans/earlier.json", busy=False)
    _shells, spawned = spawning(world, left + boxed(11, own), box="box-1", plan="/plans/p.json")
    assert run_headless(world) == (
        False,
        f"This session has 8 terminals open, {earlier} of them outside this sandbox's reach, and none "
        "it can reach is free for a command — wait for one, or ask the user to close some",
    )
    assert spawned == [] and all(pty.written == [] for pty in left)


def test_a_sandboxed_session_below_the_cap_opens_a_shell_of_its_own(world):
    sandboxed(world)
    left = boxed(1, 5, plan="/plans/earlier.json", busy=False)
    _shells, spawned = spawning(world, left + boxed(11, 2), box="box-1", plan="/plans/p.json")
    assert run_headless(world) == (True, "Running in new Sandboxed shell 3." + mcptools.RAN_UNSEEN)
    assert spawned == [20]


def test_two_calls_together_get_a_terminal_each(world):
    """The first shell has not forked its command yet, and reads idle."""
    shells, spawned = spawning(world)
    assert run_headless(world) == (True, "Running in new Terminal 1." + mcptools.RAN_UNSEEN)
    assert run_headless(world) == (True, "Running in new Terminal 2." + mcptools.RAN_UNSEEN)
    assert [len(shells.ptys[n].written) for n in spawned] == [1, 1]
    # A builtin is over by then, and nothing says so: the hold is.
    world["timers"].pass_time(1)
    assert run_headless(world) == (True, "Running in Terminal 1." + mcptools.RAN_UNSEEN)


def test_a_shell_that_has_not_read_its_line_yet_is_busy_for_a_while(world):
    shells, spawned = spawning(world)
    run_headless(world)
    shells.ptys[20].pending = True  # its rc files run
    world["timers"].pass_time(5)
    assert run_headless(world) == (True, "Running in new Terminal 2." + mcptools.RAN_UNSEEN)
    shells.ptys[21].busy = True
    world["timers"].pass_time(26)  # 31 s: whatever it is, it is no start
    assert run_headless(world) == (True, "Running in Terminal 1." + mcptools.RAN_UNSEEN)
    assert spawned == [20, 21]


def test_a_shell_just_typed_into_is_busy_by_its_number_too(world):
    shells, _spawned = spawning(world, [FakePty(1, "sid-1")])
    run_headless(world)
    assert run_headless(world, terminal=1) == (
        False,
        "Terminal 1 is busy running a command — pick an idle one, or omit 'terminal' to open a new tab",
    )
    # What reads it says what runs, and nothing does.
    assert "Terminal 1 (idle)" in world["tools"].dispatch(4242, "read_terminal", {})[1]
    world["timers"].pass_time(1)
    assert run_headless(world, terminal=1)[0] and len(shells.ptys[1].written) == 2


def test_at_the_cap_a_shell_just_typed_into_is_a_busy_one(world):
    ended = FakePty(1, "sid-1", reach="ended")
    _shells, spawned = spawning(world, [ended, *(FakePty(n, "sid-1", busy=True) for n in range(2, 8))])
    run_headless(world)
    assert "(7 busy running one, 1 whose network has ended)" in run_headless(world)[1]
    assert run_headless(world, terminal=1)[0]
    assert "8 terminals open and every one is busy" in run_headless(world)[1] and spawned == [20]


def test_an_ended_network_terminal_counts_towards_the_cap_and_is_not_picked(world):
    ended = [FakePty(n, "sid-1", reach="ended") for n in (1, 2)]
    busy = [FakePty(n, "sid-1", busy=True) for n in range(3, 8)]
    shells, spawned = spawning(world, ended + busy)
    assert run_headless(world) == (True, "Running in new Terminal 8." + mcptools.RAN_UNSEEN)  # beside them
    shells.ptys[20].busy = True
    assert run_headless(world) == (
        False,
        "This session has 8 terminals open and none is free for a command (6 busy running one, 2 whose "
        "network has ended) — wait for a busy one, or name one with 'terminal'",
    )
    # An ended one that still runs something is a busy one.
    ended[1].busy = True
    assert "(7 busy running one, 1 whose network has ended)" in run_headless(world)[1]
    assert [pty.written for pty in ended] == [[], []] and spawned == [20]
    # By its number it is typed into, and it is the one brought forward.
    assert run_headless(world, terminal=1) == (
        True,
        "Running in Ended network terminal 1." + mcptools.RAN_UNSEEN,
    )
    assert ended[0].written and world["typed"][-1] is ended[0]


def test_a_session_with_no_id_uses_the_shell_its_first_call_opened(world):
    world["sessions"][0] = FakeSession(session_id=None)
    shells, spawned = spawning(world)
    assert run_headless(world) == (True, "Running in new Terminal 1." + mcptools.RAN_UNSEEN)
    world["timers"].pass_time(1)
    assert run_headless(world) == (True, "Running in Terminal 1." + mcptools.RAN_UNSEEN)
    assert spawned == [20] and len(shells.ptys[20].written) == 2
    ok, text = world["tools"].dispatch(4242, "read_terminal", {})
    assert ok and "Terminal 1 (idle)" in text


def test_a_call_that_typed_nothing_brings_no_shell_forward(world):
    spawning(world, [FakePty(1, "sid-1", busy=True)])
    assert run_headless(world, terminal=1)[0] is False and run_headless(world, terminal=9)[0] is False
    assert world["typed"] == []


# -- a call whose tab went away before it answered -----------------------------------


def _tab_went(world, name, args, text=mcptools.NOT_FROM_TAB_ERROR, after=0):
    """A call a client was handed for a tab that has closed since: what it
    answers, *after* so many seconds, and what the agent hears."""
    client = attach(world, answer=lambda event: None)
    got = world["tools"].dispatch(4242, name, args)
    assert not got.resolved
    world["holder"]["client"] = None
    world["timers"].pass_time(after)
    assert world["tools"].reply(client.events[-1]["call"], False, text, client) is True
    return got


def test_a_call_whose_tab_went_is_answered_headless(world):
    shells, _spawned = spawning(world, [FakePty(3, "sid-1", "one$ make")])
    ran = _tab_went(world, "run_in_terminal", {"command": "ls"})
    assert ran.result() == (True, "Running in Terminal 1." + mcptools.RAN_UNSEEN)
    assert b"ls" in shells.ptys[3].written[0] and world["typed"] == [shells.ptys[3]]
    assert "one$ make" in _tab_went(world, "read_terminal", {}).result()[1]
    assert _tab_went(world, "notify_user", {"message": "hi"}).result() == (True, tools_mod.NOTIFY_RECORDED)
    assert len(world["state"].notifications) == 1
    assert world["timers"].due == {} and world["tools"]._calls == {}


def test_a_show_diff_whose_tab_went_is_queued_and_waits(world):
    got = _tab_went(world, "show_diff", STAGED)
    assert not got.resolved and world["state"].pending == {"sid-1": STAGED}
    world["timers"].fire_all()
    assert got.result() == (True, tools_mod.DIFF_QUEUED)


@pytest.mark.parametrize("after, waits", [(0, 10), (9, 5)])
def test_a_show_diff_whose_tab_went_answers_inside_the_calls_bound(world, after, waits):
    """The shim gives up on the call 15 s after it was made, however late the
    window said that it had no tab."""
    got = _tab_went(world, "show_diff", STAGED, after=after)
    world["timers"].pass_time(waits - 0.1)
    assert not got.resolved
    world["timers"].pass_time(0.2)
    assert got.resolved and got.result() == (True, tools_mod.DIFF_QUEUED)
    assert world["state"].pending == {"sid-1": STAGED}
    world["timers"].pass_time(10)
    assert world["timers"].due == {}


def test_a_show_diff_whose_tab_went_is_told_of_the_next_one(world):
    """And leaves no timer of the call's behind."""
    got = _tab_went(world, "show_diff", STAGED, after=9)
    client = attach(world, answer=lambda event: None)
    world["tools"].apply_pending_diffs(client, "sid-1")
    assert world["tools"].reply(client.events[-1]["call"], True, "Shown", client)
    assert got.result() == (True, "Shown") and world["timers"].due == {}


def test_only_a_tab_that_went_is_answered_headless(world, tmp_path):
    """Any other failure is the client's word, and show_image's and
    open_in_browser's refusals are passed on as they come."""
    (tmp_path / "shot.png").write_bytes(b"\x89PNG")
    shells, _spawned = spawning(world, [FakePty(3, "sid-1")])
    broken = _tab_went(world, "run_in_terminal", {"command": "ls"}, "Collins couldn't run run_in_terminal")
    assert broken.result() == (False, "Collins couldn't run run_in_terminal")
    for name, args in (
        ("show_image", {"path": str(tmp_path / "shot.png")}),
        ("open_in_browser", {"url": "https://example.com/"}),
    ):
        assert _tab_went(world, name, args).result() == (False, mcptools.NOT_FROM_TAB_ERROR), name
    assert shells.ptys[3].written == [] and world["typed"] == []


def test_a_tool_with_no_headless_half_keeps_its_refusal(world, monkeypatch):
    monkeypatch.delattr(SessionTools, "_headless_open_in_editor")
    got = _tab_went(world, "open_in_editor", {"path": "a.py"})
    assert got.result() == (False, mcptools.NOT_FROM_TAB_ERROR)


def test_a_fallback_that_fails_passes_the_refusal_on(world, monkeypatch):
    def broken(*_args):
        raise RuntimeError("no")

    monkeypatch.setattr(world["tools"], "_headless_run_in_terminal", broken)
    got = _tab_went(world, "run_in_terminal", {"command": "ls"})
    assert got.result() == (False, mcptools.NOT_FROM_TAB_ERROR)


def test_with_no_link_every_call_is_gone(monkeypatch):
    """A widget with no app behind it and no harness link (PR-1.12b: the
    Phase 1 fallback loopback is gone, D21) is refused ``gone``, visibly."""
    from collins import apilink
    from collins.api.protocol import RequestRefused

    monkeypatch.setattr(apilink, "_current", None)
    assert apilink.current() is None
    with pytest.raises(RequestRefused) as refused:
        apilink.call({"t": "pr.detail", "url": "https://github.com/o/r/pull/1"})
    assert refused.value.error == protocol.ERROR_GONE


# -- show_image on the service (PR-2.7) -----------------------------------------------------


def test_show_image_resolves_and_registers_the_path_before_the_client_sees_it(world, tmp_path):
    """The event carries the absolute path the service resolved (a
    relative one against the agent's cwd), and the path is admitted for
    the session (D38) so the client's `kind=file` GET may read it."""
    from collins.service.blobs import ImageRegistry

    world["tools"].registry = registry = ImageRegistry()
    world["sessions"][0].cwd = str(tmp_path)
    (tmp_path / "shot.png").write_bytes(b"\x89PNG")
    client = attach(world)
    got = world["tools"].dispatch(4242, "show_image", {"path": "shot.png"})
    assert got == (True, "done")
    (event,) = client.events
    assert event["arguments"]["path"] == str(tmp_path / "shot.png")
    assert str(tmp_path / "shot.png") in registry.paths("sid-1")
    assert str(tmp_path / "shot.png") in registry.paths("h-sid-1")
    gone = world["tools"].dispatch(4242, "show_image", {"path": "gone.png"})
    assert gone == (False, "No such file: gone.png")


def test_show_image_of_a_url_is_downloaded_by_the_service_before_it_is_forwarded(world):
    fetched = []

    def fetch_remote(url, done):
        fetched.append(url)
        world["holder"]["done"] = done

    world["tools"]._fetch_remote = fetch_remote
    client = attach(world)
    url = "https://example.com/plot.png"
    got = world["tools"].dispatch(4242, "show_image", {"path": url})
    assert isinstance(got, mcptools.DeferredResult) and not got.resolved
    assert fetched == [url] and client.events == []  # nothing forwarded before the bytes are here
    world["holder"]["done"](None)
    assert got.resolved and got.result() == (True, "done")
    assert client.events[0]["arguments"]["path"] == url


def test_show_image_of_a_url_the_service_cannot_fetch_says_why(world):
    world["tools"]._fetch_remote = lambda url, done: done("The server answered 404 for " + url)
    client = attach(world)
    got = world["tools"].dispatch(4242, "show_image", {"path": "https://example.com/x.png"})
    assert got == (False, "The server answered 404 for https://example.com/x.png")
    assert client.events == []
    assert world["tools"].dispatch(4242, "show_image", {"path": "ftp://example.com/x.png"})[0] is False


def test_show_image_of_a_url_with_no_client_is_recorded_after_the_download(world):
    world["tools"]._fetch_remote = lambda url, done: done(None)
    got = world["tools"].dispatch(4242, "show_image", {"path": "https://example.com/x.png"})
    assert got == (True, tools_mod.SHOW_IMAGE_RECORDED)
    (record,) = world["state"].attachments["sid-1"]
    assert record["key"] == "https://example.com/x.png"


def test_show_image_of_a_dripping_url_answers_at_the_bound(world):
    """The deferred is bounded from the start (PR 612's review): a download
    that never lands answers the agent at TOOL_BOUND_S, and a late landing
    forwards nothing."""
    world["tools"]._fetch_remote = lambda url, done: world["holder"].update(done=done)
    client = attach(world)
    got = world["tools"].dispatch(4242, "show_image", {"path": "https://example.com/drip.png"})
    assert isinstance(got, mcptools.DeferredResult) and not got.resolved
    (bound,) = [ms for ms, _fn, _args in world["timers"].due.values()]
    assert bound == int(tools_mod.TOOL_BOUND_S * 1000)
    world["timers"].fire_all()
    assert got.result() == (False, "Timed out after 14s fetching https://example.com/drip.png")
    world["holder"]["done"](None)
    assert client.events == []


def test_show_image_of_a_url_that_lands_cancels_its_bound(world):
    world["tools"]._fetch_remote = lambda url, done: done(None)
    attach(world)
    got = world["tools"].dispatch(4242, "show_image", {"path": "https://example.com/x.png"})
    assert got == (True, "done") and world["timers"].due == {}


def test_notify_user_with_no_client_runs_the_notify_command(world):
    runs = []
    world["tools"].notifications = ServiceNotifications(
        world["state"],
        get_setting=lambda key: "notify-me" if key == "notify_command" else None,
        run_async=lambda fn: fn(),
        run=lambda template, env: runs.append((template, env)) or (0, ""),
    )
    got = world["tools"].dispatch(4242, "notify_user", {"message": "Done"})
    assert got == (True, tools_mod.NOTIFY_RECORDED)
    ((template, env),) = runs
    assert template == "notify-me"
    assert env["COLLINS_NOTIFY_KIND"] == "message" and env["COLLINS_NOTIFY_BODY"] == "Done"
    assert env["COLLINS_NOTIFY_SESSION"] == "sid-1"
    assert env["COLLINS_NOTIFY_URL"] == ""


def test_a_forks_message_links_to_the_forks_own_page(world, tmp_path, monkeypatch):
    """The link is read off the row the message is filed under, never the
    session a fork was started from."""
    items = {}
    for session_id, bridge in (("sid-1", "cse_0rigin0000"), ("sid-fork", "cse_f0rk000000")):
        path = tmp_path / f"{session_id}.jsonl"
        path.write_text(json.dumps({"type": "bridge-session", "bridgeSessionId": bridge}) + "\n")
        items[session_id] = SimpleNamespace(
            display_name=session_id, session=SimpleNamespace(project_name="p", jsonl_path=path)
        )
    runs = []
    tools = world["tools"]
    monkeypatch.setattr(tools.store, "get_item", items.get)
    monkeypatch.setattr(tools, "_row_id", lambda session: "sid-fork")
    tools.notifications = ServiceNotifications(
        world["state"],
        get_setting={"notify_command": "notify-me"}.get,
        run_async=lambda fn: fn(),
        run=lambda template, env: runs.append(env) or (0, ""),
    )
    assert tools.dispatch(4242, "notify_user", {"message": "Done"})[0] is True
    (env,) = runs
    assert env["COLLINS_NOTIFY_SESSION"] == "sid-fork"
    assert env["COLLINS_NOTIFY_URL"] == "https://claude.ai/code/session_f0rk000000"
