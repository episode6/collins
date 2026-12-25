import json
import threading

import pytest

from collins import bgstatus
from collins.bgstatus import (
    BackgroundStatusPoller,
    ListUnreadable,
    fetch_background_busy_ids,
    fetch_background_ids,
    match_background_fork,
)
from collins.providers import BackgroundAgent, ClaudeProvider, Provider


class FakeThread:
    """Captures thread targets instead of running them, so tests drive the
    fetch → _apply flow synchronously."""

    started: list["FakeThread"] = []

    def __init__(self, target=None, daemon=None) -> None:
        self.target = target

    def start(self) -> None:
        FakeThread.started.append(self)


@pytest.fixture
def fake_threads(monkeypatch):
    FakeThread.started = []
    monkeypatch.setattr(threading, "Thread", FakeThread)
    return FakeThread.started


def test_apply_diffs_sets_and_notifies():
    changes = []
    poller = BackgroundStatusPoller(fetch=set, on_change=changes.append)
    poller._apply({"a", "b"})
    assert poller.background_ids == {"a", "b"}
    assert changes == [{"a", "b"}]
    # Symmetric difference: departed ids re-sync too, not just arrivals.
    poller._apply({"b", "c"})
    assert poller.background_ids == {"b", "c"}
    assert changes[-1] == {"a", "c"}


def test_apply_unchanged_set_does_not_notify():
    changes = []
    poller = BackgroundStatusPoller(fetch=set, on_change=changes.append)
    poller._apply({"a"})
    poller._apply({"a"})
    assert changes == [{"a"}]


def test_apply_none_keeps_last_known_ids():
    # A fetch that raised reports None: keep the last-known set rather than
    # clearing every dot on a transient failure.
    changes = []
    poller = BackgroundStatusPoller(fetch=set, on_change=changes.append)
    poller._apply({"a"})
    poller._apply(None)
    assert poller.background_ids == {"a"}
    assert changes == [{"a"}]


def test_refresh_coalesces_concurrent_requests(fake_threads):
    poller = BackgroundStatusPoller(fetch=lambda: {"a"})
    poller.refresh()
    poller.refresh()  # lands while the first fetch is "in flight"
    poller.refresh()
    assert len(fake_threads) == 1
    # Completing the in-flight fetch runs exactly one queued follow-up.
    poller._apply({"a"})
    assert len(fake_threads) == 2
    poller._apply({"a"})
    assert len(fake_threads) == 2


def test_refresh_after_stop_is_a_noop(fake_threads):
    poller = BackgroundStatusPoller(fetch=set)
    poller.stop()
    poller.refresh()
    assert fake_threads == []


def test_set_polling_starts_once_and_stops(fake_threads):
    poller = BackgroundStatusPoller(fetch=set)
    poller.set_polling(True)
    poller.set_polling(True)  # idempotent: one timer, one refresh
    assert len(fake_threads) == 1
    assert poller._poll_source is not None
    poller.set_polling(False)
    assert poller._poll_source is None
    poller.stop()


def test_fetch_background_ids_unions_providers(monkeypatch):
    monkeypatch.setattr(
        bgstatus,
        "available_providers",
        lambda: [ClaudeProvider()],
    )
    monkeypatch.setattr(
        ClaudeProvider,
        "read_background_agents",
        lambda self, include_finished: [
            BackgroundAgent(session_id="s1", job_id="j1", cwd="/p"),
            BackgroundAgent(session_id="s2", job_id="j2", cwd="/q"),
        ],
    )
    assert fetch_background_ids() == {"s1", "s2"}


def test_a_list_that_was_not_read_is_no_empty_one(monkeypatch):
    """It would take the running look off every agent's row, and with it the
    question an archive or a trash asks."""
    monkeypatch.setattr(bgstatus, "available_providers", lambda: [ClaudeProvider()])
    monkeypatch.setattr(ClaudeProvider, "read_background_agents", lambda self, include_finished: None)
    with pytest.raises(ListUnreadable):
        fetch_background_ids()
    monkeypatch.setattr(bgstatus, "available_providers", list)  # swapping itself under PATH
    with pytest.raises(ListUnreadable):
        fetch_background_ids()


