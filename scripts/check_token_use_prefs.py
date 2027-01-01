#!/usr/bin/env python3
"""End-to-end check for the Token use preferences group — dev machine.

The settings that spend the user's Claude quota sit together in a Token use
group directly under General: the two model pickers, the login-renew
switch, what becomes of interrupted sessions, and the Model list row (which says it is free). The Built-in MCP
tools group follows it, up from the bottom of the page. The rows are built
by tokensettings and only wrapped for search by prefs, so this checks that
the page really is laid out that way, that the search bar still finds every
moved row, and that the renew switch writes its setting. The web interface's port, which
saves once it settles, is checked at the end. None of it is
reachable from pytest — tests/conftest.py blocks the GTK stack, and the
layout promise the unit suite holds (tests/test_prefslayout.py) is data,
not widgets — so it is checked here, against a real App:

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_token_use_prefs.py

The model catalog is a canned list patched over claudemodels, so nothing
here reaches the network; the CLI is a shim that draws an idle prompt.

Run it behind the headless wrapper, or a window opens on the user's screen.
"""

import json
import os
import sys
import tempfile

E2E = tempfile.mkdtemp(prefix="collins-tokenprefs-")
RUN = "r" + "".join(c for c in os.path.basename(E2E) if c.isalnum())

# Isolation first: every one of these is read at import time somewhere below.
os.environ["COLLINS_DEBUG_API"] = "1"  # the e2e probe (debug.*): served only with this set
os.environ["COLLINS_APP_ID"] = f"com.episode6.Collins.E2E.{RUN}"
os.environ["COLLINS_PROJECTS_DIR"] = f"{E2E}/projects"
os.environ["COLLINS_CLAUDE_CONFIG"] = f"{E2E}/claude.json"
os.environ["COLLINS_CHATS_DIR"] = f"{E2E}/chats"
os.environ["COLLINS_USAGE_FIXTURE"] = f"{E2E}/usage-fixture.json"  # no usage poll, no token repair
os.environ["XDG_CONFIG_HOME"] = f"{E2E}/config"
os.environ["XDG_STATE_HOME"] = f"{E2E}/state"
os.environ["XDG_CACHE_HOME"] = f"{E2E}/cache"  # no saved model list from a real run
os.environ["LANG"] = "C"  # the check reads English titles

SHIM = f"{E2E}/bin/claude"

for path in (f"{E2E}/chats", f"{E2E}/bin", f"{E2E}/projects", f"{E2E}/config/collins"):
    os.makedirs(path, exist_ok=True)
with open(f"{E2E}/claude.json", "w", encoding="utf-8") as fh:
    fh.write("{}")
with open(f"{E2E}/usage-fixture.json", "w", encoding="utf-8") as fh:
    json.dump({"limits": [], "extra_usage": {"is_enabled": False}}, fh)
# Titles on None so nothing asks the shim for a `-p` run; no usage panel;
# the first-launch welcome answered already.
with open(f"{E2E}/config/collins/state.json", "w", encoding="utf-8") as fh:
    fh.write(
        '{"settings": {"title_model": "none", "show_usage_panel": false, "language": "", '
        '"welcome_seen": true, "gh_welcome_dismissed": true}}'
    )

with open(SHIM, "w", encoding="utf-8") as fh:
    fh.write(
        "#!/usr/bin/env python3\n"
        "import sys, time\n"
        "if '--help' in sys.argv:\n"
        "    sys.exit(0)\n"
        "sys.stdout.write('\\u276f  ')\n"
        "sys.stdout.flush()\n"
        "while True:\n"
        "    time.sleep(3600)\n"
    )
os.chmod(SHIM, 0o755)
os.environ["PATH"] = f"{E2E}/bin:{os.environ['PATH']}"

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Vte", "3.91")
import e2e_service  # noqa: E402
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from collins import apilink, claudemodels, i18n, mcptools, prefs, prefslayout, tokensettings  # noqa: E402
from collins.app import App  # noqa: E402
from collins.prefs import PreferencesDialog  # noqa: E402
from collins.state import SERVICE_SETTINGS, AppState  # noqa: E402

PASSED = 0
FAILED = 0


def check(label: str, ok: bool, detail: object = "") -> None:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"  ok  {label}")
    else:
        FAILED += 1
        print(f"FAIL  {label}  {detail}")


# -- the stubs ---------------------------------------------------------------

