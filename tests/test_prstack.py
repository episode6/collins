"""Tests for prstack — the GitHub stack a PR is in: one recorded GraphQL reply
parsed into the rail's record, the gates every entry passes (it is repository
content), the window kept around the page's own PR, the record that crosses
the wire, and the extension check's memo."""

import copy
import json

import pytest

from collins import prstack, prstatus
from collins.prstack import PrStack, StackEntry

PAGE = "https://github.com/episode6/collins/pull/646"
REPO = "episode6/collins"

# Recorded 2026-12-13 with `gh api graphql` and prstack's own query, for
# episode6/collins PR 646 (stack 650, every entry merged by then).
RECORDED = json.loads(
    '{"data":{"repository":{"pullRequest":{"stack":{"number":650,"baseRefName":"main",'
    '"size":6,"entries":{"nodes":['
    '{"position":1,"pullRequest":{"number":644,"title":"API: say what a server must serve '
    '(families, levels, implementation)","url":"https://github.com/episode6/collins/pull/644",'
    '"state":"MERGED","isDraft":false}},'
    '{"position":2,"pullRequest":{"number":645,"title":"sshremote without /proc; a discovery '
    'command per connection","url":"https://github.com/episode6/collins/pull/645",'
    '"state":"MERGED","isDraft":false}},'
    '{"position":3,"pullRequest":{"number":646,"title":"The window gates on families and '
    'hardens its assumptions (PR-S2)","url":"https://github.com/episode6/collins/pull/646",'
    '"state":"MERGED","isDraft":false}},'
    '{"position":4,"pullRequest":{"number":647,"title":"docs/api: the terminal contract page; '
    'the stream fixtures go MIT (PR-S3)","url":"https://github.com/episode6/collins/pull/647",'
    '"state":"MERGED","isDraft":false}},'
    '{"position":5,"pullRequest":{"number":648,"title":"docs/api: the session-facts page and '
    'the CLI appendix (PR-S4)","url":"https://github.com/episode6/collins/pull/648",'
    '"state":"MERGED","isDraft":false}},'
    '{"position":6,"pullRequest":{"number":649,"title":"The conformance kit: a client that '
    'holds a server to the API\'s pages (PR-S5)","url":"https://github.com/episode6/collins/pull/649",'
    '"state":"MERGED","isDraft":false}}]}}}}}}'
)


def _url(number, repo=REPO, host="github.com"):
    return f"https://{host}/{repo}/pull/{number}"


def _node(number, position, state="OPEN", draft=False, title=None, url=None):
    return {
        "position": position,
        "pullRequest": {
            "number": number,
            "title": f"PR {number}" if title is None else title,
            "url": _url(number) if url is None else url,
            "state": state,
            "isDraft": draft,
        },
    }


def _reply(nodes, number=7, base="main", size=None):
    return {"data": {"repository": {"pullRequest": {"stack": {
        "number": number,
        "baseRefName": base,
        "size": len(nodes) if size is None else size,
        "entries": {"nodes": nodes},
    }}}}}


def _stack(*states, number=7, base="main", extension=True, first=700):
    entries = tuple(
        StackEntry(first + i, _url(first + i), f"PR {first + i}", state)
        for i, state in enumerate(states)
    )
    return PrStack(number=number, base=base, entries=entries, size=len(entries), extension=extension)


# -- parse ----------------------------------------------------------------------


def test_the_recorded_reply_parses_in_position_order():
    reply = copy.deepcopy(RECORDED)
    nodes = reply["data"]["repository"]["pullRequest"]["stack"]["entries"]["nodes"]
    nodes.reverse()  # GitHub's order is not what orders them: position is
    known, stack = prstack.parse(PAGE, reply)
    assert known is True
    assert stack.number == 650
    assert stack.base == "main"
    assert stack.size == 6
    assert [e.number for e in stack.entries] == [644, 645, 646, 647, 648, 649]
    assert {e.state for e in stack.entries} == {"MERGED"}
    assert stack.entries[2].title == "The window gates on families and hardens its assumptions (PR-S2)"
    assert stack.extension is False
    assert prstack.index_of(stack, PAGE) == 2
    assert (stack.hidden_below, prstack.hidden_above(stack)) == (0, 0)


