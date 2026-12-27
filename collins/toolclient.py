# Original to the ghackett fork of agent-session-manager
# (https://github.com/r4nd3l/agent-session-manager, GPL-3.0): this file has no
# upstream version, so it carries no modification notice. Licensed GPL-3.0
# with the rest of the project.

"""The client's half of the session tools (split-service spec §3.7, PR-1.11).

The service dispatches every tool call (`service.tools.SessionTools`: the
identity, the switches, what a sandboxed session is offered, the tools a
session's own data serves). A tool that needs the session's tab reaches a
client that has it as a `tool` event; this module is what the
client does with it: finds the tab whose `Session` the event's `handle`
names, runs the tool's half that touches widgets, and answers with a
`tool-reply` (at once, or when a `mcptools.DeferredResult` it started
resolves). The halves are the bodies `App._mcp_*` had, taking the same
``(window, tab)`` and the service's `sandboxed` reading of the caller:

- `open_in_browser` (this device's default browser, `Gtk.UriLauncher`: the
  URL names nothing of the service's machine, so it is no local extra; the
  one tool that needs no tab, so it comes to the active client for a session
  no window shows and is launched over the main window),
- `open_in_editor`, `show_image` (the lightbox over the service's blob: the
  path the service resolved, `kind=file`, or the URL it downloaded,
  `kind=remote`; PR-2.7), `notify_user` (the delivery table, with this client's focus;
  the row itself is minted by the service through the notification mirror),
- `show_diff` (the git page opened unfocused, the load awaited, the reveal;
  `_ShowDiff`), `diff_context`, `annotate_diff`, `highlight_diff`,
  `clear_diff_marks` (on the page, its load awaited; the marks written
  through to the service's store by the page's mirror),
- `read_terminal`, `run_in_terminal` (the tab's panel shells: the service's ptys,
  where a shell opened for the call is a pty the service spawns and this
  client reveals, never focused).

`start_session` has no half here: the service starts the sibling itself
(`service/startsession.py`), whoever is attached, and no tab is opened for
it.

A tab is found by its session's handle (`ClientSession.handle`, the
service's name for it), so a session whose id has not resolved yet is
still found. GTK (it drives widgets); never imported by the service.
"""

from __future__ import annotations

import logging
import os
import threading
import time

from gi.repository import GLib, Gtk

from . import (
    apilink,
    diffmodel,
    diffnotes,
    editorfiles,
    gitinfo,
    gitloads,
    linkpatterns,
    mcptools,
    notifycenter,
    remotefiles,
    remoteimages,
)
from .api import protocol
from .api.protocol import RequestRefused
from .lightbox import show_image
from .terminal import TerminalTab

log = logging.getLogger(__name__)

# How long a tool's `fs.stat` of a path the agent named may hold the main
# loop (a `~` path): the service answers a stat on a
# worker at once, so this only bounds a service that went away mid-call.
STAT_TIMEOUT_S = 5.0



def _await_page_settled(tab, page, then, what: str | None = None) -> None:
    """Poll *page* (GitPage) until it has settled — no read or reveal in
    flight — then call *then(error)*: None when it did, else the reason it
    never will (the page or its tab closed, the not-a-repo card, the
    deadline). What every diff tool waits on: the page reads its diff on a
    thread, so its public face (card, opening, settled) is read on a
    timeout rather than hooked into. One deadline bounds the wait
    (gitloads.SHOW_DIFF_DEADLINE_S, under the CLI's own MCP timeout);
    whatever happens the page stays open, showing what it shows. *what*
    names the load in the deadline's words when the caller asked for one.
    """
    deadline = time.monotonic() + gitloads.SHOW_DIFF_DEADLINE_S

    def poll() -> bool:
        if tab.get_root() is None or tab.git_page is not page:
            then("The git page closed before the diff loaded")
            return GLib.SOURCE_REMOVE
        if page.card == "not-a-repo" and not page.opening:
            # The card is final only once no open is out: a page that stood
            # on it when the tree turned up (open_git_page's load re-opens
            # the view) shows it until the open's thread lands.
            then("The session's working directory isn't inside a git repository")
            return GLib.SOURCE_REMOVE
        if page.settled():
            then(None)
            return GLib.SOURCE_REMOVE
        if time.monotonic() >= deadline:
            loading = f"finish loading {what}" if what else "settle"
            then(
                f"The git page didn't {loading} in time; it is open in Collins and shows "
                + (page.breadcrumb_text() or "nothing yet")
            )
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    GLib.timeout_add(gitloads.SHOW_DIFF_POLL_MS, poll)


