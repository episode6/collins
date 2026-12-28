# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""What the web interface lists (`collins/service/weblists.py`), on a real
store: the groups and rows the window's sidebar is sent, and a session as a
client is told of it. The sidebar itself is scripts/check_web_sidebar.py's."""

import json
import time
import uuid
from pathlib import Path

import pytest

from collins import chats, claudemodels, prstatus, remotelink
from collins.models import CHATS_GROUP, FAV_GROUP
from collins.service import weblists
from collins.service.storefeed import StoreFeed
from collins.sessions import Session
from collins.store import SessionStore

NOW = time.time()
LINK = "https://claude.ai/code/session_0123456789ab"


@pytest.fixture
def staged(app_state, tmp_path, monkeypatch):
    """A `StoreFeed` over sessions given as (name, cwd, how), newest first; its
    `ids` by name, and `run` to say which are running."""
    monkeypatch.setattr(chats, "CHATS_DIR", tmp_path / "chats")
    state = app_state.AppState(migrate=True, device=False)
    store = SessionStore(state)
    running = set()
    feed = StoreFeed(store, state, lambda: running)
    feed.ids, feed.run = {}, running.add

    def stage(*rows):
        found = []
        for index, (name, cwd) in enumerate(rows):
            session_id = feed.ids[name] = str(uuid.uuid4())
            found.append(
                Session(
                    session_id=session_id,
                    jsonl_path=tmp_path / f"{session_id}.jsonl",
                    cwd=str(cwd),
                    preview=name,
                    mtime=NOW - 3600 * (index + 1),
                    created=NOW - 7200 * (index + 1),
                )
            )
        store._last_sessions = found
        store._apply()

    feed.stage = stage
    return feed


def full(feed, tmp_path):
    """One of everything the sidebar groups."""
    feed.stage(
        ("a1", "/w/alpha"),
        ("a2", "/w/alpha"),
        ("b1", "/w/beta"),
        ("b2", "/w/beta/.claude/worktrees/wt"),
        ("starred", "/w/beta"),
        ("only-starred", "/w/gamma"),
        ("only-archived", "/w/delta"),
        ("put-away-project", "/w/epsilon"),
        ("chat", tmp_path / "chats" / "c1"),
    )
    store = feed.store
    store.set_favorites([feed.ids["starred"], feed.ids["only-starred"]], True)
    store.set_archived(feed.ids["a2"], True)
    store.set_archived(feed.ids["only-archived"], True)
    store.set_project_archived("epsilon", True)
    store.add_project("/w/zeta")  # a folder with no session yet
    feed.state.set_project_order(["zeta", "beta", "alpha", "gone"])  # as a drag in the sidebar saves it
    store._apply()


def drawn(feed):
    """The headers and the rows under them that the window makes of the `rows`
    event it is sent (`RemoteStore._on_rows`, `SessionSidebar._rebuild_rows`)."""
    sent = []
    client = object()
    feed.subscribe(client, sent.append)
    feed.unsubscribe(client)
    [event] = [one for one in sent if one["t"] == "rows"]
    rows, under = iter(event["rows"]), {}
    for one in event["groups"]:
        under[one["kind"], one["name"]] = [next(rows) for _ in range(one["count"])]
    empty = {(one["kind"], one["name"]) for one in event["empty"]}
    keys = [FAV_GROUP] if FAV_GROUP in under else []
    keys += [CHATS_GROUP]
    keys += [("proj", name) for name in event["order"] if ("proj", name) in under or ("proj", name) in empty]
    return [(key, under.get(key, [])) for key in keys]


def listed(feed):
    return [(key, [one.session_id for one in rows]) for key, rows in weblists.groups(feed)]


def test_the_list_is_what_the_sidebar_is_sent(staged, tmp_path):
    full(staged, tmp_path)
    names = {session_id: name for name, session_id in staged.ids.items()}
    seen = [(key, [names[one] for one in rows]) for key, rows in listed(staged)]
    assert seen == [
        (FAV_GROUP, ["starred", "only-starred"]),
        (CHATS_GROUP, ["chat"]),
        (("proj", "delta"), []),  # not placed yet: over the ones that are
        (("proj", "gamma"), []),
        (("proj", "zeta"), []),
        (("proj", "beta"), ["b1", "b2"]),
        (("proj", "alpha"), ["a1"]),
    ]
    assert listed(staged) == drawn(staged)


