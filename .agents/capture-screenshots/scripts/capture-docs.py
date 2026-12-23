"""Capture one docs screenshot scene of Collins.

Usage: python3 capture-docs.py <repo-root> <output.png> --scene NAME
       [--settle-ms N] [--size WxH] [--set KEY=JSON ...]

Scenes: main-window, hero, quick-switcher, session-details, mcp-servers,
preferences, terminal-panel, new-chat, composer, pr-page, editor-panel,
editor-preview, editor-picker, attachments-panel, notifications, notification-card,
preferences-notifications, preferences-notify-command, welcome, welcome-cli,
git-page, git-page-notes, connect-dialog, sized-for, path-picker,
server-switcher.

connect-dialog opens the app menu's Connect to... dialog over a staged
ssh connection (written to ui-state.json before the app starts; nothing
connects or tests anywhere) with the add form filled in. sized-for opens
a session's tab and attaches a second client on another device to its pty,
which takes the size (the check_two_clients.py recipe), so the tab is
pinned under its "Sized for <device>" banner. path-picker opens the
service-side folder picker on ~/dev. The remote guide shows all three.
server-switcher (the home page's and the remote guide's) opens a session and drops down the sidebar title's
service quick switcher over three staged ssh connections; the menu is
its own surface, so it is rendered apart and pasted onto the window at
the title button (nothing is picked, nothing connects).

git-page opens a session's git page on its working tree (stage-docs-data.sh
leaves alpha-widgets with an unstaged edit, a staged one and an untracked
file on a two-commit branch), the page revealed without taking the
keyboard the way the footer's button does. git-page-notes opens the same
page on the branch's whole diff and lands an agent note and a highlight
on it through the page's own doors (what annotate_diff / highlight_diff
would), then reveals the annotated file. git-page-commit and
git-page-commit-folded are PR shots: the page on the branch's first commit
(the one stage-docs-data.sh gives a body), its commit card brought out or
folded. git-page-gap-note is a PR shot too: the branch's diff with a gap
of the annotated file expanded and a user note added from the gap's own
menu on one of the drawn lines — a note outside every hunk.

notifications opens a session, stages a few rows straight through the
app's notification center (a message, a coalesced bell, a finished run —
no real bell rings) and opens the history sheet from the header bell.
notification-card stages the same rows and shows two of them as in-app
cards over the session instead (a message and the bell), through the
window's card stack directly, with their clocks stopped for the shot.

The two welcome scenes shoot the first-launch dialog (collins/welcome.py),
so they need the staged state's welcome_seen set back to false (--set
welcome_seen=false; refresh-docs-screenshots.sh does). welcome shows the
CLI found; welcome-cli hides the service's `claude` (remotecli) and seeds
~/.local/bin/claude under the scratch HOME, so the dialog opens on the
ask, prefilled with the launcher's usual place and a green verdict.

Same isolation env contract as the skill's capture.py (a per-run COLLINS_APP_ID,
COLLINS_PROJECTS_DIR, COLLINS_CLAUDE_CONFIG, COLLINS_CHATS_DIR,
XDG_CONFIG_HOME, XDG_STATE_HOME, plus COLLINS_USAGE_FIXTURE, HOME=<dir> and
a claude shim on PATH from stage-docs-data.sh), and the same
scripts/with-headless-display.sh wrapper. refresh-docs-screenshots.sh runs
every scene with that env and drops the PNGs where the docs read them.

--size and --set edit the staged state.json's settings before the app starts
(the window's size comes from there, as do the panel widths), so one staged
tree serves every scene. --pr-body FILE stages a markdown file as the
pr-page scene's description, for a PR's before/after shots of body rendering,
--pr-expand presses its Show more first, --pr-copy right-click-copies its
first code block just before the shot, so the "Copied" pill is in it, and
--pr-files shows the Files view instead, two lines selected and a note
landed on them through the diff's own doors. --pr-stack puts the PR in the
middle of a five-PR stack (one merged below it, one draft on top, the
neighbours' statuses staged in the window's cache), so the page shows the
stack rail down its left edge (the docs' pr-stack-rail.png).
--pr-stack-actions is that stack with the gh stack extension installed and
the popover of the PR above the page's open, for a PR's shot of the stack's
actions: "Merge stack" on the header, "Merge up to" and "Rebase stack" in
the popover (pasted to the right of its node, see `_paste_popover`).
--pr-stack-confirm presses that popover's "Merge up to" instead, so the
shot is of the question it asks first (nothing is ever confirmed).
--pr-stack-hidden is the same stack seen from its upper window, three
members hidden below the rail (its "+3"), whose question says so.
--pr-stack-menu opens the header button's right-click instead of a node's
popover ("Merge stack and archive session" among its rows), and with
--pr-stack-confirm presses that row for its question: the page's PR has
open ones above it, so that is the "not the top of its stack" warning.
"""

import argparse
import json
import os
import sys
import tempfile
import time
import uuid