CATALOG = [
    claudemodels.ClaudeModel("claude-sonnet-5", "Sonnet 5", "2026-03-01"),
    claudemodels.ClaudeModel("claude-haiku-4-5", "Haiku 4.5", "2025-10-01"),
]
claudemodels.available_models = lambda: list(CATALOG)
claudemodels.refresh_models = lambda: list(CATALOG)
claudemodels.cached_models = lambda: list(CATALOG)
claudemodels.cache_fetched_at = lambda: 1.0
claudemodels.cache_failed = lambda: False


def later(fn, ms: int = 1000) -> bool:
    GLib.timeout_add(ms, fn)
    return GLib.SOURCE_REMOVE


def titles(group) -> list[str]:
    return [row.get_title() for row in group.rows]


def visible_rows(dialog) -> list[str]:
    # Both pages, This device first: the device rows come first within a
    # mixed group too, so a list that was one page's order is still it.
    return [
        row.get_title()
        for page in dialog._pages
        for group in page.groups
        if group.get_visible()
        for row in group.rows
        if row.get_visible()
    ]


# The page's groups, by prefslayout name, as their headings read.
HEADINGS = {
    "cli": "",
    "general": "General",
    "token_use": "Token use",
    "mcp_tools": "Built-in MCP tools",
    "sessions": "Session behavior",
    "sandbox": "Sandbox",
    "notifications": "Notifications",
    "composer": "Composer",
    "terminal": "Terminal",
    "footer_apps": "Footer apps",
    "client_access": "Client access",
    "pull_requests": "Pull requests",
    "git": "Git",
    "web": "Web interface",
    "caffeine": "Caffeine Mode",
    "editor": "Editor",
}

i18n.init(AppState().get_setting("language"))
# The service is its own process (PR-1.12b): started here, with this
# check's environment, before the app connects to it.
# The model catalog the service answers with: the same canned list this
# process patched over claudemodels (scripts/e2e_stubs.py).
e2e_service.start_service(stubs={"models": claudemodels.model_records(CATALOG)})
app = App()

exit_code = 1
tries = 0
state: dict = {}


# -- the steps ---------------------------------------------------------------


def resume_row():
    """A *Resume interrupted sessions* row built anew."""
    rows = tokensettings.build_token_rows(AppState(), lambda: None)
    return next(row for row in rows if row.get_title() == "Resume interrupted sessions")


def stage() -> bool:
    """Wait for the window, then open preferences the menu item would."""
    global tries
    tries += 1
    win = app.get_active_window()
    if win is None:
        if tries > 40:  # ~10s
            print("timed out waiting for the window", file=sys.stderr)
            app.quit()
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE
    dialog = PreferencesDialog(win.state, lambda: state.setdefault("changes", []).append(1))
    dialog.present(win)
    state.update(win=win, dialog=dialog)
    return later(step_layout)


def labels_under(widget):
    child = widget.get_first_child()
    while child is not None:
        if isinstance(child, Gtk.Label):
            yield child
        yield from labels_under(child)
        child = child.get_next_sibling()


def step_host_markup(win) -> None:
    """The hello's host is a remote machine's word and the page's
    description is Pango markup (rule 5): a host with markup characters is
    shown as it is, not parsed. Patched here, in the client's own process."""
    real = apilink.service_host, apilink.implementation
    apilink.service_host = lambda: "a&b<c>"
    apilink.implementation = lambda: "x&y<z>"  # the hello's word, as the host is
    try:
        other = PreferencesDialog(win.state, lambda: None)
    finally:
        apilink.service_host, apilink.implementation = real
    page = other._service_page
    check(
        "the service page's description carries the host and the server escaped",
        page.get_description() == "The Collins service on a&amp;b&lt;c&gt;\nServed by x&amp;y&lt;z&gt;",
        page.get_description(),
    )
    shown = [lb.get_text() for lb in labels_under(page) if lb.get_text().startswith("The Collins service")]
    check(
        "and its label shows both verbatim",
        shown == ["The Collins service on a&b<c>\nServed by x&y<z>"],
        shown,
    )
    apilink.service_host = lambda: "a&b<c>"
    apilink.implementation = lambda: None
    try:
        unnamed = PreferencesDialog(win.state, lambda: None)
    finally:
        apilink.service_host, apilink.implementation = real
    check(
        "a server that names itself nothing shows only the host",
        unnamed._service_page.get_description() == "The Collins service on a&amp;b&lt;c&gt;",
        unnamed._service_page.get_description(),
    )