def test_parse_carries_the_extension_flag_it_is_given():
    _known, stack = prstack.parse(PAGE, RECORDED, extension=True)
    assert stack.extension is True


def test_a_pr_in_no_stack_is_known_and_absent():
    reply = {"data": {"repository": {"pullRequest": {"stack": None}}}}
    assert prstack.parse(PAGE, reply) == (True, None)


@pytest.mark.parametrize("reply", [
    None,
    [],
    "stack",
    {},
    {"data": None},
    {"data": {"repository": None}},
    {"data": {"repository": {"pullRequest": None}}},
    {"data": {"repository": {"pullRequest": {}}}},  # a GitHub with no such field
    {"data": {"repository": {"pullRequest": {"stack": "650"}}}},
    {"errors": [{"message": "Field 'stack' doesn't exist on type 'PullRequest'"}]},
])
def test_a_reply_that_isnt_one_is_unknown(reply):
    assert prstack.parse(PAGE, reply) == (False, None)


@pytest.mark.parametrize("number", [0, -1, None, "650", True, 10**9 + 1])
def test_a_stack_number_must_be_a_positive_int(number):
    reply = _reply([_node(645, 1), _node(646, 2)], number=number)
    assert prstack.parse(PAGE, reply) == (False, None)


def test_entries_that_arent_a_list_are_unknown():
    reply = _reply([])
    reply["data"]["repository"]["pullRequest"]["stack"]["entries"] = {"nodes": "x"}
    assert prstack.parse(PAGE, reply) == (False, None)


def test_a_page_url_that_isnt_a_pr_is_unknown():
    assert prstack.parse("https://example.com/pull/1", RECORDED) == (False, None)


def test_open_and_draft_read_as_two_states():
    reply = _reply([
        _node(645, 1, "OPEN", draft=True),
        _node(646, 2, "OPEN"),
        _node(647, 3, "CLOSED", draft=True),  # isDraft only ever qualifies OPEN
    ])
    _known, stack = prstack.parse(PAGE, reply)
    assert [e.state for e in stack.entries] == ["DRAFT", "OPEN", "CLOSED"]


@pytest.mark.parametrize("bad", [
    _node(647, 3, url=_url(647, host="evil.example.com")),  # another host
    _node(647, 3, url=_url(647, repo="episode6/other")),  # another repository
    _node(647, 3, url="https://github.com/episode6/collins/issues/647"),  # not a PR page
    _node(647, 3, url="http://github.com/episode6/collins/pull/647"),  # not https
    _node(647, 3, url="https://github.com/episode6/collins/pull/647?x=--version"),
    {"position": 3, "pullRequest": {**_node(647, 3)["pullRequest"], "url": 7}},
    _node(0, 3, url=_url(0)),  # a bad number
    _node(-647, 3),
    {"position": 3, "pullRequest": {**_node(647, 3)["pullRequest"], "number": "647"}},
    {"position": 3, "pullRequest": {**_node(647, 3)["pullRequest"], "number": True}},
    _node(647, 3, url=_url(648)),  # a number the URL doesn't name
    _node(647, 3, state="UNKNOWN"),  # an unknown state
    _node(647, 3, state="DRAFT"),  # not a GraphQL state at all
    _node(647, 3, state=None),
    _node(647, 0),  # a position that isn't positive
    _node(647, "3"),
    _node(647, True),
    _node(647, 3, url="https://github.com/episode6/collins/pull/" + "6" * 5000),  # too long for int()
    _node(647, 3, url="https://github.com/episode6/collins/pull/0647"),  # a leading zero
    _node(647, 3, url="https://github.com/episode6/collins/pull/\u0666\u0664\u0667"),  # Arabic-Indic digits
    _node(647, 3, url="https://github.com/episode6/collins/pull/647\n"),  # a trailing newline
    {"position": 3, "pullRequest": None},
    "647",
])
def test_an_entry_that_fails_a_gate_is_dropped(bad):
    reply = _reply([_node(645, 1), _node(646, 2), bad])
    known, stack = prstack.parse(PAGE, reply)
    assert known is True
    assert [e.number for e in stack.entries] == [645, 646]


