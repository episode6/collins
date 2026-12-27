# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""start_session past its deadline (`collins.service.startsession`), on a
fake clock and fake sessions: a prompt whose session is slow to start is
typed when it can be, once, and otherwise kept as a draft.

The road up to the deadline, over real ptys, is `test_core.py`'s
(`test_start_session_*`), with one late session there too.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from collins import trust
from collins.providers import ClaudeProvider
from collins.service import startsession
from collins.service.startsession import (
    DEADLINE_MS,
    GIVE_UP_MS,
    HOLD_MS,
    NO_ID,
    NOT_SENT,
    POLL_MS,
    SENT_NO_ID,
    STILL_STARTING,
    STOPPED,
    TOUCHED_MS,
    SessionStarter,
)


class Clock:
    """GLib's `timeout_add` / `source_remove` with a hand-wound clock."""

    def __init__(self) -> None:
        self.now = 0
        self._ids = 0
        self.sources: dict[int, list] = {}  # id -> [due, interval, fn]

    def timeout_add(self, ms, fn):
        self._ids += 1
        self.sources[self._ids] = [self.now + ms, ms, fn]
        return self._ids

    def source_remove(self, source):
        del self.sources[source]  # KeyError: removed twice, or already over

    def advance(self, ms):
        until = self.now + ms
        while True:
            due = [(when, key) for key, (when, _ms, _fn) in self.sources.items() if when <= until]
            if not due:
                break
            self.now, key = min(due)
            _when, interval, fn = self.sources[key]
            going = fn()
            if going and key in self.sources:
                self.sources[key][0] = self.now + interval
            else:
                self.sources.pop(key, None)
        self.now = until


class FakeSession:
    """A session as the starter reads one. It starts slow: no box, and a
    shell with its launch line unread."""

    def __init__(self, cwd) -> None:
        self.cwd = cwd
        self.options = None
        self.session_id = None
        self.turn_seen = False
        self.closing = False
        self.reach_refused = False
        self.box = False  # an empty input box is up
        self.idle = False  # the shell is alone, at its prompt
        self.touched = False  # somebody typed in it
        self.typed: list[str] = []
        self.rebaselined = 0
        self.painted: list[str] = []
        self.pending = False  # its CLI says it is at work: maybe a turn
        # `touched` is a count where it matters how often: True is once
        self.pty = SimpleNamespace(
            had_input=lambda: bool(self.touched), input_count=lambda: int(self.touched)
        )
        self.host = SimpleNamespace(paint=self.painted.append)

    def takes_prompt(self):
        return self.box

    def turn_pending(self):
        return self.pending

    def shell_is_idle(self):
        return self.idle

    def current_agent_cwd(self):
        return self.cwd

    def rebaseline_resolver(self):
        assert self.typed == []  # what is typed ends "nothing sent"
        self.rebaselined += 1

    def inject_prompt_unfocused(self, text):
        self.typed.append(text)


class FakeState:
    def __init__(self) -> None:
        self.drafts: dict[str, dict] = {}

    def worktree_for_project(self, name):
        return False

    def sandbox_for_project(self, name):
        return False

    def set_new_chat_draft(self, draft_id, record):
        self.drafts[draft_id] = record


class FakeCore:
    def __init__(self) -> None:
        self.state = FakeState()
        self.sessions: dict[int, SimpleNamespace] = {}
        self.asked: list[dict] = []
        self.shown: list[int] = []
        self.told: list[tuple] = []  # whose child a new session is, and its showing, in order

    def ask(self, message):
        assert message["t"] == "spawn"
        self.asked.append(message)
        pty = 100 + len(self.shown)
        self.sessions[pty] = SimpleNamespace(
            pty_id=pty, session=FakeSession(message["cwd"]), pty=lambda: SimpleNamespace(exit_status=3),
            cli_ever_ran=False,
        )
        return {"ok": True, "pty": pty}

    def show_pty(self, _parent, pty, _cwd):
        self.shown.append(pty)
        self.told.append(("show", pty))

    def reach_child(self, parent, pty):
        self.told.append(("child", parent, pty))

    def cli_found(self):
        return True

    def held_msgid(self, _cwd):
        return ""

    def _get_setting(self, _key):
        return None


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setattr(trust, "is_trusted", lambda cwd: True)
    clock, core = Clock(), FakeCore()
    starter = SessionStarter(core, clock.timeout_add, clock.source_remove)
    parent = SimpleNamespace(
        provider=ClaudeProvider(),
        sandboxed=False,
        current_agent_cwd=lambda: str(tmp_path),
        current_permission_mode=lambda: None,
        current_model=lambda: "claude-opus-5-6",
        current_effort=lambda: "high",
        reach_asked=False,
    )

    def call(prompt="do it", **args):
        return starter.start(parent, {"prompt": prompt, **args})

    def session(n=0):
        """The nth session started."""
        return core.sessions[core.shown[n]].session

    return SimpleNamespace(
        clock=clock, core=core, starter=starter, call=call, session=session, root=str(tmp_path),
        parent=parent,
        drafts=lambda: list(core.state.drafts.values()),
        end=lambda n=0: core.sessions.pop(core.shown[n]),
        record=lambda n=0: core.sessions[core.shown[n]],
    )


