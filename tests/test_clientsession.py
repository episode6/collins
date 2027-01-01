# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""The client's mirror of a service session (collins.clientsession): every
`session` field lands on the attribute the tab's forwarder reads, the reads
answer from the mirror with no round trip, and each request the tab makes
is the message of api.protocol it should be, through a fake client that
records them and answers as the test says (PR-1.12a, spec §3.19)."""

import pytest

from collins import apilink, editorfiles
from collins.api import protocol
from collins.api.protocol import RequestRefused
from collins.clientsession import (
    PROMPT_LOST,
    PROMPT_OWED,
    PROMPT_TYPED,
    ClientSession,
    prompt_outcome,
)
from collins.providers import ClaudeProvider, EnteredPrompt, SessionOptions

ID = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
OTHER = "1f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"


class FakeClient:
    """Records every request; answers each with what `replies` holds for
    its type (a dict), or refuses it (a RequestRefused)."""

    def __init__(self):
        self.sent = []
        self.replies = {}
        self.refuse = set()
        self.waiting = []

    def request(self, message):
        checked = protocol.validate(dict(message, id=1), protocol.CLIENT)
        assert isinstance(checked, protocol.Message), checked
        self.sent.append(message)
        if message["t"] in self.refuse:
            raise RequestRefused(protocol.ERROR_REFUSED, "no", {})
        return dict(self.replies.get(message["t"], {}))

    def send(self, message, on_reply=None, on_refused=None):
        """`Link.send`: held until the test lands it, as a socket would."""
        checked = protocol.validate(dict(message, id=1), protocol.CLIENT)
        assert isinstance(checked, protocol.Message), checked
        self.sent.append(message)
        self.waiting.append((message, on_reply, on_refused))

    def land(self):
        message, on_reply, on_refused = self.waiting.pop(0)
        if message["t"] in self.refuse:
            on_refused(RequestRefused(protocol.ERROR_REFUSED, "no", {}))
        else:
            on_reply(dict(self.replies.get(message["t"], {})))


@pytest.fixture
def mirror():
    client = FakeClient()
    session = ClientSession(
        request=client.request,
        send=client.send,
        provider=ClaudeProvider(),
        cwd="/home/u/project",
        options=SessionOptions(model="opus"),
    )
    session.pty, session.handle = 7, "s-4"
    return session, client


def event(**fields):
    return {"t": "session", "pty": 7, "handle": "s-4", **fields}


# -- the fields --------------------------------------------------------------------


def test_the_identity_is_seeded_from_the_tabs_arguments(mirror):
    session, _client = mirror
    assert session.session_id is None and session.cwd == "/home/u/project"
    assert session.options == SessionOptions(model="opus")
    assert session.current_model() == "opus"  # the options, until the transcript says


def test_a_forks_tab_remembers_what_it_forked(mirror):
    """The service's first word on a fork is that it is a new session: no
    fork, no id, then one of its own."""
    session, client = mirror
    assert session.fork_origin is None  # a new session's

    def opened(**kwargs):
        return ClientSession(request=client.request, send=client.send, provider=ClaudeProvider(), **kwargs)

    assert opened(session_id=ID).fork_origin is None  # a resume's
    fork = opened(session_id=ID, fork=True)
    assert fork.fork_origin == ID
    fork.apply(event(fork=False, session=None))
    assert (fork.fork, fork.session_id, fork.fork_origin) == (False, None, ID)
    fork.apply(event(session=OTHER, fork_origin=OTHER))
    assert (fork.session_id, fork.fork_origin) == (OTHER, ID)


def test_a_fork_inherits_what_its_origin_had_at_the_first_ask(mirror):
    session, client = mirror
    fork = ClientSession(
        request=client.request, send=client.send, provider=ClaudeProvider(), session_id=ID, fork=True
    )
    fork.apply(event(fork=False, session=OTHER))
    assert fork.inherits("pull/1", ["pull/1", "pull/2"])
    assert not fork.inherits("pull/3", ["pull/1", "pull/2", "pull/3"])  # its origin's since: news here
    assert fork.inherits("pull/2", [])  # and one its origin lost is still none
    assert not session.inherits("pull/1", ["pull/1"])  # no fork


def test_every_field_lands_on_the_attribute_the_forwarder_reads(mirror):
    session, _client = mirror
    changed = session.apply(
        event(
            session=ID,
            fork=True,
            options={"model": "sonnet", "effort": "high", "add_dirs": ["/x"], "sandbox": True},
            continue_recent=True,
            cwd="/home/u/project",
            agent_cwd="/home/u/project/.claude/worktrees/x",
            pid=4242,
            resolver_cwd="/home/u/project",
            initial_command="claude",
            worktree_launch=True,
            new_chat_prompt="hi",
            shells_follow_armed=True,
            closing=False,
            sandboxed=True,
            sandbox_box="b" * 32,
            sandbox_plan_path="/run/plan.json",
            defaults_owed=True,
            can_restart=True,
            takes_prompt=False,
            entered={"text": "half", "rows_below": 1},
            prompt_block="This session isn't at an empty prompt.",
            unstarted=False,
            foreign_paste=False,
            side_panel={"columns": 67, "of": 159},
            agent_running=True,
            running_command=True,
            model="claude-opus-5-5",
            effort="max",
            permission_mode="acceptEdits",
            transcript_path="/home/u/.claude/projects/p/" + ID + ".jsonl",
            prs=[{"url": "https://github.com/o/r/pull/1", "number": 1}],
            touched_files=["/home/u/project/a.py"],
            attachments=[{"key": "/x.png"}],
            ledger_armed=True,
            busy=True,
        )
    )
    assert session.session_id == ID and session.fork is True
    assert session.options == SessionOptions(model="sonnet", effort="high", add_dirs=("/x",), sandbox=True)
    assert session.continue_recent is True
    assert session.current_agent_cwd() == "/home/u/project/.claude/worktrees/x"
    assert session.child_pid() == 4242
    assert session.initial_command == "claude" and session.worktree_launch is True
    assert session.new_chat_prompt == "hi" and session.shells_follow_armed is True
    assert session.side_panel == {"columns": 67, "of": 159}
    assert session.sandboxed and session.sandbox_box == "b" * 32
    assert session.sandbox_plan_path == "/run/plan.json" and session.can_restart_sandboxed()
    assert session.takes_prompt_now() is False
    assert session.entered_prompt() == EnteredPrompt(text="half", rows_below=1)
    assert session.prompt_block_text() == "This session isn't at an empty prompt."
    assert session.has_running_command() and session.agent_is_running()
    assert session.model == "claude-opus-5-5" and session.current_model() == "claude-opus-5-5"
    assert session.current_effort() == "max" and session.current_permission_mode() == "acceptEdits"
    assert session.transcript_path.endswith(".jsonl")
    assert session.prs[0]["number"] == 1 and session.touched_files == ["/home/u/project/a.py"]
    assert session.attachments == [{"key": "/x.png"}] and session.ledger_armed and session.busy
    assert "session_id" in changed and "options" in changed and "busy" in changed


def test_a_partial_event_leaves_the_other_fields_as_they_were(mirror):
    """The snapshot comes whole on attach and changed fields after (D28):
    a field an event leaves out keeps its value."""
    session, _client = mirror
    session.apply(
        event(
            session=ID, agent_cwd="/a", takes_prompt=True, model="claude-opus-5-5",
            prs=[{"url": "https://github.com/o/r/pull/1", "number": 1}], busy=True,
        )
    )
    assert session.apply(event(takes_prompt=False)) == {"takes_prompt"}
    assert session.session_id == ID and session.current_agent_cwd() == "/a"
    assert session.current_model() == "claude-opus-5-5" and session.busy is True
    assert session.prs == [{"url": "https://github.com/o/r/pull/1", "number": 1}]
    assert session.takes_prompt_now() is False


def test_only_what_moved_is_reported(mirror):
    session, _client = mirror
    session.apply(event(takes_prompt=True, agent_cwd="/a"))
    assert session.apply(event(takes_prompt=True)) == set()
    assert session.apply(event(takes_prompt=False)) == {"takes_prompt"}
    assert session.takes_prompt_now() is False


def test_the_one_shots_are_reported_whenever_sent(mirror):
    session, _client = mirror
    assert session.apply(event(landed=True)) == {"landed"}
    assert session.apply(event(landed=True)) == {"landed"}
    assert session.apply(event(reset=True, finished=True)) == {"reset", "finished"}
    assert session.apply(event(forked="1f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0")) == {"forked"}
    assert session.forked == "1f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
    assert session.apply(event(landed=False)) == set()


def test_an_event_for_another_pty_is_ignored(mirror):
    session, _client = mirror
    assert session.apply({"t": "session", "pty": 8, "handle": "s-9", "takes_prompt": True}) == set()
    assert session.takes_prompt_now() is False


def test_the_exit_blanks_the_reads(mirror):
    session, _client = mirror
    session.apply(event(takes_prompt=True, running_command=True, agent_running=True, pid=1, unstarted=True))
    session.exit()
    assert not session.takes_prompt_now() and not session.has_running_command()
    assert not session.agent_is_running() and session.child_pid() is None
    assert not session.unstarted_thread()
    assert session.prompt_block_text()  # a gone session takes no prompt


@pytest.mark.parametrize(
    ("fields", "takes"),
    [
        ({"agent_running": True, "takes_prompt": True}, True),
        ({"agent_running": True, "entered": {"text": "half", "rows_below": 0}}, True),
        ({"agent_running": True}, False),  # still starting, or a dialog in the box's place
        ({"agent_running": True, "entered": {"text": "[Pasted text #1]"}, "foreign_paste": True}, False),
        ({"agent_running": False, "takes_prompt": True}, False),
        ({"agent_running": False, "entered": {"text": "half", "rows_below": 0}}, False),
    ],
)
def test_a_composer_is_raised_unasked_only_over_a_drawn_box(mirror, fields, takes):
    session, _requests = mirror
    session.apply(event(**fields))
    assert session.takes_composer() is takes
    session.exit()
    assert not session.takes_composer()


def test_the_cli_has_exited_only_once_it_was_seen_up(mirror):
    """Should-fix 5 of PR 605's review: `running_command` is False until
    the CLI's first output settles, so a fresh spawn or an attach is not a
    shell left after its CLI; it is one once the CLI was seen and has gone,
    or the pty exited."""
    session, _client = mirror
    assert not session.cli_exited()  # nothing landed yet: the CLI is coming up
    session.apply(event(running_command=False, takes_prompt=False))
    assert not session.cli_exited()
    session.apply(event(running_command=True))
    assert session.cli_seen and not session.cli_exited()
    session.apply(event(running_command=False))
    assert session.cli_exited()  # the shell has the terminal back
    session.apply(event(running_command=True))  # a restart in the same shell
    assert not session.cli_exited()
    session.exit()
    assert session.cli_exited()


def test_the_model_and_effort_fall_back_to_the_options_while_the_transcript_is_silent(mirror):
    session, _client = mirror
    assert session.current_model() == "opus" and session.current_effort() == ""
    session.apply(event(model=None, effort=None))
    assert session.current_model() == "opus"
    assert session.model is None  # the footer hides the chip on None


# -- the requests --------------------------------------------------------------------


def test_prompts_switches_and_writes_are_the_protocols_requests(mirror):
    session, client = mirror
    session.inject_prompt("hello")
    session.inject_prompt_unfocused("hi\nthere")
    session.switch_model("sonnet", composer_open=True)
    session.switch_effort("max")
    session.write_text(" @a.py ")
    assert client.sent == [
        {"t": "prompt", "pty": 7, "text": "hello", "focus": True},
        {"t": "prompt", "pty": 7, "text": "hi\nthere", "focus": False},
        {"t": "switch", "pty": 7, "model": "sonnet", "composer_open": True},
        {"t": "switch", "pty": 7, "effort": "max", "composer_open": False},
        {"t": "write", "pty": 7, "text": " @a.py "},
    ]
    # A drop's tokens: the service puts the leading space in front.
    session.write_mention("@b.py @c.py ")
    assert client.sent[-1] == {"t": "write", "pty": 7, "text": "@b.py @c.py ", "mention": True}


@pytest.mark.parametrize("ask", [
    lambda s: s.inject_prompt("hi"),
    lambda s: s.inject_prompt_unfocused("hi"),
    lambda s: s.write_text("hi"),
    lambda s: s.write_mention("@a.png "),
    lambda s: s.switch_model("opus"),
    lambda s: s.switch_effort("high"),
    lambda s: s.send_composed("hi", lambda: None),
    lambda s: s.begin_cut(),
    lambda s: s.cancel_cut(),
    lambda s: s.restore_draft("hi"),
    lambda s: s.mention("/p/a.py"),
    lambda s: s.begin_close("/exit"),
    lambda s: s.nudge_exit(),
    lambda s: s.relaunch_without_worktree(),
    lambda s: s.probe_call("inject_prompt", "hi"),
    lambda s: s.probe_set("session_id", None),
])
def test_a_request_that_may_reach_the_cli_touches_the_session(mirror, ask):
    session, _client = mirror
    assert not session.touched
    ask(session)
    assert session.touched


def test_the_requests_that_only_keep_the_mirror_touch_nothing(mirror):
    session, client = mirror
    session.set_transcript_path("/t.jsonl")
    session.relocate_transcript("/t.jsonl")
    session.request_update()
    session.restore_prs([{"url": "u"}])
    session.judge_cwd("/p", "/p")
    session.set_shells_follow_armed(True)
    session.arm_resolver()
    session.end_close()
    session.probe("fork")
    assert len(client.sent) == 9
    assert not session.touched


@pytest.mark.parametrize("held, before, now, outcome", [
    (True, "s-a-1", "s-a-1", PROMPT_OWED),
    (True, "s-a-1", "s-b-1", PROMPT_OWED),
    (False, "s-a-1", "s-a-1", PROMPT_TYPED),
    (False, "s-a-1", "s-b-1", PROMPT_LOST),  # a restarted service answers for the pty
    (False, "", "s-b-1", PROMPT_TYPED),
    (False, "s-a-1", None, PROMPT_TYPED),
])
def test_what_became_of_a_first_prompt(held, before, now, outcome):
    assert prompt_outcome(held=held, handle_before=before, handle_now=now) == outcome


def test_a_send_clears_the_composer_only_when_it_went(mirror):
    session, client = mirror
    cleared = []
    client.replies["send"] = {"sent": False}
    session.send_composed("draft", lambda: cleared.append(1))
    assert cleared == []
    assert client.sent[-1] == {"t": "send", "pty": 7, "text": "draft", "composer_open": True}
    client.replies["send"] = {"sent": True}
    session.send_composed("draft", lambda: cleared.append(2))
    assert cleared == [2]


def test_the_cut_is_begun_and_called_off_by_handle(mirror):
    session, client = mirror
    client.replies["cut"] = {"handle": "cut-3"}
    assert session.begin_cut() == "cut-3"
    session.cancel_cut("cut-3")
    session.cancel_cut()
    assert client.sent == [
        {"t": "cut", "pty": 7},
        {"t": "cut.cancel", "pty": 7, "handle": "cut-3"},
        {"t": "cut.cancel", "pty": 7},
    ]
    client.refuse.add("cut")
    assert session.begin_cut() is None
    assert session.cut_refusal == "no"  # D55: the refusal's msgid, for the tab to paint
    client.refuse.discard("cut")
    client.replies["cut"] = {"handle": "cut-4"}
    assert session.begin_cut() == "cut-4" and session.cut_refusal is None


def test_a_person_who_writes_is_said_once_per_pty_and_link(mirror):
    session, client = mirror
    word = {"t": "composing", "pty": 7}
    session.relinked()
    assert client.sent == []  # nobody has
    session.composing()
    session.composing()
    assert client.sent == [word]
    assert session.touched is False  # it puts nothing in the box
    session.relinked()  # another service maybe, which nobody has told
    session.composing()
    assert client.sent == [word, word]
    session.pty = 8
    session.composing()
    assert client.sent[2:] == [{"t": "composing", "pty": 8}]
    session.exited = True
    session.relinked()
    session.composing()
    assert len(client.sent) == 3


def test_a_service_that_does_not_know_who_writes_is_not_asked_again(mirror):
    session, client = mirror
    client.refuse.add("composing")
    session.composing()
    client.land()
    session.composing()
    assert client.sent == [{"t": "composing", "pty": 7}]


def test_who_writes_before_there_is_a_pty_is_said_once_there_is_one():
    client = FakeClient()
    session = ClientSession(request=client.request, send=client.send, provider=ClaudeProvider())
    session.composing()
    session.composing()
    assert client.sent == []
    session.apply(event())  # by whichever road the pty comes
    assert client.sent == [{"t": "composing", "pty": 7}]
    session.composing()
    session.pty = None
    session.pty = 7
    session.pty = 8  # owed once: another pty hears of it at the next change
    assert client.sent == [{"t": "composing", "pty": 7}]


def test_a_session_that_nobody_wrote_to_owes_nothing(mirror):
    session, client = mirror
    session.pty = 8
    assert client.sent == []


def test_nothing_is_owed_after_the_exit(mirror):
    session, client = mirror
    session.exit()
    session.composing()
    session.pty = None
    session.composing()
    session.exited = False
    session.pty = 8
    assert client.sent == []


def test_what_is_owed_is_not_said_without_the_family(monkeypatch):
    client = FakeClient()
    session = ClientSession(request=client.request, send=client.send, provider=ClaudeProvider())
    session.composing()
    monkeypatch.setattr(apilink, "has", lambda cap: False)
    session.pty = 7
    assert client.sent == []


def test_a_draft_goes_back_through_the_service(mirror):
    session, client = mirror
    client.replies["draft.restore"] = {"restored": True}
    assert session.restore_draft("kept") is True
    client.replies["draft.restore"] = {"restored": False}
    assert session.restore_draft("kept") is False
    assert session.restore_draft("") is True  # nothing to put back


def test_the_mention_answers_the_refusals_reason(mirror):
    session, client = mirror
    assert session.mention("/home/u/project/a.py", 2, 4) is None
    assert client.sent[-1] == {
        "t": "mention", "pty": 7, "path": "/home/u/project/a.py", "start_line": 2, "end_line": 4,
    }
    client.refuse.add("mention")
    assert session.mention("/home/u/project/a.py") == "no"


def test_the_transcript_and_the_resolver_requests(mirror):
    session, client = mirror
    session.set_transcript_path("/t.jsonl")
    session.set_transcript_path(None)
    session.relocate_transcript("/w.jsonl")
    session.request_update(discover=True)
    session.restore_prs([{"url": "https://github.com/o/r/pull/1"}, "junk"])
    session.arm_resolver()
    assert [m["t"] for m in client.sent] == [
        "transcript.set", "transcript.set", "transcript.relocate", "transcript.update",
        "prs.restore", "resolver.arm",
    ]
    assert client.sent[0]["path"] == "/t.jsonl" and client.sent[1]["path"] is None
    assert client.sent[3]["discover"] is True
    assert client.sent[4]["records"] == [{"url": "https://github.com/o/r/pull/1"}]


@pytest.fixture
def no_families():
    """A link whose last hello listed no family (D5)."""

    class Bare(apilink.Link):
        def __init__(self) -> None:
            super().__init__()
            self.families = frozenset()

    apilink.set_current(Bare())
    yield
    apilink.set_current(None)


def test_with_no_family_the_session_sends_none_of_their_requests(mirror, no_families):
    session, client = mirror
    assert session.begin_cut() is None
    session.cancel_cut()
    session.composing()
    session.request_update(True)
    session.relocate_transcript("/x")
    session.set_transcript_path("/x")
    session.restore_prs([{"url": "u"}])
    session.end_close()
    session.nudge_exit()
    session.relaunch_without_worktree()
    session.set_shells_follow_armed(True)
    assert session.shells_follow_armed is True  # the flag is the tab's alone
    assert session.restore_draft("a draft") is False  # so it stays in the stash
    assert session.judge_cwd("/x", "/y") is None
    scopes = []
    session.settle_cwd("/x", "/y", scopes.append)
    assert scopes == [None]
    assert session.restart_sandboxed() is False
    assert client.sent == []


def test_an_exit_goes_out_with_no_families(mirror, no_families):
    session, client = mirror
    assert session.begin_close("\x03\x03") is True
    assert client.sent[-1]["t"] == "close" and client.sent[-1]["mode"] == "exit"


def test_with_no_composer_a_send_is_a_prompt_into_an_empty_box(mirror, no_families):
    session, client = mirror
    cleared = []
    session.send_composed("a draft", lambda: cleared.append(True))
    assert client.sent[-1] == {
        "t": "prompt",
        "pty": 7,
        "text": "a draft",
        "focus": False,
        "when_empty": True,
    }
    assert cleared == [True]
    client.refuse.add("prompt")
    said = []
    cleared.clear()
    session.send_composed("another", lambda: cleared.append(True), on_refused=lambda: said.append(True))
    assert cleared == [] and said == [True]


def test_with_no_composer_a_switch_types_the_command(mirror, no_families):
    session, client = mirror
    session.switch_model("opus")
    assert client.sent[-1] == {
        "t": "prompt",
        "pty": 7,
        "text": "/model opus",
        "focus": True,
        "when_empty": True,
    }
    session.switch_effort("low")
    assert client.sent[-1]["text"] == "/effort low"
    client.refuse.add("prompt")
    said = []
    session.switch_model("sonnet", on_refused=lambda: said.append(True))
    assert said == [True]


def test_with_no_composer_a_mention_is_written(mirror, no_families):
    session, client = mirror
    assert session.mention("/home/u/project/a.py") is None
    assert client.sent[-1]["t"] == "write" and client.sent[-1]["mention"] is True
    assert "a.py" in client.sent[-1]["text"]


def test_the_cwd_settles_as_a_follow_scope(mirror):
    session, client = mirror
    scopes = []
    client.replies["cwd.settle"] = {"scope": "auto"}
    session.settle_cwd("/home/u/project/.claude/worktrees/x", "/home/u/project", scopes.append)
    assert scopes == []  # the tick never waits on the service (spec §2.3): it lands later
    client.land()
    assert scopes == [editorfiles.FollowScope.AUTO]
    client.replies["cwd.settle"] = {"scope": "offer"}
    session.settle_cwd("/elsewhere", "/home/u/project", scopes.append)
    client.land()
    assert scopes[-1] is editorfiles.FollowScope.OFFER
    client.replies["cwd.settle"] = {"scope": ""}
    session.settle_cwd(None, "/home/u/project", scopes.append)
    client.land()
    assert scopes[-1] is None
    client.refuse.add("cwd.settle")
    scopes.clear()
    session.settle_cwd("/x", "/home/u/project", scopes.append)
    client.land()
    assert scopes == [None]
    session.set_shells_follow_armed(False)
    assert client.sent[-1] == {"t": "shells.follow", "pty": 7, "armed": False}
    assert session.shells_follow_armed is False


def test_the_close_flows_are_requests(mirror):
    session, client = mirror
    assert session.begin_close("\x03\x03") is True
    session.nudge_exit()
    session.end_close()
    session.relaunch_without_worktree()
    assert client.sent == [
        {"t": "close", "pty": 7, "mode": "exit", "text": "\x03\x03"},
        {"t": "close.nudge", "pty": 7},
        {"t": "close.end", "pty": 7},
        {"t": "restart.worktreeless", "pty": 7},
    ]
    client.refuse.add("close")
    assert session.begin_close("\x03\x03") is False  # the window forces it


def test_the_restart_goes_by_the_box(mirror):
    session, client = mirror
    assert session.restart_sandboxed() is False  # no box: nothing to restart
    session.apply(event(sandbox_box="b" * 32))
    assert session.restart_sandboxed() is True
    assert client.sent[-1] == {"t": "sandbox.restart", "box": "b" * 32, "pty": 7, "handle": "s-4"}
    client.refuse.add("sandbox.restart")
    assert session.restart_sandboxed() is False


def test_nothing_is_asked_before_the_spawn_or_after_the_exit():
    client = FakeClient()
    session = ClientSession(request=client.request, send=client.send, provider=ClaudeProvider())
    session.inject_prompt("x")
    session.begin_cut()
    assert client.sent == []
    session.pty = 7
    session.exit()
    session.write_text("x")
    assert client.sent == []


def test_a_refusal_fails_soft(mirror):
    session, client = mirror
    client.refuse.add("prompt")
    session.inject_prompt("x")  # logged, not raised


# -- the probe (D27) ----------------------------------------------------------------------


def test_the_probe_reads_sets_and_calls_by_name(mirror):
    session, client = mirror
    client.replies["debug.session.get"] = {"value": {"a": 1}}
    assert session.probe("finish_ledger.armed") == {"a": 1}
    session.probe_set("session_id", ID)
    client.replies["debug.session.call"] = {"value": "ok"}
    assert session.probe_call("transcript.set_path", "/t.jsonl", discover=True) == "ok"
    assert client.sent[-2:] == [
        {"t": "debug.session.set", "pty": 7, "name": "session_id", "value": ID},
        {
            "t": "debug.session.call",
            "pty": 7,
            "name": "transcript.set_path",
            "args": ["/t.jsonl"],
            "kwargs": {"discover": True},
        },
    ]


def test_a_refused_probe_is_an_error_and_a_gone_pty_is_none(mirror):
    session, client = mirror
    client.refuse.add("debug.session.get")
    with pytest.raises(RuntimeError):
        session.probe("session_id")
    session.exit()
    assert session.probe("session_id") is None and session.probe_call("child_pid") is None


# -- the decisions the tab makes on the session's events --------------------------------


def test_the_cuts_three_states_decide_what_the_tab_does():
    """`seeded` seeds an open composer and stashes for a closed one (the
    erase can land after the cancel, over a socket); `refused` lowers an
    open composer and asks nothing of a closed one; `cancelled` asks
    nothing — the service let the handle go."""
    from collins.clientsession import CUT_IGNORE, CUT_REFUSE, CUT_SEED, CUT_STASH

    assert ClientSession.cut_action("seeded", True) == CUT_SEED
    assert ClientSession.cut_action("seeded", False) == CUT_STASH
    assert ClientSession.cut_action("refused", True) == CUT_REFUSE
    assert ClientSession.cut_action("refused", False) == CUT_IGNORE
    assert ClientSession.cut_action("cancelled", True) == CUT_IGNORE
    assert ClientSession.cut_action(None, True) == CUT_IGNORE


def test_a_seed_under_an_unknown_handle_is_never_dropped():
    """Should-fix 5 of the review: over a socket the `seeded` event can
    outrun the `cut` reply that names its handle (D26: events on the
    primary connection, the reply on the sync channel), and the tab used
    to `return` on a handle it did not know — the box erased, the text
    gone. An unknown handle's seed is the closed-composer case: stashed."""
    from collins.clientsession import CUT_IGNORE, CUT_STASH

    assert ClientSession.cut_action("seeded", True, known=False) == CUT_STASH
    assert ClientSession.cut_action("seeded", False, known=False) == CUT_STASH
    assert ClientSession.cut_action("refused", True, known=False) == CUT_IGNORE
    assert ClientSession.cut_action("cancelled", True, known=False) == CUT_IGNORE


def test_the_close_budget_is_the_forced_close():
    assert ClientSession.close_action("budget") == "force"
    assert ClientSession.close_action("exited") is None
    assert ClientSession.close_action(None) is None


def test_a_prompt_only_into_an_empty_box_says_so_and_reports_the_refusal(mirror):
    session, client = mirror
    assert session.inject_prompt("go", when_empty=True) is True
    assert client.sent[-1] == {"t": "prompt", "pty": 7, "text": "go", "focus": True, "when_empty": True}
    assert session.inject_prompt_unfocused("go", when_empty=True) is True
    assert client.sent[-1] == {"t": "prompt", "pty": 7, "text": "go", "focus": False, "when_empty": True}
    client.refuse.add("prompt")
    assert session.inject_prompt("go", when_empty=True) is False
    assert session.inject_prompt("") is False


def test_a_field_the_mirror_has_no_home_for_is_dropped(mirror):
    """A newer service's field (rule 5): never set on the mirror, never
    reported as moved."""
    session, _client = mirror
    assert session.apply(event(brand_new_fact=1, takes_prompt=True)) == {"takes_prompt"}
    assert not hasattr(session, "brand_new_fact")