def test_an_unread_list_leaves_what_was_known(fake_threads, monkeypatch):
    landed = []
    monkeypatch.setattr(bgstatus.GLib, "idle_add", lambda fn, *args, **_kw: landed.append((fn, args)))

    def fetch():
        raise ListUnreadable("no")

    poller = BackgroundStatusPoller(fetch=fetch)
    poller.background_ids = {"a"}
    poller.refresh()
    fake_threads[0].target()
    (fn, args) = landed[0]
    fn(*args)
    assert poller.background_ids == {"a"} and not poller.read_once


def test_every_reading_that_lands_is_told_of_and_none_that_failed(fake_threads, monkeypatch):
    """The one that changed nothing too: a hold waits for what it says."""
    landed, told = [], []
    monkeypatch.setattr(bgstatus.GLib, "idle_add", lambda fn, *args, **_kw: landed.append((fn, args)))
    answers = [{"a"}, {"a"}, ListUnreadable("no"), set()]

    def fetch():
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    poller = BackgroundStatusPoller(fetch=fetch)
    poller.set_on_read(told.append)
    while answers:
        poller.refresh()
        fake_threads[-1].target()
        fn, args = landed.pop()
        fn(*args)
    assert told == [{"a"}, {"a"}, set()]


def test_the_first_reading_is_told_of_once(fake_threads, monkeypatch):
    landed, told = [], []
    monkeypatch.setattr(bgstatus.GLib, "idle_add", lambda fn, *args, **_kw: landed.append((fn, args)))
    answers = [ListUnreadable("no"), {"a"}, {"b"}]

    def fetch():
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    poller = BackgroundStatusPoller(fetch=fetch)
    poller.on_first_read(lambda: told.append((poller.read_once, set(poller.background_ids))))
    for so_far in ([], [(True, {"a"})], [(True, {"a"})]):
        poller.refresh()
        fake_threads[-1].target()
        fn, args = landed.pop()
        fn(*args)
        assert told == so_far


def test_a_stopped_poller_tells_nobody(fake_threads):
    told = []
    poller = BackgroundStatusPoller(fetch=set)
    poller.on_first_read(lambda: told.append(1))
    poller.stop()
    poller._apply(set())
    assert told == []


def test_what_was_forgotten_is_not_brought_back_by_an_older_reading(fake_threads, monkeypatch):
    landed, changes = [], []
    monkeypatch.setattr(bgstatus.GLib, "idle_add", lambda fn, *args, **_kw: landed.append((fn, args)))
    poller = BackgroundStatusPoller(fetch=lambda: {"a", "b"}, on_change=changes.append)
    poller._apply({"a", "b"})
    poller.refresh()
    fake_threads[0].target()  # it read the list while the agent still ran
    poller.forget({"a", "z"})
    assert poller.background_ids == {"b"} and changes[-1] == {"a"}
    fn, args = landed[0]
    fn(*args)
    assert poller.background_ids == {"b"}
    assert len(fake_threads) == 2  # and is asked again
    poller.forget({"z"})
    assert len(changes) == 2


def test_fetch_background_busy_ids_keeps_only_the_working_ones(monkeypatch):
    monkeypatch.setattr(bgstatus, "available_providers", lambda: [ClaudeProvider()])
    monkeypatch.setattr(
        ClaudeProvider,
        "background_agents",
        lambda self: [
            BackgroundAgent(session_id="working", job_id="j1", cwd="/p", busy=True),
            # Listed and alive, but waiting on the user rather than working.
            BackgroundAgent(session_id="waiting", job_id="j2", cwd="/q"),
        ],
    )
    assert fetch_background_busy_ids() == {"working"}


# -- pairing a backgrounded session with its agent ----------------------------


class FakeProvider(Provider):
    """A provider whose agent list and transcripts are handed to it."""

    id = "fake"

    def __init__(self, agents, transcripts=None):
        self._agents = agents
        self._transcripts = transcripts or {}  # session id -> path

    def background_agents(self, include_finished=False):
        # The handed-in list plays both roles; tests model finished jobs by
        # simply including or omitting them.
        return self._agents

    def transcripts_for_cwd(self, cwd):
        return [p for sid, p in self._transcripts.items() if sid in self._by_cwd(cwd)]

    def _by_cwd(self, cwd):
        return {a.session_id for a in self._agents if a.cwd == cwd}