PREVIEW_MD = """---
title: Loading spinner
status: draft
---

# Loading spinner

The spinner shows while a **dashboard** card
fetches its data. It is one element, drawn
in CSS; see [the pattern](https://example.com).

## Usage

```css
.spinner {
  animation: spin 0.8s linear infinite;
}
```

> [!NOTE]
> Honour `prefers-reduced-motion`.

- [x] Dark theme
- [ ] Reduced motion

| Size | Pixels | Where |
| --- | :-: | --- |
| `sm` | 16 | Buttons |
| `lg` | 48 | Empty cards |
"""

parser = argparse.ArgumentParser()
parser.add_argument("repo_root")
parser.add_argument("out_png")
parser.add_argument("--scene", required=True)
parser.add_argument("--settle-ms", type=int, default=3000)
parser.add_argument("--size", metavar="WxH", help="window size for this shot")
parser.add_argument("--set", action="append", default=[], metavar="KEY=JSON",
                    help="a settings key to write into the staged state.json")
parser.add_argument("--pr-body", metavar="FILE",
                    help="pr-page: a markdown file to stage as the PR's description")
parser.add_argument("--pr-expand", action="store_true",
                    help="pr-page: press the description's Show more before the shot")
parser.add_argument("--pr-copy", action="store_true",
                    help="pr-page: right-click-copy the description's first code block before the shot")
parser.add_argument("--pr-files", action="store_true",
                    help="pr-page: the Files view, with a line selection and a note on it")
parser.add_argument("--pr-stack", action="store_true",
                    help="pr-page: the PR in a five-PR GitHub stack, so the page shows its stack rail")
parser.add_argument("--pr-stack-actions", action="store_true",
                    help="pr-page: --pr-stack with the gh stack extension, a node's popover open")
parser.add_argument("--pr-stack-confirm", action="store_true",
                    help="pr-page: --pr-stack-actions, its Merge up to pressed: the confirmation")
parser.add_argument("--pr-stack-hidden", action="store_true",
                    help="pr-page: --pr-stack with three members hidden below the rail")
parser.add_argument("--pr-stack-menu", action="store_true",
                    help="pr-page: --pr-stack-actions, the header button's right-click open in the "
                         "popover's place (with --pr-stack-confirm, its archive row pressed)")
args = parser.parse_args()
if args.pr_stack_confirm or args.pr_stack_menu:
    args.pr_stack_actions = True
if args.pr_stack_hidden:
    args.pr_stack = True
if args.pr_stack_actions:
    args.pr_stack = True

SCENES = (
    "main-window", "hero", "quick-switcher", "session-details", "mcp-servers",
    "preferences", "terminal-panel", "new-chat", "composer", "pr-page",
    "editor-panel", "editor-preview", "editor-picker", "attachments-panel", "notifications",
    "notification-card", "preferences-notifications", "preferences-service",
    "preferences-search", "preferences-notify-command", "welcome", "welcome-cli",
    "git-page", "git-page-notes", "git-page-commit", "git-page-commit-folded",
    "git-page-gap-note", "connect-dialog", "sized-for", "path-picker",
    "server-switcher",
)
if args.scene not in SCENES:
    parser.error(f"unknown scene {args.scene}")


def edit_settings() -> None:
    # A setting lives in one of two files since the state split: the
    # service's in state.json, this device's (the window's size among them)
    # in ui-state.json. --size and --set write each where the app reads it.
    sys.path.insert(0, args.repo_root)
    from collins.state import DEVICE_SETTINGS

    config = os.path.join(os.environ["XDG_CONFIG_HOME"], "collins")
    path = os.path.join(config, "state.json")
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    settings = data.setdefault("settings", {})
    ui_path = os.path.join(config, "ui-state.json")
    try:
        with open(ui_path, encoding="utf-8") as fh:
            ui = json.load(fh)
    except (OSError, ValueError):
        ui = {}
    device = ui.setdefault("device", {}).setdefault("settings", {})
    edits: dict = {}
    if args.size:
        w, h = args.size.lower().split("x")
        edits["window_width"], edits["window_height"] = int(w), int(h)
    for item in args.set:
        key, _, value = item.partition("=")
        edits[key] = json.loads(value)
    # A device key left in state.json's settings would be migrated over
    # ui-state.json's on the service's first start (a staged state.json has
    # no service_id), so the first scene's size would depend on a race: pop
    # every one, whoever staged it.
    for key in [k for k in settings if k in DEVICE_SETTINGS]:
        device.setdefault(key, settings[key])
        del settings[key]
    for key, value in edits.items():
        (device if key in DEVICE_SETTINGS else settings)[key] = value
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
    with open(ui_path, "w", encoding="utf-8") as fh:
        json.dump(ui, fh, indent=2)


edit_settings()


