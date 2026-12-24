#!/usr/bin/env python3
# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""End-to-end check for the Git preferences group — dev machine.

The git page's knobs sit in a Git group directly under Pull requests: the
diff view's layout and its four switches, the untracked-files switch, the
commits panel's page size, and a default parent branch. The free-text row
keeps a name only when it can stand as one (a half-typed or flag-shaped
word wears the error style and leaves the stored answer alone), and only
once the typing settles — Enter, leaving the row and closing the dialog
save at once — since a prefix that names a branch would reload every
branch diff against it. That wait is held (SettleTimer) wherever the check
says what happens before it is over, since no amount of real time stands
for "the typing goes on": one frame drawn in software on a busy machine
takes longer than the whole wait. It runs for real once, for the save it
ends in. The search bar finds the group by the words
people have for it. None of it is reachable from pytest —
tests/conftest.py blocks the GTK stack, and the layout promise the unit
suite holds (tests/test_prefslayout.py) is data, not widgets — so it is
checked here, against a real App:

    bash .agents/capture-screenshots/scripts/with-headless-display.sh \\
        python3 scripts/check_git_prefs.py

The CLI is a shim that draws an idle prompt; nothing here opens a git
page or reaches the network.

Run it behind the headless wrapper, or a window opens on the user's screen.
"""

import json
import os
import sys
import tempfile

E2E = tempfile.mkdtemp(prefix="collins-gitprefs-")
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
os.environ["XDG_CACHE_HOME"] = f"{E2E}/cache"
os.environ["LANG"] = "C"  # the check reads English titles

SHIM = f"{E2E}/bin/claude"

for path in (f"{E2E}/chats", f"{E2E}/bin", f"{E2E}/projects", f"{E2E}/config/collins"):
    os.makedirs(path, exist_ok=True)
with open(f"{E2E}/claude.json", "w", encoding="utf-8") as fh:
    fh.write("{}")
with open(f"{E2E}/usage-fixture.json", "w", encoding="utf-8") as fh:
    json.dump({"limits": [], "extra_usage": {"is_enabled": False}}, fh)
# Titles on None so nothing asks the shim for a `-p` run; no usage panel;
# the first-launch welcome answered already and the gh card dismissed (a
# machine without gh, CI's container, would present it over Preferences,
# and a shadowed dialog turns focus off — the focus-out step needs it on);
# the git settings at their defaults, so the rows open on them.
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
from gi.repository import Adw, GLib  # noqa: E402

from collins import i18n, prefs, prefslayout  # noqa: E402
from collins.app import App  # noqa: E402
from collins.prefs import PreferencesDialog  # noqa: E402
from collins.state import AppState  # noqa: E402

PASSED = 0
FAILED = 0

ROW_TITLES = [
    "Layout",
    "Line numbers",
    "Wrap long lines",
    "Highlight changed words",
    "Hide whitespace changes",
    "Show untracked files",
    "Commits per page",
    "Default parent branch",
]


def focus_chain(widget) -> list:
    """Why grab_focus might refuse: each ancestor's sensitivity, visibility
    and focusability, innermost first."""
    out = []
    w = widget
    while w is not None:
        out.append(
            (
                type(w).__name__,
                w.get_sensitive(),
                w.is_sensitive(),
                w.get_visible(),
                w.get_focusable(),
                w.get_can_focus(),
            )
        )
        w = w.get_parent()
    return out


def check(label: str, ok: bool, detail: object = "") -> None:
    global PASSED, FAILED
    if ok:
        PASSED += 1
        print(f"  ok  {label}")
    else:
        FAILED += 1
        print(f"FAIL  {label}  {detail}")


def later(fn, ms: int = 1000) -> bool:
    GLib.timeout_add(ms, fn)
    return GLib.SOURCE_REMOVE


def titles(group) -> list[str]:
    return [row.get_title() for row in group.rows]


def visible_rows(dialog) -> list[str]:
    # Both pages, This device first (the device rows come first within a
    # mixed group too).
    return [
        row.get_title()
        for page in dialog._pages
        for group in page.groups
        if group.get_visible()
        for row in group.rows
        if row.get_visible()
    ]


def setting(key: str):
    # A fresh AppState reads the file back: what the dialog saved, not what
    # its own state object holds.
    return AppState().get_setting(key)


def saved(key: str, value) -> bool:
    """Whether *value* is what the file holds for *key*, waited for: the
    service saves it a socket's round trip after the row wrote it. The
    bound is only for a value that never comes."""
    return e2e_service.wait_until(lambda: setting(key) == value, timeout_s=20.0)


def settle() -> None:
    """Run what the main loop has ready (never the settle timer: that is
    held, see SettleTimer)."""
    # A write's reply and the service's save land over the socket a
    # moment later (PR-1.12b): pump until they have.
    e2e_service.settle()


class SettleTimer:
    """GLib as `collins.prefs` sees it, with the wait an entry row starts at
    each keystroke (`_GIT_ENTRY_SETTLE_MS`) held while *holding* is set: it
    is then over only when it is let run, never because the loop was busy.
    *waiting* is every wait started and neither over nor called off."""

    def __init__(self) -> None:
        self.holding = True
        self.waiting: list = []

    def __getattr__(self, name: str):
        return getattr(GLib, name)

    def timeout_add(self, ms: int, fn, **kwargs):
        if not self.holding or ms != prefs._GIT_ENTRY_SETTLE_MS:
            return GLib.timeout_add(ms, fn, **kwargs)
        self.waiting.append(fn)
        return fn  # the id prefs hands back to source_remove

    def source_remove(self, source) -> bool:
        if callable(source):
            self.waiting.remove(source)
            return True
        return GLib.source_remove(source)


timer = prefs.GLib = SettleTimer()


def typed(row, text: str) -> None:
    """Type *text* and press Enter: the row keeps the word at once rather
    than after the settle delay."""
    row.set_text(text)
    settle()
    row.emit("entry-activated")
    settle()


i18n.init(AppState().get_setting("language"))
# The service is its own process (PR-1.12b): started here, with this
# check's environment, before the app connects to it.
e2e_service.start_service()
app = App()

exit_code = 1
tries = 0
state: dict = {}


# -- the steps ---------------------------------------------------------------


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
    # Anything already presented over the window would shadow Preferences
    # (libadwaita turns can-focus off the dialog underneath); nothing is
    # expected here, but a stray card must not fail the focus-out step.
    other = win.get_visible_dialog()
    if other is not None:
        print(f"closing a dialog presented at launch: {other}", file=sys.stderr)
        other.force_close()
    dialog = PreferencesDialog(win.state, lambda: state.setdefault("changes", []).append(1))
    dialog.present(win)
    state.update(win=win, dialog=dialog)
    return later(step_layout)


def changes() -> int:
    return len(state.get("changes", []))


def step_layout() -> bool:
    dialog = state["dialog"]
    for side in ("device", "service"):
        page = dialog._device_page if side == "device" else dialog._service_page
        headings = [g.get_title() or "" for g in page.groups]
        index = prefslayout.page_groups(side).index("git")
        check(
            f"the Git group sits right after Pull requests on the {side} page",
            headings[index - 1 : index + 1] == ["Pull requests", "Git"],
            headings,
        )
    # The group is two halves of one title (D61): the view's own knobs on
    # This device, what the commits panel loads and the parent branch on
    # the Service page.
    git_device = dialog._group("git", "device")
    git_service = dialog._group("git", "service")
    for git in (git_device, git_service):
        check(
            "each half says what the group is for",
            (git.get_description() or "").startswith("The git page:"),
            git.get_description(),
        )
    check(
        "This device holds the view's five rows in order",
        titles(git_device) == ROW_TITLES[:5],
        titles(git_device),
    )
    check(
        "the Service page holds the other three in order",
        [t for t in titles(git_service) if t] == ROW_TITLES[5:],
        titles(git_service),
    )
    # The entry carries a title-less reason row beneath it, the way the
    # CLI path row does.
    check("the entry has a reason row under it", titles(git_service)[-1] == "", titles(git_service))
    for git in (git_device, git_service):
        check(
            "no viewer switch and no theme row (the diff view is the one viewer)",
            "Diff viewer" not in titles(git) and "Theme" not in titles(git),
            titles(git),
        )
    layout, numbers, wrap, words, whitespace = git_device.rows
    untracked, log_page, parent, _r2 = git_service.rows
    model = layout.get_model()
    labels = [model.get_string(i) for i in range(model.get_n_items())]
    check("the Layout row lists the view's three layouts", labels == ["Automatic", "Split", "Stacked"], labels)
    check("and opens on Automatic (the default)", layout.get_selected() == 0, layout.get_selected())
    check(
        "the view's switches open on their defaults (numbers on, wrap off, words on, whitespace off)",
        all(isinstance(r, Adw.SwitchRow) for r in (numbers, wrap, words, whitespace))
        and numbers.get_active()
        and not wrap.get_active()
        and words.get_active()
        and not whitespace.get_active(),
    )
    state.update(wrap=wrap)
    check("untracked files open shown", isinstance(untracked, Adw.SwitchRow) and untracked.get_active())
    check("the page size opens on twenty", isinstance(log_page, Adw.SpinRow) and log_page.get_value() == 20)
    check(
        "the parent box opens empty",
        isinstance(parent, Adw.EntryRow) and parent.get_text() == "",
        parent.get_text(),
    )
    state.update(
        git_device=git_device,
        git_service=git_service,
        layout=layout,
        untracked=untracked,
        log_page=log_page,
        parent=parent,
    )
    return later(step_writes, 200)


def step_writes() -> bool:
    layout, parent = state["layout"], state["parent"]

    layout.set_selected(1)
    check("picking Split writes the layout word", setting("git_layout") == "split", setting("git_layout"))
    check("and calls on_change", changes() == 1, changes())
    state["wrap"].set_active(True)
    check("the wrap switch writes git_wrap_lines", setting("git_wrap_lines") is True, setting("git_wrap_lines"))
    check("and called on_change", changes() == 2, changes())
    state["wrap"].set_active(False)
    del state["changes"][1:]  # the counts below predate this row: back to the one Layout change

    # Typing alone saves nothing until it settles: "de", "dev"… on the way
    # to a branch name must not each reload every branch diff.
    parent.set_text("de")
    settle()
    parent.set_text("dev")
    settle()
    check("a keystroke alone saves nothing yet", setting("git_parent_branch") == "", setting("git_parent_branch"))
    check("and calls on_change no earlier", changes() == 1, changes())
    check("the second one started the wait over", len(timer.waiting) == 1, len(timer.waiting))
    check("but the box already says the word can stand", not parent.has_css_class("error"))
    parent.set_text("bad name")
    settle()
    check("and when it can't, at once", parent.has_css_class("error"))
    timer.holding = False  # the last word's wait is the real one
    parent.set_text("develop")
    check("no wait of an earlier keystroke is left", timer.waiting == [], len(timer.waiting))
    return later(step_writes_settled, 0)


def step_writes_settled() -> bool:
    untracked = state["untracked"]
    log_page, parent = state["log_page"], state["parent"]
    check("the name lands once the typing settles", saved("git_parent_branch", "develop"), setting("git_parent_branch"))
    check("and calls on_change once", changes() == 2, changes())
    timer.holding = True
    typed(parent, "")
    check("clearing the box is automatic again", saved("git_parent_branch", ""), setting("git_parent_branch"))
    check("and drops the error style", not parent.has_css_class("error"))
    check("and calls on_change", changes() == 3, changes())

    untracked.set_active(False)
    settle()
    check("switching untracked files off writes the setting", saved("git_untracked", False))
    check("and calls on_change", changes() == 4, changes())

    log_page.set_value(50)
    settle()
    check("the page size writes an int", saved("git_log_page", 50), repr(setting("git_log_page")))
    check("and calls on_change", changes() == 5, changes())

    typed(parent, "develop")
    check("a branch name is kept", saved("git_parent_branch", "develop"), setting("git_parent_branch"))
    check("and calls on_change", changes() == 6, changes())
    typed(parent, "-x")
    check("a flag-shaped one is not", setting("git_parent_branch") == "develop", setting("git_parent_branch"))
    check("and wears the error style", parent.has_css_class("error"))
    typed(parent, "main..develop")
    check("nor is a range", setting("git_parent_branch") == "develop", setting("git_parent_branch"))
    typed(parent, "release/v1")
    check("a slash is fine", saved("git_parent_branch", "release/v1"), setting("git_parent_branch"))
    check("and drops the error style", not parent.has_css_class("error"))
    # Kept as typed; gitinfo.parent_branch takes it as develop where origin
    # has one (tests/test_gitinfo.py holds that promise).
    typed(parent, "origin/develop")
    check(
        "and so is a remote's name",
        saved("git_parent_branch", "origin/develop"),
        setting("git_parent_branch"),
    )
    typed(parent, "")
    check(
        "clearing the box is automatic again",
        saved("git_parent_branch", ""),
        setting("git_parent_branch"),
    )
    check("no other setting moved", changes() == 9, changes())
    # Focus leaving the row saves at once, too.
    state["focus_tries"] = 0
    return later(step_focus_out, 50)


def step_focus_out() -> bool:
    parent = state["parent"]
    dialog = state["dialog"]
    # An Adw.ViewStack maps one page, and a row on an unmapped page takes no
    # focus: show the Service page, where the parent box is.
    dialog._view_stack.set_visible_child(dialog._service_page)
    root = parent.get_root()
    grabbed = parent.grab_focus()
    if not grabbed and state["focus_tries"] < 60:  # ~3 s
        state["focus_tries"] += 1
        return later(step_focus_out, 50)
    focus_in = (grabbed, state["focus_tries"], dialog.get_focus(), root.get_focus() if root else None)
    parent.set_text("develop")
    settle()
    left = state["untracked"].grab_focus()
    settle()
    focus_out = (left, dialog.get_focus(), root.get_focus() if root else None)
    check(
        "leaving the row keeps the word without waiting",
        saved("git_parent_branch", "develop"),
        (
            setting("git_parent_branch"),
            "in", focus_in,
            "out", focus_out,
            "active", root.is_active() if root else None,
            "mapped", parent.get_mapped(),
            "visible dialog", state["win"].get_visible_dialog(),
            "chain", focus_chain(parent),
        ),
    )
    typed(parent, "")
    check("and it can be cleared again", saved("git_parent_branch", ""), setting("git_parent_branch"))
    return later(step_search, 200)


def step_search() -> bool:
    dialog = state["dialog"]
    git_titles = titles(state["git_device"]) + titles(state["git_service"])
    entry = dialog._search_entry
    for query, expected in (
        ("new files", ["Show untracked files"]),
        # The entry and the reason row under it show and hide together.
        ("trunk", ["Default parent branch", ""]),
        ("load more", ["Commits per page"]),
        # A theme name finds the terminal's palette row alone: the diff
        # view has no theme of its own (it follows the editor's scheme).
        ("dracula", ["Color theme"]),
        # The group's own words keep every row, by design.
        ("untracked", git_titles),
        ("parent branch", git_titles),
    ):
        entry.set_text(query)
        dialog._apply_filter()
        rows = visible_rows(dialog)
        check(f"searching {query!r} finds {expected}", rows == expected, rows)
    entry.set_text("")
    dialog._apply_filter()
    check("clearing the search shows everything again", len(visible_rows(dialog)) > 40, len(visible_rows(dialog)))
    check(
        "show_group opens on the group's title",
        dialog.show_group("git") and entry.get_text() == "Git",
        entry.get_text(),
    )
    check(
        "and shows the page the group's first half is on (This device)",
        dialog._view_stack.get_visible_child() is dialog._device_page,
    )
    dialog._apply_filter()
    rows = visible_rows(dialog)
    check("and the group's rows are all showing", all(t in rows for t in ROW_TITLES), rows)
    # Closing the dialog on a word still settling keeps it.
    state["parent"].set_text("trunk")
    settle()
    check("a settling word is not saved before the close", setting("git_parent_branch") == "", setting("git_parent_branch"))
    check("and its wait is still on", len(timer.waiting) == 1, len(timer.waiting))
    dialog.force_close()
    return later(step_closed, 300)


def step_closed() -> bool:
    check("closing the dialog keeps the word", saved("git_parent_branch", "trunk"), setting("git_parent_branch"))
    check("and leaves no wait behind", timer.waiting == [], len(timer.waiting))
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