def write_transcript(tmp_path, session_id: str, uuid: str | None) -> "object":
    """A fork's transcript: a real conversation copy, or the metadata-only stub
    the CLI leaves for a background agent that hasn't done any work yet."""
    path = tmp_path / f"{session_id}.jsonl"
    if uuid is None:
        lines = [{"type": "ai-title", "aiTitle": "T", "sessionId": session_id}]
    else:
        lines = [
            {"type": "user", "uuid": uuid, "cwd": "/proj", "message": {"content": "hi"}},
        ]
    path.write_text("\n".join(json.dumps(x) for x in lines) + "\n", encoding="utf-8")
    return path


def test_match_detects_an_in_place_detach():
    provider = FakeProvider([BackgroundAgent(session_id="old", job_id="j1", cwd="/proj")])
    # The session's own id in the agent list means it detached in place, so
    # there is no fork to record.
    assert match_background_fork(provider, "old", "/proj", "u-1", set()) == ""


def test_match_asks_for_finished_jobs(tmp_path):
    # The pairing records which transcript a job forked from, which outlives
    # the job — a fork that ran to completion before the pairing caught up
    # (e.g. a quit mid-handoff replayed at the next startup) is still the
    # fork, and must not be invisible to the matcher.
    class SpyProvider(FakeProvider):
        def background_agents(self, include_finished=False):
            assert include_finished, "pairing must see finished jobs"
            return super().background_agents(include_finished)

    agents = [BackgroundAgent(session_id="fork", job_id="j1", cwd="/proj")]
    provider = SpyProvider(agents, {"fork": write_transcript(tmp_path, "fork", "u-1")})
    assert match_background_fork(provider, "old", "/proj", "u-1", set()) == "fork"


def test_match_pairs_a_fork_by_first_message_uuid(tmp_path):
    agents = [
        BackgroundAgent(session_id="other", job_id="j1", cwd="/proj"),
        BackgroundAgent(session_id="fork", job_id="j2", cwd="/proj"),
    ]
    provider = FakeProvider(
        agents,
        {
            "other": write_transcript(tmp_path, "other", "u-other"),
            "fork": write_transcript(tmp_path, "fork", "u-1"),
        },
    )
    # /bg copies the conversation verbatim, uuids included — so the matching
    # first message identifies the fork even among same-cwd candidates.
    assert match_background_fork(provider, "old", "/proj", "u-1", set()) == "fork"


def test_match_falls_back_to_cwd_for_a_stub_fork(tmp_path):
    agents = [BackgroundAgent(session_id="fork", job_id="j1", cwd="/proj")]
    provider = FakeProvider(agents, {"fork": write_transcript(tmp_path, "fork", None)})
    # An idle background agent's transcript is a metadata stub with no messages
    # to compare, so the working directory is all there is to go on.
    assert match_background_fork(provider, "old", "/proj", "u-1", set()) == "fork"


def test_match_skips_agents_that_predate_the_detach(tmp_path):
    agents = [BackgroundAgent(session_id="fork", job_id="j1", cwd="/proj")]
    provider = FakeProvider(agents, {"fork": write_transcript(tmp_path, "fork", None)})
    assert match_background_fork(provider, "old", "/proj", "u-1", {"fork"}) is None


def test_match_rejects_a_same_cwd_agent_from_another_conversation(tmp_path):
    agents = [BackgroundAgent(session_id="fork", job_id="j1", cwd="/proj")]
    provider = FakeProvider(agents, {"fork": write_transcript(tmp_path, "fork", "u-other")})
    # Both uuids are known and they disagree: a shared working directory (two
    # tabs on the same project backgrounded at once) must not pair them.
    assert match_background_fork(provider, "old", "/proj", "u-1", set()) is None


