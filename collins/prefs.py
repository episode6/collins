# Modified from the original agent-session-manager
# (https://github.com/r4nd3l/agent-session-manager, GPL-3.0) in the ghackett
# fork. Last modified: 2026-12-29. Full change history: git log for this file.

"""Preferences dialog: terminal font, scrollback, color scheme."""

from __future__ import annotations

import shlex
import subprocess
import sys
import threading
from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk, Pango  # noqa: E402

from . import (  # noqa: E402
    apilink,
    apppicker,
    autodelete,
    choosers,
    clisetup,
    clonerepo,
    editor,
    footerapps,
    mcptools,
    notifycenter,
    notifysound,
    prefslayout,
    prefssearch,
    reachroutes,
    reachstatus,
    remotecli,
    remotenotify,
    sandboxgrants,
    sandboxplan,
    sandboxstatus,
    sessionenv,
    statusicon,
    tokensettings,
    updatecheck,
    webauth,
    websettings,
    welcome,
)
from .api import protocol
from .api.protocol import RequestRefused
from .caffeine import DURATION_KEYS, INDEFINITE, duration_label, grace_seconds
from .formatting import display_path
from .i18n import LANGUAGES, N_, _, ngettext
from .state import DEFAULT_SETTINGS, SERVICE_SETTINGS, AppState
from .themes import DEFAULT_THEME, THEME_NAMES, get_theme


def _hex_rgb(hex6: str) -> tuple[float, float, float]:
    return tuple(int(hex6[i : i + 2], 16) / 255 for i in (0, 2, 4))


def _draw_swatch(_area, cr, width: int, height: int, name: str) -> None:
    theme = get_theme(name)
    if theme is None:  # "Default" — neutral placeholder
        cr.set_source_rgb(0.55, 0.55, 0.55)
        cr.rectangle(0, 0, width, height)
        cr.fill()
        return
    r, g, b = _hex_rgb(theme["bg"])
    cr.set_source_rgb(r, g, b)
    cr.rectangle(0, 0, width, height)
    cr.fill()
    # foreground swatch, then the six accent colours (red…cyan)
    r, g, b = _hex_rgb(theme["fg"])
    cr.set_source_rgb(r, g, b)
    cr.rectangle(6, 4, 10, height - 8)
    cr.fill()
    sw, gap = 13, 3
    x = width - len([1, 2, 3, 4, 5, 6]) * (sw + gap)
    for i in (1, 2, 3, 4, 5, 6):
        r, g, b = _hex_rgb(theme["palette"][i])
        cr.set_source_rgb(r, g, b)
        cr.rectangle(x, 4, sw, height - 8)
        cr.fill()
        x += sw + gap


def _theme_swatch(name: str) -> Gtk.DrawingArea:
    area = Gtk.DrawingArea()
    area.set_content_width(130)
    area.set_content_height(22)
    area.set_valign(Gtk.Align.CENTER)
    area.set_draw_func(_draw_swatch, name)
    return area

_SCHEMES = [
    ("system", N_("Follow system"), Adw.ColorScheme.DEFAULT),
    ("light", N_("Light"), Adw.ColorScheme.FORCE_LIGHT),
    ("dark", N_("Dark"), Adw.ColorScheme.FORCE_DARK),
]

# The in-app notification card's own light/dark (notifycenter.CARD_SCHEMES,
# in the drop-down's order): the app's, or pinned either way.
_CARD_SCHEMES = [
    (notifycenter.CARD_SCHEME_APP, N_("Follow app")),
    (notifycenter.CARD_SCHEME_LIGHT, N_("Light")),
    (notifycenter.CARD_SCHEME_DARK, N_("Dark")),
]

_REACH_NEW_SUBTITLE = N_("Nothing is lent until you tick Network on a session")

# Archiving or trashing a running session stops it either way; the setting is
# whether a working one is asked about first. "exit" is the word an older
# window knows for asking nothing.
_RUNNING_BEHAVIORS = [
    ("ask", N_("Ask")),
    ("exit", N_("Never Ask")),
]

# Quitting has its own answers (split-service spec §3.21, D30): leave every
# session running in the Collins service (detach, the default), ask, stop
# them first (exit: the dialog's "Stop Sessions and Quit"), or keep every
# session exactly as it is and just hide the window (the
# dialog's "Keep Running (Hide Window)"). Short labels: a ComboRow's value
# label ellipsizes past ~130px.
_QUIT_BEHAVIORS = [
    ("detach", N_("Leave Running")),
    ("ask", N_("Ask")),
    ("exit", N_("Stop Sessions")),
    ("hide", N_("Hide Window")),
]

# What archiving does with a session's git worktree once the session has
# stopped (see MainWindow._settle_archived_worktree).
_WORKTREE_BEHAVIORS = [
    ("ask", N_("Ask")),
    ("always", N_("Always Trash")),
    ("never", N_("Never Trash")),
]

# The git page's Layout row: the diff view's layouts in
# prefslayout.GIT_LAYOUTS' order, labelled here so the labels are the
# dialog's to translate.
_GIT_LAYOUT_LABELS = {
    "auto": N_("Automatic"),
    "split": N_("Split"),
    "stack": N_("Stacked"),
}
_GIT_LAYOUTS = [(value, _GIT_LAYOUT_LABELS.get(value, label)) for value, label in prefslayout.GIT_LAYOUTS]

# How long the Git group's entry row waits after the last keystroke before
# keeping what the box holds (see _save_git_word): a parent branch is saved
# once per name typed, not once per letter, since a prefix that happens to
# name a branch ("main" on the way to "main-old") would reload every branch
# diff against it. Enter, leaving the row and closing the dialog save at
# once.
_GIT_ENTRY_SETTLE_MS = 600
# How long the web interface's port keeps still before it is saved: each one
# saved is a listener closed and another bound, and + is held to get to one.
_WEB_PORT_SETTLE_MS = 600


def _git_branch_ok(text: str) -> bool:
    """Whether *text* can stand as a branch name to look up: empty
    (automatic), or one word that is neither a flag nor a range."""
    return not text or (
        not text.startswith("-") and ".." not in text and not any(c.isspace() for c in text)
    )


# The search keywords for the Token use group's rows (tokensettings builds
# the rows; search is this dialog's business), by prefslayout.TOKEN_USE_ROWS
# key. The model pickers' tier names are what people type when they want a
# model; "auto-generate", "titles" and "off" are the switch the title
# picker's None item replaced, for anyone looking for it by its old name.
_TOKEN_ROW_TERMS = {
    "title_model": (N_("None"), "haiku", "sonnet", "opus", "auto-generate", "titles", "off"),
    "icon_model": (N_("None"), "haiku", "sonnet", "opus"),
    "auto_renew_login": ("token", "oauth", "regenerate", "refresh", "expired", "login"),
    "resume_interrupted_sessions": (
        "crash", "reboot", "restart", "resume", "interrupted", "power", "continue", "unattended",
    ),
    "model_list": (N_("Refresh"), "models api"),
}

# And for the web interface's rows that write no setting (websettings.WebRows),
# in their order.
_WEB_ROW_TERMS = (
    ("fingerprint", "sha256", "url", "listening", "problem"),
    ("qr", "code", "device", "login"),
    ("device", "devices", "revoke", "unpair", "forget"),
    ("tls", "https", "expiry", "fingerprint"),
)


def apply_color_scheme(value: str) -> None:
    for key, _label, scheme in _SCHEMES:
        if key == value:
            Adw.StyleManager.get_default().set_color_scheme(scheme)
            return


# -- search ------------------------------------------------------------------
#
# GTK hands out no way to walk a preferences group's rows or a page's groups
# back out again, so the two containers below remember what was put into them.
# Everything the search bar hides is hidden through these lists.


class _SearchableGroup(Adw.PreferencesGroup):
    """A preferences group that remembers the rows added to it."""

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.rows: list[Gtk.Widget] = []
        self.family: str | None = None  # what the service has to serve for it
        self.absent = False  # and does not, since the last hello

    def add(self, row: Gtk.Widget, *settings: str) -> None:
        """Add *row*, which writes *settings* (the keys of `state.DEFAULT_SETTINGS`
        it saves; none for a row that writes nothing). The tag is what a mixed
        group routes by (`_SplitGroup`) and what check_token_use_prefs.py holds
        the dialog's rows to `prefslayout.GROUP_SETTINGS` with."""
        super().add(row)
        row.settings = settings
        self.rows.append(row)

    def remove(self, row: Gtk.Widget) -> None:
        super().remove(row)
        if row in self.rows:
            self.rows.remove(row)


class _SplitGroup:
    """One of the mixed groups (`prefslayout.GROUP_SIDES`) while it is
    built: two `_SearchableGroup`s of one title, `.device` for This device's
    page and `.service` for the Service page. `add(row, *settings)` puts a
    row on the half of its first setting's side, so the builders keep adding
    rows in the group's order and know nothing of the pages."""

    def __init__(self, **kwargs) -> None:
        self.device = _SearchableGroup(**kwargs)
        self.service = _SearchableGroup(**kwargs)

    def add(self, row: Gtk.Widget, *settings: str) -> None:
        if not settings:
            raise ValueError("a row in a mixed group has to name the settings it writes")
        sides = {key in SERVICE_SETTINGS for key in settings}
        if len(sides) != 1:
            raise ValueError(f"a row writing {settings} is on both sides of the split")
        (self.service if sides.pop() else self.device).add(row, *settings)

    @property
    def search_terms(self) -> str:
        return getattr(self.device, "search_terms", "")

    @search_terms.setter
    def search_terms(self, value: str) -> None:
        self.device.search_terms = value
        self.service.search_terms = value


class _SearchablePage(Adw.PreferencesPage):
    """A preferences page that remembers the groups added to it."""

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.groups: list[_SearchableGroup] = []

    def add(self, group: _SearchableGroup) -> None:
        super().add(group)
        self.groups.append(group)


def _searchable(widget: Gtk.Widget, *terms: str) -> Gtk.Widget:
    """Give *widget* extra words to match, beyond its own title and subtitle.

    The options folded away inside an expander or a dropdown — "Dracula",
    "Magyar", "Detach Session" — are exactly what someone searches for,
    and none of them are in the row's own text. The same goes for a group
    whose only control sits in its header suffix: "Add application…" is on a
    button beside the Footer apps heading, not in any row.
    """
    widget.search_terms = " ".join(terms)
    return widget


def _row_text(row: Gtk.Widget) -> str:
    get_subtitle = getattr(row, "get_subtitle", None)
    return " ".join(
        (
            row.get_title() or "",
            (get_subtitle() or "") if get_subtitle is not None else "",
            getattr(row, "search_terms", ""),
        )
    )


def _group_text(group: _SearchableGroup) -> str:
    return " ".join(
        (
            group.get_title() or "",
            group.get_description() or "",
            getattr(group, "search_terms", ""),
        )
    )