def test_the_repository_and_host_compare_ignoring_case():
    reply = _reply([
        _node(645, 1, url="https://GitHub.com/Episode6/Collins/pull/645"),
        _node(646, 2),
    ])
    _known, stack = prstack.parse(PAGE, reply)
    assert [e.number for e in stack.entries] == [645, 646]


def test_a_title_is_bounded_one_line_and_never_none():
    reply = _reply([
        _node(645, 1, title="line one\nline two " + "x" * 500),
        {"position": 2, "pullRequest": {**_node(646, 2)["pullRequest"], "title": None}},
    ])
    _known, stack = prstack.parse(PAGE, reply)
    assert "\n" not in stack.entries[0].title
    assert len(stack.entries[0].title) <= prstatus._MAX_TITLE
    assert stack.entries[1].title == ""


def test_a_duplicate_url_is_dropped_the_first_position_winning():
    reply = _reply([
        _node(646, 2, title="second"),
        _node(645, 1),
        _node(646, 3, title="third"),
    ])
    _known, stack = prstack.parse(PAGE, reply)
    assert [(e.number, e.title) for e in stack.entries] == [(645, "PR 645"), (646, "second")]


def test_the_pages_own_pr_missing_is_no_stack():
    reply = _reply([_node(644, 1), _node(645, 2)])
    assert prstack.parse(PAGE, reply) == (True, None)


def test_the_pages_own_pr_dropped_by_a_gate_is_no_stack():
    reply = _reply([_node(645, 1), _node(646, 2, state="UNKNOWN")])
    assert prstack.parse(PAGE, reply) == (True, None)


def test_one_surviving_entry_is_no_stack():
    reply = _reply([_node(646, 1), _node(647, 2, url=_url(647, repo="x/y"))])
    assert prstack.parse(PAGE, reply) == (True, None)


@pytest.mark.parametrize("base, expected", [
    ("main", "main"),
    ("release/v1.2", "release/v1.2"),
    ("-rf", ""),
    ("", ""),
    (None, ""),
    ("a b", ""),
    ("x" * 300, ""),
    ("main\n", ""),  # _BRANCH's $ lets match through; fullmatch doesn't
])
def test_the_base_is_kept_only_when_it_is_a_branch_name(base, expected):
    _known, stack = prstack.parse(PAGE, _reply([_node(645, 1), _node(646, 2)], base=base))
    assert stack.base == expected


@pytest.mark.parametrize("size, expected", [
    (2, 2), (1, 2), (0, 2), (-5, 2), (9, 9), (10**9, 10_000), ("9", 2), (None, 2), (True, 2),
])
def test_the_size_is_clamped(size, expected):
    _known, stack = prstack.parse(PAGE, _reply([_node(645, 1), _node(646, 2)], size=size))
    assert stack.size == expected


def _long(count, page_index):
    numbers = [1000 + i for i in range(count)]
    page = _url(numbers[page_index])
    return page, _reply([_node(n, i + 1) for i, n in enumerate(numbers)], size=count + 20), numbers


def _holds(stack):
    """The invariant every stack keeps, whatever a reply claimed."""
    assert stack.size >= len(stack.entries) + stack.hidden_below
    assert stack.hidden_below >= 0 and prstack.hidden_above(stack) >= 0
    return stack


def test_truncation_keeps_the_bottom_window_when_the_page_is_in_it():
    page, reply, numbers = _long(80, 10)
    _known, stack = prstack.parse(page, reply)
    assert [e.number for e in stack.entries] == numbers[: prstack.MAX_ENTRIES]
    assert stack.size == 100  # the whole stack, as GitHub counts it
    assert (_holds(stack).hidden_below, prstack.hidden_above(stack)) == (0, 50)