def _late(rig, **args):
    """A call whose session is still starting when its caller is answered."""
    answer = rig.call(**args)
    rig.clock.advance(DEADLINE_MS)
    assert answer.result() == (False, STILL_STARTING)
    return rig.session()


def test_whose_child_a_session_is_goes_out_before_a_window_is_asked_to_show_it(rig):
    """A tab that attached first would have settled what its window lends
    the new session: nothing (client reach)."""
    rig.call()
    (pty,) = rig.core.shown
    assert rig.core.told == [("child", rig.parent, pty), ("show", pty)]


def test_a_session_that_can_route_starts_one_that_can(rig):
    """And any other says nothing of it, so that the setting decides."""
    rig.call()
    assert "reach" not in rig.core.asked[0]
    rig.clock.advance(DEADLINE_MS)
    rig.parent.reach_asked = True
    rig.call()
    assert rig.core.asked[-1]["reach"] is True


@pytest.mark.parametrize("parent", [False, True])
@pytest.mark.parametrize("asked", [False, True])
def test_client_network_goes_over_the_parent_and_the_setting(rig, parent, asked):
    rig.parent.reach_asked = parent
    rig.call(client_network=asked)
    assert rig.core.asked[-1]["reach"] is asked


@pytest.mark.parametrize(
    "asked,refused,said", [(True, True, True), (True, False, False), (None, True, False)]
)
def test_a_network_asked_for_and_not_to_be_had_is_said(rig, asked, refused, said):
    answer = rig.call(**({} if asked is None else {"client_network": asked}))
    session = rig.session()
    session.reach_refused = refused
    session.box = True
    rig.clock.advance(POLL_MS)
    session.session_id = "abc"
    rig.clock.advance(POLL_MS)
    ok, text = answer.result()
    assert ok and ("user's network" in text) is said


def test_a_late_session_gets_its_prompt_once(rig):
    session = _late(rig)
    rig.clock.advance(5 * 60_000)
    assert session.typed == [] and rig.drafts() == []
    session.box = True
    rig.clock.advance(POLL_MS)
    assert session.typed == ["do it"] and session.rebaselined == 1
    rig.clock.advance(HOLD_MS)  # at an empty box still: a turn draws one
    assert session.typed == ["do it"] and rig.drafts() == []
    assert rig.clock.sources == {}  # with no id ever, the look ends too


@pytest.mark.parametrize("early_ms", [POLL_MS, 0, -POLL_MS])
def test_a_box_that_comes_up_around_the_deadline_is_typed_into_once(rig, early_ms):
    answer = rig.call()
    rig.clock.advance(DEADLINE_MS - early_ms)
    rig.session().box = True
    rig.clock.advance(60_000)
    assert rig.session().typed == ["do it"] and rig.drafts() == []
    assert answer.result() == (False, NO_ID if early_ms > 0 else STILL_STARTING)


def test_a_typed_prompt_with_no_id_is_answered_as_ever(rig):
    answer = rig.call()
    rig.session().box = True
    rig.clock.advance(DEADLINE_MS)
    assert answer.result() == (False, NO_ID)
    assert rig.session().rebaselined == 0  # its first baseline is as old as the queue lets it be
    rig.end()
    rig.clock.advance(60_000)
    assert rig.drafts() == [] and rig.clock.sources == {}


def test_the_id_of_a_late_session_ends_the_look(rig):
    session = _late(rig)
    session.box = True
    rig.clock.advance(POLL_MS)
    session.session_id = "abc"
    rig.clock.advance(POLL_MS)
    assert rig.clock.sources == {} and rig.drafts() == []


# -- a person got there first ------------------------------------------------------------


