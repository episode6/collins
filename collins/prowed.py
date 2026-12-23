# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""The pull request pages owed to sessions that have no tab, GTK-free.

*Open new pull requests automatically* opens a PR's page beside its session
the moment the PR joins it (``pr-attached``, once per PR per session). A
session with no tab has nowhere to open one, and by the time it is opened its
PR is on the saved list, so no longer news. The app keeps the URL here and
the window that opens the session takes it (`App._note_owed_pr_page`,
`MainWindow._open_owed_pr_pages`).

In memory only: a page still owed when the window's process ends, or when it
connects to a service again, is forgotten, and the footer's chip is the way
to it.
"""

from __future__ import annotations

from collections.abc import Iterable

URLS_MAX = 20  # a session's newest; what its footer shows (session.MAX_PR_CHIPS)
SESSIONS_MAX = 200


class OwedPrPages:
    """See the module docstring."""

    def __init__(self) -> None:
        self._owed: dict[str, list[str]] = {}

    def note(self, session_id: str, url: str) -> None:
        """*url* joined *session_id* while it had no tab."""
        urls = [u for u in self._owed.pop(session_id, []) if u != url]
        self._owed[session_id] = [*urls, url][-URLS_MAX:]  # the last noted session goes last
        while len(self._owed) > SESSIONS_MAX:
            del self._owed[next(iter(self._owed))]

    def take(self, session_id: str, saved_urls: Iterable[str]) -> list[str]:
        """The pages owed to *session_id*, in the order their PRs joined it,
        and none after: the session is being opened. One whose PR has left
        the saved list since is dropped."""
        saved = set(saved_urls)
        return [url for url in self._owed.pop(session_id, []) if url in saved]

    def clear(self) -> None:
        self._owed.clear()