def test_truncation_keeps_the_top_window_when_the_page_is_above_the_bottom_one():
    page, reply, numbers = _long(80, 70)
    _known, stack = prstack.parse(page, reply)
    assert [e.number for e in stack.entries] == numbers[-prstack.MAX_ENTRIES:]
    assert stack.size == 100
    assert (_holds(stack).hidden_below, prstack.hidden_above(stack)) == (30, 20)


def test_a_bottom_entry_a_gate_dropped_is_hidden_below():
    reply = _reply([
        _node(644, 1, state="UNKNOWN"),
        *(_node(644 + i, i + 1) for i in range(1, 6)),
    ], size=6)
    _known, stack = prstack.parse(PAGE, reply)
    assert [e.number for e in stack.entries] == [645, 646, 647, 648, 649]
    assert (_holds(stack).hidden_below, prstack.hidden_above(stack)) == (1, 0)


def test_a_middle_entry_a_gate_dropped_is_counted_above():
    reply = _reply([
        *(_node(644 + i, i + 1) for i in range(0, 6) if i != 3),
        _node(647, 4, state="UNKNOWN"),
    ], size=6)
    _known, stack = prstack.parse(PAGE, reply)
    assert [e.number for e in stack.entries] == [644, 645, 646, 648, 649]
    assert (_holds(stack).hidden_below, prstack.hidden_above(stack)) == (0, 1)


def test_a_lowest_position_past_the_size_is_clamped():
    reply = _reply([_node(646, 10**9), _node(647, 10**9 + 1)], size=9)
    _known, stack = prstack.parse(PAGE, reply)
    assert stack.hidden_below == 9 - 2
    assert prstack.hidden_above(_holds(stack)) == 0


def test_truncation_at_the_edge_of_the_bottom_window():
    page, reply, numbers = _long(80, prstack.MAX_ENTRIES - 1)
    _known, stack = prstack.parse(page, reply)
    assert stack.entries[-1].url == page
    page, reply, numbers = _long(80, prstack.MAX_ENTRIES)
    _known, stack = prstack.parse(page, reply)
    assert stack.entries[-1].number == numbers[-1]
    assert prstack.index_of(stack, page) >= 0


def test_a_short_size_never_undercounts_what_was_kept():
    page, reply, _numbers = _long(80, 10)
    reply["data"]["repository"]["pullRequest"]["stack"]["size"] = 3
    _known, stack = prstack.parse(page, reply)
    assert stack.size == prstack.MAX_ENTRIES
    page, reply, _numbers = _long(80, 70)  # the top window, positions 31..80
    reply["data"]["repository"]["pullRequest"]["stack"]["size"] = 3
    _known, stack = prstack.parse(page, reply)
    assert stack.size == prstack.MAX_ENTRIES
    assert (_holds(stack).hidden_below, prstack.hidden_above(stack)) == (0, 0)


# -- fetch ----------------------------------------------------------------------


def test_fetch_asks_graphql_with_typed_variables(monkeypatch):
    calls = []

    def gh_json(args, cwd=None, timeout=None):
        calls.append((args, timeout))
        return RECORDED

    monkeypatch.setattr(prstatus, "gh_json", gh_json)
    known, stack = prstack.fetch(PAGE)
    assert known and stack.number == 650
    (args, timeout), = calls
    assert args[:2] == ["api", "graphql"]
    assert args[2:4] == ["-f", f"query={prstack._QUERY}"]
    assert args[4:] == ["-f", "owner=episode6", "-f", "name=collins", "-F", "number=646"]
    assert timeout == prstatus._GH_ACTION_TIMEOUT_S


def test_fetch_without_an_answer_is_unknown(monkeypatch):
    monkeypatch.setattr(prstatus, "gh_json", lambda args, cwd=None, timeout=None: None)
    assert prstack.fetch(PAGE) == (False, None)