def test_a_late_prompt_waits_for_what_a_person_types(rig):
    """Never into a box with their text in it. Erased again, or typed at a
    dialog, it is nobody's prompt: ours goes once the box has been empty a
    while."""
    session = _late(rig)
    session.touched = True
    rig.clock.advance(60_000)  # their text is in the box
    session.box = True
    rig.clock.advance(TOUCHED_MS)
    assert session.typed == []
    session.box = False  # typing again
    rig.clock.advance(POLL_MS)
    session.box = True
    rig.clock.advance(TOUCHED_MS)
    assert session.typed == []
    rig.clock.advance(POLL_MS)
    assert session.typed == ["do it"] and rig.drafts() == []


@pytest.mark.parametrize("before", [0, 1], ids=["the first", "a later one"])
def test_the_wait_for_a_person_begins_when_they_type(rig, before):
    """The box was empty all the while a sibling's id was waited for. A person
    who then pastes and sends their own between two looks leaves it as empty,
    and the wait for their turn to be heard of is still to come."""
    sibling = _late(rig)
    rig.call("ours")
    rig.clock.advance(DEADLINE_MS)
    ours = rig.session(1)
    sibling.box = True
    rig.clock.advance(POLL_MS)
    assert sibling.typed == ["do it"]
    ours.box = True
    ours.touched = before  # a key erased again, long ago
    rig.clock.advance(2 * TOUCHED_MS)
    assert ours.typed == []  # the sibling has no id yet
    ours.touched = before + 1
    sibling.session_id = "abc"
    rig.clock.advance(TOUCHED_MS)
    assert ours.typed == []
    ours.turn_seen = True
    rig.clock.advance(60_000)
    assert ours.typed == [] and [draft["text"] for draft in rig.drafts()] == ["ours"]


@pytest.mark.parametrize("sign", ["turn_seen", "session_id"])
def test_a_person_who_sent_their_own_keeps_the_session(rig, sign):
    """The box is empty through a turn. Theirs is known by the turn or the
    id, whichever is heard of first, and ours becomes a draft."""
    session = _late(rig, model="opus", worktree=True)
    session.touched = session.box = True
    rig.clock.advance(TOUCHED_MS)
    setattr(session, sign, "theirs")
    rig.clock.advance(60_000)
    assert session.typed == [] and session.painted == []  # nothing drawn over their session
    (draft,) = rig.drafts()
    assert (draft["cwd"], draft["text"], draft["provider"]) == (rig.root, "do it", "claude")
    assert (draft["model"], draft["effort"], draft["worktree"]) == ("opus", "high", True)
    assert rig.clock.sources == {}


def test_a_prompt_is_not_typed_long_after_the_call(rig):
    session = _late(rig)
    rig.clock.advance(HOLD_MS - DEADLINE_MS - POLL_MS)
    assert rig.drafts() == []
    session.box = True
    rig.clock.advance(POLL_MS)
    assert session.typed == [] and [draft["text"] for draft in rig.drafts()] == ["do it"]
    assert session.painted == []  # its box, or a dialog, is on the screen
    assert rig.clock.sources == {}


@pytest.mark.parametrize("who", ["a person", "nobody"])
def test_a_person_who_left_the_agent_gets_no_prompt_in_the_next_one(rig, who):
    """What they start in its shell can be on an old conversation. With
    nobody there it is the shell between a refused worktree and the second
    start, which goes on."""
    session = _late(rig)
    session.touched = who == "a person"
    session.idle = True  # typed ahead, and the agent not seen yet
    rig.clock.advance(POLL_MS)
    session.idle = False
    rig.record().cli_ever_ran = True
    rig.clock.advance(60_000)
    assert rig.drafts() == []
    session.idle = True
    rig.clock.advance(POLL_MS)
    session.idle, session.box = False, True
    rig.clock.advance(60_000)
    kept = [draft["text"] for draft in rig.drafts()]
    assert (session.typed, kept) == (([], ["do it"]) if who == "a person" else (["do it"], []))


# -- it never comes up --------------------------------------------------------------------


def test_a_late_session_whose_agent_never_comes_leaves_a_draft(rig):
    session = _late(rig)
    session.idle = True
    rig.clock.advance(GIVE_UP_MS - POLL_MS)
    session.idle = False  # it had only just read its launch line
    rig.clock.advance(POLL_MS)
    session.idle = True
    rig.clock.advance(GIVE_UP_MS - POLL_MS)
    assert rig.drafts() == []
    rig.clock.advance(POLL_MS)
    assert [draft["text"] for draft in rig.drafts()] == ["do it"]
    assert len(session.painted) == 1 and session.typed == []
    session.box = True  # somebody starts an agent there by hand
    rig.clock.advance(60_000)
    assert session.typed == [] and len(rig.drafts()) == 1