def stage_ui_state() -> None:
    """The remote guide's scenes: this device's own file, written before
    the app starts. The window's size lives here (a device setting, read
    from this file whatever state.json says) and, for connect-dialog, one
    saved ssh connection the app only reads: the dialog's Test and Connect
    are never pressed."""
    path = os.path.join(os.environ["XDG_CONFIG_HOME"], "collins", "ui-state.json")
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        data = {}
    if args.size:
        w, h = args.size.lower().split("x")
        device = data.setdefault("device", {}).setdefault("settings", {})
        device["window_width"], device["window_height"] = int(w), int(h)
    if args.scene == "connect-dialog":
        data["connections"] = [{
            "id": uuid.uuid4().hex, "name": "build box", "kind": "ssh",
            "target": "collins@build.example.net:2222", "remote_app_id": "",
        }]
    if args.scene == "server-switcher":
        data["connections"] = [
            {"id": uuid.uuid4().hex, "name": name, "kind": "ssh",
             "target": target, "remote_app_id": ""}
            for name, target in (
                ("build box", "collins@build.example.net:2222"),
                ("workstation", "collins@workstation.example.net"),
                ("gpu rig", "collins@gpu.example.net"),
            )
        ]
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)


if args.scene in ("connect-dialog", "sized-for", "path-picker", "server-switcher"):
    stage_ui_state()

sys.path.insert(0, args.repo_root)

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Graphene, Gtk  # noqa: E402

import shutil  # noqa: E402

# Keep the typed command a plain `claude` (resolved via PATH -> the staged
# shim) instead of the shim's absolute scratch path.
_orig_which = shutil.which
shutil.which = lambda cmd, *a, **k: (
    "claude" if cmd == "claude" else _orig_which(cmd, *a, **k)
)

from collins import dialogs, i18n, notifycenter, prdetail, prstack, prstatus, remotecli, trust  # noqa: E402
from collins.prstatus import PullRequest  # noqa: E402

U1 = "11111111-1111-4111-8111-111111111111"
# Every session the scene stages (stage-docs-data.sh): the shot waits for
# all of them, so a sidebar is never caught mid-scan with a project missing.
STAGED = tuple(f"{d * 8}-{d * 4}-4{d * 3}-8{d * 3}-{d * 12}" for d in "123456")
ALPHA = os.path.expanduser("~/dev/alpha-widgets")
PR_URL = "https://github.com/episode6/alpha-widgets/pull/214"

NEW_CHAT_TEXT = (
    "Add a reduced-motion variant of the spinner: respect prefers-reduced-motion, "
    "swap the rotation for a subtle opacity pulse, and cover both paths in the "
    "dashboard test suite.\n\nOpen a PR when the suite is green."
)
COMPOSER_TEXT = (
    "Add a reduced-motion variant of the spinner: respect prefers-reduced-motion, "
    "swap the rotation for a subtle opacity pulse, and cover both paths in the "
    "dashboard test suite.\n\nThen rerun the flake check 50x and paste the timing "
    "summary here."
)


def _iso(seconds_ago: int) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - seconds_ago))


def staged_detail(_url: str) -> prdetail.PullRequestDetail:
    """The PR page's data, fabricated: nothing here reaches GitHub."""
    pr = PullRequest(
        number=214, url=PR_URL, repository="episode6/alpha-widgets",
        title="Fix the flaky spinner animation on the dashboard", state="OPEN",
        passed=3, failed=0, pending=0, mergeable="MERGEABLE",
    )
    body = (
        "The flake came from animating `width` during layout — every cycle "
        "invalidated the dashboard grid.\n\n"
        "- animate `transform: rotate()` instead of width\n"
        "- pin it with two regression tests in the dashboard suite"
    )
    if args.pr_body:  # a PR's own fixture body, for before/after shots
        with open(args.pr_body, encoding="utf-8") as fh:
            body = fh.read()
    checks = tuple(prdetail.PrCheck(name=n, state="passed", url="") for n in ("lint", "test", "e2e"))
    review = prdetail.PrComment(
        author="claude", created_at=_iso(2 * 3600),
        body="Reviewed — the transform-only animation removes the layout thrash, "
             "and the regression tests cover the flake. LGTM.",
        url="",
    )
    css_patch = (
        "@@ -5,10 +5,10 @@\n"
        "   height: 28px;\n"
        "   border-radius: 50%;\n"
        "   border: 3px solid var(--accent-dim);\n"
        "-  animation: grow 800ms linear infinite;\n"
        "+  animation: spin 800ms linear infinite;\n"
        " }\n"
        " \n"
        "-@keyframes grow {\n"
        "-  from { width: 28px; }\n"
        "-  to   { width: 34px; }\n"
        "+@keyframes spin {\n"
        "+  from { transform: rotate(0deg); }\n"
        "+  to   { transform: rotate(360deg); }\n"
        " }\n"
    )
    test_patch = (
        "@@ -0,0 +1,9 @@\n"
        "+from dashboard import spinner\n"
        "+\n"
        "+\n"
        "+def test_spinner_animates_transform_only():\n"
        "+    rules = spinner.animated_properties()\n"
        "+    assert rules == {\"transform\"}\n"
        "+\n"
        "+\n"
        "+def test_spinner_respects_reduced_motion():\n"
    )
    files = (
        prdetail.PrFile(path="src/dashboard/spinner.css", additions=12, deletions=9, patch=css_patch),
        prdetail.PrFile(path="tests/test_spinner.py", additions=36, deletions=8, patch=test_patch,
                        change_type="added"),
    )
    return prdetail.PullRequestDetail(
        summary=pr, body=body, author="ghackett", created_at=_iso(3 * 86400),
        base_ref="main", head_ref="fix/spinner-flake", base_oid="a" * 40, head_oid="b" * 40,
        head_repository="episode6/alpha-widgets", additions=48, deletions=17, changed_files=2,
        labels=("bug",), checks=checks, timeline=(review,), files=files, threads=(),
        viewer_is_author=True, stack=staged_stack(), stack_known=args.pr_stack,
    )