def test_fetch_refuses_a_non_pr_url(monkeypatch):
    calls = []
    monkeypatch.setattr(prstatus, "gh_json", lambda args, **kw: calls.append(args))
    assert prstack.fetch("https://example.com/pull/1?x=--version") == (False, None)
    assert calls == []


# -- records --------------------------------------------------------------------


def test_a_record_makes_the_round_trip_whole():
    _known, stack = prstack.parse(PAGE, RECORDED, extension=True)
    record = prstack.to_record(stack)
    assert set(record) == {"number", "base", "size", "extension", "hidden_below", "entries"}
    assert set(record["entries"][0]) == {"number", "url", "title", "state"}
    assert prstack.from_record(PAGE, json.loads(json.dumps(record))) == stack


def test_hidden_below_makes_the_round_trip():
    page, reply, _numbers = _long(80, 70)
    _known, stack = prstack.parse(page, reply)
    assert stack.hidden_below == 30
    record = json.loads(json.dumps(prstack.to_record(stack)))
    assert record["hidden_below"] == 30
    assert prstack.from_record(page, record) == stack


@pytest.mark.parametrize("value, expected", [(-1, 0), (10**9, 6 - 6), (0, 0)])
def test_from_record_clamps_hidden_below(value, expected):
    stack = prstack.from_record(PAGE, _record(hidden_below=value))
    assert stack.hidden_below == expected


def test_from_record_clamps_hidden_below_to_what_size_leaves():
    stack = prstack.from_record(PAGE, _record(size=9, hidden_below=10**9))
    assert stack.hidden_below == 9 - 6
    assert prstack.hidden_above(stack) == 0


def _record(**overrides):
    _known, stack = prstack.parse(PAGE, RECORDED, extension=True)
    return {**prstack.to_record(stack), **overrides}


def _with_entry(index, **overrides):
    record = _record()
    record["entries"][index] = {**record["entries"][index], **overrides}
    return record


@pytest.mark.parametrize("record", [
    None,
    [],
    "650",
    _record(number=0),
    _record(number="650"),
    _record(number=True),
    _record(entries=None),
    _record(entries={}),
    _record(entries=_record()["entries"][2:3]),  # one entry is no stack
    _record(entries=_record()["entries"][:2]),  # the page's own PR missing
    _record(entries=_record()["entries"] * 9),  # over the cap, and duplicates
    _record(size="6"),
    _record(size=None),
    _record(base=None),
    {k: v for k, v in _record().items() if k != "hidden_below"},
    _record(hidden_below="1"),
    _record(hidden_below=True),
    _record(hidden_below=None),
    _with_entry(0, url=_url(644, host="evil.example.com")),
    _with_entry(0, url=_url(644, repo="episode6/other")),
    _with_entry(0, url="https://github.com/episode6/collins/issues/644"),
    _with_entry(0, url="javascript:alert(1)"),
    _with_entry(0, number=0),
    _with_entry(0, number=645),  # not the number its URL names
    _with_entry(0, state="UNKNOWN"),
    _with_entry(0, state=None),
    _with_entry(0, title=None),
    _with_entry(1, url=_url(644)),  # a duplicate
    _with_entry(0, url="https://github.com/episode6/collins/pull/" + "6" * 5000),
    _with_entry(0, url="https://github.com/episode6/collins/pull/0644"),
    _with_entry(0, url="https://github.com/episode6/collins/pull/\u0666\u0664\u0664"),
    _with_entry(0, url=_url(644) + "\n"),
    {**_record(), "entries": [*_record()["entries"][:5], "x"]},
])
def test_from_record_rejects_each_malformed_shape(record):
    assert prstack.from_record(PAGE, record) is None


def test_from_record_needs_a_pr_page_url():
    assert prstack.from_record("https://example.com/x", _record()) is None