class PreferencesDialog(Adw.Dialog):
    """on_change() is called after any setting is saved, so the window can
    push the new settings into open terminal tabs.

    An Adw.Dialog wrapping the page by hand rather than an
    Adw.PreferencesDialog: the search bar has to stay pinned above the
    settings while they scroll, which takes a toolbar of our own. Adwaita's
    built-in preferences search hides behind a header button and answers on a
    separate results page, and it matches neither group titles ("Terminal")
    nor the options inside an expander ("Dracula").
    """

    def __init__(self, state: AppState, on_change: Callable[[], None]) -> None:
        # A fixed size, unlike Adw.PreferencesDialog's grow-to-fit-the-page:
        # the dialog has to hold still while filtering empties it out, or it
        # would resize under the pointer on every keystroke. Small windows
        # still clamp it down.
        super().__init__(title=_("Preferences"), content_width=640, content_height=700)
        self._state = state
        self._on_change = on_change

        self._search_entry = Gtk.SearchEntry(placeholder_text=_("Search settings…"), hexpand=True)
        # A name of its own for screen readers: placeholder text is announced
        # unreliably at best, and it is gone the moment anyone types.
        self._search_entry.update_property(
            [Gtk.AccessibleProperty.LABEL], [_("Search settings")]
        )
        self._search_entry.connect("search-changed", self._on_search_changed)
        self._search_entry.connect("stop-search", self._on_search_stopped)

        # Two pages (PR-3.3, D61): the settings this device keeps and the
        # ones the Collins service keeps, behind a switcher in the header.
        # A mixed group (prefslayout.GROUP_SIDES) is two groups of one title,
        # one on each page.
        host = apilink.service_host()
        self._device_page = _SearchablePage(title=_("This device"), icon_name="computer-symbolic")
        self._service_page = _SearchablePage(
            title=_("Service"),
            icon_name="network-server-symbolic",
            description=(
                # The page's description is Pango markup, and the hello's
                # host is the service's word (a remote machine's): escaped.
                _("The Collins service on {host}").format(host=GLib.markup_escape_text(host))
                if host
                else _("The Collins service")
            )
            + self._implementation_line(),
        )
        self._pages = (self._device_page, self._service_page)
        self._groups: dict[tuple[str, str], _SearchableGroup] = {}

        # The groups, in the order prefslayout promises them — a loop over
        # data rather than a run of page.add calls, so the order is one the
        # unit suite can hold the page to (the Token use group directly under
        # General, above all).
        builders = {
            "cli": self._build_cli_group,
            "general": self._build_general_group,
            "token_use": self._build_token_use_group,
            "mcp_tools": self._build_mcp_tools_group,
            "sessions": self._build_sessions_group,
            "sandbox": self._build_sandbox_group,
            "notifications": self._build_notifications_group,
            "composer": self._build_composer_group,
            "terminal": self._build_terminal_group,
            "footer_apps": self._build_footer_apps_group,
            "client_access": self._build_client_access_group,
            "pull_requests": self._build_pr_group,
            "git": self._build_git_group,
            "web": self._build_web_group,
            "caffeine": self._build_caffeine_group,
            "editor": self._build_editor_group,
        }
        for name in prefslayout.GROUPS:
            if name in prefslayout.GROUP_FAMILIES and not apilink.has(prefslayout.GROUP_FAMILIES[name]):
                continue  # no such surface on this service (D5): hidden, not disabled
            built = builders[name](state)
            if isinstance(built, _SplitGroup) != (prefslayout.GROUP_SIDES[name] == "mixed"):
                raise ValueError(f"the {name} group is built as the wrong kind for its side")
            halves = (
                (("device", built.device), ("service", built.service))
                if isinstance(built, _SplitGroup)
                else ((prefslayout.GROUP_SIDES[name], built),)
            )
            for side, group in halves:
                group.family = prefslayout.GROUP_FAMILIES.get(name)
                (self._device_page if side == "device" else self._service_page).add(group)
                self._groups[(name, side)] = group

        self._no_results = Adw.StatusPage(
            icon_name="system-search-symbolic",
            title=_("No settings found"),
            description=_("Try a different search."),
        )
        # Not homogeneous: the placeholder is free to be smaller than the
        # settings, which would otherwise widen the dialog to fit it.
        self._stack = Gtk.Stack(hhomogeneous=False, vhomogeneous=False)
        self._view_stack = Adw.ViewStack()
        self._device_vsp = self._view_stack.add_titled_with_icon(
            self._device_page, "device", _("This device"), "computer-symbolic"
        )
        self._service_vsp = self._view_stack.add_titled_with_icon(
            self._service_page, "service", _("Service"), "network-server-symbolic"
        )
        self._stack.add_named(self._view_stack, "settings")
        self._stack.add_named(self._no_results, "no-results")

        # The box lines up with the setting rows rather than running the full
        # width of the dialog. Reproducing that inset takes the same clamp the
        # page uses, not a fixed margin: Adw.Clamp eases the gap open between
        # its tightening threshold and its maximum, so the rows sit 12px in at
        # 360px wide and 54px in at 640px. Same two numbers, same 12px margin
        # on the clamped child, and the two agree at every width.
        self._search_entry.set_margin_start(12)
        self._search_entry.set_margin_end(12)
        self._search_entry.set_margin_top(6)
        self._search_entry.set_margin_bottom(6)
        search_bar = Adw.Clamp(
            child=self._search_entry, maximum_size=600, tightening_threshold=400
        )

        toolbar_view = Adw.ToolbarView(content=self._stack)
        header = Adw.HeaderBar()
        header.set_title_widget(
            Adw.ViewSwitcher(stack=self._view_stack, policy=Adw.ViewSwitcherPolicy.WIDE)
        )
        toolbar_view.add_top_bar(header)
        toolbar_view.add_top_bar(search_bar)
        # Preferences opens ready to type into: the box is named as the
        # focus, because the view switcher's buttons come first in the focus
        # chain now and Adw.Dialog would hand one of them the focus.
        # _on_search_stopped keeps Escape closing anyway.
        self.set_child(toolbar_view)
        self.set_focus(self._search_entry)

    @staticmethod
    def _implementation_line() -> str:
        """The server's name under the host (D2: shown, and nothing gated on
        it). The hello's word, so escaped as the host is."""
        name = apilink.implementation()
        if not name:
            return ""
        return "\n" + _("Served by {name}").format(name=GLib.markup_escape_text(name))

    def _build_cli_group(self, state: AppState) -> _SearchableGroup:
        # Above everything on the Service page, under no heading: the CLI is
        # the tool the app is about, and the row that answers "which claude
        # is Collins running?" shouldn't take scrolling — or a category — to
        # find. It runs where the service runs, so it heads that page.
        cli_group = _SearchableGroup()
        self._build_cli_rows(state, cli_group)
        return cli_group

    def _build_general_group(self, state: AppState) -> _SplitGroup:
        # General: what Collins looks like and what the sidebar shows.
        general_group = _SplitGroup(title=_("General"))
        current_lang = state.get_setting("language") or ""
        self._initial_lang = current_lang
        current_label = next(
            (label for code, label in LANGUAGES if code == current_lang), LANGUAGES[0][1]
        )
        # Restart now rides the row as a suffix, shown once the choice
        # differs from the language this run started in.
        self._restart_btn = Gtk.Button(label=_("Restart now"), valign=Gtk.Align.CENTER)
        self._restart_btn.add_css_class("suggested-action")
        self._restart_btn.set_visible(False)
        self._restart_btn.connect("clicked", self._on_restart)
        self._lang_expander = Adw.ExpanderRow(title=_("Language"), subtitle=current_label)
        self._lang_expander.add_suffix(self._restart_btn)
        lang_radio_group = None
        for code, label in LANGUAGES:
            row = Adw.ActionRow(title=label)
            radio = Gtk.CheckButton()
            if lang_radio_group is None:
                lang_radio_group = radio
            else:
                radio.set_group(lang_radio_group)
            radio.set_active(code == current_lang)
            radio.connect("toggled", self._on_language_radio, code, label)
            row.add_prefix(radio)
            row.set_activatable_widget(radio)
            self._lang_expander.add_row(row)
        general_group.add(
            _searchable(
                self._lang_expander, _("Restart now"), *(label for _c, label in LANGUAGES)
            ),
            "language",
        )
        scheme_row = Adw.ComboRow(title=_("Dark / Light Mode"))
        scheme_labels = [_(label) for _k, label, _s in _SCHEMES]
        scheme_row.set_model(Gtk.StringList.new(scheme_labels))
        current_scheme = state.get_setting("color_scheme") or "system"
        scheme_row.set_selected(
            next((i for i, (k, _l, _s) in enumerate(_SCHEMES) if k == current_scheme), 0)
        )
        scheme_row.connect("notify::selected", self._on_scheme_changed)
        general_group.add(_searchable(scheme_row, *scheme_labels), "color_scheme")
        self._build_status_icon_row(state, general_group)
        self._tab_drag_row = Adw.SwitchRow(
            title=_("Tab drag handles"),
            subtitle=_(
                "Drag any panel tab by its handle to move, reorder, or "
                "split it. Relies on GTK internals — turn off to fall back "
                "to plain tab dragging plus a drag grip on each panel"
            ),
        )
        self._tab_drag_row.set_active(bool(state.get_setting("panel_tab_drag_handles")))
        self._tab_drag_row.connect("notify::active", self._on_tab_drag_changed)
        general_group.add(self._tab_drag_row, "panel_tab_drag_handles")
        self._folder_path_row = Adw.SwitchRow(
            title=_("Show folder paths in sidebar"),
        )
        self._folder_path_row.set_active(bool(state.get_setting("show_folder_path")))
        self._folder_path_row.connect("notify::active", self._on_folder_path_changed)
        general_group.add(self._folder_path_row, "show_folder_path")
        icon_size_row = Adw.SpinRow.new_with_range(16, 32, 2)
        icon_size_row.set_title(_("Project icon size"))
        icon_size_row.set_subtitle(_("Size of the project and folder icons in the sidebar"))
        icon_size_row.set_value(int(state.get_setting("project_icon_size") or 16))
        icon_size_row.connect("notify::value", self._on_icon_size_changed)
        general_group.add(icon_size_row, "project_icon_size")
        if apilink.has(protocol.CAP_JOBS):  # a clone is a job (D5)
            self._build_clone_directory_row(state, general_group)
        self._usage_panel_row = Adw.SwitchRow(
            title=_("Show Claude usage"),
            subtitle=_("Show subscription usage limits below the session list"),
        )
        self._usage_panel_row.set_active(bool(state.get_setting("show_usage_panel")))
        self._usage_panel_row.connect("notify::active", self._on_usage_panel_changed)
        if apilink.has(protocol.CAP_USAGE):  # no panel to show on a service without it (D5)
            general_group.add(self._usage_panel_row, "show_usage_panel")
        self._update_check_row = Adw.SwitchRow(
            title=_("Check for updates"),
            subtitle=_(
                "Ask GitHub once a day whether a newer Collins is out, and "
                "notify you when one is. Through your gh login, or anonymously"
            ),
        )
        self._update_check_row.set_active(bool(state.get_setting(updatecheck.SETTING)))
        self._update_check_row.connect("notify::active", self._on_update_check_changed)
        general_group.add(
            _searchable(self._update_check_row, "update", "upgrade", "version", "release", "github"),
            updatecheck.SETTING,
        )
        return general_group

    def _build_clone_directory_row(self, state: AppState, group: _SearchableGroup | _SplitGroup) -> None:
        """Where Add project → Clone repository starts its "Clone into"
        field (clone_directory). The path is the subtitle; the folder button
        picks another, and the reset button — shown only once one was
        picked — goes back to the home folder."""
        self._clone_dir_row = Adw.ActionRow(title=_("Clone repositories into"))
        browse = Gtk.Button(
            icon_name="folder-open-symbolic",
            valign=Gtk.Align.CENTER,
            tooltip_text=_("Choose the folder new clones go in"),
        )
        browse.add_css_class("flat")
        browse.connect("clicked", lambda *_: self._browse_clone_directory())
        self._clone_dir_reset = Gtk.Button(
            icon_name="edit-undo-symbolic",
            valign=Gtk.Align.CENTER,
            tooltip_text=_("Use the home folder"),
        )
        self._clone_dir_reset.add_css_class("flat")
        self._clone_dir_reset.connect("clicked", lambda *_: self._set_clone_directory("~"))
        self._clone_dir_row.add_suffix(self._clone_dir_reset)
        self._clone_dir_row.add_suffix(browse)
        self._refresh_clone_directory_row(state.get_setting("clone_directory"))
        group.add(
            _searchable(
                self._clone_dir_row, "clone", "git", "repository", "folder", "directory", "add project"
            ),
            "clone_directory",
        )

    def _refresh_clone_directory_row(self, value) -> None:
        shown = display_path(clonerepo.parent_directory(value))
        self._clone_dir_row.set_subtitle(
            _("Add project → Clone repository starts in {folder}").format(folder=shown)
        )
        self._clone_dir_reset.set_visible(shown != "~")

    def _set_clone_directory(self, value: str) -> None:
        self._state.set_setting("clone_directory", value)
        self._refresh_clone_directory_row(value)
        self._on_change()

    def _browse_clone_directory(self) -> None:
        # Stored "~/…" under home, so a synced state.json means the same
        # folder on a machine with a different user name. The chooser is
        # the desktop's for a `local` client, the path picker otherwise
        # (§3.11, PR-3.2).
        choosers.choose_folder(
            self,
            _("Choose the folder new clones go in"),
            clonerepo.parent_directory(self._state.get_setting("clone_directory")),
            lambda path: self._set_clone_directory(display_path(path)),
        )

    def _build_token_use_group(self, state: AppState) -> _SearchableGroup:
        """The settings that spend the user's Claude quota, together and
        directly under General (see prefslayout). The rows are
        tokensettings' — built there so a first-launch dialog can show the
        same ones — and only the search keywords are added here."""
        group = _SearchableGroup(
            title=_(tokensettings.TITLE), description=_(tokensettings.DESCRIPTION)
        )
        _searchable(group, *tokensettings.SEARCH_TERMS)
        rows = tokensettings.build_token_rows(state, self._on_change)
        for key, row in zip(prefslayout.TOKEN_USE_ROWS, rows, strict=True):
            # The N_-marked terms ("None", "Refresh") are what the row shows,
            # so they match in the user's language; the rest are English
            # keywords gettext hands back untouched.
            # The Model list row writes nothing; the others their setting.
            group.add(
                _searchable(row, *(_(term) for term in _TOKEN_ROW_TERMS[key])),
                *(() if key == "model_list" else (key,)),
            )
        return group

    def _build_mcp_tools_group(self, state: AppState) -> _SearchableGroup:
        """The on/off switch for each tool Collins offers a session — the
        rows are tokensettings.build_mcp_rows', by tool name."""
        group = _SearchableGroup(
            title=_(tokensettings.MCP_TITLE), description=_(tokensettings.MCP_DESCRIPTION)
        )
        self._mcp_tool_rows = tokensettings.build_mcp_rows(state, self._on_change)
        for name, row in self._mcp_tool_rows.items():
            # The tool's name is in the subtitle already; "session tools" is
            # what the group used to be called.
            group.add(_searchable(row, "session tools", name), mcptools.tool_setting_key(name))
        self._redirect_browser_row = Adw.SwitchRow(
            title=_("Open shells' web pages here"),
            subtitle=_(
                "Pages that programs in a session or its panel shells open "
                "(xdg-open, $BROWSER) go to this window's browser through "
                "open_in_browser. Applies to shells opened after a change"
            ),
        )
        self._redirect_browser_row.set_active(bool(state.get_setting("redirect_browser_opens")))
        self._redirect_browser_row.connect("notify::active", self._on_redirect_browser_changed)
        group.add(
            _searchable(self._redirect_browser_row, "browser", "xdg-open", "BROWSER", "redirect"),
            "redirect_browser_opens",
        )
        return group

    def _build_sessions_group(self, state: AppState) -> _SplitGroup:
        sessions_group = _SplitGroup(title=_("Session behavior"))
        self._restore_session_row = Adw.SwitchRow(
            title=_("Reopen the last session"),
            subtitle=_(
                "Open the session that was active when the app was last "
                "closed, even if it had ended. Off, only one that was still "
                "running comes back"
            ),
        )
        self._restore_session_row.set_active(bool(state.get_setting("restore_last_session")))
        self._restore_session_row.connect("notify::active", self._on_restore_session_changed)
        sessions_group.add(
            _searchable(self._restore_session_row, "launch", "restore", "resume", "startup"),
            "restore_last_session",
        )
        self._worktree_row = Adw.SwitchRow(
            title=_("Start new sessions in a git worktree"),
            subtitle=_(
                "Git projects only; each new session works in its own fresh "
                "worktree, so it won't see uncommitted local changes. "
                "Right-click a project header to override per project"
            ),
        )
        self._worktree_row.set_active(bool(state.get_setting("worktree_new_sessions")))
        self._worktree_row.connect("notify::active", self._on_worktree_changed)
        sessions_group.add(self._worktree_row, "worktree_new_sessions")
        # Client reach: both are the service's (its launches, its off
        # switch for commands), so they sit on the Service page, and only
        # for a service that has the family (D5).
        self._reach_new_row = Adw.SwitchRow(
            title=_("Start new sessions ready for client network"),
            subtitle=_(_REACH_NEW_SUBTITLE),
        )
        self._reach_new_row.set_active(bool(state.get_setting("reach_new_sessions")))
        self._reach_new_row.connect("notify::active", self._on_reach_new_changed)
        self._reach_exec_row = Adw.SwitchRow(
            title=_("Commands on clients"),
            subtitle=_("Let a client offer its machine to a session"),
        )
        self._reach_exec_row.set_active(bool(state.get_setting("reach_exec")))
        self._reach_exec_row.connect("notify::active", self._on_reach_exec_changed)
        if apilink.has(protocol.CAP_REACH):
            self._sync_reach_new_row()
            stop = reachstatus.listen(lambda _word: self._sync_reach_new_row())
            self.connect("closed", lambda *_a: stop())
            sessions_group.add(
                _searchable(self._reach_new_row, "reach", "lan", "subnet", "route", "remote", "namespace"),
                "reach_new_sessions",
            )
            sessions_group.add(
                _searchable(self._reach_exec_row, "reach", "exec", "run", "remote", "collins-client"),
                "reach_exec",
            )
        # What sessions start with (sessionenv), the service's to store and
        # to hand out, for one that has the family (D5). The second list is
        # for sessions only a service with client reach can launch.
        if apilink.has(protocol.CAP_ENV):
            words = ("variable", "variables", "env", "export", "PATH", "port")
            self._session_env_row = self._env_row(state, _("Session environment"), "session_env")
            sessions_group.add(_searchable(self._session_env_row, *words), "session_env")
            if apilink.has(protocol.CAP_REACH):
                self._reach_env_row = self._env_row(
                    state, _("Client network environment"), "reach_session_env"
                )
                sessions_group.add(
                    _searchable(self._reach_env_row, *words, "reach", "adb"), "reach_session_env"
                )
        self._cli_title_row = Adw.SwitchRow(
            title=_("Follow Claude's own session names"),
            subtitle=_(
                "Rename sessions whenever Claude names or renames them — "
                "/rename and its automatic titles; manually renamed "
                "sessions keep their name"
            ),
        )
        self._cli_title_row.set_active(bool(state.get_setting("cli_title_sessions")))
        self._cli_title_row.connect("notify::active", self._on_cli_title_changed)
        sessions_group.add(_searchable(self._cli_title_row, "rename", "cli", "title"), "cli_title_sessions")
        self._add_running_behavior_row(
            sessions_group,
            _("When archiving or trashing a running session"),
            _(
                "The session is stopped either way. Unsaved files and "
                "background agents are always asked about"
            ),
            "archive_running_session",
        )
        if apilink.has(protocol.CAP_JOBS):  # a worktree's trash is a job (D5)
            self._add_running_behavior_row(
                sessions_group,
                _("When archiving a session in a git worktree"),
                _(
                    "Whether to move the session's worktree to the trash once it "
                    "has stopped; Undo brings it back with the session"
                ),
                "archive_worktree",
                behaviors=_WORKTREE_BEHAVIORS,
            )
        self._quit_behavior_row = self._add_running_behavior_row(
            sessions_group,
            _("When quitting with running sessions"),
            _(
                "Closing a window while agent sessions are still running. Leave "
                "Running quits and the sessions keep working in the Collins service"
            ),
            "quit_with_running_sessions",
            behaviors=_QUIT_BEHAVIORS,
        )
        # Hide Window works without a status icon (relaunching or clicking a
        # notification brings the window back), but the row should say what
        # the desktop can't show. Seeded from the status-icon row's answer,
        # kept live by the same availability watch that row runs.
        self._sync_quit_behavior_subtitle(self._status_icon_host_seed)
        self._remote_archive_row = Adw.SwitchRow(
            title=_("Archive on claude.ai too"),
            subtitle=_(
                "A session that also appears on claude.ai is archived and "
                "restored there along with the toggle here; best-effort, "
                "archiving locally never waits on it"
            ),
        )
        self._remote_archive_row.set_active(bool(state.get_setting("archive_on_claude_ai")))
        self._remote_archive_row.connect("notify::active", self._on_remote_archive_changed)
        sessions_group.add(
            _searchable(self._remote_archive_row, "claude.ai", "remote", "web", "sync"),
            "archive_on_claude_ai",
        )
        self._build_auto_delete_row(state, sessions_group)
        self._attach_autodock_row = Adw.SwitchRow(
            title=_("Show the attachments panel automatically"),
            subtitle=_(
                "Dock a session's attachments panel beside it the first "
                "time it shows an image — only in a tab wide enough to "
                "spare the column, past the terminal's maximum width. Once "
                "per session tab, so one you close again stays closed"
            ),
        )
        self._attach_autodock_row.set_active(
            bool(state.get_setting("dock_attachments_when_room"))
        )
        self._attach_autodock_row.connect("notify::active", self._on_attach_autodock_changed)
        sessions_group.add(
            _searchable(self._attach_autodock_row, "images", "gallery", "dock"),
            "dock_attachments_when_room",
        )
        self._progress_termprop_row = Adw.SwitchRow(
            title=_("Exact busy tracking from the agent"),
            subtitle=_(
                "Read Claude Code's own progress announcements for the "
                "sidebar's working indicator, instead of only inferring from "
                "terminal output (fully applies to newly opened tabs)"
            ),
        )
        self._progress_termprop_row.set_active(bool(state.get_setting("progress_termprop")))
        self._progress_termprop_row.connect("notify::active", self._on_progress_termprop_changed)
        sessions_group.add(self._progress_termprop_row, "progress_termprop")
        self._bg_poll_row = Adw.SwitchRow(
            title=_("Poll for background sessions"),
            subtitle=_(
                "Fallback: check the agent CLI every 20 seconds in case the "
                "rows of background sessions stop updating on their own"
            ),
        )
        self._bg_poll_row.set_active(bool(state.get_setting("background_status_poll")))
        self._bg_poll_row.connect("notify::active", self._on_bg_poll_changed)
        if apilink.has(protocol.CAP_BACKGROUND):  # no /bg rows to keep up (D5)
            sessions_group.add(self._bg_poll_row, "background_status_poll")
        return sessions_group

    def _build_auto_delete_row(self, state: AppState, group: _SearchableGroup | _SplitGroup) -> None:
        """Delete archived sessions after: a number and, as its suffix, the
        unit drop-down (days / weeks / months / years). 0 is never, and the
        row says so in its subtitle rather than with a separate switch."""
        unit_labels = [_(label) for _v, label, _s in autodelete.UNITS]
        self._auto_delete_row = Adw.SpinRow.new_with_range(0, autodelete.MAX_COUNT, 1)
        self._auto_delete_row.set_title(_("Delete archived sessions after"))
        self._auto_delete_row.set_subtitle(
            _(
                "Move a session's transcript to the trash once it has been "
                "archived this long; 0 keeps them forever. Checked once a day"
            )
        )
        count = state.get_setting(autodelete.SETTING_COUNT)
        if isinstance(count, bool) or not isinstance(count, (int, float)) or count < 0:
            count = 0
        self._auto_delete_row.set_value(min(int(count), autodelete.MAX_COUNT))
        self._auto_delete_unit = Gtk.DropDown.new_from_strings(unit_labels)
        self._auto_delete_unit.set_valign(Gtk.Align.CENTER)
        unit = state.get_setting(autodelete.SETTING_UNIT)
        unit_values = [value for value, _l, _s in autodelete.UNITS]
        if unit not in unit_values:
            unit = autodelete.DEFAULT_UNIT
        self._auto_delete_unit.set_selected(unit_values.index(unit))
        self._auto_delete_row.add_suffix(self._auto_delete_unit)
        self._auto_delete_row.connect("notify::value", self._on_auto_delete_count_changed)
        self._auto_delete_unit.connect("notify::selected", self._on_auto_delete_unit_changed)
        group.add(
            _searchable(
                self._auto_delete_row,
                "auto",
                "automatic",
                "delete",
                "trash",
                "archive",
                "retention",
                "expire",
                *unit_labels,
            ),
            autodelete.SETTING_COUNT,
            autodelete.SETTING_UNIT,
        )

    def _build_sandbox_group(self, state: AppState) -> _SearchableGroup:
        """Sandboxed sessions (see sandboxplan): the default for new
        sessions, what a box hands over, and whether one can be built here
        at all — the status row at the bottom says so, and every switch
        above it goes insensitive when it can't (their values are kept:
        the machine, not the choice, is what is missing)."""
        group = _SearchableGroup(title=_("Sandbox"))
        _searchable(group, *prefslayout.SANDBOX_SEARCH_TERMS)
        self._sandbox_rows: list[Adw.PreferencesRow] = []

        def switch(key: str, title: str, subtitle: str, *terms: str) -> Adw.SwitchRow:
            row = Adw.SwitchRow(title=title, subtitle=subtitle)
            row.set_active(bool(state.get_setting(key)))
            row.connect("notify::active", self._on_sandbox_switch, key)
            group.add(_searchable(row, *terms), key)
            self._sandbox_rows.append(row)
            return row

        switch(
            "sandbox_new_sessions",
            _("Sandbox new sessions"),
            _(
                "Run each new session in a bubblewrap box: the project read-write, "
                "~/.claude and toolchain caches shared, the rest of the disk absent. "
                "Right-click a project header to override per project"
            ),
            "new", "default", "project",
        )
        switch(
            "sandbox_bypass_permissions",
            _("Skip permission prompts inside"),
            _(
                "Sandboxed sessions start with --permission-mode bypassPermissions: "
                "the box is then the only barrier"
            ),
            "bypass", "prompt", "dangerously",
        )
        switch(
            "sandbox_share_gh",
            _("Share GitHub CLI login"),
            _(
                "The agent inside holds your GitHub token (as GH_TOKEN); without it, "
                "gh is logged out and HTTPS pushes fail"
            ),
            "github", "token", "push",
        )
        switch(
            "sandbox_share_ssh",
            _("Share SSH agent"),
            _(
                "The agent socket goes in: the agent inside can sign with your keys "
                "— push as you — without seeing them"
            ),
            "agent", "keys", "push",
        )
        switch(
            "sandbox_settings_editable",
            _("Let sandboxed sessions write settings and hooks"),
            _(
                "~/.claude settings, skills, commands, agents and CLAUDE.md, the "
                "repository's git hooks, ~/.local/bin. Needed for /model and /effort "
                "to persist inside and for a symlinked settings.json; what is written "
                "there runs in every session"
            ),
            "settings", "hook", "model", "effort", "skills", "commands", "agents",
            "git", "bin", "install",
        )
        # The session tools a sandboxed session is offered unless its own
        # chip says otherwise: every tool runs on the host, outside the
        # box, so the list is short by default. The search can't read
        # inside an expander: the tools' names ride on the row itself.
        tools_row = Adw.ExpanderRow(
            title=_("Tools a sandboxed session may call"),
            subtitle=_(
                "Every tool runs outside the box. The Sandboxed chip changes "
                "the list for one session"
            ),
        )
        self._sandbox_tool_rows = tokensettings.build_sandbox_tool_rows(state, self._on_change)
        for row in self._sandbox_tool_rows.values():
            tools_row.add_row(row)
        # A tool switched off for every session is off inside a box too:
        # its row here follows that switch, which sits in a group of this
        # same dialog (built before this one: prefslayout.GROUPS) and
        # writes its setting before this handler hears of it.
        for row in getattr(self, "_mcp_tool_rows", {}).values():
            row.connect(
                "notify::active",
                lambda *_a: tokensettings.sync_sandbox_tool_rows(
                    self._sandbox_tool_rows, self._state
                ),
            )
        group.add(
            _searchable(
                tools_row, "tools", "mcp", "session tools", *self._sandbox_tool_rows
            ),
            *mcptools.default_sandbox_tool_settings(),
        )
        self._sandbox_rows.append(tools_row)
        # The status row: whether a box can be built here, and why not.
        self._sandbox_status_row = Adw.ActionRow(title=_("Bubblewrap"), activatable=False)
        self._sandbox_status_icon = Gtk.Image(valign=Gtk.Align.CENTER)
        self._sandbox_status_row.add_suffix(self._sandbox_status_icon)
        group.add(
            _searchable(
                self._sandbox_status_row,
                "status", "available", "installed", "bindfs", "fuse", "live",
            )
        )
        self._refresh_sandbox_status()
        # The probe is the service's; its verdict reaches this client as an
        # event (sandboxstatus). Until it lands the row says so.
        stop = sandboxstatus.listen(lambda _reason: self._refresh_sandbox_status())
        self.connect("closed", lambda *_a: stop())
        return group

    def _env_row(self, state: AppState, title: str, key: str) -> Adw.EntryRow:
        """A list of variables on one line, `NAME=value; NAME=value`. One
        that the line can't show as it is can only be read, or an apply
        would store what it shows."""
        row = Adw.EntryRow(title=title, show_apply_button=True)
        lines = state.get_setting(key)
        row.set_text(sessionenv.join_text(lines))
        row.set_tooltip_text(_("NAME=value; NAME=value. {port}: a free port of the session's own."))
        if not sessionenv.fits_text(lines):
            row.set_editable(False)
            row.set_tooltip_text(
                _("Holds a value this box can't show. Edit state.json, or clear the setting there.")
            )
        row.connect("changed", lambda row: row.remove_css_class("error"))
        row.connect("apply", self._on_env_apply, key)
        return row

    def _on_env_apply(self, row: Adw.EntryRow, key: str) -> None:
        """Keep what the box holds, all of it or none: one entry that is no
        variable marks the row and leaves the stored list as it was. The text
        stays as typed (see `_on_networks_apply`)."""
        lines = sessionenv.split_text(row.get_text())
        if lines is None:
            row.add_css_class("error")
        elif lines != self._state.get_setting(key):
            self._state.set_setting(key, lines)
            self._on_change()

    def _sync_reach_new_row(self) -> None:
        """*Start new sessions ready for client network* takes a choice only
        on a service that can make such a launch, and says in the service's own words why
        this one cannot (D17). The switch shows the stored value either way
        and is not set here: its handler would write it back."""
        word = reachstatus.service_reach()
        self._reach_new_row.set_sensitive(word == reachstatus.AVAILABLE)
        why_not = None if word in (None, reachstatus.AVAILABLE) else GLib.markup_escape_text(_(word))
        self._reach_new_row.set_subtitle(why_not or _(_REACH_NEW_SUBTITLE))

    def _refresh_sandbox_status(self) -> bool:
        reason = sandboxstatus.probe_reason()
        available = reason == ""
        for row in self._sandbox_rows:
            row.set_sensitive(available)
        if reason is None:
            subtitle = _("Checking whether a sandbox can be built here…")
            icon = "content-loading-symbolic"
        elif available:
            subtitle = _("bubblewrap found and user namespaces work: sessions can be sandboxed")
            icon = "emblem-ok-symbolic"
        elif reason == sandboxplan.REASON_NO_BWRAP:
            subtitle = _("bubblewrap not installed — install the bubblewrap package to sandbox sessions")
            icon = "dialog-warning-symbolic"
        else:
            subtitle = _(
                "user namespaces are restricted on this system, so bubblewrap can't "
                "build a sandbox"
            )
            icon = "dialog-warning-symbolic"
        if available:
            live = self._live_grants_line()
            if live:
                subtitle = f"{subtitle}\n{live}"
        self._sandbox_status_row.set_subtitle(subtitle)
        self._sandbox_status_icon.set_from_icon_name(icon)
        return GLib.SOURCE_REMOVE

    @staticmethod
    def _live_grants_line() -> str:
        """The status row's second line: whether a directory allowed while
        a session runs reaches it at once (sandboxgrants, the service's:
        `service.status`'s ``live``), or waits for the restart and why. ""
        when the service runs no live grants at all, or can't be asked."""
        try:
            status = apilink.call({"t": "service.status"})
        except RequestRefused:
            return ""
        reason = status.get("live")
        if reason is None:
            return ""
        if not reason:
            return _("Allowed directories reach a running session")
        reasons = {
            sandboxgrants.REASON_NO_BINDFS: _("bindfs not installed"),
            sandboxgrants.REASON_NO_FUSERMOUNT: _("fusermount3 not installed"),
            sandboxgrants.REASON_NO_FUSE: _("FUSE is not available"),
            sandboxgrants.REASON_NO_PROPAGATION: _(
                "mounts don't propagate from the sandbox directory"
            ),
        }
        return _("Allowed directories apply at the next restart — {reason}").format(
            reason=reasons.get(reason, reason)
        )

    def _on_sandbox_switch(self, row: Adw.SwitchRow, _pspec, key: str) -> None:
        self._state.set_setting(key, row.get_active())
        self._on_change()

    def _build_notifications_group(self, state: AppState) -> _SplitGroup:
        """The spec's Notifications group: the in-app card and its own
        light/dark, the sound it plays, bells from other sessions, and
        finished runs.

        The sound row is a combo of the three shapes the setting takes —
        Default (the desktop's message sound), None, and Custom…, which opens
        a file picker — with a ▶ beside it, the one place a user hears what
        they picked. Its subtitle says what the choice means in words
        (notifycenter.sound_subtitle), and, when GStreamer is not here to
        play anything, says that instead and the row goes insensitive: the
        beep is what a card gets then, whatever the row says.
        """
        group = _searchable(
            _SplitGroup(title=_("Notifications")),
            *prefslayout.NOTIFICATION_SEARCH_TERMS,
        )
        self._inapp_row = Adw.SwitchRow(
            title=_("In-app notifications"),
            subtitle=_(
                "Show a message from another session inside the window while "
                "Collins is focused. Off sends every notification to the desktop"
            ),
        )
        self._inapp_row.set_active(bool(state.get_setting("inapp_notifications")))
        self._inapp_row.connect("notify::active", self._on_inapp_changed)
        group.add(_searchable(self._inapp_row, "card", "banner", "desktop", "popup"), "inapp_notifications")

        # The subtitle is kept short: the selected value gets what the
        # subtitle leaves, and "Follow app" was coming back as "Follo…"
        # behind a longer one.
        self._card_scheme_row = Adw.ComboRow(
            title=_("Card theme"),
            subtitle=_("The in-app card's own light or dark, whatever the app is"),
        )
        card_scheme_labels = [_(label) for _k, label in _CARD_SCHEMES]
        self._card_scheme_row.set_model(Gtk.StringList.new(card_scheme_labels))
        current_card_scheme = state.get_setting("notification_color_scheme")
        self._card_scheme_row.set_selected(
            next((i for i, (k, _l) in enumerate(_CARD_SCHEMES) if k == current_card_scheme), 0)
        )
        self._card_scheme_row.connect("notify::selected", self._on_card_scheme_changed)
        group.add(
            _searchable(self._card_scheme_row, *card_scheme_labels, "theme", "color", "scheme", "mode"),
            "notification_color_scheme",
        )

        self._sound_row = Adw.ComboRow(title=_("Sound"))
        # The named choices (see notifycenter.sound_choices), then Custom…:
        # the combo's rows are the values' positions, and the file chooser
        # is the one row past them.
        choices = notifycenter.sound_choices()
        self._sound_choices = [value for value, _label in choices]
        labels = [label for _value, label in choices]
        self._sound_row.set_model(Gtk.StringList.new(labels + [_("Custom…")]))
        self._sound_value = str(state.get_setting("notification_sound") or notifycenter.SOUND_DEFAULT)
        self._sound_row.set_selected(self._sound_index(self._sound_value))
        self._sound_row.connect("notify::selected", self._on_sound_selected)
        # Re-picking the combo's "Custom…" while it is already the selection
        # emits nothing (GtkSingleSelection is silent when the position stands
        # still), so a chosen file would be a dead end without a second way
        # in: the folder button, shown only while a file is the choice.
        self._sound_browse = Gtk.Button(
            icon_name="document-open-symbolic",
            valign=Gtk.Align.CENTER,
            tooltip_text=_("Choose a different sound file"),
        )
        self._sound_browse.add_css_class("flat")
        self._sound_browse.connect("clicked", lambda *_: self._browse_sound())
        self._sound_row.add_suffix(self._sound_browse)
        self._sound_play = Gtk.Button(
            icon_name="media-playback-start-symbolic",
            valign=Gtk.Align.CENTER,
            tooltip_text=_("Play the notification sound"),
        )
        self._sound_play.add_css_class("flat")
        self._sound_play.connect("clicked", self._on_sound_play)
        self._sound_row.add_suffix(self._sound_play)
        self._refresh_sound_row()
        group.add(
            _searchable(self._sound_row, *labels, _("Custom…"), "file", "gstreamer", "mute", "chime"),
            "notification_sound",
        )

        self._bell_row = Adw.SwitchRow(
            title=_("Bells from other sessions"),
            subtitle=_(
                "A terminal bell from a session you aren't looking at posts a "
                "notification and plays the sound. Off keeps the desktop's beep"
            ),
        )
        self._bell_row.set_active(bool(state.get_setting("bell_notifications")))
        self._bell_row.connect("notify::active", self._on_bell_notifications_changed)
        group.add(_searchable(self._bell_row, "beep", "BEL", "terminal"), "bell_notifications")

        self._announce_row = Adw.SwitchRow(
            title=_("Announce finished runs"),
            subtitle=_("Also notify when a session's run finishes, not only when it asks for you"),
        )
        self._announce_row.set_active(bool(state.get_setting("announce_finished_runs")))
        self._announce_row.connect("notify::active", self._on_announce_finished_changed)
        group.add(
            _searchable(self._announce_row, "finished", "done", "complete", "green"),
            "announce_finished_runs",
        )
        self._build_notify_command_rows(state, group)
        return group

    def _build_notify_command_rows(self, state: AppState, group: _SplitGroup) -> None:
        """The Service half of the Notifications group (PR-3.4, D62): the
        command the service runs for a notification no window is attached
        to, with a *Send test* button and a caption under it. The box saves
        by the Git group's entry rows' rules (the settle timer, Enter,
        leaving the row, closing the dialog; a text `shlex` cannot split
        wears the error style and leaves the setting alone; empty saves
        "", off). *Send test* commits the box through that same path and
        sends the box's text, not the saved setting, so a save the service
        refuses cannot test an older command without a word. Under them, how
        long a finished run waits before the command runs for it."""
        terms = ("command", "script", "push", "ntfy", "webhook", "phone", "away", "headless")
        self._notify_command_row = Adw.EntryRow(title=_("Notification command"))
        self._notify_command_row.set_text(state.get_setting("notify_command") or "")
        self._notify_test_button = Gtk.Button(label=_("Send test"), valign=Gtk.Align.CENTER)
        self._notify_test_button.connect("clicked", self._on_notify_test_clicked)
        self._notify_command_row.add_suffix(self._notify_test_button)
        self._notify_command_help = _(
            "Run on the service's machine for a message, a finished run or a phone paired with "
            "the web interface when no Collins window is attached. The notification is in "
            "COLLINS_NOTIFY_KIND, _TITLE, _BODY, _SESSION, _PROJECT and _URL. The command is split "
            "like a shell would split it but run without one; it gets 10 seconds"
        )
        self._notify_command_caption = Adw.ActionRow(activatable=False, selectable=False)
        # The caption shows text the service sent (the OS's words): never markup.
        self._notify_command_caption.set_use_markup(False)
        self._notify_command_caption.add_css_class("dim-label")
        self._notify_command_caption.set_subtitle(self._notify_command_help)
        self._notify_testing = False
        self._refresh_notify_test_button()
        # Every widget the handlers touch exists before the first signal can fire.
        self._notify_command_row.connect("changed", self._on_notify_command_changed)
        self._notify_command_row.connect("entry-activated", self._on_notify_command_activated)
        self._flush_git_word_on_focus_out(
            self._notify_command_row, "notify_command", remotenotify.command_ok
        )
        self.connect("closed", lambda *_a: self._flush_notify_command())
        group.add(_searchable(self._notify_command_row, *terms), "notify_command")
        group.add(_searchable(self._notify_command_caption, *terms), "notify_command")
        self._notify_delay_row = Adw.SpinRow.new_with_range(0, 600, 5)
        self._notify_delay_row.set_title(_("Finished-run delay"))
        self._notify_delay_row.set_subtitle(
            _(
                "Seconds a session must stay idle, with no background work, before "
                "the command runs for a finished run"
            )
        )
        delay = state.get_setting("notify_finish_delay")
        if not isinstance(delay, int) or isinstance(delay, bool):
            delay = DEFAULT_SETTINGS["notify_finish_delay"]
        self._notify_delay_row.set_value(delay)
        self._notify_delay_row.connect("notify::value", self._on_notify_delay_changed)
        group.add(
            _searchable(self._notify_delay_row, *terms, "delay", "debounce"), "notify_finish_delay"
        )

    def _on_notify_delay_changed(self, row: Adw.SpinRow, _pspec) -> None:
        self._state.set_setting("notify_finish_delay", int(row.get_value()))
        self._on_change()

    def _refresh_notify_test_button(self) -> None:
        text = self._notify_command_row.get_text()
        self._notify_test_button.set_sensitive(
            not self._notify_testing and remotenotify.command_runnable(text)
        )

    def _on_notify_command_changed(self, row: Adw.EntryRow) -> None:
        # The caption shows the help again the next time the box changes.
        self._notify_command_caption.set_subtitle(self._notify_command_help)
        self._notify_command_caption.remove_css_class("error")
        self._notify_command_caption.add_css_class("dim-label")
        self._refresh_notify_test_button()
        self._save_git_word(row, "notify_command", remotenotify.command_ok)

    def _on_notify_command_activated(self, row: Adw.EntryRow) -> None:
        self._flush_git_word(row, "notify_command", remotenotify.command_ok)

    def _flush_notify_command(self) -> None:
        self._flush_git_word(self._notify_command_row, "notify_command", remotenotify.command_ok)

    def _on_notify_test_clicked(self, _button) -> None:
        row = self._notify_command_row
        self._flush_git_word(row, "notify_command", remotenotify.command_ok)
        self._commit_git_word(row, "notify_command", remotenotify.command_ok)
        text = row.get_text().strip()
        if not remotenotify.command_runnable(text):
            return
        self._notify_testing = True
        self._refresh_notify_test_button()
        remotenotify.run_test(text, self._on_notify_test_result)

    def _on_notify_test_result(self, status: int | None, error: str) -> None:
        self._notify_testing = False
        self._refresh_notify_test_button()
        caption = self._notify_command_caption
        failed = status is None or status != 0
        if status is not None:
            caption.set_subtitle(_("Exit status {status}").format(status=status))
        else:
            caption.set_subtitle(error)
        if failed:
            caption.add_css_class("error")
            caption.remove_css_class("dim-label")
        else:
            caption.remove_css_class("error")
            caption.add_css_class("dim-label")

    def _sound_index(self, value: str) -> int:
        """Which of the combo's rows the setting's value is: a named
        choice's own, or the Custom… row past them for a file."""
        if not value:
            value = notifycenter.SOUND_DEFAULT
        if value in self._sound_choices:
            return self._sound_choices.index(value)
        return self._sound_custom_index

    @property
    def _sound_custom_index(self) -> int:
        return len(self._sound_choices)

    def _sound_is_custom(self) -> bool:
        return self._sound_index(self._sound_value) == self._sound_custom_index

    def _refresh_sound_row(self) -> None:
        """The subtitle says what the choice means — or, with no GStreamer,
        why the row is greyed and what a card gets instead."""
        self._sound_browse.set_visible(self._sound_is_custom())
        if notifysound.available():
            self._sound_row.set_subtitle(notifycenter.sound_subtitle(self._sound_value))
            self._sound_row.set_sensitive(True)
            self._sound_play.set_sensitive(not notifycenter.sound_is_silent(self._sound_value))
        else:
            self._sound_row.set_subtitle(
                _("Sound needs GStreamer ({package}); the desktop's beep is used instead").format(
                    package=notifysound.GSTREAMER_PACKAGE
                )
            )
            self._sound_row.set_sensitive(False)

    def _build_composer_group(self, state: AppState) -> _SearchableGroup:
        composer_group = _SearchableGroup(title=_("Composer"))
        self._composer_typing_row = Adw.SwitchRow(
            title=_("Typing opens the composer"),
            subtitle=_(
                "Start typing at an agent's empty prompt and the composer "
                "opens with what you typed. A dialog, a menu and the CLI's "
                "own /, !, # and @ keep their keys"
            ),
        )
        self._composer_typing_row.set_active(bool(state.get_setting("composer_on_typing")))
        self._composer_typing_row.connect("notify::active", self._on_composer_typing_changed)
        if apilink.has(protocol.CAP_COMPOSER):  # with none a key is the CLI's own (D5)
            composer_group.add(self._composer_typing_row, "composer_on_typing")
        self._attach_overlay_row = Adw.SwitchRow(
            title=_("Floating composer button"),
            subtitle=_(
                "Overlay a semi-transparent button on the corner of each "
                "agent terminal that opens the composer, a spell-checked "
                "prompt box"
            ),
        )
        self._attach_overlay_row.set_active(bool(state.get_setting("attach_overlay_button")))
        self._attach_overlay_row.connect("notify::active", self._on_attach_overlay_changed)
        composer_group.add(self._attach_overlay_row, "attach_overlay_button")
        self._composer_enter_row = Adw.SwitchRow(
            title=_("Enter sends composer text"),
            subtitle=_(
                "Off: Enter inserts a newline and Ctrl+Enter sends. "
                "Shift+Enter always inserts a newline"
            ),
        )
        self._composer_enter_row.set_active(
            bool(state.get_setting("composer_enter_sends"))
        )
        self._composer_enter_row.connect("notify::active", self._on_composer_enter_changed)
        composer_group.add(self._composer_enter_row, "composer_enter_sends")
        self._spell_click_row = Adw.SwitchRow(
            title=_("Right-click aims spell-check"),
            subtitle=_(
                "Right-clicking a misspelled word in the composer offers "
                "corrections for that word. Off: corrections follow the "
                "text cursor instead, and a right-click never moves it"
            ),
        )
        self._spell_click_row.set_active(bool(state.get_setting("composer_spell_click")))
        self._spell_click_row.connect("notify::active", self._on_spell_click_changed)
        composer_group.add(self._spell_click_row, "composer_spell_click")
        return composer_group

    def _build_terminal_group(self, state: AppState) -> _SearchableGroup:
        terminal_group = _SearchableGroup(title=_("Terminal"))
        current_theme = state.get_setting("terminal_theme") or DEFAULT_THEME
        if current_theme not in THEME_NAMES:
            current_theme = DEFAULT_THEME
        self._theme_expander = Adw.ExpanderRow(title=_("Color theme"), subtitle=current_theme)
        radio_group = None
        for name in THEME_NAMES:
            row = Adw.ActionRow(title=name)
            radio = Gtk.CheckButton()
            if radio_group is None:
                radio_group = radio
            else:
                radio.set_group(radio_group)
            radio.set_active(name == current_theme)
            radio.connect("toggled", self._on_theme_radio, name)
            row.add_prefix(radio)
            row.set_activatable_widget(radio)
            row.add_suffix(_theme_swatch(name))
            self._theme_expander.add_row(row)
        terminal_group.add(_searchable(self._theme_expander, *THEME_NAMES), "terminal_theme")

        font_row = Adw.ActionRow(title=_("Font"), subtitle=_("Applies to all terminal tabs"))
        self._font_button = Gtk.FontDialogButton(dialog=Gtk.FontDialog(), valign=Gtk.Align.CENTER)
        current_font = state.get_setting("font") or ""
        if current_font:
            self._font_button.set_font_desc(Pango.FontDescription.from_string(current_font))
        self._font_button.connect("notify::font-desc", self._on_font_changed)
        font_row.add_suffix(self._font_button)

        reset_font = Gtk.Button(icon_name="edit-clear-symbolic", valign=Gtk.Align.CENTER)
        reset_font.add_css_class("flat")
        reset_font.set_tooltip_text(_("Reset to default font"))
        reset_font.connect("clicked", self._on_font_reset)
        font_row.add_suffix(reset_font)
        terminal_group.add(font_row, "font")

        scroll_row = Adw.SpinRow.new_with_range(1_000, 1_000_000, 1_000)
        scroll_row.set_title(_("Scrollback lines"))
        scroll_row.set_value(int(state.get_setting("scrollback") or 10_000))
        scroll_row.connect("notify::value", self._on_scrollback_changed)
        terminal_group.add(scroll_row, "scrollback")

        max_width_row = Adw.SpinRow.new_with_range(0, 6_000, 20)
        max_width_row.set_title(_("Max width"))
        max_width_row.set_subtitle(
            _("Stop growing past this width and center in the tab instead (0 = no limit)")
        )
        max_width_row.set_value(int(state.get_setting("terminal_max_width") or 0))
        max_width_row.connect("notify::value", self._on_terminal_max_width_changed)
        terminal_group.add(max_width_row, "terminal_max_width")

        # use_markup off, and set before the title: the bare "&" in the title
        # is not valid Pango markup.
        self._easy_copy_row = Adw.SwitchRow(use_markup=False)
        self._easy_copy_row.set_title(_("Easy copy & paste"))
        self._easy_copy_row.set_subtitle(
            _(
                "Ctrl+C copies selected text (otherwise interrupts as usual), "
                "Ctrl+V pastes, and right-click opens a copy/paste menu"
            )
        )
        self._easy_copy_row.set_active(bool(state.get_setting("easy_copy_paste")))
        self._easy_copy_row.connect("notify::active", self._on_easy_copy_changed)
        terminal_group.add(self._easy_copy_row, "easy_copy_paste")
        return terminal_group

    def _build_footer_apps_group(self, state: AppState) -> _SearchableGroup:
        self._footer_apps_group = _SearchableGroup(
            title=_("Footer apps"),
            description=_("Buttons in each tab's footer that open the tab's directory"),
        )
        add_app_btn = Gtk.Button(icon_name="list-add-symbolic", valign=Gtk.Align.CENTER)
        add_app_btn.add_css_class("flat")
        add_app_btn.set_tooltip_text(_("Add application…"))
        add_app_btn.connect("clicked", self._on_add_footer_app)
        self._footer_apps_group.set_header_suffix(add_app_btn)
        _searchable(self._footer_apps_group, _("Add application…"))
        self._footer_app_rows: list[Adw.PreferencesRow] = []
        self._rebuild_footer_apps()
        # The launchers are local extras (§3.12): a window that is not on
        # the service's machine has no footer buttons and no "Open In…" for
        # these picks to appear in, so the group is hidden there, from the
        # page and from the search (`_apply_filter`).
        self._footer_apps_group.local_only = True
        self._footer_apps_group.set_visible(apilink.is_local())
        return self._footer_apps_group

    def _build_client_access_group(self, state: AppState) -> _SearchableGroup:
        """What this device lends a session (client reach), so far its networks.
        A window on the service's own machine lends nothing and shows none of
        it."""
        group = _SearchableGroup(
            title=_("Client access"),
            description=_(
                "Subnets lent to a session with Network on. Empty: follows this device's "
                "Ethernet and Wi-Fi networks. A list is fixed. Does not limit Commands."
            ),
        )
        self._networks_row = Adw.EntryRow(title=_("Networks"), show_apply_button=True)
        self._networks_row.set_text(reachroutes.join_routes(state.get_setting("reach_routes")))
        self._networks_detect = Gtk.Button(label=_("Detect"), valign=Gtk.Align.CENTER)
        self._networks_detect.connect("clicked", self._on_networks_detect)
        self._networks_row.add_suffix(self._networks_detect)
        self._networks_row.connect("changed", self._on_networks_changed)
        self._networks_row.connect("apply", self._on_networks_apply)
        group.add(
            _searchable(self._networks_row, _("Detect"), "reach", "lan", "subnet", "cidr", "route", "vpn"),
            "reach_routes",
        )
        group.remote_only = True
        group.set_visible(not apilink.is_local())
        return group

    def _on_networks_changed(self, row: Adw.EntryRow) -> None:
        row.remove_css_class("error")
        self._networks_detect.set_label(_("Detect"))

    def _on_networks_apply(self, row: Adw.EntryRow) -> None:
        """Keep what the box holds, once it is asked for and never as it is
        typed: half of a list is a list too, and says something else. One bad
        entry keeps the stored list as it was. The text stays as it was typed:
        setting it here would offer it to be applied once more."""
        routes = reachroutes.split_routes(row.get_text())
        if routes is None:
            row.add_css_class("error")
        elif routes != self._state.get_setting("reach_routes"):
            self._state.set_setting("reach_routes", routes)
            # What is lent already follows at once, a connection included.
            reach = getattr(Gio.Application.get_default(), "reach_client", None)
            if reach is not None:
                reach.routes_changed()
            self._on_change()

    def _on_networks_detect(self, button: Gtk.Button) -> None:
        """Fill the box with the networks this device is on now. They are kept
        by the box's own apply alone, as typed ones are: a list is fixed, while
        an empty box follows the device. With none found, or when they could not
        be read, the box stays as it is, and the button says which."""
        button.set_sensitive(False)

        def landed(routes: list[str] | None) -> bool:
            button.set_sensitive(True)
            if routes is None:
                button.set_label(_("Read failed"))
            else:
                button.set_label(_("Detect") if routes else _("None found"))
            if routes:
                # In this order: the row shows its apply button for a change
                # made while it is being edited, and for no other.
                self._networks_row.grab_focus()
                self._networks_row.set_text(reachroutes.join_routes(routes))
            return GLib.SOURCE_REMOVE

        def work() -> None:
            GLib.idle_add(landed, reachroutes.detect_routes(), priority=GLib.PRIORITY_DEFAULT)

        threading.Thread(target=work, name="collins-detect-routes", daemon=True).start()

    def _build_pr_group(self, state: AppState) -> _SplitGroup:
        pr_group = _SplitGroup(title=_("Pull requests"))
        pr_scale_row = Adw.SpinRow.new_with_range(50, 300, 5)
        pr_scale_row.set_title(_("Text size"))
        pr_scale_row.set_subtitle(
            _(
                "Reading-text size in the pull request panel, as a percentage "
                "of the app font; buttons and menus keep the app size"
            )
        )
        pr_scale_row.set_value(int(state.get_setting("pr_font_scale") or 100))
        pr_scale_row.connect("notify::value", self._on_pr_font_scale_changed)
        pr_group.add(pr_scale_row, "pr_font_scale")
        # Not "Show images": the MCP-tools group already has a row by
        # that name (the show_image tool), and one Preferences window can't
        # carry two of them.
        self._pr_images_row = Adw.SwitchRow(
            title=_("Show embedded images"),
            subtitle=_(
                "Render the images a description or comment embeds, and the "
                "changed image files, as pictures; click one to open it full "
                "size. Off, they stay links and patches, and opening a pull "
                "request downloads nothing. The editor's Markdown preview "
                "follows this too"
            ),
        )
        self._pr_images_row.set_active(bool(state.get_setting("pr_inline_images")))
        self._pr_images_row.connect("notify::active", self._on_pr_images_changed)
        pr_group.add(self._pr_images_row, "pr_inline_images")
        self._pr_autoshow_row = Adw.SwitchRow(
            title=_("Open new pull requests automatically"),
            subtitle=_(
                "Open a pull request's panel beside its session as soon as "
                "the session picks the PR up. Once per pull request, so one "
                "you close again stays closed"
            ),
        )
        self._pr_autoshow_row.set_active(bool(state.get_setting("open_pr_panel_on_attach")))
        self._pr_autoshow_row.connect("notify::active", self._on_pr_autoshow_changed)
        pr_group.add(_searchable(self._pr_autoshow_row, "attach", "dock"), "open_pr_panel_on_attach")
        self._confirm_merges_row = Adw.SwitchRow(
            title=_("Confirm before merging"),
            subtitle=_(
                "Ask before merging a pull request, enabling auto-merge, or "
                "merging and archiving the session. Off, the click merges; "
                "closing a pull request unmerged still asks either way"
            ),
        )
        self._confirm_merges_row.set_active(bool(state.get_setting("confirm_merges")))
        self._confirm_merges_row.connect("notify::active", self._on_confirm_merges_changed)
        pr_group.add(_searchable(self._confirm_merges_row, "merge", "archive", "dialog"), "confirm_merges")
        self._attach_prompt_prs_row = Adw.SwitchRow(
            title=_("Attach pull requests linked in prompts"),
            subtitle=_(
                "Put every pull request a new session's first prompt links "
                "by URL on that session's row, without waiting for the agent "
                "to touch it; \"PR 12\" alone is not enough"
            ),
        )
        self._attach_prompt_prs_row.set_active(bool(state.get_setting("attach_prompt_prs")))
        self._attach_prompt_prs_row.connect("notify::active", self._on_attach_prompt_prs_changed)
        pr_group.add(self._attach_prompt_prs_row, "attach_prompt_prs")
        self._pr_title_row = Adw.SwitchRow(
            title=_("Rename sessions after their pull requests"),
            subtitle=_(
                "Retitle a session to match the newest pull request opened "
                "in it; manually renamed sessions keep their name"
            ),
        )
        self._pr_title_row.set_active(bool(state.get_setting("pr_title_sessions")))
        self._pr_title_row.connect("notify::active", self._on_pr_title_changed)
        pr_group.add(self._pr_title_row, "pr_title_sessions")
        self._pr_launch_row = Adw.SwitchRow(
            title=_("Refresh pull requests at launch"),
            subtitle=_(
                "Ask GitHub about every listed session's pull requests once on "
                "startup, so the marks in the sidebar start out current rather "
                "than as they were left"
            ),
        )
        self._pr_launch_row.set_active(bool(state.get_setting("refresh_prs_on_launch")))
        self._pr_launch_row.connect("notify::active", self._on_pr_launch_changed)
        pr_group.add(self._pr_launch_row, "refresh_prs_on_launch")
        return pr_group

    def _build_git_group(self, state: AppState) -> _SplitGroup:
        """The git page's knobs (see gitpage.py and gitloads.Options): how
        the diff view draws, what its commits panel loads, and the branch
        the page measures against. All of them reach an open page as they
        change. The diff's colours and font are the editor's (Preferences →
        Editor), not a row here."""
        git_group = _SplitGroup(
            title=_("Git"),
            description=_("The git page: how the diff is drawn and what the commits panel loads"),
        )
        _searchable(git_group, *prefslayout.GIT_SEARCH_TERMS)
        self._git_layout_row = self._add_running_behavior_row(
            git_group,
            _("Layout"),
            _("Side by side, stacked, or whichever fits the width"),
            "git_layout",
            _GIT_LAYOUTS,
        )
        # The view's own four (diffview.set_options).
        self._git_line_numbers_row = Adw.SwitchRow(
            title=_("Line numbers"),
            subtitle=_("The old and new line-number columns beside each hunk"),
        )
        self._git_line_numbers_row.set_active(bool(state.get_setting("git_line_numbers")))
        self._git_line_numbers_row.connect(
            "notify::active", self._on_git_switch_changed, "git_line_numbers"
        )
        git_group.add(_searchable(self._git_line_numbers_row, "gutter", "numbers"), "git_line_numbers")
        self._git_wrap_row = Adw.SwitchRow(
            title=_("Wrap long lines"),
            subtitle=_("Wrap instead of scrolling each hunk sideways"),
        )
        self._git_wrap_row.set_active(bool(state.get_setting("git_wrap_lines")))
        self._git_wrap_row.connect("notify::active", self._on_git_switch_changed, "git_wrap_lines")
        git_group.add(_searchable(self._git_wrap_row, "wrap", "truncate"), "git_wrap_lines")
        self._git_word_diff_row = Adw.SwitchRow(
            title=_("Highlight changed words"),
            subtitle=_("Emphasise what moved within a changed line"),
        )
        self._git_word_diff_row.set_active(bool(state.get_setting("git_word_diff")))
        self._git_word_diff_row.connect("notify::active", self._on_git_switch_changed, "git_word_diff")
        git_group.add(_searchable(self._git_word_diff_row, "word", "emphasis", "inline"), "git_word_diff")
        self._git_hide_whitespace_row = Adw.SwitchRow(
            title=_("Hide whitespace changes"),
            subtitle=_("Draw lines that differ only in whitespace as unchanged"),
        )
        self._git_hide_whitespace_row.set_active(bool(state.get_setting("git_hide_whitespace")))
        self._git_hide_whitespace_row.connect(
            "notify::active", self._on_git_switch_changed, "git_hide_whitespace"
        )
        git_group.add(
            _searchable(self._git_hide_whitespace_row, "whitespace", "indent", "ignore"),
            "git_hide_whitespace",
        )

        self._git_untracked_row = Adw.SwitchRow(
            title=_("Show untracked files"),
            subtitle=_(
                "List files git doesn't track yet in working-tree reviews. Off, the "
                "page and the files panel show only tracked changes"
            ),
        )
        self._git_untracked_row.set_active(bool(state.get_setting("git_untracked")))
        self._git_untracked_row.connect("notify::active", self._on_git_untracked_changed)
        git_group.add(_searchable(self._git_untracked_row, "new files", "exclude"), "git_untracked")

        log_page_row = Adw.SpinRow.new_with_range(5, 200, 5)
        log_page_row.set_title(_("Commits per page"))
        log_page_row.set_subtitle(
            _("How many commits each group of the commits panel shows before its load more… row")
        )
        log_page_row.set_value(int(state.get_setting("git_log_page") or 20))
        log_page_row.connect("notify::value", self._on_git_log_page_changed)
        git_group.add(_searchable(log_page_row, "load more", "log"), "git_log_page")

        # A branch name, not a picker: Preferences is app-wide and one
        # repository's branches can't serve the rest, so the name is looked
        # up per repository and skipped where it isn't found.
        parent_terms = ("base", "main", "trunk", "vs", "stacked")
        self._git_parent_row = Adw.EntryRow(title=_("Default parent branch"))
        self._git_parent_row.set_text(state.get_setting("git_parent_branch") or "")
        self._git_parent_row.connect("changed", self._on_git_parent_changed)
        self._git_parent_row.connect("entry-activated", self._on_git_parent_activated)
        self._flush_git_word_on_focus_out(self._git_parent_row, "git_parent_branch", _git_branch_ok)
        self.connect("closed", lambda *_a: self._flush_git_words())
        git_group.add(_searchable(self._git_parent_row, *parent_terms), "git_parent_branch")
        parent_reason = Adw.ActionRow(activatable=False, selectable=False)
        parent_reason.add_css_class("dim-label")
        parent_reason.set_subtitle(
            _(
                "Empty: automatic. The page measures the branch against the local "
                "branch it stacks on when git shows one, else the attached pull "
                "request's base, then this branch when the repository has it "
                "(develop, or origin/develop for one only the remote has), then the "
                "default branch"
            )
        )
        git_group.add(_searchable(parent_reason, *parent_terms), "git_parent_branch")
        return git_group

    def _build_web_group(self, state: AppState) -> _SearchableGroup:
        """The web interface's five settings (service/web.py), then how it is
        doing, its phones and its certificate (`websettings`). The three boxes
        save on Enter or their tick alone, never as the typing settles: half
        an address is an address too, and each one saved is another
        certificate for every phone to trust. The port saves once it settles:
        each one saved closes the listener and binds another."""
        group = _SearchableGroup(
            title=_("Web interface"),
            description=_("Pages the service offers a phone's browser over HTTPS on a private network"),
        )
        _searchable(group, "phone", "mobile", "browser", "remote", "https")

        def caption(text: str, *settings: str) -> None:
            row = Adw.ActionRow(activatable=False, selectable=False)
            row.set_subtitle(text)
            group.add(_searchable(row), *settings)

        def entry(key: str, title: str, ok: Callable[[str], bool], *terms: str) -> Adw.EntryRow:
            row = Adw.EntryRow(title=title, show_apply_button=True)
            row.set_text(state.get_setting(key) or "")
            row.connect("changed", self._on_web_entry_changed, ok)
            row.connect("apply", self._on_web_entry_applied, key, ok)
            group.add(_searchable(row, *terms), key)
            return row

        self._web_enabled_row = Adw.SwitchRow(
            title=_("Serve the web interface"),
            subtitle=_("Listens on the address below. Off, nothing of Collins is on the network"),
        )
        self._web_enabled_row.set_active(state.get_setting("web_enabled") is True)
        self._web_enabled_row.connect("notify::active", self._on_web_enabled_changed)
        group.add(_searchable(self._web_enabled_row, "listen", "enable"), "web_enabled")
        self._web_bind_row = entry(
            "web_bind", _("Listen on address"), lambda t: not t or webauth.bind_allowed(t) is not None,
            "bind", "ip",
        )
        caption(
            _(
                "An address the service's machine has on a private network (192.168.1.20). "
                "* listens on every address it has, public ones included; 0.0.0.0 on every IPv4 one"
            ),
            "web_bind",
        )
        self._web_port_row = Adw.SpinRow.new_with_range(1024, 65535, 1)
        self._web_port_row.set_title(_("Port"))
        port = state.get_setting("web_port")
        if not isinstance(port, int) or isinstance(port, bool):
            port = DEFAULT_SETTINGS["web_port"]
        self._web_port_row.set_value(port)
        self._web_port_row.connect("notify::value", self._on_web_port_changed)
        self._web_port_save = 0
        self.connect("closed", lambda *_a: self._flush_web_port())
        group.add(_searchable(self._web_port_row, "tcp"), "web_port")
        self._web_sources_row = entry(
            "web_allowed_sources", _("Allowed sources"), lambda t: webauth.parse_sources(t) is not None,
            "ip", "range", "allow",
        )
        caption(
            _(
                "The addresses and ranges that may connect (192.168.1.31 192.168.2.0/24), all of "
                "private networks. * allows every address. Empty: nobody. Any address of the "
                "service's own machine has to be listed by itself: neither a range nor * lets it in"
            ),
            "web_allowed_sources",
        )
        self._web_names_row = entry(
            "web_names", _("Names"), lambda t: len(webauth.valid_names(t)) == len(set(t.lower().split())),
            "dns", "host", "certificate",
        )
        caption(
            _(
                "Names the machine has on your network, if any. Another address or other names make "
                "a new certificate, which every phone has to trust again"
            ),
            "web_bind", "web_names",
        )
        self._web_rows = websettings.WebRows()
        for row, terms in zip(self._web_rows.rows, _WEB_ROW_TERMS, strict=True):
            group.add(_searchable(row, *terms))
        self._web_rows.follow(group)
        return group

    def _save_web_setting(self, key: str, value: object) -> None:
        self._state.set_setting(key, value)
        self._on_change()
        self._web_rows.refresh()  # the service has it before it is asked

    def _on_web_enabled_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        self._save_web_setting("web_enabled", bool(row.get_active()))

    def _on_web_port_changed(self, _row: Adw.SpinRow, _pspec) -> None:
        if self._web_port_save:
            GLib.source_remove(self._web_port_save)

        def settled() -> bool:
            self._web_port_save = 0
            self._commit_web_port()
            return GLib.SOURCE_REMOVE

        self._web_port_save = GLib.timeout_add(
            _WEB_PORT_SETTLE_MS, settled, priority=GLib.PRIORITY_DEFAULT
        )

    def _flush_web_port(self) -> None:
        """Keep the port now, when one is still settling: the dialog closes."""
        if self._web_port_save:
            GLib.source_remove(self._web_port_save)
            self._web_port_save = 0
            self._commit_web_port()

    def _commit_web_port(self) -> None:
        port = int(self._web_port_row.get_value())
        if port != self._state.get_setting("web_port"):
            self._save_web_setting("web_port", port)

    def _on_web_entry_changed(self, row: Adw.EntryRow, ok: Callable[[str], bool]) -> None:
        if ok(row.get_text().strip()):
            row.remove_css_class("error")
        else:
            row.add_css_class("error")

    def _on_web_entry_applied(self, row: Adw.EntryRow, key: str, ok: Callable[[str], bool]) -> None:
        text = row.get_text().strip()
        if ok(text) and text != (self._state.get_setting(key) or ""):
            self._save_web_setting(key, text)

    def _build_caffeine_group(self, state: AppState) -> _SearchableGroup:
        caffeine_group = _SearchableGroup(title=_("Caffeine Mode"))
        self._caffeine_screen_row = Adw.SwitchRow(
            title=_("Keep screen on"),
            subtitle=_(
                "Hold the screen on as well as keeping the computer awake. "
                "Off lets the screen turn off as usual, while an unattended "
                "agent still keeps the computer from sleeping"
            ),
        )
        self._caffeine_screen_row.set_active(bool(state.get_setting("caffeine_keep_screen_on")))
        self._caffeine_screen_row.connect("notify::active", self._on_caffeine_screen_changed)
        caffeine_group.add(self._caffeine_screen_row, "caffeine_keep_screen_on")
        # Minutes, not a duration key: the grace is a short wait, and a spin
        # row keeps any length one drag away without a menu of guesses.
        self._caffeine_grace_row = Adw.SpinRow.new_with_range(1, 120, 1)
        self._caffeine_grace_row.set_title(_("Until idle grace period"))
        self._caffeine_grace_row.set_subtitle(
            _(
                "How many minutes Until idle keeps the computer awake after "
                "the last session stops working; any session picking work "
                "back up restarts the wait"
            )
        )
        self._caffeine_grace_row.set_value(
            grace_seconds(state.get_setting("caffeine_idle_grace_minutes")) // 60
        )
        self._caffeine_grace_row.connect("notify::value", self._on_caffeine_grace_changed)
        caffeine_group.add(self._caffeine_grace_row, "caffeine_idle_grace_minutes")
        self._caffeine_launch_row = Adw.SwitchRow(
            title=_("Turn on at launch"),
            subtitle=_(
                "Start with Caffeine Mode already on, keeping the computer "
                "awake until you turn it off from the header"
            ),
        )
        self._caffeine_launch_row.set_active(bool(state.get_setting("caffeine_on_launch")))
        self._caffeine_launch_row.connect("notify::active", self._on_caffeine_launch_changed)
        caffeine_group.add(self._caffeine_launch_row, "caffeine_on_launch")
        # The same durations the button's context menu offers, so "on at
        # launch" doesn't have to mean "on until you remember it".
        self._caffeine_timer_row = Adw.ComboRow(
            title=_("Turn off after"),
            subtitle=self._caffeine_timer_subtitle(),
        )
        duration_labels = [duration_label(key) for key in DURATION_KEYS]
        self._caffeine_timer_row.set_model(Gtk.StringList.new(duration_labels))
        current_timer = state.get_setting("caffeine_launch_timer") or INDEFINITE
        self._caffeine_timer_row.set_selected(
            DURATION_KEYS.index(current_timer) if current_timer in DURATION_KEYS
            else DURATION_KEYS.index(INDEFINITE)
        )
        self._caffeine_timer_row.set_sensitive(self._caffeine_launch_row.get_active())
        self._caffeine_timer_row.connect("notify::selected", self._on_caffeine_timer_changed)
        caffeine_group.add(_searchable(self._caffeine_timer_row, *duration_labels), "caffeine_launch_timer")
        return caffeine_group

    def _build_editor_group(self, state: AppState) -> _SearchableGroup:
        editor_group = _SearchableGroup(title=_("Editor"))

        scheme_ids = [""] + sorted(editor.GtkSource.StyleSchemeManager.get_default().get_scheme_ids())
        current_editor_scheme = state.get_setting("editor_style_scheme") or ""
        if current_editor_scheme not in scheme_ids:
            current_editor_scheme = ""

        def scheme_label(scheme_id: str) -> str:
            return scheme_id or _("Follow app theme")

        self._editor_scheme_expander = Adw.ExpanderRow(
            title=_("Color scheme"), subtitle=scheme_label(current_editor_scheme)
        )
        scheme_radio_group = None
        for scheme_id in scheme_ids:
            row = Adw.ActionRow(title=scheme_label(scheme_id))
            radio = Gtk.CheckButton()
            if scheme_radio_group is None:
                scheme_radio_group = radio
            else:
                radio.set_group(scheme_radio_group)
            radio.set_active(scheme_id == current_editor_scheme)
            radio.connect("toggled", self._on_editor_scheme_radio, scheme_id)
            row.add_prefix(radio)
            row.set_activatable_widget(radio)
            self._editor_scheme_expander.add_row(row)
        editor_group.add(
            _searchable(self._editor_scheme_expander, *(scheme_label(s) for s in scheme_ids)),
            "editor_style_scheme",
        )

        font_row = Adw.ActionRow(title=_("Font"), subtitle=_("Applies to the editor panel"))
        self._editor_font_button = Gtk.FontDialogButton(dialog=Gtk.FontDialog(), valign=Gtk.Align.CENTER)
        current_editor_font = state.get_setting("editor_font") or ""
        if current_editor_font:
            self._editor_font_button.set_font_desc(Pango.FontDescription.from_string(current_editor_font))
        self._editor_font_button.connect("notify::font-desc", self._on_editor_font_changed)
        font_row.add_suffix(self._editor_font_button)

        reset_editor_font = Gtk.Button(icon_name="edit-clear-symbolic", valign=Gtk.Align.CENTER)
        reset_editor_font.add_css_class("flat")
        reset_editor_font.set_tooltip_text(_("Reset to system monospace"))
        reset_editor_font.connect("clicked", self._on_editor_font_reset)
        font_row.add_suffix(reset_editor_font)
        editor_group.add(font_row, "editor_font")

        self._editor_line_numbers_row = Adw.SwitchRow(title=_("Show line numbers"))
        self._editor_line_numbers_row.set_active(bool(state.get_setting("editor_show_line_numbers")))
        self._editor_line_numbers_row.connect("notify::active", self._on_editor_line_numbers_changed)
        editor_group.add(self._editor_line_numbers_row, "editor_show_line_numbers")

        self._editor_hidden_files_row = Adw.SwitchRow(
            title=_("Show hidden files"),
            subtitle=_("Show dotfiles in the editor's file tree"),
        )
        self._editor_hidden_files_row.set_active(bool(state.get_setting("editor_show_hidden_files")))
        self._editor_hidden_files_row.connect("notify::active", self._on_editor_hidden_files_changed)
        editor_group.add(self._editor_hidden_files_row, "editor_show_hidden_files")

        pop_out_row = Adw.SpinRow.new_with_range(0, 30_000, 100)
        pop_out_row.set_title(_("Open in a window on small screens"))
        pop_out_row.set_subtitle(
            _(
                "On screens this many pixels wide or narrower (after display "
                "scaling), the editor opens in its own window instead of a "
                "panel (0 = always open as a panel)"
            )
        )
        pop_out_row.set_value(int(state.get_setting("editor_pop_out_screen_width") or 0))
        pop_out_row.connect("notify::value", self._on_editor_pop_out_width_changed)
        editor_group.add(pop_out_row, "editor_pop_out_screen_width")

        narrow_row = Adw.SpinRow.new_with_range(0, 5_000, 20)
        narrow_row.set_title(_("Single column when narrow"))
        narrow_row.set_subtitle(
            _(
                "An editor column this many pixels wide or narrower shows the "
                "file tree and the open file one at a time, with a back button "
                "beside the tabs (0 = always side by side)"
            )
        )
        narrow_row.set_value(int(state.get_setting("editor_narrow_width") or 0))
        narrow_row.connect("notify::value", self._on_editor_narrow_width_changed)
        editor_group.add(narrow_row, "editor_narrow_width")
        return editor_group

    def _build_status_icon_row(self, state: AppState, group: _SearchableGroup | _SplitGroup) -> None:
        """The status icon's switch, and the truth about whether this desktop
        can show one.

        An ActionRow carrying its own Gtk.Switch rather than an Adw.SwitchRow:
        with no host on the bus the switch has to go insensitive, and an
        insensitive widget is skipped by GTK's tooltip picking (so is
        everything inside it), which would take the explanation down with it.
        The row stays sensitive and keeps the tooltip; only the switch inside
        it stops responding.
        """
        self._status_icon_row = Adw.ActionRow(title=_("Show status icon"))
        self._status_icon_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self._status_icon_switch.set_active(bool(state.get_setting("status_icon")))
        self._status_icon_switch.connect("notify::active", self._on_status_icon_changed)
        self._status_icon_row.add_suffix(self._status_icon_switch)
        self._status_icon_row.set_activatable_widget(self._status_icon_switch)
        group.add(
            _searchable(self._status_icon_row, "tray", "top bar", "indicator", "AppIndicator"),
            "status_icon",
        )
        # Seeded synchronously so the row opens saying something, then
        # followed live: availability moves under a running app — extensions
        # get switched on and off, and an X11 shell restart takes the watcher
        # with it — and the watch's own first answer is a main-loop turn away.
        # The seed is kept for the quit-behavior row, built after this row,
        # so the dialog makes one synchronous bus round trip, not two.
        self._status_icon_host_seed = statusicon.available()
        self._on_status_icon_host(self._status_icon_host_seed)
        self._status_icon_watch = statusicon.watch_availability(self._on_status_icon_host)
        self.connect("closed", lambda *_: statusicon.unwatch(self._status_icon_watch))

    def _on_status_icon_host(self, present: bool) -> None:
        # The subtitle describes what the item does *today*: the unread count
        # is drawn onto the icon by a later change, and a row promising a
        # badge nothing draws yet would be a row that lies.
        self._status_icon_switch.set_sensitive(present)
        self._status_icon_row.set_subtitle(
            _("Shows Collins in the top bar, with a menu that jumps to any running session")
            if present
            else _(
                "No status-icon support was found in this desktop — GNOME "
                "needs an AppIndicator extension"
            )
        )
        self._status_icon_row.set_tooltip_text(
            None if present else _("Nothing on this desktop can show a status icon")
        )
        # The quit row's Hide Window choice leans on the icon to bring a
        # hidden window back; built after this group, so the first seed lands
        # before the row exists and the row seeds itself instead.
        if getattr(self, "_quit_behavior_row", None) is not None:
            self._sync_quit_behavior_subtitle(present)

    def _sync_quit_behavior_subtitle(self, host_present: bool) -> None:
        subtitle = _(
            "Closing a window while agent sessions are still running. Leave "
            "Running quits and the sessions keep working in the Collins service"
        )
        if not host_present:
            subtitle += ". " + _(
                "Without a status icon, a hidden window comes back by "
                "relaunching Collins or clicking a session notification"
            )
        self._quit_behavior_row.set_subtitle(subtitle)

    def _on_status_icon_changed(self, switch: Gtk.Switch, _pspec) -> None:
        self._state.set_setting("status_icon", switch.get_active())
        self._on_change()

    def _build_cli_rows(self, state: AppState, group: _SearchableGroup) -> None:
        """Where the Claude Code CLI is — the same question the welcome
        dialog asks a launch that can't find it (welcome), now answerable
        after the fact: point at a different install, or clear the box to
        fall back to whatever PATH offers. Tabs already open keep the CLI
        they started with. Every verdict is the service's (remotecli): the
        CLI runs where it runs."""
        self._cli_row = Adw.EntryRow(title=_("Path to the claude executable"))
        self._cli_verdict = Gtk.Image(valign=Gtk.Align.CENTER)
        self._cli_row.add_suffix(self._cli_verdict)
        # A chooser picks a path of this device: the service's only when
        # the two share a disk (a local extra: hidden, not disabled).
        if apilink.is_local():
            browse = Gtk.Button(label=_("Browse…"), valign=Gtk.Align.CENTER)
            browse.add_css_class("flat")
            browse.connect("clicked", self._on_cli_browse)
            self._cli_row.add_suffix(browse)
        self._cli_row.set_text(state.get_setting(clisetup.PATH_SETTING) or "")
        self._cli_row.connect("changed", self._on_cli_path_changed)
        group.add(_searchable(self._cli_row, "claude", "CLI", "PATH", _("Browse…")), clisetup.PATH_SETTING)

        # The verdict's reason, directly under the box like the welcome
        # dialog's: a title-less row in the same list. The same search terms
        # as the entry keep the two showing and hiding together.
        self._cli_reason = Adw.ActionRow(activatable=False, selectable=False)
        self._cli_reason.add_css_class("dim-label")
        group.add(_searchable(self._cli_reason, "claude", "CLI", "PATH", _("Browse…")), clisetup.PATH_SETTING)
        self._refresh_cli_row(save=False)

    def _on_cli_path_changed(self, _row: Adw.EntryRow) -> None:
        self._refresh_cli_row(save=True)

    def _refresh_cli_row(self, save: bool) -> None:
        """Judge the path in the box on the welcome dialog's scale, keep it when it
        would be accepted there, and say why either way.

        Saved states are the acceptable ones — plus empty, which here means
        "rely on PATH alone" (the setting's default). Anything else (a typo,
        a half-typed path) just wears its red x while the stored answer
        stays; closing preferences mid-typo loses nothing.

        The verdict is asked of the service, where the path is a path; it
        lands a moment later (`_settle_cli_row`), and only for the text the
        box still holds.
        """
        text = self._cli_row.get_text().strip()
        if not text:
            self._settle_cli_row(text, None, save)
            return
        remotecli.check(text, lambda status: self._settle_cli_row(text, status, save))

    def _settle_cli_row(self, text: str, status: str | None, save: bool) -> None:
        if text != self._cli_row.get_text().strip():
            return  # a later keystroke's verdict is on its way
        acceptable = not text or status in welcome.MARKS
        stored = self._state.get_setting(clisetup.PATH_SETTING) or ""
        if save and acceptable and text != stored:
            # The service swaps the old answer's PATH entry for the new
            # one's as the write lands, so the next tab (and every headless
            # claude run) picks up the change.
            self._state.set_setting(clisetup.PATH_SETTING, text)
            self._on_change()
            if not text:
                # Cleared: what PATH alone offers is the service's to say,
                # once the write has landed (the refresh rides behind it).
                remotecli.refresh(lambda: self._settle_cli_row(text, None, False))
                return
        if text:
            icon, style = welcome.MARKS.get(status, welcome.BAD_MARK)
            reason = welcome.reason_for(status, text)
        elif remotecli.found_at():
            icon, style = welcome.MARKS[clisetup.OK]
            reason = _("Using the claude found on PATH at {path}.").format(
                path=remotecli.found_at()
            )
        else:
            icon, style = welcome.BAD_MARK
            reason = _(
                "claude isn't on PATH — Collins will ask where it is at the "
                "next launch."
            )
        self._cli_verdict.set_from_icon_name(icon)
        for name in ("success", "warning", "error"):
            if name == style:
                self._cli_verdict.add_css_class(name)
            else:
                self._cli_verdict.remove_css_class(name)
        self._cli_reason.set_subtitle(reason)

    def _on_cli_browse(self, _button: Gtk.Button) -> None:
        picker = Gtk.FileDialog(title=_("Choose the claude executable"))

        def picked(picker: Gtk.FileDialog, result) -> None:
            try:
                file = picker.open_finish(result)
            except Exception:
                return  # dismissed
            if file is not None and file.get_path():
                # As picked — a symlink stays a symlink (see clisetup).
                self._cli_row.set_text(file.get_path())
                self._cli_row.set_position(-1)

        picker.open(self.get_root(), None, picked)


    # -- search --------------------------------------------------------------

    def _on_search_changed(self, _entry: Gtk.SearchEntry) -> None:
        self._apply_filter()

    def _on_search_stopped(self, _entry: Gtk.SearchEntry) -> None:
        # Escape empties the box, and closes preferences once it is already
        # empty. The box holds the focus from the moment the dialog opens, so
        # it swallows the key — without this, Escape would stop closing
        # preferences at all.
        if self._search_entry.get_text():
            self._search_entry.set_text("")
        else:
            self.close()

    def _group(self, name: str, side: str) -> _SearchableGroup | None:
        """The group *name* has on the page of *side* ("device" or "service");
        None when it has no half there (prefslayout.page_groups)."""
        return self._groups.get((name, side))

    def show_group(self, name: str) -> bool:
        """Open on one group: the search box is filled with the group's title,
        so the dialog is filtered to that group — plus any other row that
        happens to name it (see _apply_filter) — the way someone who typed
        it would see it, and the one filter this dialog has (an
        Adw.PreferencesPage can scroll to its top, not to a group). The page
        shown is the group's side's; a mixed group lands on This device, the
        first page.

        *name* is a prefslayout.GROUPS entry. False, with the dialog left
        whole, for a name the layout doesn't have or a group with no title to
        search by (the untitled CLI rows) — a caller pointing at a group that
        isn't built yet gets plain Preferences rather than an empty page.
        """
        if name not in prefslayout.GROUPS:
            return False
        side = "device" if prefslayout.GROUP_SIDES[name] in ("device", "mixed") else "service"
        group = self._group(name, side)
        title = (group.get_title() if group is not None else "") or ""
        if not title:
            return False
        self._view_stack.set_visible_child_name(side)
        self._search_entry.set_text(title)
        return True

    def apply_families(self) -> None:
        """A hello listed the service's families while this is open
        (`MainWindow.apply_families`)."""
        self._sync_family_groups()
        if hasattr(self, "_web_rows"):
            self._web_rows.refresh()

    def _sync_family_groups(self) -> None:
        """A group whose family went is hidden, and shown again when it is
        back. One that was not there when this was built comes with the next
        Preferences."""
        for page in self._pages:
            for group in page.groups:
                group.absent = bool(group.family) and not apilink.has(group.family)
        self._apply_filter()

    def _apply_filter(self) -> None:
        """Hide every setting the search box doesn't name, on both pages.

        A group whose own title matches keeps all of its rows: someone typing
        "terminal" wants that whole section, not just the rows that happen to
        repeat the word. Two rules make a search over two pages no worse than
        one over one: each page's tab carries the number of rows it matched
        (while a query is typed), and when the page shown has none but the
        other has, the other is shown. Clearing the search never switches
        back.
        """
        query = self._search_entry.get_text()
        counts: list[int] = []
        for page in self._pages:
            count = 0
            for group in page.groups:
                if getattr(group, "remote_only" if apilink.is_local() else "local_only", False):
                    # A local extra's settings away from the service's machine,
                    # or what a window over ssh lends, on it: never offered.
                    group.set_visible(False)
                    continue
                if group.absent:
                    group.set_visible(False)  # its family is not served any more (D5)
                    continue
                whole_group = prefssearch.matches(query, _group_text(group))
                matched_rows = 0
                for row in group.rows:
                    visible = whole_group or prefssearch.matches(query, _row_text(row))
                    row.set_visible(visible)
                    matched_rows += visible
                group.set_visible(matched_rows > 0)
                count += matched_rows
            counts.append(count)
        for vsp, count in zip((self._device_vsp, self._service_vsp), counts, strict=True):
            vsp.set_badge_number(count if query.strip() else 0)
        shown = 0 if self._view_stack.get_visible_child() is self._device_page else 1
        if counts[shown] == 0 and counts[1 - shown] > 0:
            self._view_stack.set_visible_child(self._pages[1 - shown])
        self._stack.set_visible_child_name("settings" if any(counts) else "no-results")

    def _on_editor_scheme_radio(self, radio: Gtk.CheckButton, scheme_id: str) -> None:
        if not radio.get_active():
            return
        self._state.set_setting("editor_style_scheme", scheme_id)
        self._editor_scheme_expander.set_subtitle(scheme_id or _("Follow app theme"))
        self._on_change()

    def _on_editor_font_changed(self, button: Gtk.FontDialogButton, _pspec) -> None:
        desc = button.get_font_desc()
        self._state.set_setting("editor_font", desc.to_string() if desc else "")
        self._on_change()

    def _on_editor_font_reset(self, _button: Gtk.Button) -> None:
        self._editor_font_button.set_font_desc(None)
        self._state.set_setting("editor_font", "")
        self._on_change()

    def _on_editor_line_numbers_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        self._state.set_setting("editor_show_line_numbers", row.get_active())
        self._on_change()

    def _on_editor_hidden_files_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        self._state.set_setting("editor_show_hidden_files", row.get_active())
        self._on_change()

    def _on_editor_pop_out_width_changed(self, row: Adw.SpinRow, _pspec) -> None:
        self._state.set_setting("editor_pop_out_screen_width", int(row.get_value()))
        self._on_change()

    def _on_editor_narrow_width_changed(self, row: Adw.SpinRow, _pspec) -> None:
        self._state.set_setting("editor_narrow_width", int(row.get_value()))
        self._on_change()

    def _on_font_changed(self, button: Gtk.FontDialogButton, _pspec) -> None:
        desc = button.get_font_desc()
        self._state.set_setting("font", desc.to_string() if desc else "")
        self._on_change()

    def _on_font_reset(self, _button: Gtk.Button) -> None:
        self._font_button.set_font_desc(None)
        self._state.set_setting("font", "")
        self._on_change()

    def _on_scrollback_changed(self, row: Adw.SpinRow, _pspec) -> None:
        self._state.set_setting("scrollback", int(row.get_value()))
        self._on_change()

    def _on_terminal_max_width_changed(self, row: Adw.SpinRow, _pspec) -> None:
        self._state.set_setting("terminal_max_width", int(row.get_value()))
        self._on_change()

    def _on_pr_font_scale_changed(self, row: Adw.SpinRow, _pspec) -> None:
        self._state.set_setting("pr_font_scale", int(row.get_value()))
        self._on_change()

    def _on_pr_images_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        self._state.set_setting("pr_inline_images", bool(row.get_active()))
        self._on_change()

    def _on_pr_autoshow_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        self._state.set_setting("open_pr_panel_on_attach", bool(row.get_active()))
        self._on_change()

    def _on_confirm_merges_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        self._state.set_setting("confirm_merges", bool(row.get_active()))
        self._on_change()

    def _save_git_word(self, row: Adw.EntryRow, key: str, ok: Callable[[str], bool]) -> None:
        """Wear the error style while the box holds nothing that can stand
        as *key*'s value, and keep what it holds once the typing settles
        (_GIT_ENTRY_SETTLE_MS after the last keystroke — Enter, leaving the
        row and closing the dialog don't wait): a half-typed or unusable
        name leaves the stored answer where it was, so closing preferences
        on it loses nothing — the CLI row's rule. One pending save per row,
        reading the box when it runs, so replacing the text (a paste over a
        selection, set_text) — which empties the box and refills it in two
        "changed" emissions — saves the real name once, never the empty
        one in between."""
        text = row.get_text().strip()
        if ok(text):
            row.remove_css_class("error")
        else:
            row.add_css_class("error")
        pending = getattr(row, "_git_save_source", None)
        if pending is not None:
            GLib.source_remove(pending)

        def settled() -> bool:
            row._git_save_source = None
            self._commit_git_word(row, key, ok)
            return GLib.SOURCE_REMOVE

        # PRIORITY_DEFAULT, not idle: a starved display (CI's Xvfb) never
        # reaches the idle band.
        row._git_save_source = GLib.timeout_add(
            _GIT_ENTRY_SETTLE_MS, settled, priority=GLib.PRIORITY_DEFAULT
        )

    def _flush_git_word(self, row: Adw.EntryRow, key: str, ok: Callable[[str], bool]) -> None:
        """Keep the box's word now, when a save is waiting on the typing to
        settle: Enter, the focus leaving the row, the dialog closing."""
        pending = getattr(row, "_git_save_source", None)
        if pending is None:
            return
        GLib.source_remove(pending)
        row._git_save_source = None
        self._commit_git_word(row, key, ok)

    def _commit_git_word(self, row: Adw.EntryRow, key: str, ok: Callable[[str], bool]) -> None:
        text = row.get_text().strip()
        if not ok(text):
            return
        if text != (self._state.get_setting(key) or ""):
            self._state.set_setting(key, text)
            self._on_change()

    def _flush_git_word_on_focus_out(self, row: Adw.EntryRow, key: str, ok: Callable[[str], bool]) -> None:
        """Tab or a click elsewhere keeps the word at once: the focus
        controller watches the row and its entry (contains-focus), since
        the keyboard sits in the Gtk.Text inside the row."""
        focus = Gtk.EventControllerFocus()

        def on_focus(controller: Gtk.EventControllerFocus, _pspec) -> None:
            if not controller.contains_focus():
                self._flush_git_word(row, key, ok)

        focus.connect("notify::contains-focus", on_focus)
        row.add_controller(focus)

    def _flush_git_words(self) -> None:
        self._flush_git_word(self._git_parent_row, "git_parent_branch", _git_branch_ok)

    def _on_git_parent_changed(self, row: Adw.EntryRow) -> None:
        self._save_git_word(row, "git_parent_branch", _git_branch_ok)

    def _on_git_parent_activated(self, row: Adw.EntryRow) -> None:
        self._flush_git_word(row, "git_parent_branch", _git_branch_ok)

    def _on_git_untracked_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        self._state.set_setting("git_untracked", bool(row.get_active()))
        self._on_change()

    def _on_git_log_page_changed(self, row: Adw.SpinRow, _pspec) -> None:
        self._state.set_setting("git_log_page", int(row.get_value()))
        self._on_change()

    def _on_git_switch_changed(self, row: Adw.SwitchRow, _pspec, key: str) -> None:
        """The native view's four switches (git_line_numbers, git_wrap_lines,
        git_word_diff, git_hide_whitespace): saved, and fanned out to every
        open page."""
        self._state.set_setting(key, bool(row.get_active()))
        self._on_change()

    def _on_theme_radio(self, radio: Gtk.CheckButton, name: str) -> None:
        if not radio.get_active():
            return
        self._state.set_setting("terminal_theme", name)
        self._theme_expander.set_subtitle(name)
        self._on_change()

    def _on_scheme_changed(self, row: Adw.ComboRow, _pspec) -> None:
        key = _SCHEMES[row.get_selected()][0]
        self._state.set_setting("color_scheme", key)
        apply_color_scheme(key)
        self._on_change()

    def _on_caffeine_screen_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        self._state.set_setting("caffeine_keep_screen_on", row.get_active())
        self._on_change()

    def _on_caffeine_launch_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        self._state.set_setting("caffeine_on_launch", row.get_active())
        # Nothing to time when nothing is turned on at launch.
        self._caffeine_timer_row.set_sensitive(row.get_active())
        self._on_change()

    def _caffeine_timer_subtitle(self) -> str:
        """The launch-timer row's subtitle, quoting the actual Until-idle
        grace rather than a hardcoded five minutes, so the two rows can never
        disagree about how long "idle" takes to arrive."""
        minutes = grace_seconds(self._state.get_setting("caffeine_idle_grace_minutes")) // 60
        return ngettext(
            "How long that launch-time Caffeine Mode runs before it turns "
            "itself off. Until idle never does: it holds the computer "
            "awake while any session is working (and {n} minute past), "
            "dozing in between",
            "How long that launch-time Caffeine Mode runs before it turns "
            "itself off. Until idle never does: it holds the computer "
            "awake while any session is working (and {n} minutes past), "
            "dozing in between",
            minutes,
        ).format(n=minutes)

    def _on_caffeine_grace_changed(self, row: Adw.SpinRow, _pspec) -> None:
        self._state.set_setting("caffeine_idle_grace_minutes", int(row.get_value()))
        # The launch-timer subtitle quotes the grace; keep them agreeing.
        self._caffeine_timer_row.set_subtitle(self._caffeine_timer_subtitle())
        self._on_change()

    def _on_caffeine_timer_changed(self, row: Adw.ComboRow, _pspec) -> None:
        self._state.set_setting("caffeine_launch_timer", DURATION_KEYS[row.get_selected()])
        self._on_change()

    def _on_easy_copy_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        self._state.set_setting("easy_copy_paste", row.get_active())
        self._on_change()

    def _on_attach_overlay_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        self._state.set_setting("attach_overlay_button", row.get_active())
        self._on_change()

    def _on_inapp_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        self._state.set_setting("inapp_notifications", row.get_active())
        self._on_change()

    def _on_card_scheme_changed(self, row: Adw.ComboRow, _pspec) -> None:
        self._state.set_setting("notification_color_scheme", _CARD_SCHEMES[row.get_selected()][0])
        self._on_change()

    def _on_bell_notifications_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        self._state.set_setting("bell_notifications", row.get_active())
        self._on_change()

    def _on_announce_finished_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        self._state.set_setting("announce_finished_runs", row.get_active())
        self._on_change()

    def _on_update_check_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        self._state.set_setting(updatecheck.SETTING, row.get_active())
        self._on_change()

    def _on_sound_selected(self, row: Adw.ComboRow, _pspec) -> None:
        """A named choice is written at once; Custom… asks for the file
        first and writes on the pick, falling back to the row's previous
        choice when the picker is dismissed — a "Custom" with no file behind
        it would be a setting that means nothing. Changing one file for
        another is the folder button's job (see _build_notifications_group):
        this never fires for a row that is already the selection."""
        selected = row.get_selected()
        if selected == self._sound_index(self._sound_value):
            return
        if selected < self._sound_custom_index:
            self._set_sound(self._sound_choices[selected])
        else:
            self._browse_sound()

    def _set_sound(self, value: str) -> None:
        self._sound_value = value
        self._state.set_setting("notification_sound", value)
        self._sound_row.set_selected(self._sound_index(value))
        self._refresh_sound_row()
        self._on_change()

    def _browse_sound(self) -> None:
        picker = Gtk.FileDialog(title=_("Choose a notification sound"))
        audio = Gtk.FileFilter()
        audio.set_name(_("Sound files"))
        audio.add_mime_type("audio/*")
        filters = Gio.ListStore.new(Gtk.FileFilter)
        filters.append(audio)
        picker.set_filters(filters)
        picker.set_default_filter(audio)
        if self._sound_is_custom():
            picker.set_initial_file(Gio.File.new_for_path(self._sound_value))

        def picked(picker: Gtk.FileDialog, result) -> None:
            try:
                file = picker.open_finish(result)
            except GLib.Error:
                file = None  # dismissed
            path = file.get_path() if file is not None else None
            if path:
                self._set_sound(path)
            else:
                self._sound_row.set_selected(self._sound_index(self._sound_value))

        picker.open(self.get_root(), None, picked)

    def _on_sound_play(self, _button: Gtk.Button) -> None:
        """Hear the choice, now — past the debounce and the single-flight
        gate, but never past the desktop's mute (see notifysound.play)."""
        notifysound.play(self._sound_value, force=True)

    def _on_composer_typing_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        self._state.set_setting("composer_on_typing", row.get_active())
        self._on_change()

    def _on_spell_click_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        self._state.set_setting("composer_spell_click", row.get_active())
        self._on_change()

    def _on_composer_enter_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        self._state.set_setting("composer_enter_sends", row.get_active())
        self._on_change()

    def _on_tab_drag_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        self._state.set_setting("panel_tab_drag_handles", row.get_active())
        self._on_change()

    def _on_attach_autodock_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        self._state.set_setting("dock_attachments_when_room", bool(row.get_active()))
        self._on_change()

    def _add_running_behavior_row(
        self,
        group: _SearchableGroup | _SplitGroup,
        title: str,
        subtitle: str,
        key: str,
        behaviors: list[tuple[str, str]] | None = None,
    ) -> Adw.ComboRow:
        behaviors = behaviors if behaviors is not None else _RUNNING_BEHAVIORS
        row = Adw.ComboRow(title=title, subtitle=subtitle)
        labels = [_(label) for _v, label in behaviors]
        row.set_model(Gtk.StringList.new(labels))
        values = [value for value, _l in behaviors]
        current = self._state.get_setting(key)
        if current == "background":
            # What an older build stored for a /bg handoff, which Collins no
            # longer sends: the window reads it as a detach.
            current = "detach"
        row.set_selected(values.index(current) if current in values else 0)
        row.connect("notify::selected", self._on_running_behavior_changed, key, values)
        group.add(_searchable(row, *labels), key)
        return row

    def _on_running_behavior_changed(
        self, row: Adw.ComboRow, _pspec, key: str, values: list[str]
    ) -> None:
        self._state.set_setting(key, values[row.get_selected()])
        self._on_change()

    def _on_auto_delete_count_changed(self, row: Adw.SpinRow, _pspec) -> None:
        # Read at each sweep (autodelete.maybe_sweep reads the settings
        # dict); no listener needs an apply nudge.
        self._state.set_setting(autodelete.SETTING_COUNT, int(row.get_value()))

    def _on_auto_delete_unit_changed(self, dropdown: Gtk.DropDown, _pspec) -> None:
        index = dropdown.get_selected()
        if 0 <= index < len(autodelete.UNITS):
            self._state.set_setting(autodelete.SETTING_UNIT, autodelete.UNITS[index][0])

    def _on_remote_archive_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        # Read at each archive, so it takes effect immediately; no listener
        # needs an apply nudge.
        self._state.set_setting("archive_on_claude_ai", row.get_active())

    def _on_bg_poll_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        self._state.set_setting("background_status_poll", row.get_active())
        self._on_change()

    def _on_redirect_browser_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        self._state.set_setting("redirect_browser_opens", row.get_active())
        self._on_change()

    def _on_progress_termprop_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        self._state.set_setting("progress_termprop", row.get_active())
        self._on_change()

    def _on_folder_path_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        self._state.set_setting("show_folder_path", row.get_active())
        self._on_change()

    def _on_icon_size_changed(self, row: Adw.SpinRow, _pspec) -> None:
        self._state.set_setting("project_icon_size", int(row.get_value()))
        self._on_change()

    def _on_usage_panel_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        self._state.set_setting("show_usage_panel", row.get_active())
        self._on_change()

    def _on_cli_title_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        self._state.set_setting("cli_title_sessions", row.get_active())
        self._on_change()

    def _on_attach_prompt_prs_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        self._state.set_setting("attach_prompt_prs", row.get_active())


    def _on_pr_title_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        self._state.set_setting("pr_title_sessions", row.get_active())
        self._on_change()

    def _on_pr_launch_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        # Only ever read at startup, so this takes effect from the next launch.
        self._state.set_setting("refresh_prs_on_launch", row.get_active())
        self._on_change()

    def _on_worktree_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        self._state.set_setting("worktree_new_sessions", row.get_active())
        self._on_change()

    def _on_reach_new_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        self._state.set_setting("reach_new_sessions", row.get_active())
        self._on_change()

    def _on_reach_exec_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        self._state.set_setting("reach_exec", row.get_active())
        self._on_change()

    def _on_restore_session_changed(self, row: Adw.SwitchRow, _pspec) -> None:
        # Only ever read at startup, so this takes effect from the next launch.
        self._state.set_setting("restore_last_session", row.get_active())
        self._on_change()

    # -- footer apps ---------------------------------------------------------

    def _footer_app_ids(self) -> list[str]:
        # Copy before mutating so the shared DEFAULT_SETTINGS list is never
        # edited in place.
        return list(self._state.get_setting("footer_apps") or [])

    def _rebuild_footer_apps(self) -> None:
        for row in self._footer_app_rows:
            self._footer_apps_group.remove(row)
        self._footer_app_rows = []
        apps = footerapps.resolve_apps(self._footer_app_ids())
        for index, (app_id, info) in enumerate(apps):
            row = Adw.ActionRow(title=info.get_display_name() or app_id, subtitle=app_id)
            row.add_prefix(apppicker.app_icon_image(info, 32))
            up_btn = Gtk.Button(icon_name="go-up-symbolic", valign=Gtk.Align.CENTER)
            up_btn.set_tooltip_text(_("Move up"))
            up_btn.set_sensitive(index > 0)
            up_btn.connect("clicked", self._on_move_footer_app, app_id, -1)
            down_btn = Gtk.Button(icon_name="go-down-symbolic", valign=Gtk.Align.CENTER)
            down_btn.set_tooltip_text(_("Move down"))
            down_btn.set_sensitive(index < len(apps) - 1)
            down_btn.connect("clicked", self._on_move_footer_app, app_id, 1)
            remove_btn = Gtk.Button(icon_name="edit-delete-symbolic", valign=Gtk.Align.CENTER)
            remove_btn.set_tooltip_text(_("Remove"))
            remove_btn.connect("clicked", self._on_remove_footer_app, app_id)
            for btn in (up_btn, down_btn, remove_btn):
                btn.add_css_class("flat")
                row.add_suffix(btn)
            self._footer_apps_group.add(row, "footer_apps")
            self._footer_app_rows.append(row)
        if not apps:
            row = Adw.ActionRow(title=_("No apps configured"))
            row.set_sensitive(False)
            self._footer_apps_group.add(row, "footer_apps")
            self._footer_app_rows.append(row)

    def _on_add_footer_app(self, _button: Gtk.Button) -> None:
        dialog = apppicker.AppPickerDialog(
            exclude_ids=set(self._footer_app_ids()), on_select=self._append_footer_app
        )
        dialog.present(self)

    def _append_footer_app(self, app_id: str) -> None:
        apps = self._footer_app_ids()
        if app_id not in apps:
            apps.append(app_id)
            self._save_footer_apps(apps)

    def _on_remove_footer_app(self, _button: Gtk.Button, app_id: str) -> None:
        apps = [a for a in self._footer_app_ids() if a != app_id]
        self._save_footer_apps(apps)

    def _on_move_footer_app(self, _button: Gtk.Button, app_id: str, delta: int) -> None:
        apps = self._footer_app_ids()
        index = apps.index(app_id) if app_id in apps else -1
        target = index + delta
        if index < 0 or not 0 <= target < len(apps):
            return
        apps[index], apps[target] = apps[target], apps[index]
        self._save_footer_apps(apps)

    def _save_footer_apps(self, apps: list[str]) -> None:
        self._state.set_setting("footer_apps", apps)
        self._rebuild_footer_apps()
        # The rebuilt rows are visible by default; put the search back over them.
        self._apply_filter()
        self._on_change()

    def _on_language_radio(self, radio: Gtk.CheckButton, code: str, label: str) -> None:
        if not radio.get_active():
            return
        self._state.set_setting("language", code)
        self._lang_expander.set_subtitle(label)
        self._restart_btn.set_visible(code != self._initial_lang)
        self._on_change()

    def _on_restart(self, _button: Gtk.Button) -> None:
        # Relaunch after a short delay so this instance fully exits and frees
        # the single-instance lock before the new one registers.
        subprocess.Popen(
            ["sh", "-c", f"sleep 1.5; exec {shlex.quote(sys.executable)} -m collins"],
            start_new_session=True,
        )
        app = Gio.Application.get_default()
        if app is not None:
            app.quit()