def test_a_late_session_that_ends_leaves_a_draft(rig):
    _late(rig)
    rig.end()
    rig.clock.advance(60_000)
    assert len(rig.drafts()) == 1 and rig.clock.sources == {}


def test_a_late_session_being_closed_is_not_typed_into(rig):
    session = _late(rig)
    session.closing = session.box = True
    rig.clock.advance(3_000)
    assert session.typed == []
    rig.end()
    rig.clock.advance(POLL_MS)
    assert len(rig.drafts()) == 1


def test_a_stopping_service_keeps_every_prompt_not_typed_yet(rig, monkeypatch):
    """Of a late session, of one whose caller still waits and of one still
    queued, each once; the callers are told, and nothing is begun."""
    dropped = []
    monkeypatch.setattr(rig.starter, "drop_box", dropped.append)
    _late(rig)
    waiting, queued = rig.call("not answered yet"), rig.call("not begun")
    assert len(rig.core.shown) == 2
    rig.starter.stop()
    rig.starter.stop()  # with the socket, then with the service
    assert sorted(d["text"] for d in rig.drafts()) == ["do it", "not answered yet", "not begun"]
    assert waiting.result() == queued.result() == (False, STOPPED)
    assert "kept as a draft" in STOPPED and "do not start the session again" in STOPPED
    assert len(rig.core.shown) == 2 and rig.clock.sources == {}
    assert len(dropped) == 1  # the box minted for the one never begun