def step_layout() -> bool:
    dialog = state["dialog"]
    device, service = dialog._device_page, dialog._service_page
    check("the dialog opens on This device", dialog._view_stack.get_visible_child() is device)
    # The view switcher's buttons come first in the focus chain: the dialog
    # names the search box as its focus, so typing after opening searches.
    # (The focus sits on the entry's inner text widget, its editable.)
    focus = dialog.get_focus()
    check(
        "the search box has the focus",
        focus is not None and (focus is dialog._search_entry or focus.is_ancestor(dialog._search_entry)),
        focus,
    )
    step_host_markup(state["win"])
    for side, page in (("device", device), ("service", service)):
        headings = [g.get_title() or "" for g in page.groups]
        check(
            f"the {side} page's groups come in prefslayout's order",
            headings == [HEADINGS[name] for name in prefslayout.page_groups(side)],
            headings,
        )
    headings = [g.get_title() or "" for g in service.groups]
    check("Token use is directly under General", headings[1:3] == ["General", "Token use"], headings)
    check("Built-in MCP tools follows it", headings[3:4] == ["Built-in MCP tools"], headings)
    token = service.groups[2]
    check(
        "the Token use group holds its rows in order",
        titles(token)
        == [
            "Session title model",
            "Icon generation model",
            "Auto-renew the Claude login",
            "Resume interrupted sessions",
            "Model list",
        ],
        titles(token),
    )
    check(
        "the group says what it is for",
        (token.get_description() or "").startswith("Each of these runs Claude on your behalf"),
        token.get_description(),
    )
    check(
        "the model rows left General",
        "Icon generation model" not in titles(service.groups[1]) + titles(device.groups[0]),
    )
    check(
        "the title picker left Session behavior",
        "Session title model" not in titles(service.groups[4]) + titles(device.groups[1]),
    )
    mcp = service.groups[3]
    check(
        "the MCP group's description carries the disclosure",
        "read_terminal" in (mcp.get_description() or ""),
        mcp.get_description(),
    )
    # One switch per tool, plus the shells' browser redirect that rides on
    # open_in_browser (redirect_browser_opens).
    check(
        "the MCP group still lists every tool",
        len(mcp.rows) == len(mcptools.TOOLS) + 1,
        len(mcp.rows),
    )
    renew = token.rows[2]
    resume = token.rows[3]
    status = token.rows[4]
    state.update(renew=renew, resume=resume, status=status, pickers=token.rows[:2])
    check("the renew switch opens on (the default)", isinstance(renew, Adw.SwitchRow) and renew.get_active())
    values = [resume.get_model().get_string(i) for i in range(resume.get_model().get_n_items())]
    check(
        "interrupted sessions are left, reopened or told to go on, and reopened by default",
        values == ["Off", "Reopen", "Continue"] and resume.get_selected() == 1,
        (values, resume.get_selected()),
    )
    check(
        "the Model list row says it is free",
        (status.get_subtitle() or "").endswith("free, no tokens"),
        status.get_subtitle(),
    )
    return later(step_pin, 200)


def step_pin() -> bool:
    """The dialog's rows against prefslayout's data, which no GTK-free test
    can see: every row names the settings it writes, a group has a half on a
    page exactly when prefslayout.page_groups puts it there, every row sits
    on the page of its settings' side, and the keys over a group's halves are
    GROUP_SETTINGS' for it (D61: the table had drifted from the dialog)."""
    dialog = state["dialog"]
    problems: list[str] = []
    for name in prefslayout.GROUPS:
        side = prefslayout.GROUP_SIDES[name]
        keys: set[str] = set()
        for half_side in ("device", "service"):
            group = dialog._group(name, half_side)
            wanted = name in prefslayout.page_groups(half_side)
            if (group is not None) != wanted:
                problems.append(f"{name}: a half on {half_side} is {group is not None}, wanted {wanted}")
            if group is None:
                continue
            for row in group.rows:
                settings = getattr(row, "settings", None)
                # _SearchableGroup.add is the only way onto a page, so this
                # cannot fire today; it guards a future bypass of it.
                if settings is None:
                    problems.append(f"{name}/{half_side}: a row with no settings tag")
                    continue
                if side == "mixed" and not settings:
                    problems.append(f"{name}/{half_side}: a mixed group's row names no setting")
                for key in settings:
                    if (key in SERVICE_SETTINGS) != (half_side == "service"):
                        problems.append(f"{name}: {key} is on the {half_side} page")
                keys.update(settings)
        table = set(prefslayout.GROUP_SETTINGS[name])
        if keys != table:
            problems.append(f"{name}: rows only {sorted(keys - table)}, table only {sorted(table - keys)}")
    check("every row is on its settings' page and the dialog agrees with GROUP_SETTINGS", not problems, problems)
    return later(step_catalog)