def test_favorites_are_newest_first_whichever_works(staged, tmp_path):
    full(staged, tmp_path)
    one = staged.ids["only-starred"]  # the older one, active last
    store = staged.store
    next(s for s in store._last_sessions if s.session_id == one).mtime = NOW
    store._last_sessions.sort(key=lambda s: s.mtime, reverse=True)
    store._apply()
    assert listed(staged)[0] == (FAV_GROUP, [staged.ids["starred"], one])
    assert listed(staged) == drawn(staged)


def test_a_window_that_shows_the_archive_changes_nothing_here(staged, tmp_path):
    full(staged, tmp_path)
    before = listed(staged)
    staged.store.set_show_archived(True)
    assert len(staged.store.row_items()) == 9
    assert listed(staged) == before


def test_with_nothing_at_all_there_are_the_chats(staged):
    staged.stage()
    assert listed(staged) == drawn(staged) == [(CHATS_GROUP, [])]
    assert weblists.home(staged) == [
        {"kind": "chats", "name": "", "folder": "", "last": "", "running": 0, "unread": 0, "busy": False}
    ]
    assert weblists.groups(None) == [] and weblists.session(None, "x", remotelink.LinkCache()) is None


def test_a_group_says_when_and_how_many(staged):
    staged.stage(("a", "/w/alpha"), ("b", "/w/alpha"), ("c", "/w/alpha"), ("d", "/w/beta"))
    staged.run(staged.ids["b"])
    staged.store.set_background(staged.ids["c"], "running")
    staged.store.set_unread(staged.ids["a"], True)
    by_name = {one["name"]: one for one in weblists.home(staged)}
    assert {name: one.pop("folder") for name, one in by_name.items()} == {
        "": "", "alpha": "/w/alpha", "beta": "/w/beta"
    }  # fmt: skip
    idle = {"kind": "proj", "busy": False}
    assert by_name["alpha"] == {**idle, "name": "alpha", "last": "1h ago", "running": 2, "unread": 1}
    assert by_name["beta"] == {**idle, "name": "beta", "last": "4h ago", "running": 0, "unread": 0}


def test_a_projects_folder_is_its_repository(staged):
    """Where its icon is: a worktree's session says the repository, and a
    project that is only a kept header the folder it was kept with."""
    staged.stage(("a", "/w/alpha/.claude/worktrees/x"), ("b", "/w/alpha/sub"), ("c", "/w/beta"))
    staged.store.state.keep_virtual_projects({"kept": "/w/kept"})
    staged.store._apply()
    folders = {one["name"]: one["folder"] for one in weblists.home(staged)}
    assert folders == {
        "": "", "alpha": "/w/alpha", "sub": "/w/alpha/sub", "beta": "/w/beta", "kept": "/w/kept"
    }  # fmt: skip
    assert weblists.group(staged, ("proj", "alpha"), "", remotelink.LinkCache())["folder"] == "/w/alpha"
    assert weblists.group(staged, CHATS_GROUP, "", remotelink.LinkCache())["folder"] == ""


class Links:
    """A `LinkCache` that says who was asked for."""

    def __init__(self):
        self.asked = []

    def link(self, path):
        self.asked.append(path)
        return LINK


def test_thirty_to_a_page_in_the_sidebars_order_whatever_runs(staged, monkeypatch):
    staged.stage(*[(f"s{n}", "/w/alpha") for n in range(65)])
    for name in ("s0", "s31"):
        staged.run(staged.ids[name])
    staged.store.set_background(staged.ids["s64"], "running")
    links = Links()
    key = ("proj", "alpha")
    page = weblists.group(staged, key, "2", links)
    assert (page["page"], page["pages"], page["kind"], page["name"]) == (2, 3, "proj", "alpha")
    assert [one["title"] for one in page["sessions"]] == [f"s{n}" for n in range(30, 60)]
    assert [one["title"] for one in page["sessions"] if one["running"]] == ["s31"]
    assert links.asked == [staged.store.get_session(staged.ids["s31"]).jsonl_path]  # this page's alone
    last = weblists.group(staged, key, "3", Links())
    assert [(one["title"], one["link"]) for one in last["sessions"] if one["running"]] == [("s64", "")]
    still = {staged.ids["s0"]}  # s31 has ended, so nothing on page 2 runs
    monkeypatch.setattr(staged, "_running", lambda: still)
    page = weblists.group(staged, key, "2", Links())
    assert not any(one["running"] for one in page["sessions"]) and page["running"] is True
    for asked, at in (("", 1), ("0", 1), ("-1", 1), ("x", 1), ("3", 3), ("4", 3), ("9" * 5000, 1), ("²", 1)):
        assert weblists.group(staged, key, asked, Links())["page"] == at, asked[:9]
    weblists.home(staged)
    assert len(links.asked) == 1  # none for the projects