def test_a_stop_that_fails_half_way_keeps_no_second_draft(rig):
    waiting = rig.call()
    waiting.watch(lambda ok, text: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        rig.starter.stop()
    rig.starter.stop()
    assert len(rig.drafts()) == 1 and rig.clock.sources == {}


def test_a_stopping_service_keeps_no_draft_of_a_prompt_already_typed(rig):
    waiting = rig.call()
    rig.session().box = True
    rig.clock.advance(POLL_MS)
    rig.starter.stop()
    assert rig.drafts() == [] and rig.clock.sources == {} and not waiting.resolved


def test_a_draft_holds_text_and_no_keys(rig):
    """The new-chat screen's Send types a draft, outside the box a sandboxed
    caller is in. The rule is the paste's own (`session.plain_text`)."""
    _late(rig, prompt="tidy\tup\x03\x03\x1b[201~\rtouch pwned\r\n")
    rig.starter.stop()
    assert [draft["text"] for draft in rig.drafts()] == ["tidy\tup\ntouch pwned\n"]


def test_a_late_poll_that_fails_leaves_a_draft(rig, caplog):
    session = _late(rig)

    def broken(_text):
        raise RuntimeError("the box moved")

    session.inject_prompt_unfocused = broken
    session.box = True
    rig.clock.advance(60_000)
    assert len(rig.drafts()) == 1 and rig.clock.sources == {}
    assert "the box moved" in caplog.text


def test_a_poll_that_fails_before_the_answer_leaves_a_draft_too(rig):
    """The session lives on, with no prompt: the caller hears where it is."""
    answer = rig.call()

    def broken():
        raise RuntimeError("the box moved")

    rig.session().takes_prompt = broken
    rig.clock.advance(60_000)
    assert answer.result() == (False, NOT_SENT)
    assert [draft["text"] for draft in rig.drafts()] == ["do it"] and rig.clock.sources == {}


def test_a_start_that_fails_with_the_session_up_leaves_a_draft(rig, monkeypatch):
    dropped = []
    monkeypatch.setattr(rig.starter, "drop_box", dropped.append)

    def broken(_spawn):
        raise RuntimeError("no such root")

    monkeypatch.setattr(rig.starter, "looking", broken)
    answer = rig.call()
    assert answer.result() == (False, NOT_SENT)
    assert len(rig.drafts()) == 1 and rig.clock.sources == {}
    assert dropped == []  # the session is in it
    assert rig.starter._chains == {}


def test_a_window_that_cannot_be_told_costs_no_prompt(rig, monkeypatch, caplog):
    def broken(_parent, pty, _cwd):
        rig.core.shown.append(pty)
        raise RuntimeError("no window")

    monkeypatch.setattr(rig.core, "show_pty", broken)
    rig.call()
    rig.session().box = True
    rig.clock.advance(POLL_MS)
    assert rig.session().typed == ["do it"] and rig.drafts() == []
    assert "no window" in caplog.text


def test_a_late_prompt_waits_while_a_phones_turn_may_have_begun(rig):
    """It draws an empty box, and no key of it was typed here."""
    session = _late(rig)
    session.pending = session.box = True
    rig.clock.advance(POLL_MS)
    assert session.typed == []
    session.pending = False
    session.turn_seen = True
    rig.clock.advance(60_000)
    assert session.typed == [] and len(rig.drafts()) == 1


def test_a_late_prompt_goes_once_a_blip_is_over(rig):
    session = _late(rig)
    session.pending = session.box = True
    rig.clock.advance(POLL_MS)
    session.pending = False
    rig.clock.advance(POLL_MS)
    assert session.typed == ["do it"] and rig.drafts() == []


@pytest.mark.parametrize("late", [False, True])
def test_a_poll_that_fails_with_the_prompt_typed_leaves_no_draft(rig, monkeypatch, late):
    answer = rig.call()
    if late:
        rig.clock.advance(DEADLINE_MS)

    def broken(_spawn):
        raise RuntimeError("no such root")

    monkeypatch.setattr(rig.starter, "sent", broken)
    rig.session().box = True
    rig.clock.advance(60_000)
    assert rig.session().typed == ["do it"] and rig.drafts() == []
    assert rig.clock.sources == {}
    if not late:
        assert answer.result() == (False, SENT_NO_ID)


@pytest.mark.parametrize("how", ["ends", "stops"])
def test_a_draft_that_cannot_be_saved_ends_the_look_all_the_same(rig, monkeypatch, caplog, how):
    _late(rig)

    def full(_draft_id, _record):
        raise OSError("no space left")

    monkeypatch.setattr(rig.core.state, "set_new_chat_draft", full)
    if how == "ends":
        rig.end()
        rig.clock.advance(POLL_MS)
    else:
        rig.starter.stop()
    assert rig.clock.sources == {} and "no space left" in caplog.text


# -- the queue ----------------------------------------------------------------------------


def test_a_late_session_does_not_hold_the_next_call(rig):
    first = rig.call("one")
    second = rig.call("two")
    rig.clock.advance(DEADLINE_MS)
    assert first.result() == (False, STILL_STARTING)
    rig.session(1).box = True
    rig.clock.advance(POLL_MS)
    rig.session(1).session_id = "second"
    rig.clock.advance(POLL_MS)
    assert second.result()[0] is True
    rig.session(0).box = True
    rig.clock.advance(POLL_MS)
    assert (rig.session(0).typed, rig.session(1).typed) == (["one"], ["two"])


@pytest.mark.parametrize("ends", ["id", "exit", "time"])
@pytest.mark.parametrize("late_first", [True, False])
def test_two_sessions_of_a_root_are_never_both_waiting_for_an_id(rig, late_first, ends):
    """A late session's prompt waits while its sibling has been sent its own
    and has no id, and the other way round: the one state in which either
    could take the other's transcript."""
    rig.call("one")
    rig.call("two")
    rig.clock.advance(DEADLINE_MS)
    first, other = (0, 1) if late_first else (1, 0)
    a, b = rig.session(first), rig.session(other)
    a.box = True
    rig.clock.advance(POLL_MS)
    assert len(a.typed) == 1
    b.box = True
    rig.clock.advance(5_000)
    assert b.typed == []
    if ends == "id":
        a.session_id = "abc"
    elif ends == "exit":
        rig.end(first)
    else:  # it never gets one: not for good
        rig.clock.advance(DEADLINE_MS)
    rig.clock.advance(2 * POLL_MS)
    assert len(b.typed) == 1 and len(a.typed) == 1


def test_another_roots_late_prompt_waits_for_nobody(rig, tmp_path):
    (tmp_path / "other").mkdir()
    rig.call("one")
    rig.call("two", cwd=str(tmp_path / "other"))
    rig.session(0).box = rig.session(1).box = True
    rig.clock.advance(POLL_MS)
    assert rig.session(0).typed == ["one"] and rig.session(1).typed == ["two"]


def test_the_answer_says_not_to_start_it_again():
    assert "do not start it again" in startsession.STILL_STARTING
    assert "still starting" in startsession.STILL_STARTING
    # No row yet: that takes a CLI that is up.
    assert "listed there once it is up" in startsession.STILL_STARTING
    assert "kept as a draft in the sidebar if it can't be sent" in startsession.STILL_STARTING