def step_catalog() -> bool:
    # The canned catalog lands on the pickers off a worker: None, the
    # default, then the two models.
    for row in state["pickers"]:
        model = row.get_model()
        labels = [model.get_string(i) for i in range(model.get_n_items())]
        check(
            f"{row.get_title()} lists None, the default, then the catalog",
            labels[:1] == ["None"]
            and labels[1].startswith("Default")
            and labels[2:] == ["Sonnet 5", "Haiku 4.5"],
            labels,
        )
    check(
        "the Model list row dates the catalog and stays free",
        "2 models" in (state["status"].get_subtitle() or "")
        and (state["status"].get_subtitle() or "").endswith("free, no tokens"),
        state["status"].get_subtitle(),
    )
    # The switch writes its setting and tells the window.
    state["renew"].set_active(False)
    e2e_service.settle()
    check("switching renew off writes the setting", AppState().get_setting("auto_renew_login") is False)
    check("and calls on_change", len(state.get("changes", [])) == 1, state.get("changes"))
    state["renew"].set_active(True)
    e2e_service.settle()
    check("switching it back writes the setting", AppState().get_setting("auto_renew_login") is True)
    state["resume"].set_selected(0)
    e2e_service.settle()
    kept = AppState().get_setting("resume_interrupted_sessions")
    check("choosing Off for interrupted sessions writes the setting", kept == "off", kept)
    state["resume"].set_selected(1)
    e2e_service.settle()
    kept = AppState().get_setting("resume_interrupted_sessions")
    check("and Reopen writes it back", kept == "reopen", kept)
    state["resume"].set_selected(2)
    e2e_service.settle()
    kept = AppState().get_setting("resume_interrupted_sessions")
    check("and Continue, the one that spends", kept == "continue", kept)
    shown = resume_row().get_selected_item().get_string()
    check("which a row built anew shows", shown == "Continue", shown)
    state["resume"].set_selected(1)
    e2e_service.settle()
    # A word from a service of some other build, straight in the mirror.
    mirror = state["win"].state.settings
    mirror["resume_interrupted_sessions"] = "sometimes"
    rows = tokensettings.build_token_rows(state["win"].state, lambda: None)
    row = next(row for row in rows if row.get_title() == "Resume interrupted sessions")
    mirror["resume_interrupted_sessions"] = "reopen"
    shown = row.get_selected_item().get_string()
    check("and one with a word it does not know shows Reopen", shown == "Reopen", shown)
    # When they come back, for a service that does not start with its machine.
    # This one's app id has no unit, so what it says of itself is set here.
    after = (
        "After a crash or restart of the service's machine. Continue also tells sessions that were "
        "working, or waiting on background work, to go on, which spends tokens with nobody watching."
    )
    check("the row says when", state["resume"].get_subtitle() == after, state["resume"].get_subtitle())
    said = {}
    for word in ("boot", "login", "window"):
        apilink.call({"t": "debug.sandbox", "target": "core", "name": "__setattr__", "args": ["autostart", word]})
        row = resume_row()
        e2e_service.settle()
        said[word] = row.get_subtitle()
    check(
        "and what brings the service itself back, when the machine does not",
        said == {
            "boot": after,
            "login": f"{after} The service starts when you log in there.",
            "window": f"{after} The service starts with the first window, so sessions come back then.",
        },
        said,
    )
    return later(step_search, 200)


def step_search() -> bool:
    dialog = state["dialog"]
    entry = dialog._search_entry
    stack = dialog._view_stack

    def badges() -> tuple[int, int]:
        return dialog._device_vsp.get_badge_number(), dialog._service_vsp.get_badge_number()

    # A search over two pages is no worse than one over one: it shows the
    # page that has the match, and each tab says how many rows it has.
    stack.set_visible_child(dialog._service_page)
    entry.set_text("dracula")
    dialog._apply_filter()
    check(
        "a match on the other page switches to it",
        stack.get_visible_child() is dialog._device_page and visible_rows(dialog) == ["Color theme"],
        visible_rows(dialog),
    )
    check("the tabs count the matches (device 1, service 0)", badges() == (1, 0), badges())
    entry.set_text("parent branch")
    dialog._apply_filter()
    check("a page that has matches stays shown", stack.get_visible_child() is dialog._device_page)
    check("the tabs count both halves of the Git group (5 and 4)", badges() == (5, 4), badges())
    entry.set_text("")
    dialog._apply_filter()
    check("clearing the search keeps the page", stack.get_visible_child() is dialog._device_page)
    check("and hides the counts", badges() == (0, 0), badges())
    for query, expected in (
        ("oauth", ["Auto-renew the Claude login"]),
        ("auto-generate", ["Session title model"]),
        ("models api", ["Model list"]),
        ("reboot", ["Resume interrupted sessions"]),
        (
            "quota",
            [
                "Session title model",
                "Icon generation model",
                "Auto-renew the Claude login",
                "Resume interrupted sessions",
                "Model list",
            ],
        ),
        # Not read_terminal: the group's description names it, and a group
        # whose own text matches keeps every row, by design.
        # …and the Sandbox group's expander, which holds a switch for the
        # same tool: what a sandboxed session is offered.
        (
            "run_in_terminal",
            ["Run commands in the terminal panel", "Tools a sandboxed session may call"],
        ),
    ):
        entry.set_text(query)
        dialog._apply_filter()
        rows = visible_rows(dialog)
        check(f"searching {query!r} finds {expected}", rows == expected, rows)
    entry.set_text("")
    dialog._apply_filter()
    check("clearing the search shows everything again", len(visible_rows(dialog)) > 40, len(visible_rows(dialog)))
    return step_sandbox_tools()