def test_a_group_that_is_not_listed_is_none(staged, tmp_path):
    full(staged, tmp_path)
    for key in (("proj", "nope"), ("proj", "epsilon"), ("proj", ""), ("proj", "/w/beta"), ("proj", "Beta")):
        assert weblists.group(staged, key, "", Links()) is None, key
    assert weblists.group(staged, ("proj", "zeta"), "", Links())["sessions"] == []


def test_a_session_as_a_client_is_told_of_it(staged):
    staged.stage(("one", "/w/alpha"))
    session_id = staged.ids["one"]
    links = Links()

    def one():
        return weblists.session(staged, session_id, links)["session"]

    fields = staged.item_fields(staged.store.get_session(session_id))
    assert one() == {
        "id": session_id,
        "title": fields["display_name"],
        "subtitle": fields["subtitle"],
        "preview": "one",
        "running": False,
        "busy": False,
        "unread": False,
        "waiting": False,
        "interrupted": False,
        "link": "",
        "resumable": True,
        "prs": [],
        "pr_state": None,
        "pr_badge": None,
    }
    assert links.asked == []  # it is not running
    staged.store.rename(session_id, "Another name")
    staged.run(session_id)
    staged.store.set_busy(session_id, True)
    staged.store.get_session(session_id).state = "waiting"
    staged.store._apply()
    now = one()
    assert (now["title"], now["running"], now["busy"], now["waiting"]) == ("Another name", True, True, True)
    staged.store.get_session(session_id).state = "interrupted"
    now = weblists.session(staged, session_id, links)["session"]
    assert (now["waiting"], now["interrupted"]) == (False, True)
    assert (now["link"], now["resumable"]) == (LINK, False)


def test_a_sessions_pull_requests_are_the_hubs(staged, monkeypatch):
    """Every one, the oldest first, with the mark the sidebar makes of them, and
    nothing asked of GitHub for a page."""
    monkeypatch.setattr(prstatus, "_schedule", lambda url: pytest.fail(url))
    staged.stage(("one", "/w/alpha"), ("two", "/w/alpha"))
    url = "https://github.com/o/r/pull/"
    records = [
        {"number": 1, "url": f"{url}1", "repository": "o/r", "title": "First", "state": "MERGED"},
        {"number": 2, "url": f"{url}2", "state": "OPEN", "checks": {"passed": 2, "failed": 1}},
    ]
    staged.store.pr_store.set_records(staged.ids["one"], records)
    found = weblists.session(staged, staged.ids["one"], Links())["session"]
    assert found["prs"] == [
        {
            "url": f"{url}1", "slug": "o/r#1", "title": "First", "state": "MERGED", "badge": None,
            "standing": [("Merged pull request", {})], "checks": [],
        },
        {
            "url": f"{url}2", "slug": "#2", "title": "", "state": "OPEN", "badge": "failed",
            "standing": [("Open pull request", {})],
            "checks": [("{n} passed", {"n": 2}), ("{n} failed", {"n": 1})],
        },
    ]  # fmt: skip
    assert (found["pr_state"], found["pr_badge"]) == ("OPEN", "failed")
    rows = weblists.group(staged, ("proj", "alpha"), "", Links())["sessions"]
    assert [len(row["prs"]) for row in rows] == [2, 0]


def test_work_is_said_of_what_runs_alone(staged):
    """The sidebar's rule for its barber pole: a flag left on a session that
    ended is no work."""
    staged.stage(("one", "/w/alpha"))
    session_id = staged.ids["one"]

    def busy():
        group = {row["name"]: row for row in weblists.home(staged)}["alpha"]
        return group["busy"], weblists.session(staged, session_id, Links())["session"]["busy"]

    staged.store.set_busy(session_id, True)
    staged.store.get_item(session_id).set_property("busy", True)
    assert busy() == (False, False)
    staged.run(session_id)
    assert busy() == (True, True)