def test_from_record_bounds_what_it_keeps():
    record = _with_entry(0, title="a\nb " + "x" * 500)
    record.update(base="main\n", size=10**9, extension="yes")
    stack = prstack.from_record(PAGE, record)
    assert "\n" not in stack.entries[0].title
    assert len(stack.entries[0].title) <= prstatus._MAX_TITLE
    assert stack.base == ""
    assert stack.size == 10_000
    assert stack.extension is False


# -- merge arithmetic -----------------------------------------------------------


@pytest.mark.parametrize("states, index, mergeable, span", [
    (("OPEN", "OPEN", "OPEN"), 2, True, (700, 701, 702)),
    (("OPEN", "OPEN", "OPEN"), 0, True, (700,)),
    (("MERGED", "MERGED", "OPEN", "OPEN"), 3, True, (702, 703)),
    (("MERGED", "OPEN"), 0, False, ()),  # the entry itself is merged
    (("OPEN", "DRAFT"), 1, False, (700,)),  # the entry itself is a draft
    (("DRAFT", "OPEN"), 1, False, (701,)),  # a draft below
    (("CLOSED", "OPEN"), 1, False, (701,)),  # a closed PR below
    (("MERGED", "CLOSED", "OPEN"), 2, False, (702,)),
    (("OPEN", "OPEN", "DRAFT"), 1, True, (700, 701)),  # a draft above is no matter
    (("OPEN", "CLOSED"), 1, False, (700,)),
    (("MERGED", "MERGED"), 1, False, ()),
])
def test_mergeable_through_and_merge_span(states, index, mergeable, span):
    stack = _stack(*states)
    assert prstack.mergeable_through(stack, index) is mergeable
    assert tuple(e.number for e in prstack.merge_span(stack, index)) == span


@pytest.mark.parametrize("states", [
    ("OPEN", "OPEN", "OPEN"),
    ("MERGED", "OPEN", "OPEN"),
    ("MERGED", "MERGED", "OPEN"),
    ("OPEN", "DRAFT", "OPEN"),
    ("CLOSED", "OPEN", "OPEN"),
    ("OPEN", "OPEN", "DRAFT"),
    ("MERGED", "MERGED", "MERGED"),
])
def test_members_hidden_below_change_neither_answer(states):
    """What sits below the kept entries cannot be seen, so it is not judged:
    the kept ones answer as they would with nothing hidden, and the span
    lists the kept open ones and no more (`hidden_below` is what says the
    merge reaches further)."""
    stack = _stack(*states)
    hidden = PrStack(stack.number, stack.base, stack.entries, stack.size + 3, True, hidden_below=3)
    for index in range(len(states)):
        assert prstack.mergeable_through(hidden, index) is prstack.mergeable_through(stack, index)
        assert prstack.merge_span(hidden, index) == prstack.merge_span(stack, index)
    assert all(e.state == "OPEN" for e in prstack.merge_span(hidden, 2))


def test_a_stack_seen_from_its_upper_window_merges_through():
    stack = _stack("OPEN", "OPEN", "OPEN")
    hidden = PrStack(stack.number, stack.base, stack.entries, stack.size + 1, True, hidden_below=1)
    assert prstack.mergeable_through(hidden, 2) is True
    assert prstack.mergeable_through(hidden, 0) is True
    assert len(prstack.merge_span(hidden, 2)) == 3  # the kept ones: one more may land


@pytest.mark.parametrize("index", [-1, 3, 99])
def test_an_index_off_the_stack_merges_nothing(index):
    stack = _stack("OPEN", "OPEN", "OPEN")
    assert prstack.mergeable_through(stack, index) is False
    assert prstack.merge_span(stack, index) == ()


def test_index_of_finds_a_url_ignoring_case_and_misses_with_minus_one():
    stack = _stack("OPEN", "OPEN")
    assert prstack.index_of(stack, _url(701)) == 1
    assert prstack.index_of(stack, _url(701, repo="Episode6/Collins")) == 1
    assert prstack.index_of(stack, _url(999)) == -1