# --pr-stack: PR 214 in the middle of a stack, bottom first, and what the
# window's status cache says of each neighbour (the rail's marks).
STACK_PRS = (
    (212, "Extract the dashboard's animation tokens", "MERGED", None),
    (213, "Move the spinner onto the tokens", "OPEN", {"passed": 3, "failed": 0, "pending": 0}),
    (214, "Fix the flaky spinner animation on the dashboard", "OPEN", None),
    (215, "Add a reduced-motion variant of the spinner", "OPEN", {"passed": 1, "failed": 0, "pending": 2}),
    (216, "Document the dashboard's motion settings", "DRAFT", None),
)


def staged_stack() -> prstack.PrStack | None:
    if not args.pr_stack:
        return None
    entries = tuple(
        prstack.StackEntry(number=n, url=f"https://github.com/episode6/alpha-widgets/pull/{n}",
                           title=title, state=state)
        for n, title, state, _checks in STACK_PRS
    )
    hidden = 3 if args.pr_stack_hidden else 0
    return prstack.PrStack(number=211, base="main", entries=entries, size=len(entries) + hidden,
                           extension=args.pr_stack_actions, hidden_below=hidden)


def stage_stack_statuses() -> None:
    for n, title, state, checks in STACK_PRS:
        if checks is not None and n != 214:
            prstatus.absorb_entry(f"https://github.com/episode6/alpha-widgets/pull/{n}", {
                "state": state, "checks": checks, "title": title, "mergeable": "MERGEABLE",
            })


if args.scene == "pr-page":
    prdetail.fetch = staged_detail
    # The page asks the service (`pr.detail`), a process of its own since
    # the split: the staged reply goes in through the e2e stubs, applied
    # there under the debug flag, and the service is this tree's (a shim
    # ahead of an installed `collins-service` on PATH), not the system's.
    _stub_dir = tempfile.mkdtemp(prefix="collins-docs-stubs-")
    with open(os.path.join(_stub_dir, "stubs.json"), "w", encoding="utf-8") as fh:
        json.dump({"pr_detail": prdetail.detail_record(staged_detail(PR_URL))}, fh)
    with open(os.path.join(_stub_dir, "collins-service"), "w", encoding="utf-8") as fh:
        fh.write(f'#!/bin/sh\nexec "{sys.executable}" -m collins.service.main "$@"\n')
    os.chmod(os.path.join(_stub_dir, "collins-service"), 0o755)
    os.environ["PATH"] = _stub_dir + os.pathsep + os.environ["PATH"]
    os.environ["PYTHONPATH"] = args.repo_root + (
        os.pathsep + os.environ["PYTHONPATH"] if os.environ.get("PYTHONPATH") else ""
    )
    os.environ["COLLINS_DEBUG_API"] = "1"
    os.environ["COLLINS_E2E_STUBS"] = os.path.join(args.repo_root, "scripts", "e2e_stubs.py")
    os.environ["COLLINS_E2E_STUBS_DATA"] = os.path.join(_stub_dir, "stubs.json")

# The CLI launcher's usual place, under the scratch HOME: what the not-found
# ask prefills. The entry then reads it as ~/.local/bin/claude (see stage).
CLI_HOME_LAUNCHER = os.path.expanduser("~/.local/bin/claude")
if args.scene == "welcome":
    # The found state names the claude in use, the service's word
    # (remotecli); its lookup lands on the scratch shim, so say where a
    # real one usually is.
    remotecli.found_at = lambda: "~/.local/bin/claude"
if args.scene == "welcome-cli":
    # A launch whose service can't find claude: the dialog's blocking
    # state. The shim stays on PATH for everything else; the pre-fill and
    # the verdict are still the service's, judged under the scratch HOME.
    remotecli.missing = lambda: True
    remotecli.found_at = lambda: None
    os.makedirs(os.path.dirname(CLI_HOME_LAUNCHER), exist_ok=True)
    shutil.copy(os.path.join(os.path.dirname(os.environ["COLLINS_PROJECTS_DIR"]), "bin", "claude"),
                CLI_HOME_LAUNCHER)
    os.chmod(CLI_HOME_LAUNCHER, 0o755)

from collins.app import App  # noqa: E402
from collins.state import AppState  # noqa: E402

i18n.init(AppState().get_setting("language"))
if args.scene == "new-chat":
    trust.trust_dir(trust.trust_root(ALPHA))  # no trust dialog over the shot
app = App()
exit_code = 1
tries = 0


def open_tab(win, uuid: str):
    win.open_session(app.store.get_session(uuid))
    return win.tab_view.get_selected_page().get_child()


def selected_tab(win):
    return win.tab_view.get_selected_page().get_child()