def step_sandbox_tools() -> bool:
    """A tool switched off for every session is off inside a box too, and
    its row under Sandbox says so rather than staying a switch that
    decides nothing. The rows' own sensitivity is what is read: the group
    above them is greyed whole on a machine with no bubblewrap."""
    dialog = state["dialog"]
    every, boxed = dialog._mcp_tool_rows, dialog._sandbox_tool_rows
    check("Sandbox has a row per tool", list(boxed) == [t["name"] for t in mcptools.TOOLS], list(boxed))
    on = sorted(name for name, row in boxed.items() if row.get_active())
    check("seven of them on", on == sorted(mcptools.SANDBOX_DEFAULT_TOOLS), on)
    check("each of them live while its tool is on", all(row.get_sensitive() for row in boxed.values()))
    row = boxed["show_diff"]
    line = row.get_subtitle()
    check("the row carries the tool's own line", line.startswith("show_diff"), line)
    every["show_diff"].set_active(False)
    check("switched off for every session, its Sandbox row is greyed", not row.get_sensitive())
    check(
        "…and says why",
        row.get_subtitle() == "Switched off for every session under Built-in MCP tools",
        row.get_subtitle(),
    )
    check("…keeping what it said", row.get_active() and AppState().get_setting("sandbox_tool_show_diff") is True)
    check("the rows beside it are as they were", boxed["show_image"].get_sensitive() and boxed["run_in_terminal"].get_sensitive())
    every["show_diff"].set_active(True)
    check("switched back on, the row is live again", row.get_sensitive() and row.get_subtitle() == line, row.get_subtitle())
    boxed["run_in_terminal"].set_active(True)
    e2e_service.settle()
    check("a Sandbox row writes its own setting", AppState().get_setting("sandbox_tool_run_in_terminal") is True)
    check("…and not the tool's", AppState().get_setting("mcp_tool_run_in_terminal") is True)
    boxed["run_in_terminal"].set_active(False)
    e2e_service.settle()
    check("…both ways", AppState().get_setting("sandbox_tool_run_in_terminal") is False)
    return step_web_port()


def step_web_port() -> bool:
    """Each port saved closes the web interface's listener and binds another,
    so a + held down is one save, once it settles or the dialog closes."""
    dialog = state["dialog"]
    kept = dialog._state
    writes: list[int] = []
    real = kept.set_setting

    def counted(key, value):
        if key == "web_port":
            writes.append(value)
        return real(key, value)

    kept.set_setting = counted
    try:
        for port in range(7444, 7451):
            dialog._web_port_row.set_value(port)
        check("a port on the way to another is not saved", writes == [], writes)
        e2e_service.wait_until(lambda: writes, timeout_s=20.0)
        check("the one it settles on is, once", writes == [7450], writes)
        prefs._WEB_PORT_SETTLE_MS = 600_000  # only the close can save now
        dialog._web_port_row.set_value(7460)
        dialog.close()
        e2e_service.wait_until(lambda: len(writes) > 1, timeout_s=20.0)
        check("closing the dialog saves one that is still settling", writes == [7450, 7460], writes)
        saved = e2e_service.wait_until(lambda: AppState().get_setting("web_port") == 7460, timeout_s=20.0)
        check("and the service has it", saved, AppState().get_setting("web_port"))
    finally:
        kept.set_setting = real
    return done()


def done() -> bool:
    global exit_code
    print(f"\n{PASSED} passed, {FAILED} failed")
    exit_code = 0 if FAILED == 0 else 1
    app.quit()
    return GLib.SOURCE_REMOVE


GLib.timeout_add(250, stage)
app.run([])
sys.exit(exit_code)
