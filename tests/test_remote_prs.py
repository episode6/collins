# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""The PR hub on the service and its client mirror (spec §3.15, PR-1.11):
the `pr` snapshot and events, the hub's three signals and its equality
guard on both sides, an optimistic write and a refused one reverting, and
the gh requests (with the page's data making the round trip whole)."""

import pytest

from collins import prdetail, prstack, prstatus, remoteprs
from collins.api import protocol
from collins.api.protocol import RequestRefused
from collins.apilink import Link
from collins.prstore import PrStore, record_urls
from collins.remoteprs import RemotePrStore
from collins.service import prfeed

URL1 = "https://github.com/o/r/pull/1"
URL2 = "https://github.com/o/r/pull/2"
URL3 = "https://github.com/o/r/pull/3"


class State:
    def __init__(self):
        self.session_prs = {}

    def get_session_prs(self, session_id):
        return list(self.session_prs.get(session_id) or [])

    def set_session_prs(self, session_id, prs):
        if prs:
            self.session_prs[session_id] = list(prs)
        else:
            self.session_prs.pop(session_id, None)


class Wire(Link):
    """A client link to a PrFeed over the protocol's validation, with a
    switch that refuses every pr.set, and one that holds the events back:
    requests and events ride two connections, so a `pr.set` can be answered
    before an event sent ahead of it lands."""

    def __init__(self, feed):
        super().__init__()
        self.feed = feed
        self.refuse = False
        self.hold = False
        self.held = []
        self.calls = []
        # Every request as it was made: (the message, the wait Link.call
        # was asked for, None being the link's default).
        self.requests = []

    def deliver(self, event):
        assert isinstance(protocol.validate(dict(event), protocol.SERVICE), protocol.Message)
        if self.hold:
            self.held.append(event)
        else:
            self.dispatch(event)

    def release(self):
        """What was held lands, in the order it was sent."""
        self.hold = False
        held, self.held = self.held, []
        assert held, "nothing was held back: the case proves nothing"
        for event in held:
            self.dispatch(event)

    def _request(self, message, timeout=None):
        self.calls.append(message["t"])
        self.requests.append((dict(message), timeout))
        checked = protocol.validate({**message, "id": 1}, protocol.CLIENT)
        assert isinstance(checked, protocol.Message), checked
        if self.refuse:
            raise RequestRefused(protocol.ERROR_REFUSED, "no", {})
        if checked.type == "pr.set":
            raw = self.feed.set_records(checked)
        else:
            raw = prfeed.handle_gh(checked)
        answer = protocol.validate_response(raw, checked.type)
        return dict(answer.fields)


@pytest.fixture
def hub():
    state = State()
    state.session_prs["s0"] = [{"number": 1, "url": URL1}]
    return PrStore(state, dispatch=lambda fn, *a: fn(*a))


def connect(hub):
    feed = prfeed.PrFeed(hub)
    wire = Wire(feed)
    mirror = RemotePrStore(wire)
    feed.subscribe(wire, wire.deliver)
    signals = []
    mirror.connect("session-changed", lambda _m, sid: signals.append(("changed", sid)))
    mirror.connect("pr-attached", lambda _m, sid, url: signals.append(("attached", sid, url)))
    mirror.connect("status-changed", lambda _m, url: signals.append(("status", url)))
    return feed, wire, mirror, signals


def test_the_snapshot_fills_the_mirror(hub):
    _feed, _wire, mirror, signals = connect(hub)
    assert mirror.records("s0") == [{"number": 1, "url": URL1}]
    assert [pr.url for pr in mirror.prs("s0")] == [URL1]


def test_a_write_is_optimistic_and_its_echo_is_silent(hub):
    _feed, wire, mirror, signals = connect(hub)
    signals.clear()
    mirror.set_records("s1", [{"number": 2, "url": URL2}])
    assert signals == [("changed", "s1"), ("attached", "s1", URL2)]  # once, here
    assert hub.records("s1") == [{"number": 2, "url": URL2}]  # and on the service
    assert wire.calls == ["pr.set"]


def test_a_reset_clears_the_mirror_and_announces_each_session_once(hub):
    """Nit 10 of PR 604's review: a session whose records were removed on
    the service while the link was down kept them in the mirror (the
    snapshot names only the sessions with records; the equality guard
    hides the rest). `reset()` beside the other mirrors' clears them."""
    _feed, _wire, mirror, signals = connect(hub)
    mirror.set_records("s1", [{"number": 2, "url": URL2}])
    signals.clear()
    mirror.reset()
    assert sorted(signals) == [("changed", "s0"), ("changed", "s1")]
    assert mirror.records("s0") == [] and mirror.prs("s1") == []
    mirror.reset()  # empty: quiet
    assert len(signals) == 2
    # The next snapshot fills it again, once per session.
    hub2_feed = prfeed.PrFeed(hub)
    hub2_feed.subscribe(_wire, _wire.deliver)
    assert mirror.records("s0") == [{"number": 1, "url": URL1}]


def _entry(passed: int, pending: int = 0) -> dict:
    return prstatus._entry({
        "state": "OPEN", "title": "One", "mergeable": "MERGEABLE",
        "statusCheckRollup": [{"status": "COMPLETED", "conclusion": "SUCCESS"}] * passed
        + [{"status": "IN_PROGRESS", "conclusion": ""}] * pending,
    })


@pytest.fixture
def two_caches(status_cache, monkeypatch):
    """The service's status cache apart from the client's, as two processes
    have them: the returned dict is what the service holds."""
    held: dict[str, dict] = {}
    monkeypatch.setattr(prfeed.prstatus, "status_entries", lambda: dict(held))
    return held


def test_a_reconnect_shows_the_status_that_moved_while_the_link_was_down(hub, two_caches):
    """The client missed the `pr-status`: its own old entry must not hide
    what the service knows, and a widget on the URL alone hears of it."""
    feed, wire, mirror, signals = connect(hub)
    wire.deliver(protocol.event("pr-status", url=URL1, status=_entry(0, pending=2)))
    assert mirror.prs("s0")[0].pending == 2
    feed.unsubscribe(wire)
    two_caches[URL1] = _entry(2)
    mirror.reset()
    signals.clear()
    feed.subscribe(wire, wire.deliver)
    pr = mirror.prs("s0")[0]
    assert (pr.passed, pr.pending) == (2, 0)
    assert signals[-1] == ("status", URL1)


def test_a_restarted_service_takes_no_status_back(hub, two_caches):
    """Its cache is empty and its saved record can be older than what the
    client saw another session's fetch bring."""
    feed, wire, mirror, _signals = connect(hub)
    wire.deliver(protocol.event("pr-status", url=URL1, status=_entry(2)))
    mirror.reset()
    prfeed.PrFeed(hub).subscribe(wire, wire.deliver)
    assert mirror.prs("s0")[0].passed == 2


def test_a_status_the_snapshot_brought_is_still_saved_by_a_write(hub, two_caches):
    """The snapshot's records are what is saved, or the mirror's guard would
    take the write that saves the newer status for an echo."""
    two_caches[URL1] = _entry(3)
    _feed, wire, mirror, _signals = connect(hub)
    assert mirror.records("s0") == [{"number": 1, "url": URL1}]
    mirror.set_prs("s0", mirror.prs("s0"))
    assert wire.calls == ["pr.set"]
    assert hub.records("s0")[0]["checks"]["passed"] == 3


def test_status_entries_are_the_ones_that_landed(status_cache):
    prstatus.absorb_entry(URL1, _entry(1))
    prstatus._statuses[URL2] = (0.0, None)  # a fetch that failed
    assert prstatus.status_entries() == {URL1: _entry(1)}
    prstatus.forget_statuses()
    assert prstatus.status_entries() == {}


def test_the_equality_guard_holds_on_the_client(hub):
    _feed, wire, mirror, signals = connect(hub)
    signals.clear()
    mirror.set_records("s0", [{"number": 1, "url": URL1}])
    assert signals == [] and wire.calls == []


def test_a_change_on_the_service_reaches_the_mirror_with_its_newcomers(hub):
    _feed, _wire, mirror, signals = connect(hub)
    signals.clear()
    hub.attach("s0", [prstatus.PullRequest(number=2, url=URL2)])
    assert [r["url"] for r in mirror.records("s0")] == [URL1, URL2]
    assert signals == [("changed", "s0"), ("attached", "s0", URL2)]
    signals.clear()
    hub.set_records("s0", list(hub.records("s0")))  # unchanged: nothing anywhere
    assert signals == []


def test_a_refresh_keeps_what_the_service_added_while_it_ran(hub):
    """The window's landings write through the mirror: a `pr` event between
    the ask and the answer is on the list they are laid over."""
    _feed, wire, mirror, signals = connect(hub)
    asked = mirror.prs("s0")
    hub.attach("s0", [prstatus.PullRequest(number=2, url=URL2)])
    signals.clear()
    mirror.refresh("s0", asked, [prstatus.PullRequest(number=1, url=URL1, title="One")])
    for side in (mirror, hub):
        assert [(pr.number, pr.title) for pr in side.prs("s0")] == [(1, "One"), (2, None)]
    assert signals == [("changed", "s0")]  # the title; nothing announced again
    assert wire.calls == ["pr.set"]


# -- a write that crosses an event on its way here --------------------------------


def _pr(number, title=None):
    return prstatus.PullRequest(number=number, url=f"https://github.com/o/r/pull/{number}", title=title)


def _listed(side, session_id="s0"):
    return [(pr.number, pr.title) for pr in prstatus.from_records(side.records(session_id))]


def test_a_write_keeps_what_the_service_saved_and_the_window_had_not_heard_of(hub):
    _feed, wire, mirror, signals = connect(hub)
    asked = mirror.prs("s0")
    signals.clear()
    wire.hold = True
    hub.attach("s0", [_pr(2)])
    assert _listed(mirror) == [(1, None)]  # not heard of
    mirror.refresh("s0", asked, [_pr(1, "One")])
    assert _listed(hub) == [(1, "One"), (2, None)]
    wire.release()
    assert _listed(mirror) == _listed(hub) == [(1, "One"), (2, None)]
    assert [s for s in signals if s[0] == "attached"] == [("attached", "s0", URL2)]
    assert wire.calls == ["pr.set"]


def test_the_tab_s_write_keeps_it_too(hub):
    _feed, wire, mirror, signals = connect(hub)
    signals.clear()
    wire.hold = True
    hub.attach("s0", [_pr(2)])
    mirror.set_records("s0", prstatus.to_records([_pr(1, "One")]))
    assert _listed(hub) == [(1, "One"), (2, None)]
    wire.release()
    assert _listed(mirror) == _listed(hub) == [(1, "One"), (2, None)]
    # The tab adopts the list, and its next save says what is there.
    mirror.set_records("s0", hub.records("s0"))
    assert [s for s in signals if s[0] == "attached"] == [("attached", "s0", URL2)]
    assert wire.calls == ["pr.set"]


def test_a_write_does_not_bring_back_a_forgotten_list(hub):
    _feed, wire, mirror, _signals = connect(hub)
    wire.hold = True
    hub.set_records("s0", [])
    mirror.set_records("s0", prstatus.to_records([_pr(1, "One")]))
    assert hub.records("s0") == []
    wire.release()
    assert mirror.records("s0") == []


def test_a_merge_that_changes_nothing_still_settles_the_mirror(hub):
    """The merge comes out as what is saved, so the hub's guard sends no
    event for it: the one still on its way is what the mirror ends on."""
    _feed, wire, mirror, signals = connect(hub)
    signals.clear()
    wire.hold = True
    hub.set_prs("s0", [_pr(1, "One"), _pr(2)])
    assert len(wire.held) == 1
    mirror.set_records("s0", prstatus.to_records([_pr(1, "One")]))
    assert len(wire.held) == 1  # nothing for the merge
    wire.release()
    assert mirror.records("s0") == hub.records("s0")
    assert _listed(hub) == [(1, "One"), (2, None)]
    assert wire.calls == ["pr.set"]
    assert [s for s in signals if s[0] == "attached"] == [("attached", "s0", URL2)]


def test_a_newcomer_of_the_window_is_announced_once_past_a_held_event(hub):
    """The held event's list lacks the window's own newcomer, which the event
    after it names as new."""
    _feed, wire, mirror, signals = connect(hub)
    signals.clear()
    wire.hold = True
    hub.attach("s0", [_pr(2)])
    mirror.set_records("s0", prstatus.to_records([_pr(1), _pr(3)]))
    wire.release()
    assert [number for number, _title in _listed(mirror)] == [1, 3, 2]
    assert mirror.records("s0") == hub.records("s0")
    attached = [url for kind, *rest in signals if kind == "attached" for url in rest[1:]]
    assert sorted(attached) == [URL2, URL3]


def test_a_newcomer_the_base_cannot_name_is_announced_all_the_same(hub):
    """`record_urls` holds a URL to what the wire takes; what is new here is
    a matter of the list alone."""
    _feed, wire, mirror, signals = connect(hub)
    signals.clear()
    odd = f"{URL3}\n"
    mirror.set_records("s1", [{"number": 3, "url": odd}])
    mirror.set_records("s1", [{"number": 3, "url": odd, "title": "Three"}])
    assert [s for s in signals if s[0] == "attached"] == [("attached", "s1", odd)]
    assert [message["base"] for message, _timeout in wire.requests] == [[], []]
    assert _listed(hub, "s1") == [(3, "Three")]


def test_a_pr_of_a_forgotten_session_is_news_again(hub):
    _feed, _wire, mirror, signals = connect(hub)
    hub.set_records("s0", [])
    signals.clear()
    hub.attach("s0", [_pr(1)])
    assert signals == [("changed", "s0"), ("attached", "s0", URL1)]


def test_two_windows_writing_at_once_both_keep_their_newcomer(hub):
    feed, wire, mirror, signals = connect(hub)
    wire2 = Wire(feed)
    mirror2 = RemotePrStore(wire2)
    feed.subscribe(wire2, wire2.deliver)
    signals.clear()
    wire.hold = wire2.hold = True
    mirror.set_records("s0", prstatus.to_records([_pr(1), _pr(2)]))
    mirror2.set_records("s0", prstatus.to_records([_pr(1), _pr(3)]))
    assert sorted(number for number, _title in _listed(hub)) == [1, 2, 3]
    wire.release()
    wire2.release()
    assert mirror.records("s0") == mirror2.records("s0") == hub.records("s0")
    assert [s for s in signals if s[0] == "attached"] == [("attached", "s0", URL2), ("attached", "s0", URL3)]


def test_a_base_built_from_any_saved_records_is_a_valid_request():
    """A `base` the protocol does not take would have the write refused, and
    a refused write is put back."""
    good = [{"number": 1, "url": URL1}, {"number": 2, "url": URL2}]
    odd = [
        {"number": 3},
        {"number": 3, "url": 3},
        "no record",
        None,
        {"number": 3, "url": "http://example.com/x"},
        {"number": 3, "url": f"{URL3}\n"},  # the pattern's `$` lets it through
        {"number": 3, "url": f"https://github.com/o/{'r' * protocol.PATH_MAX}/pull/3"},
        {"number": 1, "url": URL1, "title": "again"},
    ]
    base = record_urls([good[0], *odd, good[1]])
    assert base == [URL1, URL2]
    message = {"t": "pr.set", "session": "s0", "prs": good, "base": base, "id": 1}
    checked = protocol.validate(message, protocol.CLIENT)
    assert isinstance(checked, protocol.Message) and checked.get("base") == base


# -- pr.set on the feed ----------------------------------------------------------


def _set(feed, prs, base=None):
    message = {"t": "pr.set", "session": "s0", "prs": prstatus.to_records(prs), "id": 1}
    if base is not None:
        message["base"] = base
    checked = protocol.validate(message, protocol.CLIENT)
    assert isinstance(checked, protocol.Message), checked
    assert feed.set_records(checked) == protocol.reply(1)  # the reply says nothing of a merge


def test_a_set_without_a_base_replaces(hub):
    feed, _wire, _mirror, _signals = connect(hub)
    _set(feed, [_pr(2)])
    assert _listed(hub) == [(2, None)]


def test_a_set_with_a_base_merges_and_announces_nothing_it_kept(hub):
    feed, _wire, _mirror, _signals = connect(hub)
    hub.attach("s0", [_pr(2)])
    events = []
    feed.subscribe(object(), events.append)
    events.clear()
    _set(feed, [_pr(1, "One"), _pr(3)], base=[URL1])
    assert _listed(hub) == [(1, "One"), (3, None), (2, None)]
    (event,) = events
    assert [r["number"] for r in event["prs"]] == [1, 3, 2]
    assert event["attached"] == [URL3]


def test_a_set_with_an_empty_base_only_adds(hub):
    feed, _wire, _mirror, _signals = connect(hub)
    _set(feed, [_pr(2)], base=[])
    assert _listed(hub) == [(2, None), (1, None)]


def test_a_merge_is_cut_to_the_newest(hub):
    feed, _wire, _mirror, _signals = connect(hub)
    full = [_pr(number) for number in range(10, 10 + protocol.PRS_MAX)]
    _set(feed, full, base=[])  # PR 1 is saved, and not in the base
    numbers = [number for number, _title in _listed(hub)]
    assert len(numbers) == protocol.PRS_MAX
    assert numbers == [*range(11, 10 + protocol.PRS_MAX), 1]


def test_a_refused_write_reverts_and_says_so(hub):
    _feed, wire, mirror, signals = connect(hub)
    signals.clear()
    wire.refuse = True
    mirror.set_records("s0", [])
    assert mirror.records("s0") == [{"number": 1, "url": URL1}]
    assert signals == [("changed", "s0"), ("changed", "s0")]
    assert hub.records("s0") == [{"number": 1, "url": URL1}]


def test_a_status_change_is_absorbed_and_signalled(hub, monkeypatch):
    feed, _wire, mirror, signals = connect(hub)
    monkeypatch.setattr(prstatus, "status_entry", lambda url: {"state": "OPEN", "title": "T"})
    absorbed = []
    monkeypatch.setattr(prstatus, "absorb_entry", lambda url, entry: absorbed.append((url, entry)))
    feed._on_status_changed(hub, URL1)
    assert signals[-1] == ("status", URL1)
    assert absorbed == [(URL1, {"state": "OPEN", "title": "T"})]


# -- the gh requests -------------------------------------------------------------


@pytest.fixture
def wired(hub, monkeypatch):
    feed, wire, _mirror, _signals = connect(hub)
    monkeypatch.setattr(remoteprs.apilink, "current", lambda: wire)
    return wire


def test_an_action_runs_on_the_service_and_brings_its_words_back(wired, monkeypatch):
    from collins import practions

    seen = []
    monkeypatch.setattr(practions, "perform", lambda key, pr: seen.append((key, pr.url)) or "not mergeable")
    pr = prstatus.PullRequest(number=1, url=URL1, repository="o/r")
    assert remoteprs.perform("merge", pr) == "not mergeable"
    assert seen == [("merge", URL1)]
    monkeypatch.setattr(practions, "comment", lambda pr, body: None)
    assert remoteprs.comment(pr, "hi") is None


def test_a_refused_action_reads_as_its_failure(wired):
    wired.refuse = True
    assert remoteprs.perform("merge", prstatus.PullRequest(number=1, url=URL1)) == "no"


def test_a_stack_merge_is_waited_for_longer_than_any_other_action(wired, monkeypatch):
    """gh may run a stack merge for minutes, and the link's default wait
    would report a failure for a merge that then lands. Everything else
    keeps the default, and the request is the same two fields either way."""
    from collins import practions

    seen = []
    monkeypatch.setattr(practions, "perform", lambda key, pr: seen.append((key, pr.url)))
    monkeypatch.setattr(practions, "comment", lambda pr, body: seen.append(("comment", pr.url)))
    pr = prstatus.PullRequest(number=1, url=URL1, repository="o/r")
    assert remoteprs.perform(practions.STACK_MERGE, pr) is None
    message, timeout = wired.requests[-1]
    assert timeout == practions.STACK_MERGE_CALL_TIMEOUT_S == 210
    assert message == {"t": "pr.action", "pr": prstatus.to_record(pr), "key": "stack-merge"}
    # The same merge with the archive behind it is the same run on the
    # service, and waited for as long.
    assert remoteprs.perform(practions.STACK_MERGE_ARCHIVE, pr) is None
    message, timeout = wired.requests[-1]
    assert timeout == practions.STACK_MERGE_CALL_TIMEOUT_S
    assert message == {"t": "pr.action", "pr": prstatus.to_record(pr), "key": "stack-merge-archive"}
    for key in (practions.MERGE, practions.AUTO_MERGE, practions.MERGE_ARCHIVE, practions.READY,
                practions.CLOSE, practions.REVIEW, practions.STACK_REBASE, "anything"):
        remoteprs.perform(key, pr)
        message, timeout = wired.requests[-1]
        assert timeout is None, key
        assert set(message) == {"t", "pr", "key"} and message["key"] == key
    assert seen[:2] == [("stack-merge", URL1), ("stack-merge-archive", URL1)]
    # The others never ask for a longer wait either.
    remoteprs.comment(pr, "hi")
    remoteprs.invalidate(URL1)
    assert all(timeout is None for _message, timeout in wired.requests[-2:])


def test_a_stack_merge_the_service_does_not_know_reads_as_its_refusal(wired):
    """A service from before the key answers in `perform`'s own words."""
    pr = prstatus.PullRequest(number=1, url=URL1, repository="o/r")
    assert remoteprs.perform("no-such-action", pr) == "Collins doesn't know how to do that."


def test_invalidating_several_urls_is_one_request(wired, monkeypatch):
    """What follows a stack merge: every live PR of the stack due at once,
    asked on the GTK thread, so in one round trip."""
    dropped = []
    monkeypatch.setattr(prstatus, "invalidate", dropped.append)
    before = len(wired.requests)
    remoteprs.invalidate_all([URL1, URL2, URL1, "--version", "", None])
    assert len(wired.requests) == before + 1
    message, timeout = wired.requests[-1]
    assert message == {"t": "pr.fetch", "urls": [URL1, URL2], "invalidate": True}
    assert timeout is None
    assert dropped == [URL1, URL2]
    remoteprs.invalidate_all(["--version"])
    remoteprs.invalidate_all([])
    assert len(wired.requests) == before + 1


def test_invalidating_more_urls_than_a_request_holds_sends_the_rest_after(wired, monkeypatch):
    monkeypatch.setattr(prstatus, "invalidate", lambda url: None)
    urls = [f"https://github.com/o/r/pull/{n}" for n in range(1, protocol.PRS_MAX + 4)]
    before = len(wired.requests)
    remoteprs.invalidate_all(urls)
    sent = [message["urls"] for message, _timeout in wired.requests[before:]]
    assert [len(batch) for batch in sent] == [protocol.PRS_MAX, 3]
    assert [url for batch in sent for url in batch] == urls


def _detail():
    pr = prstatus.PullRequest(number=1, url=URL1, repository="o/r", title="Fix", state="OPEN")
    comment = prdetail.PrComment("ada", "2026-01-01T00:00:00Z", "LGTM", "https://github.com/x")
    thread = prdetail.PrThread("PRRT_1", "a.py", 3, False, True, (comment,))
    return prdetail.PullRequestDetail(
        summary=pr,
        body="Body",
        author="ada",
        created_at="2026-01-01T00:00:00Z",
        base_ref="main",
        head_ref="fix",
        base_oid="a" * 40,
        head_oid="b" * 40,
        head_repository="",
        additions=3,
        deletions=1,
        changed_files=1,
        labels=("bug",),
        checks=(prdetail.PrCheck("ci", "PASSED", "https://github.com/c"),),
        timeline=(comment, prdetail.PrReview("bob", "2026-01-02T00:00:00Z", "APPROVED", ""), thread),
        files=(
            prdetail.PrFile("a.py", 3, 1, "@@ -1 +1 @@\n-a\n+b", "MODIFIED"),
            prdetail.PrFile("b.png", 0, 0, None),
        ),
        threads=(thread,),
        viewer_is_author=True,
    )


def test_the_pages_data_makes_the_round_trip_whole(wired, monkeypatch):
    detail = _detail()
    monkeypatch.setattr(prdetail, "fetch", lambda url: detail)
    assert remoteprs.fetch_detail(URL1) == detail
    monkeypatch.setattr(prdetail, "fetch", lambda url: None)
    assert remoteprs.fetch_detail(URL1) is None


@pytest.fixture
def status_cache():
    """The process's status cache, empty around the test (the service's and
    the client's halves share it here)."""
    prstatus._statuses.clear()
    prstatus._inflight.clear()
    yield
    prstatus._statuses.clear()
    prstatus._inflight.clear()


# -- the details kept -------------------------------------------------------------


@pytest.fixture
def details(wired, status_cache, monkeypatch):
    """Nothing kept, a clock of the test's, and a service that answers every
    detail with the one staged under its URL."""
    remoteprs.forget_details()
    clock = {"now": 1000.0}
    monkeypatch.setattr(remoteprs, "_now", lambda: clock["now"])
    monkeypatch.setattr(prdetail, "fetch", lambda url: _detail())
    yield clock
    remoteprs.forget_details()


def test_a_detail_read_is_kept_and_current_for_a_minute(details):
    assert remoteprs.cached_detail(URL1) is None
    assert not remoteprs.detail_is_current(URL1)
    detail = remoteprs.fetch_detail(URL1)
    assert remoteprs.cached_detail(URL1) is detail
    details["now"] += remoteprs.DETAIL_FRESH_S - 1
    assert remoteprs.detail_is_current(URL1)
    details["now"] += 1
    assert not remoteprs.detail_is_current(URL1)
    assert remoteprs.cached_detail(URL1) is detail  # old, and still shown


def test_a_url_in_another_case_is_the_same_pr(details):
    detail = remoteprs.fetch_detail(URL1)
    other = URL1.replace("/o/r/", "/O/R/")
    assert remoteprs.cached_detail(other) is detail
    remoteprs.details_moved([other])
    assert not remoteprs.detail_is_current(URL1)


def test_a_failed_read_keeps_the_detail_there_is(details, monkeypatch):
    detail = remoteprs.fetch_detail(URL1)
    monkeypatch.setattr(prdetail, "fetch", lambda url: None)
    assert remoteprs.fetch_detail(URL1) is None
    assert remoteprs.cached_detail(URL1) is detail


def test_a_status_that_says_otherwise_makes_a_detail_out_of_date(details):
    detail = remoteprs.fetch_detail(URL1)
    prstatus.absorb_entry(URL1, {**_entry(1), "state": "MERGED"})
    assert prstatus.known(detail.summary).state == "MERGED"
    assert not remoteprs.detail_is_current(URL1)


def test_the_status_of_the_same_reply_leaves_a_detail_current(details, monkeypatch):
    """Through gh's own reply, its status absorbed and its summary over the
    wire: the two must compare equal, or no detail would ever be current."""
    data = {
        "title": "One", "state": "OPEN", "isDraft": False, "mergeable": "MERGEABLE", "headRefOid": "a" * 40,
        "statusCheckRollup": [
            {"name": "ci", "conclusion": "SUCCESS"}, {"name": "e2e", "status": "IN_PROGRESS"},
        ],
        "comments": [{"author": {"login": "claude"}, "viewerDidAuthor": False, "body": "hi",
                      "createdAt": "2026-01-01T00:00:00Z"}],
        "commits": [{"oid": "a" * 40, "committedDate": "2026-01-02T00:00:00Z"}],
    }

    def fetch(url):
        prstatus.absorb(url, data)
        return prdetail.parse_detail(url, data, None)

    monkeypatch.setattr(prdetail, "fetch", fetch)
    assert remoteprs.fetch_detail(URL1).summary.title == "One"
    assert prstatus.status_entry(URL1) is not None
    assert remoteprs.detail_is_current(URL1)


def test_an_action_makes_a_detail_out_of_date_failed_or_not(details, monkeypatch):
    from collins import practions

    pr = prstatus.PullRequest(number=1, url=URL1, repository="o/r")
    for answer in (None, "not mergeable"):
        monkeypatch.setattr(practions, "perform", lambda key, pr, answer=answer: answer)
        details["now"] += 1
        remoteprs.fetch_detail(URL1)
        remoteprs.fetch_detail(URL2)
        assert remoteprs.detail_is_current(URL1)
        remoteprs.perform(practions.MERGE, pr)
        assert not remoteprs.detail_is_current(URL1)
        assert remoteprs.detail_is_current(URL2)
        remoteprs.perform(practions.STACK_MERGE, pr)  # moves its neighbours too
        assert not remoteprs.detail_is_current(URL2)


def test_a_read_asked_for_before_the_pr_moved_is_not_current(details, monkeypatch):
    def fetch(url):
        details["now"] += 2
        remoteprs.details_moved([url])  # while gh was answering
        details["now"] += 2
        return _detail()

    monkeypatch.setattr(prdetail, "fetch", fetch)
    remoteprs.fetch_detail(URL1)
    assert remoteprs.cached_detail(URL1) is not None
    assert not remoteprs.detail_is_current(URL1)


def test_a_stack_merge_covers_a_neighbour_whose_first_read_is_out(details, monkeypatch):
    from collins import practions

    monkeypatch.setattr(practions, "perform", lambda key, pr: None)

    def fetch(url):
        remoteprs.perform(practions.STACK_MERGE, prstatus.PullRequest(number=1, url=URL1, repository="o/r"))
        return _detail()

    monkeypatch.setattr(prdetail, "fetch", fetch)
    remoteprs.fetch_detail(URL2)
    assert remoteprs.cached_detail(URL2) is not None
    assert not remoteprs.detail_is_current(URL2)
    monkeypatch.setattr(prdetail, "fetch", lambda url: _detail())
    details["now"] += 1
    remoteprs.fetch_detail(URL2)
    assert remoteprs.detail_is_current(URL2)


def test_a_read_of_the_service_left_behind_is_not_kept(details, monkeypatch):
    def fetch(url):
        remoteprs.forget_details()  # the window switched service meanwhile
        return _detail()

    monkeypatch.setattr(prdetail, "fetch", fetch)
    remoteprs.fetch_detail(URL1)
    assert remoteprs.cached_detail(URL1) is None


def test_the_least_recently_used_detail_goes_first(details):
    urls = [f"https://github.com/o/r/pull/{n}" for n in range(1, remoteprs.DETAILS_KEPT + 1)]
    for url in urls:
        remoteprs.fetch_detail(url)
    assert remoteprs.cached_detail(urls[0]) is not None  # looked at again
    remoteprs.fetch_detail("https://github.com/o/r/pull/999")
    assert remoteprs.cached_detail(urls[0]) is not None
    assert remoteprs.cached_detail(urls[1]) is None


def _stacked_detail():
    stack = prstack.PrStack(9, "main", (
        prstack.StackEntry(1, URL1, "Fix", "OPEN"),
        prstack.StackEntry(2, URL2, "Next", "OPEN"),
    ), 2, False)
    return prdetail.PullRequestDetail(**{**_detail().__dict__, "stack": stack, "stack_known": True})


def _detail_reply(url):
    checked = protocol.validate({"t": "pr.detail", "url": url, "id": 1}, protocol.CLIENT)
    assert isinstance(checked, protocol.Message), checked
    answer = protocol.validate_response(prfeed.handle_gh(checked), "pr.detail")
    assert isinstance(answer, protocol.Response) and answer.ok, answer
    return answer.fields["detail"]


NEIGHBOUR = {"state": "OPEN", "checks": {"passed": 1, "failed": 0, "pending": 0}}


def test_a_stacked_detail_carries_the_stacks_cached_statuses(status_cache, monkeypatch):
    monkeypatch.setattr(prdetail, "fetch", lambda url: _stacked_detail())
    prstatus.absorb_entry(URL2, NEIGHBOUR)
    assert _detail_reply(URL1)["stack_statuses"] == {URL2: NEIGHBOUR}


def test_a_detail_in_no_stack_carries_no_statuses(status_cache, monkeypatch):
    monkeypatch.setattr(prdetail, "fetch", lambda url: _detail())
    prstatus.absorb_entry(URL2, NEIGHBOUR)
    assert "stack_statuses" not in _detail_reply(URL1)


def test_the_client_fills_what_it_lacks_from_the_detail(wired, status_cache, monkeypatch):
    detail = _stacked_detail()
    record = {**prdetail.detail_record(detail), "stack_statuses": {URL2: NEIGHBOUR}}
    monkeypatch.setattr(remoteprs, "_call", lambda message: {"detail": record})
    assert remoteprs.fetch_detail(URL1) == detail
    assert prstatus.status_entry(URL2) == NEIGHBOUR


def test_the_client_keeps_an_entry_it_already_holds(wired, status_cache, monkeypatch):
    detail = _stacked_detail()
    record = {**prdetail.detail_record(detail), "stack_statuses": {URL2: NEIGHBOUR}}
    monkeypatch.setattr(remoteprs, "_call", lambda message: {"detail": record})
    prstatus.absorb_entry(URL2, {"state": "MERGED"})
    assert remoteprs.fetch_detail(URL1) == detail
    assert prstatus.status_entry(URL2) == {"state": "MERGED"}


def test_a_patch_too_long_for_the_wire_crosses_as_none():
    detail = _detail()
    big = prdetail.PrFile("big.txt", 1, 0, "+" * (prdetail.WIRE_PATCH_MAX + 1))
    record = prdetail.detail_record(prdetail.PullRequestDetail(**{**detail.__dict__, "files": (big,)}))
    assert record["files"][0]["patch"] is None


def test_the_sweep_runs_on_the_service(wired, monkeypatch):
    def fake(targets):
        return {sid: [*prs, prstatus.PullRequest(number=2, url=URL2)] for sid, prs, _cwd in targets}

    monkeypatch.setattr(prstatus, "sweep", fake)
    swept = remoteprs.sweep([("s0", [prstatus.PullRequest(number=1, url=URL1)], "/home/u/p")])
    assert [pr.url for pr in swept["s0"]] == [URL1, URL2]
    assert [pr.url for pr in remoteprs.resync([prstatus.PullRequest(number=1, url=URL1)])] == [URL1, URL2]


def test_a_pr_blob_is_a_url_the_blobcache_fetches(wired, monkeypatch, tmp_path):
    """`fetch_blob` (PR-2.2): `pr.blob` names the URL, the GET (here the
    service's `PrBlobs`, inline) answers the bytes, and what comes back is
    the blobcache's file — a second fetch is answered 304 from it."""
    from collins import blobcache

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    gh_calls = []
    monkeypatch.setattr(prstatus, "gh_bytes", lambda args, max_bytes=None: gh_calls.append(args) or b"PNG")
    blobs = prfeed.PrBlobs(dispatch=lambda fn: fn(), spawn=lambda fn, _name: fn())
    gets = []

    def http_get(path_query, headers=None, timeout=60.0):
        gets.append(dict(headers or {}))
        answer = []
        blobs.blob(None, path_query.split("?", 1)[1], (headers or {}).get("If-None-Match"),
                   lambda status, hdrs, body: answer.append((status, hdrs, body)))
        return answer[0]

    wired.http_get = http_get
    sha = "a" * 40
    file = remoteprs.fetch_blob("o/r", sha, "docs/shot.png")
    assert file.read_bytes() == b"PNG" and file.suffix == ".png"
    assert file.parent.parent == blobcache.cache_root()
    again = remoteprs.fetch_blob("o/r", sha, "docs/shot.png")
    assert again == file and len(gh_calls) == 1 and gets[1]["If-None-Match"].startswith('"pr-')
    with pytest.raises(Exception, match="Not a commit"):
        remoteprs.fetch_blob("o/r", "main", "docs/shot.png")
    assert wired.calls.count("pr.blob") == 3


def test_a_pr_blob_over_the_cap_is_413_and_reads_as_too_large(wired, monkeypatch, tmp_path):
    """The PR 610 review's nit 6: a file over `prblobs.MAX_BLOB_BYTES` was a
    404 ("No such file") because `gh_bytes` answered None for the cap and
    a miss alike. The cap is told apart (`prstatus.TooLarge` →
    `prblobs.BlobTooLarge` → 413) and the client's words say so; a miss is
    still 404."""
    from collins import blobcache, prblobs

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    answers = {"big.png": prstatus.TooLarge("over"), "gone.png": None}

    def gh_bytes(args, max_bytes=None):
        answer = answers[args[1].rsplit("/", 1)[-1].split("?")[0]]
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(prstatus, "gh_bytes", gh_bytes)
    blobs = prfeed.PrBlobs(dispatch=lambda fn: fn(), spawn=lambda fn, _name: fn())

    def http_get(path_query, headers=None, timeout=60.0):
        answer = []
        blobs.blob(None, path_query.split("?", 1)[1], (headers or {}).get("If-None-Match"),
                   lambda status, hdrs, body: answer.append((status, hdrs, body)))
        return answer[0]

    wired.http_get = http_get
    sha = "a" * 40
    with pytest.raises(prblobs.BlobError, match="too large"):
        remoteprs.fetch_blob("o/r", sha, "big.png")
    with pytest.raises(prblobs.BlobError, match="No such file"):
        remoteprs.fetch_blob("o/r", sha, "gone.png")
    assert blobcache._reason(413) != blobcache._reason(404)


# -- the gh requests leave the service's main loop ------------------------------------------


def _request(message):
    checked = protocol.validate({**message, "id": 7}, protocol.CLIENT)
    assert isinstance(checked, protocol.Message), checked
    return checked


def test_a_gh_request_runs_on_a_thread_and_settles_through_dispatch(monkeypatch):
    """A tab switch froze the window: the page's `pr.detail` ran gh on the
    service's loop, and the tab's `pr.fetch` (a call on the GTK thread)
    queued behind it. The handler now runs where *spawn* puts it, and the
    reply lands only through *dispatch*."""
    import threading

    ran_on = []
    monkeypatch.setattr(prdetail, "fetch", lambda url: ran_on.append(threading.current_thread().name))
    spawned, dispatched = [], []
    deferred = prfeed.handle_gh_later(
        _request({"t": "pr.detail", "url": URL1}),
        dispatch=dispatched.append,
        spawn=lambda fn, name: spawned.append((fn, name)),
    )
    assert not deferred.settled and ran_on == []  # nothing ran on the caller's loop
    ((run, name),) = spawned
    assert name == "pr.detail"
    worker = threading.Thread(target=run, name="worker")
    worker.start()
    worker.join()
    assert ran_on == ["worker"] and not deferred.settled
    dispatched.pop()()
    assert deferred.settled and deferred.reply == protocol.reply(7)


def test_a_gh_request_that_raises_settles_failed(monkeypatch):
    def boom(url):
        raise RuntimeError("gh exploded")

    monkeypatch.setattr(prdetail, "fetch", boom)
    deferred = prfeed.handle_gh_later(
        _request({"t": "pr.detail", "url": URL1}),
        dispatch=lambda fn: fn(),
        spawn=lambda fn, _name: fn(),
    )
    assert deferred.settled
    assert deferred.reply["error"] == protocol.ERROR_FAILED


def test_a_reread_asks_again_by_the_session_s_id(hub, monkeypatch):
    """What a pull-request action leaves to do, with no tab in it: the list
    is asked for off the main loop and laid over what is there by then."""
    _feed, wire, mirror, _signals = connect(hub)
    ran = []

    class Now:
        def __init__(self, target, **_kw):
            self.start = lambda: (ran.append("worker"), target())

    monkeypatch.setattr(remoteprs.threading, "Thread", Now)
    monkeypatch.setattr(
        remoteprs.GLib, "idle_add", lambda f, *args, priority: (ran.append(priority), f(*args))
    )

    def resync(prs):
        hub.attach("s0", [_pr(2)])  # while it ran
        return [_pr(pr.number, "Merged") for pr in prs]

    monkeypatch.setattr(remoteprs, "resync", resync)
    mirror.reread("s0")
    assert ran == ["worker", remoteprs.GLib.PRIORITY_DEFAULT]
    assert _listed(mirror) == _listed(hub) == [(1, "Merged"), (2, None)]
    ran.clear()
    wire.calls.clear()
    mirror.reread("unknown")  # a session with none: nothing to ask
    assert not ran and not wire.calls

    def refused(_prs):
        raise ValueError("prs: too long")

    monkeypatch.setattr(remoteprs, "resync", refused)
    mirror.reread("s0")  # a list the protocol won't carry: the saved one stands
    assert ran == ["worker"]
    assert _listed(mirror) == [(1, "Merged"), (2, None)]