def test_match_declines_ambiguous_cwd_when_strict(tmp_path):
    agents = [
        BackgroundAgent(session_id="f1", job_id="j1", cwd="/proj"),
        BackgroundAgent(session_id="f2", job_id="j2", cwd="/proj"),
    ]
    provider = FakeProvider(
        agents,
        {
            "f1": write_transcript(tmp_path, "f1", None),
            "f2": write_transcript(tmp_path, "f2", None),
        },
    )
    # Replaying a pending detach after a restart has no "agents that predate
    # the /bg" set to narrow things down, so two stub candidates in the same
    # directory are a coin flip — and a wrong pairing would hide a good row
    # and point it at someone else's agent.
    assert match_background_fork(provider, "old", "/proj", "", set(), unique_cwd=True) is None
    # One candidate is unambiguous.
    provider._agents = agents[:1]
    assert match_background_fork(provider, "old", "/proj", "", set(), unique_cwd=True) == "f1"


def test_match_skips_an_agent_another_row_already_claims(tmp_path):
    agents = [
        BackgroundAgent(session_id="claimed", job_id="j1", cwd="/proj"),
        BackgroundAgent(session_id="fork", job_id="j2", cwd="/proj"),
    ]
    provider = FakeProvider(
        agents,
        {
            "claimed": write_transcript(tmp_path, "claimed", None),
            "fork": write_transcript(tmp_path, "fork", None),
        },
    )
    # Replaying a pending detach passes the agents other sessions already
    # forward to: one of two same-cwd stubs is spoken for, which leaves the
    # other unambiguous.
    assert (
        match_background_fork(provider, "old", "/proj", "", {"claimed"}, unique_cwd=True)
        == "fork"
    )


def test_match_returns_none_without_a_cwd_to_compare():
    provider = FakeProvider([BackgroundAgent(session_id="fork", job_id="j1", cwd="/proj")])
    assert match_background_fork(provider, "old", "", "", set()) is None
    assert match_background_fork(provider, "old", None, None, set()) is None


# -- the background gate ------------------------------------------------------


def _blocker(**overrides):
    """A tab that can be backgrounded, with individual facts overridden."""
    facts = dict(
        is_session=True,
        supports_detach=True,
        is_fork=False,
        session_id="sess",
        has_row=True,
        detach_in_flight=False,
    )
    facts.update(overrides)
    return bgstatus.background_blocker(**facts)


def test_a_registered_idle_session_can_be_backgrounded():
    assert _blocker() == ""


def test_a_non_session_tab_cannot_be_backgrounded():
    assert _blocker(is_session=False) == bgstatus.BLOCK_NOT_SESSION


def test_a_sandboxed_session_is_never_backgrounded():
    # The daemon respawns a job on the host, outside any box; the refusal
    # outranks registration because it never goes away.
    assert _blocker(is_sandboxed=True) == bgstatus.BLOCK_SANDBOXED
    assert _blocker(is_sandboxed=True, session_id=None) == bgstatus.BLOCK_SANDBOXED
    assert _blocker(is_sandboxed=True, detach_in_flight=True) == bgstatus.BLOCK_SANDBOXED
    assert _blocker(is_sandboxed=False) == ""


def test_a_provider_without_detach_cannot_be_backgrounded():
    assert _blocker(supports_detach=False) == bgstatus.BLOCK_UNSUPPORTED


def test_a_thread_without_a_session_id_yet_is_unregistered():
    # The transcript resolver hasn't named it: a /bg now would detach an agent
    # nothing could record, let alone find again.
    assert _blocker(session_id=None) == bgstatus.BLOCK_UNREGISTERED


def test_a_session_with_no_row_yet_is_unregistered():
    # The id is known but the store hasn't scanned it, so there is no row to
    # disable during the handoff or to redirect once the fork id lands.
    assert _blocker(has_row=False) == bgstatus.BLOCK_UNREGISTERED


def test_a_fork_tab_is_unregistered():
    # A fork shares the original's id and writes nothing under it.
    assert _blocker(is_fork=True) == bgstatus.BLOCK_UNREGISTERED


def test_another_handoff_in_flight_blocks_every_session():
    assert _blocker(detach_in_flight=True) == bgstatus.BLOCK_IN_FLIGHT


def test_registration_is_reported_before_the_in_flight_gate():
    # Both true: the tab-specific reason is the more useful one to show.
    assert _blocker(session_id=None, detach_in_flight=True) == bgstatus.BLOCK_UNREGISTERED
