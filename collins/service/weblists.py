# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""What the web interface lists (`~/specs/collins/mobile-web.md` §3.6, §3.7):
the window's sidebar, as plain dicts for `webpages`.

The groups are the sidebar's, in its order: Favorites when there are any, Chats,
then the store's `resolved_project_order`, which is what the `rows` event orders
its groups and its empty headers by and what the sidebar draws
(`MainWindow`'s `SessionSidebar._rebuild_rows`). A group's sessions are the
store's rows, in their order. What the sidebar has and this does not: rows that
are no session yet (a draft, a session with no id), and what is out of sight,
which *Show archived sessions* draws in the window and never here.

A session is read as a client is told of it, off `StoreFeed.item_fields`. No
file is read but a running session's transcript, for its link, by the
`LinkCache` that bounds it; the caller says which sessions are on the page. Its
pull requests are the hub's (`PrStore.prs`), as the sidebar's mark has them: what is
known by then, and nothing here asks GitHub.
"""

from __future__ import annotations

from datetime import datetime

from .. import prstatus
from ..models import CHATS_GROUP, FAV_GROUP
from ..remotelink import LinkCache
from ..sessions import worktree_project_root
from ..store import _relative_time

PAGE = 30  # sessions on one page of a group


def groups(feed) -> list[tuple[tuple, list]]:
    """The groups in the sidebar's order, each the store's key for it, (kind,
    name), and its `Session`s, newest first."""
    if feed is None:
        return []
    store, rows = feed.store, {}
    for item in store.row_items():
        if not store.is_out_of_sight(item.session):  # drawn with "show archived"
            rows.setdefault(tuple(item.group_key), []).append(item.session)
    keys = [FAV_GROUP] if FAV_GROUP in rows else []
    keys.append(CHATS_GROUP)
    # The order covers archived projects too, which have no header.
    keys += [
        ("proj", name) for name in store.resolved_project_order if not store.state.is_project_archived(name)
    ]
    return [(key, rows.get(key, [])) for key in keys]


def listed(feed, key: tuple) -> bool:
    """Whether the group *key* is on the list."""
    return key in dict(groups(feed))


def folder(feed, key: tuple, sessions: list) -> str:
    """The folder of the project *key*, whose listed sessions are *sessions*:
    where its `project-icon.svg` is. A worktree's session answers with its
    repository, as the sidebar's header does; "" for a group that is no
    project, and for a project with no folder known."""
    if key[0] != "proj":
        return ""
    for one in sessions:
        if one.cwd:
            return worktree_project_root(one.cwd) or one.cwd
    store = feed.store
    return store.state.get_virtual_projects().get(key[1]) or store.project_cwd(key[1]) or ""


def home(feed) -> list[dict]:
    """The groups as `webpages.render_home` takes them, each with its `folder`
    besides (`folder`), which no page shows."""
    listed, running = [], feed.running() if feed is not None else set()
    for (kind, name), sessions in groups(feed):
        fields = [feed.item_fields(session, running) for session in sessions]
        last = max((one["mtime"] for one in fields), default=0)
        listed.append(
            {
                "kind": kind,
                "name": name,
                "folder": folder(feed, (kind, name), sessions),
                "last": _relative_time(datetime.fromtimestamp(last)) if last else "",
                "running": sum(_runs(one) for one in fields),
                "unread": sum(one["unread"] for one in fields),
                # The sidebar's rule for the barber pole: it runs, and is working.
                "busy": any(_runs(one) and one["busy"] for one in fields),
            }
        )
    return listed


def group(feed, key: tuple, page: str, links: LinkCache) -> dict | None:
    """One group as `webpages.render_group` takes it: the sessions on its page
    *page* (as the address has it; the nearest there is, for one there is not), in
    the sidebar's order whether they run or not, and whether any of the group's
    is `running`, on this page or another. None for a group that is not listed."""
    found = dict(groups(feed)).get(key)
    if found is None:
        return None
    ptys = feed.running()
    sessions = [(one, feed.item_fields(one, ptys)) for one in found]
    pages = max(1, -(-len(sessions) // PAGE))
    # Six digits: `int` takes its time over a very long one.
    at = min(max(1, int(page)), pages) if page.isdecimal() and len(page) <= 6 else 1
    return {
        "kind": key[0],
        "name": key[1],
        "folder": folder(feed, key, found),
        "page": at,
        "pages": pages,
        "running": any(_runs(fields) for _one, fields in sessions),
        "sessions": [_session(feed, *row, links) for row in sessions[(at - 1) * PAGE : at * PAGE]],
    }


def session(feed, session_id: str, links: LinkCache) -> dict | None:
    """One session, and the group its page leads back to, as
    `webpages.render_session` takes them; None for one the store does not have
    or keeps out of sight, which is not listed either."""
    found = feed.store.get_session(session_id) if feed is not None else None
    if found is None or feed.store.is_out_of_sight(found):
        return None
    item = feed.store.get_item(session_id)
    kind, name = item.group_key if item is not None else ("proj", found.project_name)
    fields = feed.item_fields(found)
    return {"group": {"kind": kind, "name": name}, "session": _session(feed, found, fields, links)}


def _runs(fields: dict) -> bool:
    """Whether the sidebar draws it as running: in the service, or as a
    background agent of the CLI's own."""
    return fields["running"] or bool(fields["background"])


def _pull_request(pr: prstatus.PullRequest) -> dict:
    return {
        "url": pr.url,
        "slug": pr.slug,
        "title": pr.title or "",
        "state": pr.state,
        "badge": pr.badge,
        "standing": prstatus.standing(pr),
        "checks": prstatus.check_counts(pr),
    }


def _session(feed, session, fields: dict, links: LinkCache) -> dict:
    runs = _runs(fields)
    prs = feed.store.pr_store.prs(session.session_id)
    return {
        "id": session.session_id,
        "title": fields["display_name"],
        "subtitle": fields["subtitle"],
        "preview": fields["preview"],
        "running": runs,
        "busy": runs and fields["busy"],
        "unread": fields["unread"],
        "waiting": fields["state"] == "waiting",
        "interrupted": fields["state"] == "interrupted",
        # The link of one that ended leads to a session nobody serves, and a
        # background agent is not known to be served.
        "link": links.link(session.jsonl_path) if fields["running"] else "",
        # Not one the sidebar greys out, either: it is on its way elsewhere.
        "resumable": not (runs or fields["syncing"] or fields["backgrounding"]),
        # All of them, the oldest first, and the one mark the sidebar makes of them.
        "prs": [_pull_request(pr) for pr in prs],
        "pr_state": prstatus.combined_state(prs),
        "pr_badge": prstatus.combined_badge(prs),
    }