def test_entry_pr_seeds_the_status_cache_read():
    entry = StackEntry(701, _url(701), "", "DRAFT")
    pr = prstack.entry_pr(entry, REPO)
    assert pr == prstatus.PullRequest(number=701, url=_url(701), repository=REPO, title=None, state="DRAFT")
    assert prstack.entry_pr(StackEntry(701, _url(701), "Hi", "OPEN"), REPO).title == "Hi"


# -- the status line (fourth amendment) ----------------------------------------


@pytest.mark.parametrize(
    ("number", "state", "checks", "line"),
    [
        (56, "OPEN", (1, 2), "#56 · Open pull request · 1 passed, 2 failed"),
        (53, "MERGED", (0, 0), "#53 · Merged pull request"),
        (56, None, (0, 0), "#56"),
    ],
)
def test_status_line_says_neither_the_title_nor_the_repository(number, state, checks, line):
    pr = prstatus.PullRequest(
        number=number, url=_url(number), repository="episode6/collins",
        title="Stack step title", state=state, passed=checks[0], failed=checks[1],
    )
    said = prstack.status_line(pr)
    assert said == line
    assert "Stack step title" not in said and "episode6/collins" not in said


# -- the extension --------------------------------------------------------------


@pytest.fixture
def extension(monkeypatch):
    """Stub `gh stack --version` and the clock; returns (answers, calls, clock)."""
    monkeypatch.setattr(prstack, "_extension", None)
    monkeypatch.setattr(prstack, "_extension_asked", float("-inf"))
    answers = []
    calls = []
    clock = {"now": 1000.0}

    def gh_succeeds(args):
        calls.append(args)
        return answers.pop(0)

    monkeypatch.setattr(prstatus, "gh_succeeds", gh_succeeds)
    monkeypatch.setattr(prstack.time, "monotonic", lambda: clock["now"])
    return answers, calls, clock


def test_the_extension_check_keeps_a_yes_for_good(extension):
    answers, calls, clock = extension
    answers.append(True)
    assert prstack.extension_installed() is True
    clock["now"] += 10_000
    assert prstack.extension_installed() is True
    assert calls == [["stack", "--version"]]


def test_the_extension_check_asks_a_no_again_after_a_minute(extension):
    answers, calls, clock = extension
    answers.extend([False, False, True])
    assert prstack.extension_installed() is False
    clock["now"] += 59
    assert prstack.extension_installed() is False
    assert len(calls) == 1
    clock["now"] += 1
    assert prstack.extension_installed() is False
    assert len(calls) == 2
    clock["now"] += 30
    assert prstack.extension_installed() is False
    assert len(calls) == 2
    clock["now"] += 30
    assert prstack.extension_installed() is True
    assert len(calls) == 3
    clock["now"] += 1
    assert prstack.extension_installed() is True
    assert len(calls) == 3


def test_open_above_lists_the_open_and_draft_entries_over_an_index():
    """What a merge up to an index leaves unmerged among the shown entries,
    bottom first: merged and closed ones are nothing left open."""
    def entry(number, state):
        return prstack.StackEntry(
            number, f"https://github.com/episode6/collins/pull/{number}", f"PR {number}", state
        )

    states = ("MERGED", "OPEN", "OPEN", "CLOSED", "DRAFT", "MERGED", "OPEN")
    entries = tuple(entry(53 + i, state) for i, state in enumerate(states))
    stack = prstack.PrStack(650, "main", entries, len(entries) + 4, True, 1)
    assert [e.number for e in prstack.open_above(stack, 0)] == [54, 55, 57, 59]
    assert [e.number for e in prstack.open_above(stack, 2)] == [57, 59]
    assert [e.number for e in prstack.open_above(stack, 4)] == [59]
    # The top entry has nothing above it, whatever is hidden above the rail.
    assert prstack.open_above(stack, 6) == ()
    assert prstack.hidden_above(stack) == 3
    settled = prstack.PrStack(650, "main", (entries[1], entries[0], entries[3]), 3, True)
    assert prstack.open_above(settled, 0) == ()