class _ShowDiff:
    """One show_diff tool call in flight: a commit ref resolved to its sha
    on a thread, the git page opened (or fronted, never focused) on the
    load, the page awaited until the load has landed, then — with a file
    named — the view's reveal (synchronous); the deferred reply resolves
    with what the page ended up showing (mcptools.reveal_reply: the load,
    the file's hunk count and the hunk the view landed on), or the first
    reason it couldn't. A failed call is reported, not undone.
    """

    def __init__(self, tab, root: str, loaded, path, side, line, hunk, deferred) -> None:
        self._tab = tab
        self._root = root
        self._loaded = loaded
        self._path = path
        self._side = side or diffmodel.NEW
        self._line = line
        self._hunk = hunk
        self._deferred = deferred
        self._page = None

    def begin(self) -> None:
        ref = gitloads.show_ref(self._loaded)
        if ref is None:
            self._open()
            return
        cwd = self._tab.current_agent_cwd()

        def work() -> None:
            sha = gitloads.resolve_commit(cwd, ref)
            GLib.idle_add(self._resolved, ref, sha, priority=GLib.PRIORITY_DEFAULT)

        threading.Thread(target=work, name="show-diff-rev-parse", daemon=True).start()

    def _resolved(self, ref: str, sha: str | None) -> bool:
        if sha is None:
            self._finish(False, f"No commit named {ref} in {self._root}")
        elif not sha:
            self._finish(False, f"git couldn't be asked about {ref} (is it on PATH?)")
        else:
            self._loaded = {gitloads.SHOW_KEY: sha}
            self._open()
        return GLib.SOURCE_REMOVE

    def _what(self) -> str:
        ref = gitloads.show_ref(self._loaded)
        return f"commit {gitloads.short_ref(ref)}" if ref else f"the {self._loaded} diff"

    def _open(self) -> None:
        tab = self._tab
        if tab.get_root() is None:
            self._finish(False, "That session's tab closed before the diff could be shown")
            return
        # Revealed, never focused: the agent asked, nobody clicked, and the
        # user's keyboard stays where it was (the attachments panel's
        # autodock makes the same choice).
        if not tab.open_git_page(mode=self._loaded, focus=False):
            self._finish(False, "The session's working directory isn't inside a git repository")
            return
        page = tab.git_page
        if page is None:
            self._finish(False, "Collins couldn't open the git page")
            return
        self._page = page
        _await_page_settled(tab, page, self._settled, what=self._what())

    def _settled(self, error: str | None) -> None:
        if error is not None:
            self._finish(False, error)
            return
        page = self._page
        if not page.shows(self._loaded):
            hint = ""
            if self._loaded == "branch":
                hint = (
                    " — no parent branch resolves for this branch; the user can "
                    "set one in Preferences → Git"
                )
            self._finish(
                False,
                f"The git page couldn't load {self._what()}{hint}; it shows " + page.breadcrumb_text(),
            )
            return
        try:
            self._reveal()
        except Exception:  # never leave the shim waiting on a widget's surprise
            logging.getLogger(__name__).exception("show_diff: reveal failed")
            self._finish(False, "Collins couldn't reveal that in the git page")

    def _reveal(self) -> None:
        page = self._page
        breadcrumb = page.breadcrumb_text()
        path, side = self._path, self._side
        if path is None:
            self._finish(True, mcptools.reveal_reply(breadcrumb))
            return
        file = diffmodel.find_file(page.context().files, path, side)
        refusal = None
        if file is None:
            refusal = f"{path} isn't in that diff"
        elif self._hunk is not None:
            refusal = mcptools.hunk_refusal(path, self._hunk, file)
        if refusal is None and not page.reveal(
            path, hunk=None if self._hunk is None else self._hunk - 1, side=side, line=self._line, focus=False
        ):
            refusal = f"{path} isn't in that diff"
        if refusal is not None:
            self._finish(False, f"The git page loaded {self._what()}, but {refusal}")
            return
        view = page.diff_view
        holds = self._line is None or view.holds_line(path, side, self._line)
        self._finish(
            True,
            mcptools.reveal_reply(
                breadcrumb, path, side, self._line, self._hunk, file, view.current()[1], holds
            ),
        )

    def _finish(self, ok: bool, text: str) -> None:
        self._deferred.resolve(ok, text)