def stage(win) -> list[tuple[int, callable]]:
    """Open what the scene needs now, and return the steps that follow —
    (delay-ms, callable) pairs run one after another before the shot. A
    tab needs a beat to settle before its panels can be asked for."""
    scene = args.scene
    if scene == "hero":
        open_tab(win, U1)
    elif scene == "quick-switcher":
        win._quick_switch()
        win._switcher._entry.set_text("exp")
    elif scene == "session-details":
        # The details dialog shows the raw cwd; swap in a presentable path
        # (matching the claude.json project key) for the screenshot.
        session = app.store.get_session(U1)
        object.__setattr__(session, "cwd", "/home/ghackett/dev/alpha-widgets")
        win.activate_action("win.session-details", GLib.Variant.new_string(U1))
    elif scene == "mcp-servers":
        dialogs.mcp_browser_dialog(win)
    elif scene == "preferences":
        win.activate_action("win.preferences")
    elif scene in ("preferences-service", "preferences-search"):
        # Preferences is two pages (This device, Service); the first is
        # the "preferences" scene. These open the dialog and show the
        # Service page, or type a search that has matches on both with the
        # tabs' counts (not docs shots: a PR's).
        win.activate_action("win.preferences")

        def second_view() -> None:
            dialog = win.get_visible_dialog()
            if scene == "preferences-service":
                dialog._view_stack.set_visible_child(dialog._service_page)
            else:
                dialog._search_entry.set_text("parent branch")

        return [(1200, second_view)]
    elif scene == "preferences-notify-command":
        # The Service page filtered to the Notifications group, the
        # command box holding `true` and Send test already clicked (a PR
        # shot: the caption reads Exit status 0).
        win.activate_action("win.preferences")

        def service_view() -> None:
            dialog = win.get_visible_dialog()
            dialog._view_stack.set_visible_child(dialog._service_page)
            dialog._search_entry.set_text("notification")

        def send_test() -> None:
            dialog = win.get_visible_dialog()
            row = dialog._group("notifications", "service").rows[0]
            row.set_text("true")
            dialog._notify_test_button.emit("clicked")

        return [(1200, service_view), (600, send_test)]
    elif scene == "preferences-notifications":
        # The dialog filtered to the Notifications group, the way the
        # sheet's Preferences… link opens it (not a docs shot: a PR's).
        win._show_preferences("notifications")
    elif scene == "terminal-panel":
        open_tab(win, U1).show_panel()
    elif scene == "new-chat":
        win._start_new_session(ALPHA)
        selected_tab(win).seed_new_chat_text(NEW_CHAT_TEXT)
    elif scene == "composer":
        tab = open_tab(win, U1)
        tab._agent_is_running = lambda: True  # the gate on opening it by button
        return [(1500, tab.open_composer), (700, lambda: tab._composer.set_text(COMPOSER_TEXT))]
    elif scene == "pr-page":
        tab = open_tab(win, U1)
        if args.pr_stack:
            stage_stack_statuses()
        steps = [(1500, lambda: tab.open_pr_page_url(PR_URL))]
        if args.pr_expand:
            steps.append((2000, lambda: tab._find_pr_page(PR_URL)._description_fold.set_expanded(True)))
        if args.pr_copy:
            # The copied pill shows for copylabel.FLASH_MS (1.2 s) and the
            # shot comes settle_ms after the last step: copy 600 ms ahead
            # of it (a source tree without CodeBlockView has no pill).
            def walk(widget):
                child = widget.get_first_child()
                while child is not None:
                    yield child
                    yield from walk(child)
                    child = child.get_next_sibling()

            def copy_first_code() -> bool:
                from collins import mdwidgets

                kind = getattr(mdwidgets, "CodeBlockView", None)
                page = tab._find_pr_page(PR_URL)
                code = next((w for w in walk(page) if kind is not None and isinstance(w, kind)), None)
                if code is not None:
                    code.copy()
                return GLib.SOURCE_REMOVE

            def arm_copy() -> None:
                GLib.timeout_add(max(0, args.settle_ms - 600), copy_first_code)

            steps.append((2000 if not args.pr_expand else 400, arm_copy))
        if args.pr_files:
            def files_view() -> None:
                page = tab._find_pr_page(PR_URL)
                page._stack.set_visible_child_name("files")

            def note() -> None:
                view = tab._find_pr_page(PR_URL).diff_view
                view.select_lines("src/dashboard/spinner.css", 0, 6, 11)
                view.add_note_at_cursor()
                view.set_note_editor_text(
                    "Does reduced-motion still stop this?\n"
                    "The old width animation was covered by the media query; transform isn't."
                )
                view.commit_note()
                view.select_lines("src/dashboard/spinner.css", 0, 3, 4)

            steps += [(2000, files_view), (600, note)]
        if args.pr_stack_actions:
            def open_node_popover() -> None:
                global popover_shot
                page = tab._find_pr_page(PR_URL)
                node = next(n for n in page._rail.nodes() if n.entry.number == 215)
                # The shim draws no input box, so the session reads as one
                # a prompt would not land in and "Rebase stack" as greyed:
                # shown as it is beside an agent at an empty prompt.
                tab.prompt_block = lambda: ""
                # The rail's own open_popover, without the grab: a grabbing
                # popup never maps under the headless shell.
                popover = page._stack_popover(node.entry, node.index)
                popover.set_parent(node)
                popover.set_position(Gtk.PositionType.RIGHT)
                popover.set_autohide(False)
                popover.popup()
                popover_shot = (node, popover, "right")

            def press_merge() -> None:
                global popover_shot
                _node, popover, _side = popover_shot
                popover_shot = None
                button = next(w for w in walk_widgets(popover)
                              if isinstance(w, Gtk.Button) and (w.get_label() or "").startswith("Merge up to"))
                button.emit("clicked")

            def open_header_menu() -> None:
                global popover_shot
                from collins import practions, prmenu

                # The bar's own _open_menu (rows from its alternates, as a
                # right-click builds them), without the grab.
                bar = tab._find_pr_page(PR_URL)._actions
                button = bar._buttons[practions.STACK_MERGE]
                popover = prmenu.new_popover(Gtk.PositionType.BOTTOM)
                popover.set_parent(button)
                popover.set_autohide(False)
                rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
                for action in bar._alternates:
                    row = prmenu.action_button(action)
                    row.connect("clicked", bar._on_alternate, popover, bar._pr, action, button)
                    rows.append(row)
                popover.set_child(rows)
                popover.popup()
                popover_shot = (button, popover)

            def press_archive() -> None:
                global popover_shot
                _button, popover = popover_shot
                popover_shot = None
                label = next(w for w in walk_widgets(popover)
                             if isinstance(w, Gtk.Label) and w.get_label() == "Merge stack and archive session")
                label.get_ancestor(Gtk.Button).emit("clicked")

            if args.pr_stack_menu:
                steps.append((2500, open_header_menu))
                if args.pr_stack_confirm:
                    steps.append((800, press_archive))
            else:
                steps.append((2500, open_node_popover))
                if args.pr_stack_confirm:
                    steps.append((800, press_merge))
        return steps
    elif scene == "editor-panel":
        tab = open_tab(win, U1)
        return [
            (1500, tab.show_editor),
            (500, lambda: tab._editor.open_file(os.path.join(ALPHA, "src/dashboard/spinner.css"))),
            # The status row prints the file's raw path; the scratch HOME
            # reads as ~ everywhere else in the shot, so make it so here too.
            (800, lambda: tab._editor._status_path.set_text(
                tab._editor._status_path.get_text().replace(os.path.expanduser("~"), "~", 1))),
        ]
    elif scene == "editor-preview":
        # A PR shot, not a docs one: a Markdown file under the footer's eye.
        tab = open_tab(win, U1)
        readme = os.path.join(ALPHA, "docs/spinner.md")

        def write_readme():
            os.makedirs(os.path.dirname(readme), exist_ok=True)
            with open(readme, "w") as fh:
                fh.write(PREVIEW_MD)

        return [
            (1500, tab.show_editor),
            (500, write_readme),
            (300, lambda: tab._editor.open_file(readme)),
            (800, lambda: tab._editor._preview_btn.set_active(True)),
            (800, lambda: tab._editor._status_path.set_text(
                tab._editor._status_path.get_text().replace(os.path.expanduser("~"), "~", 1))),
        ]
    elif scene == "editor-picker":
        # A PR shot, not a docs one: the editor with nothing opened — with
        # --set editor_width below editor_narrow_width, that's the narrow
        # pane's picker column on its own.
        tab = open_tab(win, U1)
        return [(1500, tab.show_editor)]
    elif scene == "attachments-panel":
        tab = open_tab(win, U1)
        return [(1500, lambda: tab.dock_attachments(focus=False))]
    elif scene == "git-page":
        tab = open_tab(win, U1)
        return [(1500, lambda: tab.open_git_page("unstaged", focus=False))]
    elif scene in ("git-page-commit", "git-page-commit-folded"):
        # PR shots: the page on the branch's first commit (the one with a
        # body), its commit card folded or brought out.
        tab = open_tab(win, U1)
        unfold = scene == "git-page-commit"

        def show_commit() -> None:
            tab.open_git_page({"show": "HEAD~1"}, focus=False)

        return [(1500, show_commit), (3000, lambda: tab.git_page.commit_card.set_folded(not unfold))]
    elif scene == "git-page-notes":
        from collins import diffnotes

        tab = open_tab(win, U1)

        def mark_up() -> None:
            page = tab.git_page
            page.add_notes([
                diffnotes.NoteSpec(
                    path="src/dashboard/spinner.css",
                    summary="Width no longer animates — transform only, so layout never runs mid-frame.",
                    rationale="This is what made the dashboard suite flake: the width keyframes forced a layout on every tick.",
                    author="Claude",
                    line=13,
                ),
            ])
            page.add_highlights([
                diffnotes.HighlightSpec(
                    path="src/dashboard/spinner.css", line=17, start=8, end=30, tone=diffnotes.TONE_INFO,
                ),
            ])
            page.reveal("src/dashboard/spinner.css", line=13, side="new", focus=False)

        return [(1500, lambda: tab.open_git_page("branch", focus=False)), (3000, mark_up)]
    elif scene == "git-page-gap-note":
        tab = open_tab(win, U1)
        path = "src/dashboard/spinner.css"
        state: dict = {}

        def expand() -> None:
            view = tab.git_page.diff_view
            rows = view.gap_rows(path)
            state["gap"] = rows[0][0] if rows else None
            if state["gap"]:
                view.expand_gap(path, state["gap"])

        def note() -> None:
            view = tab.git_page.diff_view
            address = state.get("gap")
            if not address:
                return
            view.add_gap_note(path, address, 1)
            view.set_note_editor_text(
                "Keep this selector as is\nThe dashboard theme overrides it; a rename here breaks the override."
            )
            view.commit_note()
            tab.git_page.reveal(path, hunk=0, focus=False)

        return [(1500, lambda: tab.open_git_page("branch", focus=False)), (3000, expand), (1500, note)]
    elif scene == "connect-dialog":
        win.activate_action("win.connect-to")

        def fill_form() -> None:
            dialog = win.get_visible_dialog()
            # Nothing of this machine's login or hostname in frame.
            dialog.name_row.set_text("workstation")
            dialog.target_row.set_text("collins@workstation.example.net")
            dialog.advanced_row.set_expanded(True)

        return [(800, fill_form)]
    elif scene == "server-switcher":
        open_tab(win, U1)

        def drop_down() -> None:
            global popover_shot
            button = win.sidebar._server_btn
            # Fill the menu the way a click does, then pop it without a
            # grab: a grabbing popup never maps under the headless shell.
            button.popup()
            popover = button.get_popover()
            popover.popdown()
            popover.set_autohide(False)
            popover.popup()
            popover_shot = (button, popover)

        return [(1500, drop_down)]
    elif scene == "path-picker":
        from collins import pathpicker

        picker = pathpicker.pick_folder(
            win, "~/dev", lambda _path: None, title="Choose project directory",
        )

        def tilde_path() -> None:
            # The listing landed and the entry shows the service's answer,
            # the scratch HOME's absolute path. The quiet setter puts the
            # typed form back without a relist: nothing rewrites it, so the
            # rows stay and the entry reads ~/dev/ as it would for a person.
            picker._set_text("~/dev/")

        return [(1500, tilde_path)]
    elif scene == "sized-for":
        # The check_two_clients.py recipe: a bare second link on another
        # device attaches to the tab's pty and takes the size with a focus
        # event, so the tab is pinned to its grid under the banner.
        from collins.api import server as api_server
        from collins.api.client import SocketLink

        tab = open_tab(win, U1)
        keep: list = []

        def attach_second() -> None:
            view = tab._view
            app_id = os.environ["COLLINS_APP_ID"]
            link = SocketLink(api_server.socket_path(app_id), app_id=app_id, device="workstation")
            link.connect()
            client = link.pty_client(lambda p, d, f: None, lambda e: None, device="workstation")
            # Narrower than the tab's own grid and as tall: the pinned tab
            # shows empty space to the right of the terminal.
            cols, rows = view._last_grid
            client.request({"t": "attach", "pty": view.pty, "cols": cols - 14, "rows": rows})
            client.send_event({"t": "focus", "pty": view.pty, "focused": True})
            keep.extend([link, client])

        return [(3000, attach_second)]
    elif scene == "notifications":
        open_tab(win, U1)
        return [(1500, stage_notifications), (300, lambda: win.notify_bell.button.set_active(True))]
    elif scene == "notification-card":
        open_tab(win, U1)
        return [(1500, stage_notifications), (300, stage_cards)]
    elif scene == "welcome-cli":
        # The dialog is up already (do_activate presented it); the prefilled
        # path is the scratch HOME's absolute one, which reads as ~ here.
        def tilde_path() -> None:
            dialog = win.get_visible_dialog()
            entry = next(w for w in _walk(dialog) if isinstance(w, Adw.EntryRow))
            entry.set_text("~/.local/bin/claude")
            entry.set_position(-1)

        return [(500, tilde_path)]
    return []