@pytest.mark.parametrize("flag", ["background", "backgrounding", "syncing"])
def test_what_is_on_its_way_elsewhere_has_no_button(staged, flag):
    """A resume of it would be a second agent on one transcript."""
    staged.stage(("one", "/w/alpha"))
    staged.store.get_item(staged.ids["one"]).set_property(flag, "running" if flag == "background" else True)
    one = weblists.session(staged, staged.ids["one"], Links())["session"]
    assert (one["link"], one["resumable"], one["running"]) == ("", False, flag == "background")


def test_where_a_session_leads_back_to(staged, tmp_path):
    full(staged, tmp_path)
    links = Links()
    for name, group in (
        ("a1", {"kind": "proj", "name": "alpha"}),
        ("b2", {"kind": "proj", "name": "beta"}),
        ("starred", {"kind": "fav", "name": ""}),
        ("chat", {"kind": "chats", "name": ""}),
    ):
        assert weblists.session(staged, staged.ids[name], links)["group"] == group
    for name in ("a2", "only-archived", "put-away-project"):
        assert weblists.session(staged, staged.ids[name], links) is None
        staged.store.set_show_archived(True)
        assert weblists.session(staged, staged.ids[name], links) is None
    assert weblists.session(staged, str(uuid.uuid4()), links) is None


def test_a_page_asks_the_pty_table_once(staged, tmp_path, monkeypatch):
    full(staged, tmp_path)
    asked = []
    monkeypatch.setattr(staged, "_running", lambda: asked.append(1) or {staged.ids["a1"]})
    rows = {row["name"]: row["running"] for row in weblists.home(staged)}
    assert len(asked) == 1 and rows.pop("alpha") == 1 and not any(rows.values())
    assert weblists.group(staged, ("proj", "alpha"), "", Links())["running"] is True and len(asked) == 2
    monkeypatch.setattr(staged, "_running", lambda: 1 / 0)
    assert not any(row["running"] for row in weblists.home(staged))


# -- Remote Control's setting ----------------------------------------------------------------------


YES, NO = {"remoteControlAtStartup": True}, {"remoteControlAtStartup": False}


@pytest.mark.parametrize(
    "managed, user, word",
    [
        (None, None, "unset"),
        (None, YES, "on"),
        (None, NO, "off"),
        (None, {"remoteControlAtStartup": "false"}, "unset"),
        (None, {"remoteControlAtStartup": 0}, "unset"),
        (None, {"remoteControlAtStartup": None}, "unset"),
        (None, {"model": "opus"}, "unset"),
        (YES, None, "on"),
        (YES, NO, "on"),
        (NO, None, "off-managed"),
        (NO, YES, "off-managed"),
        (NO, NO, "off-managed"),
        ({"model": "opus"}, YES, "on"),
        ({"model": "opus"}, NO, "off"),
        ({"remoteControlAtStartup": "true"}, NO, "off"),
        # A file that is there and cannot be read says nothing, and hides what
        # a lesser one says; one that wins is asked first.
        (None, b"\xff{", "unset"),
        (b"{", NO, "unset"),
        (b"[]", YES, "unset"),
        (NO, b"{", "off-managed"),
        (YES, b"{", "on"),
    ],
)
@pytest.mark.parametrize("moved", [False, True])
def test_whether_a_session_starts_under_remote_control(tmp_path, monkeypatch, managed, user, word, moved):
    """What the CLI documents: managed over the user's; a project's cannot say
    yes, and is not read."""
    folder = tmp_path / ("elsewhere" if moved else ".claude")
    folder.mkdir()
    monkeypatch.setenv("COLLINS_CLAUDE_CONFIG", str(tmp_path / ".claude.json"))
    monkeypatch.setattr(claudemodels, "_MANAGED_SETTINGS", tmp_path / "managed.json")
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    if moved:
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(folder))
    for path, data in ((tmp_path / "managed.json", managed), (folder / "settings.json", user)):
        if data is not None:
            Path(path).write_bytes(data if isinstance(data, bytes) else json.dumps(data).encode())
    assert remotelink.on_at_startup() == word