def _kind(shell) -> str:
    """What a panel shell is called in a terminal tool's reply."""
    return mcptools.shell_kind(
        getattr(shell, "sandboxed", False),
        getattr(shell, "network", False),
        getattr(shell, "network_ended", False),
    )


def _tool_busy(shell) -> bool:
    """Whether *shell* is no place for a tool's next command: a tool typed into
    it less than `mcptools.TOOL_TYPED_HOLD_S` ago, when its foreground says
    nothing yet of what was typed, a command waits for it to be up, or one runs
    in it, which is asked last, being a round trip. This end has no read of
    what a shell that is up has still to take in, as the service has."""
    return (
        time.monotonic() - getattr(shell, "tool_typed_at", 0.0) < mcptools.TOOL_TYPED_HOLD_S
        or getattr(shell, "has_pending_input", False)
        or shell.has_running_command()
    )


class ToolClient:
    """The client's end of the `tool` events (see the module docstring).
    *app* is the App: its windows are where the tabs are."""

    def __init__(self, app, link) -> None:
        self._app = app
        self._link = link
        if link is not None:
            link.on("tool", self._on_tool)
            link.on("pty.show", self._on_pty_show)

    # -- finding the caller's tab -------------------------------------------------

    def _main_windows(self) -> list:
        from .window import MainWindow

        return [w for w in self._app.get_windows() if isinstance(w, MainWindow)]

    def found_for(self, session):
        """The window and tab holding *session* (a `service.session.Session`
        of the service's, by its handle), or None: what every half below
        takes."""
        return self.found_for_handle(getattr(session, "handle", "") or "")

    def found_for_handle(self, handle: str):
        if not handle:
            return None
        for window in self._main_windows():
            for i in range(window.tab_view.get_n_pages()):
                tab = window.tab_view.get_nth_page(i).get_child()
                if isinstance(tab, TerminalTab) and tab.session.handle == handle:
                    return window, tab
        return None

    # -- the events ------------------------------------------------------------

    def _on_tool(self, event: dict) -> None:
        call_id = event.get("call", "")
        name = event.get("name", "")
        args = event.get("arguments") or {}
        sandboxed = bool(event.get("sandboxed"))
        # The arguments came over the wire: the schema again (rule 5).
        error = mcptools.validate_args(name, args)
        if error is not None:
            self._reply(call_id, False, error)
            return
        found = self.found_for_handle(event.get("handle") or "")
        if found is None and name == "open_in_browser":
            # It needs a window and no tab: the service sends it here for a
            # session no window shows.
            windows = self._main_windows()
            if not windows:
                # Only as this app goes: it subscribes before its first
                # window is built, but in the same turn of the main loop,
                # and a hidden window still counts. The last window can
                # close under a call that was already on its way.
                self._reply(call_id, False, mcptools.BROWSER_NEEDS_CLIENT)
                return
            found = (windows[0], None)
        handler = getattr(self, name, None) if name in mcptools.tool_names() else None
        if found is None or handler is None:
            # The tab closed after the service chose this client for it (or
            # a newer service sent a tool this build doesn't know).
            self._reply(call_id, False, mcptools.NOT_FROM_TAB_ERROR)
            return
        try:
            result = handler(found, args, sandboxed)
        except Exception:
            log.exception("tools: the %s half failed", name)
            result = (False, f"Collins couldn't run {name}")
        if isinstance(result, mcptools.DeferredResult):
            result.watch(lambda ok, text: self._reply(call_id, ok, text))
        else:
            self._reply(call_id, *result)

    def _on_pty_show(self, event: dict) -> None:
        """The service started a session for one of this client's (a
        start_session sibling) and asks for it to be shown: a tab on its pty
        in the window of the session that asked, when that window shows
        nothing. A window that shows a session keeps it (one session tab a
        window), and the new one is a running row in the sidebar. The
        session is the service's whatever happens here; a tab is how it is
        on this screen."""
        pty = event.get("pty")
        if not isinstance(pty, int) or isinstance(pty, bool):
            return
        cwd = event.get("cwd")
        found = self.found_for_handle(event.get("handle") or "")
        windows = [found[0]] if found is not None else self._main_windows()
        if not windows:
            return
        if windows[0].SINGLE_SESSION_TAB and windows[0].tab_view.get_selected_page() is not None:
            return  # the window shows a session already: this one is a running row
        try:
            windows[0].open_running_pty(
                pty, background=True, cwd=cwd if isinstance(cwd, str) and cwd else None
            )
        except Exception:
            log.exception("tools: a tab on pty %s couldn't be opened", pty)

    def _reply(self, call_id: str, ok: bool, text: str) -> None:
        if self._link is not None:
            self._link.send_event({"t": "tool-reply", "call": call_id, "ok": bool(ok), "text": str(text)})

    # -- the halves -------------------------------------------------------------

    @staticmethod
    def resolve_file(tab, raw: str) -> str | None:
        """The existing file a tool's path argument names, or None.

        Relative paths try the running agent's cwd first (it may have cd'd
        into a worktree), then the tab's project root — the same order
        clickable file references resolve in (terminal._reference_roots).
        Every trial is the service's `fs.stat` (at most two: the cwd and
        the root are folders of the service's machine, never this
        device's; D54 (7)), and a `~` is the service's home: the service
        expands it (PR-3.0 item 4).
        """
        if linkpatterns.home_led(raw) or os.path.isabs(raw):
            trials = [raw]
        else:
            roots = [tab.current_agent_cwd(), tab.editor_root]
            trials = [os.path.join(root, raw) for root in roots if root]
        for trial in trials:
            try:
                found = remotefiles.stat_path(trial, timeout=STAT_TIMEOUT_S)
            except RequestRefused:
                continue
            if found.is_file:
                return os.path.normpath(found.path or trial)
        return None

    def open_in_editor(self, found, args: dict, sandboxed: bool = False) -> mcptools.ToolResult:
        """Whether the file is inside the session's project is the service's
        answer (`TerminalTab.ask_can_open_in_editor`, PR-2.4), so the reply
        waits for it (mcptools.DeferredResult)."""
        window, tab = found
        path = self.resolve_file(tab, args["path"])
        if path is None:
            return False, f"No such file: {args['path']}"
        line = args.get("line")
        deferred = mcptools.DeferredResult()

        def landed(inside: bool) -> None:
            if tab.get_root() is None:
                deferred.resolve(False, "That session's tab closed before the file could open")
            elif not inside:
                deferred.resolve(False, "That file is outside this session's project")
            else:
                window.open_in_tab_editor(tab, path, [line - 1, 0] if line else None)
                deferred.resolve(True, "Opened in the editor.")

        tab.ask_can_open_in_editor(path, landed)
        return deferred

    def show_diff(self, found, args: dict, sandboxed: bool = False) -> mcptools.ToolResult:
        """Open the session's git page on a diff, and point it at a file.

        Everything an obviously-bad call can be refused for is checked here,
        synchronously: no repository under the agent, a `what` that is
        neither a mode nor a ref, a `file` that can't be a path in the
        diff, a `line` with no file. The rest — a commit ref checked
        against the repository (one git call, on a thread), the page opened
        and its load landed (the diff read on a thread), then the view's
        reveal — is _ShowDiff's, and the reply waits for it
        (mcptools.DeferredResult), so the agent reads back what actually
        loaded.
        """
        _window, tab = found
        if not apilink.has(protocol.CAP_GIT):
            return False, "This service has no git"  # no page to open (D5, ruling 17)
        cwd = tab.current_agent_cwd()
        root = gitinfo.repo_root(cwd)
        if root is None:
            return False, "The session's working directory isn't inside a git repository"
        loaded = gitloads.show_diff_load(args["what"])
        if loaded is None:
            return False, (
                f"'what' must be unstaged, staged, branch, or a commit ref: {args['what']!r}"
            )
        path = None
        if "file" in args:
            # The service resolved `file` before it sent the call (the
            # agent's cwd, a `~`: PR-3.0 item 5).
            path = gitloads.diff_file_path(args["file"], str(root))
            if path is None:
                return False, f"'file' must be a path inside the repository: {args['file']!r}"
        else:
            for key in ("line", "hunk", "side"):
                if key in args:
                    return False, f"'{key}' needs 'file'"
        if "line" in args and "hunk" in args:
            return False, "'line' and 'hunk' are exclusive: give one"
        deferred = mcptools.DeferredResult()
        _ShowDiff(
            tab, str(root), loaded, path, args.get("side"), args.get("line"), args.get("hunk"), deferred
        ).begin()
        return deferred

    # -- the other diff tools: the page must be open; a load in flight is waited for --

    @staticmethod
    def _on_diff_page(tab, act) -> mcptools.ToolResult:
        """Run *act(page)* → (ok, text) on the tab's git page once it has
        settled. The page must be open (show_diff opens it — the refusal
        says so); a load in flight (the watch or the footer's tick may
        have just started one, and a reveal may be waiting on it) is
        waited for behind a DeferredResult, which always resolves."""
        page = tab.git_page
        if page is None or not (page.opened or page.opening):
            return False, mcptools.PAGE_NOT_OPEN
        if page.settled():
            return act(page)
        deferred = mcptools.DeferredResult()

        def then(error: str | None) -> None:
            if error is not None:
                deferred.resolve(False, error)
                return
            try:
                deferred.resolve(*act(page))
            except Exception:
                logging.getLogger(__name__).exception("diff tool failed on the git page")
                deferred.resolve(False, "Collins couldn't act on the git page")

        _await_page_settled(tab, page, then)
        return deferred

    @staticmethod
    def _diff_path_resolver(tab, page):
        """The tool's file → repo-relative path (gitloads.diff_file_path)
        against the repository *page* shows — not the tab's live cwd,
        which an agent may have `cd`ed out of since show_diff — or None
        while the page is on its card. A relative path only there against
        the agent's cwd was made absolute by the service before the call
        came (`service.diffs.resolve_file_arg`, PR-3.0 item 5)."""
        root = page.repo_root
        if root is None:
            return None
        return lambda raw: gitloads.diff_file_path(raw, str(root))

    def diff_context(self, found, args: dict, sandboxed: bool = False) -> mcptools.ToolResult:
        _window, tab = found

        def act(page) -> tuple[bool, str]:
            return True, mcptools.diff_context_reply(
                page.context(),
                files=args.get("files", True),
                patch=args.get("patch", False),
                notes=args.get("notes", False),
            )

        return self._on_diff_page(tab, act)

    def annotate_diff(self, found, args: dict, sandboxed: bool = False) -> mcptools.ToolResult:
        _window, tab = found

        def act(page) -> tuple[bool, str]:
            resolve = self._diff_path_resolver(tab, page)
            if resolve is None:
                return False, mcptools.PAGE_NOT_OVER_A_REPO
            specs = mcptools.note_specs(args["notes"], resolve)
            if isinstance(specs, str):
                return False, f"No notes added: {specs}"
            # The batch lands whole or not at all (diffnotes.MarkStore): the
            # reason names the first address the loaded diff doesn't carry.
            added = page.add_notes(specs, focus=bool(args.get("focus")), source=diffnotes.AGENT)
            if isinstance(added, str):
                return False, f"No notes added: {added}"
            return True, mcptools.annotate_reply(added)

        return self._on_diff_page(tab, act)

    def highlight_diff(self, found, args: dict, sandboxed: bool = False) -> mcptools.ToolResult:
        _window, tab = found

        def act(page) -> tuple[bool, str]:
            resolve = self._diff_path_resolver(tab, page)
            if resolve is None:
                return False, mcptools.PAGE_NOT_OVER_A_REPO
            specs = mcptools.highlight_specs(args["marks"], resolve)
            if isinstance(specs, str):
                return False, f"No highlights added: {specs}"
            added = page.add_highlights(specs, focus=bool(args.get("focus")))
            if isinstance(added, str):
                return False, f"No highlights added: {added}"
            return True, mcptools.highlight_reply(added)

        return self._on_diff_page(tab, act)

    def clear_diff_marks(self, found, args: dict, sandboxed: bool = False) -> mcptools.ToolResult:
        _window, tab = found

        def act(page) -> tuple[bool, str]:
            path = None
            if "file" in args:
                resolve = self._diff_path_resolver(tab, page)
                path = resolve(args["file"]) if resolve is not None else None
                if path is None:
                    return False, f"'file' must be a path inside the repository: {args['file']!r}"
            targets = mcptools.clear_targets(args)
            if isinstance(targets, str):
                return False, targets
            notes, highlights = targets
            gone_notes = gone_highlights = None
            if notes:
                gone_notes = page.clear_marks(path, notes=True, include_user=bool(args.get("user")))
            if highlights:
                gone_highlights = page.clear_marks(path, highlights=True)
            return True, mcptools.clear_reply(gone_notes, gone_highlights, path)

        return self._on_diff_page(tab, act)

    def show_image(self, found, args: dict, sandboxed: bool = False) -> mcptools.ToolResult:
        """Float the image over *tab*'s window, the way a clicked image
        reference does (terminal._present_image). The service resolved a
        path (the event carries it absolute, and admitted it for the
        session, D38) and downloaded a URL before the call came here
        (`service.tools`), so this fetches the blob (`lightbox.show_image`:
        `kind=file` or `kind=remote`) and answers once the lightbox is up:
        "Image shown." when it decoded, a failure when it didn't. Project
        membership only gates the lightbox's "Open in Editor" button."""
        window, tab = found
        raw = args["path"]
        caption = args.get("caption")
        remote = remoteimages.looks_remote(raw)
        if remote:
            error = remoteimages.url_error(raw)
            if error is not None:
                return False, error
        elif not os.path.isabs(raw) or not editorfiles.is_image_path(raw):
            # The service sends the path it resolved; anything else is not
            # one this client should guess at (rule 5).
            return False, f"No such file: {raw}"
        # Project membership (the "Open in Editor" button) is the service's
        # answer (PR-2.4): the reply waits for it. A remote image is a URL,
        # never the project's, so it is never asked.
        deferred = mcptools.DeferredResult()

        def shown(ok: bool, why: str | None) -> None:
            if ok:
                deferred.resolve(True, "Image shown.")
            elif tab.get_root() is None:
                deferred.resolve(False, "That session's tab closed before the image arrived")
            elif why == "superseded":
                # A newer lightbox (a gallery arrow, a clicked reference,
                # another session's tool) won: not a decode failure.
                deferred.resolve(False, f"Another image replaced {raw} before it showed")
            else:
                deferred.resolve(False, f"Collins couldn't display {raw}")

        def present(can_edit: bool) -> None:
            if tab.get_root() is None:
                deferred.resolve(False, "That session's tab closed before the image could show")
                return
            on_open = (lambda: window.open_in_tab_editor(tab, raw)) if can_edit else None
            try:
                # The one place every `show_image` passes through, local and
                # remote alike, and the only one that has the agent's own
                # caption in hand. A remote image is written down under its
                # URL.
                tab.record_attachment(raw, caption=caption, origin=raw)
                show_image(
                    tab,
                    raw,
                    session=tab.image_session(),
                    can_open_in_editor=can_edit,
                    on_open_in_editor=on_open,
                    caption=caption,
                    origin=raw,
                    on_shown=shown,
                )
            except Exception:  # noqa: BLE001 - the reply must land regardless
                log.exception("show_image lightbox failed")
                deferred.resolve(False, f"Collins couldn't show {raw}")

        def dropped() -> None:
            # The ask is the lightbox's ordered one (`ask_image_open`): a
            # user's own image open landing after this one must not be
            # replaced by it, and the reverse. The reply still lands.
            deferred.resolve(False, "A newer picture was opened before this one could show")

        if remote:
            present(False)
        else:
            tab.ask_image_open(raw, present, dropped)
        return deferred

    def notify_user(self, found, args: dict, sandboxed: bool = False) -> tuple[bool, str]:
        """The reply says where the message went — a card in Collins, the
        desktop, or straight into the history because the user is looking
        at this very session — since the model can only know by asking
        (see MainWindow.notify_session and notifycenter.tool_reply)."""
        window, tab = found
        deliveries = window.notify_session(tab, args["message"])
        if deliveries is None:
            return False, "Collins couldn't post a notification"
        return True, notifycenter.tool_reply(deliveries)

    def open_in_browser(self, found, args: dict, sandboxed: bool = False) -> mcptools.ToolResult:
        """Hand the URL to this device's default browser (`Gtk.UriLauncher`,
        through the portal where there is one), over the tab's window, or
        the main window when the session has no tab (*found*'s is None). The
        reply waits for the launch so a desktop with no handler is the
        agent's to hear; it says too when this window is not on the
        session's machine (`mcptools.browser_reply`)."""
        window, _tab = found
        url = args["url"]
        refusal = mcptools.browser_url_refusal(url)
        if refusal is not None:
            return False, refusal
        same_machine = apilink.is_local()
        deferred = mcptools.DeferredResult()

        timer = {"id": 0}

        def launched(launcher: Gtk.UriLauncher, result) -> None:
            if timer["id"]:
                GLib.source_remove(timer["id"])
                timer["id"] = 0
            late = deferred.resolved  # answered already as handed over
            try:
                ok = launcher.launch_finish(result)
            except GLib.Error as error:
                log.info("tools: open_in_browser's launch failed: %s", error.message)
                if not late:
                    deferred.resolve(False, f"The user's desktop couldn't open it: {error.message}")
                return
            if late:
                return
            if ok:
                deferred.resolve(True, mcptools.browser_reply(url, same_machine))
            else:
                deferred.resolve(False, "The user's desktop couldn't open it")

        def unconfirmed() -> bool:
            # A chooser is holding the launch: answer before the service's
            # bound does, so the agent doesn't read it as a failure and
            # open the page twice (mcptools.BROWSER_CONFIRM_S).
            timer["id"] = 0
            deferred.resolve(True, mcptools.BROWSER_HANDED_OVER)
            return GLib.SOURCE_REMOVE

        try:
            Gtk.UriLauncher.new(url).launch(window, None, launched)
        except Exception:
            log.exception("tools: open_in_browser couldn't start a launch")
            deferred.resolve(False, "Collins couldn't hand that URL to a browser")
            return deferred
        if not deferred.resolved:
            timer["id"] = GLib.timeout_add(int(mcptools.BROWSER_CONFIRM_S * 1000), unconfirmed)
        return deferred

    def read_terminal(self, found, args: dict, sandboxed: bool = False) -> tuple[bool, str]:
        """Hand the agent its session's terminal-panel shells, as text: each
        one's scrollback tail under a header naming it. The dump is VTE's
        own (capture_contents — what panel history saves), or on the server
        backend the service's screen model of the shell's pty (the shell
        routes it, as it routes its busy read to the pty server), read here
        on the main loop like every dispatch, so the screen can't change mid-read;
        mcptools.terminal_reply does the tailing and keeps the reply inside
        the socket's frame limit. A sandboxed session reads only the
        shells running inside its box (mcptools.tool_shells): the user's
        own shell's scrollback is host output, and one left running in the
        box before a *Restart to apply* is no longer the session's own."""
        _window, tab = found
        visible = mcptools.tool_shells(tab.panel_shells(), sandboxed, tab.sandbox_plan_path)
        shells = visible
        if not shells:
            if sandboxed:
                return True, "No sandboxed shells are open in this session."
            return True, "No terminal-panel tabs are open in this session."
        wanted = args.get("terminal")
        if wanted is not None:
            shells = [shell for shell in shells if shell.number == wanted]
            if not shells:
                numbers = ", ".join(str(s.number) for s in visible)
                kind = "sandboxed shell" if sandboxed else "terminal"
                return False, f"No {kind} numbered {wanted} — open: {numbers}"
        sections = [
            (
                shell.number,
                shell.has_running_command(),
                shell.capture_contents(),
                _kind(shell),
            )
            for shell in shells
        ]
        lines = args.get("lines", mcptools.TERMINAL_DEFAULT_LINES)
        return True, mcptools.terminal_reply(sections, lines)

    def run_in_terminal(self, found, args: dict, sandboxed: bool = False) -> tuple[bool, str]:
        """Type a command into one of the session's panel shells — an idle
        one, never a busy one (its stdin belongs to the running program; one
        typed into a moment ago counts, `_tool_busy`) nor,
        unless named, a Network terminal whose network is over, opening a
        fresh tab when there is nothing idle to type into. The
        target is revealed but never focused: the user must see what the
        agent runs, and must not have their keyboard moved by it. A
        sandboxed session types only into a shell running inside its box
        (mcptools.tool_shells), opening one when none is idle — never into
        the user's own unconfined shell. The shell
        is a pty of the service and the command reaches it as input through
        the service (PanelTerminal.run_command), its busy read is the pty
        server's, and a shell opened for it is spawned there."""
        _window, tab = found
        wanted = args.get("terminal")
        opened = False
        shells = mcptools.tool_shells(tab.panel_shells(), sandboxed, tab.sandbox_plan_path)
        kind = "Sandboxed shell" if sandboxed else "Terminal"
        if wanted is not None:
            target = next((s for s in shells if s.number == wanted), None)
            if target is None:
                numbers = ", ".join(str(s.number) for s in shells)
                return False, f"No {kind.lower()} numbered {wanted} — open: {numbers or 'none'}"
            if _tool_busy(target):
                return False, (
                    f"{_kind(target)} {wanted} is busy running a command — pick an "
                    "idle one, or omit 'terminal' to open a new tab"
                )
        else:
            target = next(
                (s for s in shells if not getattr(s, "network_ended", False) and not _tool_busy(s)),
                None,
            )
            if target is None:
                opened = True
                # A page the service refused a shell for is tried again before
                # another is opened, or each call would leave one more. Never a
                # Network terminal: that one starts in the session's network.
                target = next(
                    (
                        s
                        for s in tab.panel_shells()
                        if getattr(s, "spawn_refused", False)
                        and not getattr(s, "network", False)
                        and bool(getattr(s, "sandboxed", False)) == bool(sandboxed)
                    ),
                    None,
                )
                if target is not None:
                    target.retry_spawn(tab.current_agent_cwd())
                else:
                    target = tab.open_panel_shell(sandboxed=sandboxed)
            if target is None or getattr(target, "spawn_refused", False):
                return False, mcptools.no_terminal(getattr(target, "spawn_refusal", ""))
        tab.reveal_panel_shell(target)
        target.run_command(args["command"])
        target.tool_typed_at = time.monotonic()
        prefix = "Running in new" if opened else "Running in"
        return True, f"{prefix} {_kind(target)} {target.number}."