def stage_notifications() -> None:
    """A morning's worth of rows, through the center rather than the wires
    that will feed it: two messages, a bell that rang three times, a finished
    run (a session flagged unread, which the app turns into the synthetic
    row), and two read rows under Earlier. Times are staged too, so the
    ages read as a spread rather than "just now" six times over."""
    center = app.notification_center
    store = app.store
    now = time.time()
    center.clear()  # the staged tree is shared: a scene shot before this one left its rows

    def row(kind, session, body, age, read=False, count=1):
        item = store.get_item(session)
        n = notifycenter.Notification(
            id=uuid.uuid4().hex, session_id=session,
            title=item.display_name, project=item.session.project_name,
            kind=kind, body=body, when=now - age, read=read, count=count,
        )
        center.post(n)
        return n

    # Oldest first: the center keeps what it is handed newest-on-top only
    # by insertion, and a read row posted last would sit above the unread.
    row(notifycenter.KIND_MESSAGE, STAGED[5],
        "Refreshed all 14 screenshots; two changed visibly (preferences, composer).",
        30 * 3600, read=True)
    row(notifycenter.KIND_MESSAGE, STAGED[3],
        "Profiling done: p95 latency is down 31% with the LRU route cache. Numbers are in the terminal.",
        2 * 3600, read=True)
    row(notifycenter.KIND_BELL, STAGED[2], "Rang the bell", 12, count=3)
    row(notifycenter.KIND_MESSAGE, STAGED[1],
        "Ready to review: the theme switch now persists across restarts. Open a PR for it?", 5)
    store.set_unread(STAGED[4], True)  # the finished run: a green row, in the app's own way
    win = app.get_active_window()
    win.notify_sheet.refresh()


def stage_cards() -> None:
    """The two newest unread rows as cards — the bell first, so the message
    lands on top as the newest — with their auto-hide clocks stopped, so
    the shot's settle time can't outlast them."""
    win = app.get_active_window()
    unread = [r for r in app.notification_center.rows()
              if not r.read and r.kind != notifycenter.KIND_FINISHED]
    for row in reversed(unread[:2]):
        card = win.notify_cards.show(row)
        GLib.idle_add(card.pause, priority=GLib.PRIORITY_DEFAULT + 1)


def _walk(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        yield from _walk(child)
        child = child.get_next_sibling()


def walk_widgets(widget):
    child = widget.get_first_child()
    while child is not None:
        yield child
        yield from walk_widgets(child)
        child = child.get_next_sibling()


# (anchor, popover) when the scene leaves a popover open: a popover is its
# own Gtk.Native, which the window's render does not include, so capture()
# renders it apart and pastes it under its anchor. A third item, "right",
# is for a popover that opens to the right of its anchor instead.
popover_shot = None


def _render(widget, w: int, h: int):
    paintable = Gtk.WidgetPaintable.new(widget)
    snapshot = Gtk.Snapshot()
    paintable.snapshot(snapshot, w, h)
    node = snapshot.to_node()
    renderer = widget.get_native().get_renderer()
    return renderer.render_texture(node, Graphene.Rect().init(0, 0, w, h))


def _paste_popover(win, texture):
    from gi.repository import Gdk, GdkPixbuf

    anchor, popover, *side = popover_shot
    if not popover.get_mapped():
        raise RuntimeError("the scene's popover never mapped")
    pw, ph = popover.get_width(), popover.get_height()
    top = Gdk.pixbuf_get_from_texture(_render(popover, pw, ph))
    bottom = Gdk.pixbuf_get_from_texture(texture)
    _ok, bounds = anchor.compute_bounds(win)
    # The position is assumed, not read (a popover's surface position is
    # the compositor's): a bottom-pointing popover centred under its
    # anchor, its own box carrying the shadow margin and the arrow above
    # the menu, or with "right" one beside its anchor, centred on it. A
    # popover GTK flips or slides would be pasted where it is not.
    if side == ["right"]:
        x = int(bounds.origin.x + bounds.size.width)
        y = max(0, int(bounds.origin.y + bounds.size.height / 2 - ph / 2))
    else:
        x = int(bounds.origin.x + bounds.size.width / 2 - pw / 2)
        y = int(bounds.origin.y + bounds.size.height)
    x = max(0, min(x, bottom.get_width() - pw))
    w = min(pw, bottom.get_width() - x)
    h = min(ph, bottom.get_height() - y)
    if w <= 0 or h <= 0:
        raise RuntimeError("the scene's popover falls outside the window")
    top.composite(bottom, x, y, w, h, x, y, 1, 1, GdkPixbuf.InterpType.NEAREST, 255)
    return Gdk.Texture.new_for_pixbuf(bottom)


def capture() -> bool:
    global exit_code
    win = app.get_active_window()
    try:
        w, h = win.get_width(), win.get_height()
        texture = _render(win, w, h)
        if popover_shot is not None:
            texture = _paste_popover(win, texture)
        texture.save_to_png(args.out_png)
        print(f"saved {args.out_png} ({w}x{h})")
        exit_code = 0
    except Exception as exc:  # noqa: BLE001
        print(f"capture failed: {exc}", file=sys.stderr)
    app.quit()
    return GLib.SOURCE_REMOVE


def run_steps(steps: list) -> None:
    if not steps:
        GLib.timeout_add(args.settle_ms, capture)
        return
    delay, fn = steps[0]

    def step() -> bool:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            print(f"scene step failed: {exc}", file=sys.stderr)
            app.quit()
            return GLib.SOURCE_REMOVE
        run_steps(steps[1:])
        return GLib.SOURCE_REMOVE

    GLib.timeout_add(delay, step)


def prepare() -> bool:
    global tries
    tries += 1
    win = app.get_active_window()
    ready = win is not None and all(app.store.get_session(u) for u in STAGED)
    if not ready:
        if tries > 40:
            print("timed out waiting for the window/sessions", file=sys.stderr)
            app.quit()
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE
    try:
        steps = stage(win)
    except Exception as exc:  # noqa: BLE001
        print(f"scene staging failed: {exc}", file=sys.stderr)
        app.quit()
        return GLib.SOURCE_REMOVE
    run_steps(steps)
    return GLib.SOURCE_REMOVE


GLib.timeout_add(250, prepare)
app.run([])
sys.exit(exit_code)
