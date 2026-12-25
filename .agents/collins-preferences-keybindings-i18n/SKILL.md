---
name: collins-preferences-keybindings-i18n
description: >-
  How to add or change a setting, a keyboard shortcut, a terminal theme or a
  translated string in Collins: state.DEFAULT_SETTINGS and AppState, the
  Preferences dialog (prefs.py) with its own search (prefssearch.py) and the
  group/row order pinned by prefslayout.py, the keybindings catalogue
  (keybindings.py) and its GTK realization (keymap.py, keybindingsdialog.py),
  VTE color themes (themes.py), and gettext via i18n.py with hand-written
  translations in po/generate.py. Use whenever touching Preferences, a
  setting's default or migration, a shortcut, the terminal palette, or any
  user-visible string.
---

# Preferences, keybindings, themes, translations

**Families.** `prefslayout.GROUP_FAMILIES` names the groups a service's family
owns whole (server-side spec D5): with the family not listed the dialog builds no
such group, on either page. A row of its own (`composer_on_typing`,
`show_usage_panel`, the clone folder) is added only after an `apilink.has`. The
Service page's description is the host, then which server it is
(`apilink.implementation`, the hello's word, escaped).

## Settings

`state.DEFAULT_SETTINGS` (in `state.py`) is the catalogue: every key with a
comment saying what it means and where it is read. `AppState.get_setting(key)`
falls back to the default; `set_setting` / `update_settings` save at once
(synchronous, atomic). Save writes every default back, so after a first save
a new key exists in every install. Migrations live in `AppState._load`
(old key spellings, `auto_title_sessions` → `title_model`, the legacy
`panel_states` shape) — one-shot, on read. Tests use the `app_state`
fixture, which isolates the config dir.

Since the state split (the service-and-client spec, §3.8) a setting lives
on one of two sides: `state.SERVICE_SETTINGS` (what the Collins service
does: which `claude`, launches, titles, archiving, the sandbox, the tools,
the git page's reading of the repository) stays in `state.json`;
`state.DEVICE_SETTINGS` (appearance, geometry, keybindings, sounds, the
tray, Caffeine, the composer's, editor's and git page's looks, which
notifications this screen shows) lives in `ui-state.json` beside it,
written by `uistate.UiState` through `AppState`. `get_setting` /
`set_setting` route, so no call site cares; `prefslayout.GROUP_SIDES`
records which side each group is on and `prefslayout.GROUP_SETTINGS` the
settings its rows write; the dialog is **two pages**, "This device" and
"Service" (PR-3.3, D61), `prefslayout.page_groups(side)` says which groups
are on each (a "mixed" group is on both, as two groups of one title).

**A setting write is optimistic** (PR-1.10, spec §3.8). The `state` the
dialog is handed is the app's `remotestate.RemoteState`, the mirror of
the service's `AppState`: `get_setting` answers off this device's
`UiState` for a device key and off the mirror for a service key, and
`set_setting` of a service key changes the mirror at once and sends a
`state.set` (`settings`, one entry per key) to the service, which saves
`state.json` and reacts (the two title switches re-project the store
there). A device key never leaves the device; the service refuses one
written through the API. When the service refuses a write the mirror
reverts and the window shows a toast, "Not saved: <reason>" (the
service's msgid, translated here); the dialog's row is not re-synced, so
it shows the refused value until it is opened again. The service's echo
lands a moment after `set_setting` returns (over the socket), so a check
reading `AppState()` off disk waits for it (`e2e_service.settle`).

To add a setting:

1. The `DEFAULT_SETTINGS` entry with its comment, and its name in
   `SERVICE_SETTINGS` or `DEVICE_SETTINGS` (`tests/test_state_split.py`
   fails until it is on exactly one side).
2. A row in `prefs.PreferencesDialog` in the right `_build_*_group`, added
   with **the settings it writes**: `group.add(row, "the_key")` (every row of
   the dialog names its keys, none for a row that writes nothing; a caption
   row names its entry's) and the key in `prefslayout.GROUP_SETTINGS` for
   the group. Groups are `_SearchableGroup`s built in `prefslayout.GROUPS`
   order (the Token use group sits directly under General on the Service
   page, and `TOKEN_USE_ROWS` pins its rows — `tests/test_prefslayout.py`
   fails if either drifts); a mixed group (General, Session behavior, Pull
   requests, Git) is a `_SplitGroup` whose `add` routes the row to the half
   of its first key's side (`state.SERVICE_SETTINGS`), so a row lands on its
   setting's page by itself and raises `ValueError` if it names no key or
   keys of both sides. `check_token_use_prefs.py`'s pin step holds every
   row's tags to the table and the side lists. Rows write the setting
   the moment they change and call `on_change` (Escape after a toggle loses
   nothing); `MainWindow.apply_preferences` fans the new settings out to tabs
   (`TerminalTab.apply_settings` → every `PanelPage.apply_settings`).
   A list typed on one line (`_networks_row`, `_env_row`) is an `Adw.EntryRow`
   with an apply button: kept whole or not at all on `apply`, `error` on the row
   until the next change, and the text left as typed (setting it would offer it to
   be applied again). A stored list the line can't show as it is
   (`sessionenv.fits_text`) makes the row not editable. `state.setting_allowed` judges the same value on the
   service, for a client that did not.
3. Search words: the dialog's search is Collins' own (`prefssearch.matches`,
   word-wise, unanchored), reading each row's title/subtitle plus the
   `search_terms` attribute `_searchable()` sets. Anything the search can't
   read — options inside an expander, a group's header-suffix button — needs
   its words smuggled in (`_group_text`, `prefslayout.NOTIFICATION_SEARCH_
   TERMS` / `GIT_SEARCH_TERMS`).
4. Docs: `docs/guide/features.md` (and the README bullet if it changes the
   feature list).

Dialog facts: two `_SearchablePage`s (`_device_page`, `_service_page`; the
service page's description names `apilink.service_host()`, the hello's
`host`) in an `Adw.ViewStack` (`_view_stack`) behind an `Adw.ViewSwitcher`
(WIDE) in the header; `_pages` is the pair, `_group(name, side)` the group
of a name on a page (None when it has no half there) and there is no single
`_page`. `show_group` shows the page of the group's side (This device for a
mixed group: `show_group("notifications")`, the notification panel's
caller, lands on This device, where the in-app rows are, though the group
has a Service half too: the *Notification command* row, PR-3.4, D62). `_apply_filter` spans both pages: each tab's badge counts its
matched rows while a query is typed, and the other page is shown when the
shown one has none and the other has (clearing never switches back); an
`Adw.ViewStack` maps one page, so a row on the other page takes no focus
until it is shown. An `Adw.Dialog` + `Adw.ToolbarView` with the search bar as a
second top bar (libadwaita's built-in search matches title+subtitle only and
pushes a separate page); an `Adw.Dialog` hands focus to its first focusable
widget on open, so the search bar translates Escape into clear-then-close; a
filtering dialog needs an explicit `content_width` / `content_height`
(dialogs are never user-resizable anyway). `Adw.PreferencesGroup.add()` puts
a non-row child in a box *below* the list — a clean caption slot — but add it
via the base class, never `_SearchableGroup.add` (the filter calls
`get_title()` on `group.rows`). `Adw.ComboRow` values get ~130 px: short
labels, explanation in the subtitle (a two-line subtitle squeezes the value
to ~40 px). `Adw.ComboRow` section headers need libadwaita 1.6 (floor is
1.5) — lists stay flat. Behaviour settings are enums. `archive_running_session` is `ask | exit`
(*Ask* / *Never Ask*: whether to ask, the session is stopped either way;
`state.SETTING_CHOICES` holds it to the two, an older `detach` or
`background` read as `ask` and written back, another value over the API
refused). `quit_with_running_sessions` is `ask | exit | hide | detach`
(`detach` its default since PR-1.12c; an install that had
`ask` moves to `detach` once, `state.migrate_device_settings`, marked by
the row-less `quit_detach_migrated`). The status-icon row watches host availability live
(`_on_status_icon_host`).

Group descriptions are rare on purpose: the audience is Linux developers, so
titles and one-line subtitles carry the meaning; a description only for a
non-obvious caveat ("Restart to apply").

## Keybindings

`keybindings.BINDINGS` (GTK-free) is the one list of shortcuts: `Binding(
action, label, defaults, group, note)` with actions in GTK's `prefix.name`
form (`win.*`, `app.*`, `editor.*`, `terminal.*`) and accelerators in GTK
syntax (`<Control><Shift>t`). User overrides live in the `keybindings`
setting (`{action: [accels]}`; empty list = unbound, absent = default);
`resolve` folds them. `keymap.py` turns the catalogue into a
`Gtk.ShortcutController` for the window (CAPTURE phase, so the CLI never sees
a claimed chord) and the editor, `set_accels_for_action` for `app.*`, and a
`KeyMatcher` the terminals' hand-rolled key handlers consult (copy only fires
with a selection; the newline chord feeds bytes — neither can be a
`Gtk.Shortcut`). `keybindingsdialog.py` rebinds by capturing a chord (window
shortcuts suspended meanwhile) and saves; the window rebuilds controllers
(`reinstall_shortcuts`). Tooltips quote chords via `keybindings.with_hint`.

Rules: a new shortcut is a `BINDINGS` entry, never a hard-coded chord. A
shortcut that must never reach the terminal keeps its action **enabled** and
no-ops internally — a disabled `NamedAction` lets the key fall through to the
VTE. Compare accelerators with `keybindings.canonical()`; GTK spells
modifiers `<Shift><Control>n`. Keycaps in the dialog need a parent with
`set_css_name("shortcut")` for Adwaita's `.keycap` rule. Free chords: the
CLI's readline owns nearly every Ctrl+letter (`Ctrl+M/I/H` are Enter/Tab/
Backspace; `Ctrl+[` ESC, `Ctrl+\` SIGQUIT, `Ctrl+/` undo, `Ctrl+Enter` is a
plain `\r`); single-modifier punctuation is exhausted (`, . ; '`); function
keys (F10–F12 free) and Alt+letter (VTE turns Alt into an ESC prefix; readline
binds some) remain. `win.swap-panel` and `win.move-panel-page` are registered
but unbound by default for custom bindings.

## Themes (`themes.py`)

`_THEMES` maps names to VTE palettes (Dracula, Solarized, Gruvbox, Nord,
Catppuccin, Tokyo Night, Monokai, One Dark, …; `Default` = VTE's own, which
is 75% grey on black under **both** light and dark — `set_default_colors`
does not follow Adwaita). `apply_terminal_theme` sets VTE colors and
`_apply_dynamic_theme_css` restyles everything that tracks the terminal
(`.terminal-gutter`, selected tab, composer and attachments panels, the
attach overlay) so there is no seam; for Default it reads the bg off the
widget (`get_color_background_for_draw`, the only getter) and pairs it with
`_VTE_DEFAULT_FG`. `terminal_foreground(name)` is what `vtehtml` divides by
to recognise dim text, and returns None for Default on purpose.
Theme-following colors belong in this dynamic provider; static CSS in
`app.py`'s `_CSS` is a **bytes literal — ASCII only** in comments.
`color_scheme` (system/light/dark) drives `Adw.StyleManager`.

## Translations (`i18n.py`, `po/`)

`i18n.init(language)` once at startup (the `language` setting, `""` =
system), then `_()` everywhere; `N_()` marks strings translated later (menu
labels in catalogues). Languages: en, hu, de, es, fr. Translations are
**hand-written dicts** in `po/generate.py` (`TRANSLATIONS[lang][msgid]`);
`python3 po/generate.py` rewrites `po/*.po` and compiles
`collins/locale/*/LC_MESSAGES/collins.mo` (commit all of them). The writer
emits only `msgid`/`msgstr` — **no plurals**, so `i18n.ngettext` always falls
back to English; write count strings as one `_()` form ("… ({n} new)").
Changing an existing msgid means changing that key in all four dicts.
`i18n.translate(msgid, args, lang=...)` is for the one reader whose language is
not this process's, a phone's browser (`webpages`).
`po/collins.pot` is regenerated only ahead of a release cut (`xgettext
--language=Python --from-code=UTF-8 -k_ -kN_ -kngettext:1,2` over
`collins/**/*.py`) together with a full translation refresh, landed as its
own PR on `main` before the branch is cut (the `release-branch-skill`'s step
0); between cuts new strings falling back to English is expected and
accepted. The desktop entry's
`GenericName[xx]` / `Comment[xx]` / `Keywords[xx]` and the metainfo's
`<summary xml:lang>` are translated by hand and invisible to xgettext. Agent-
facing strings (MCP tool descriptions and errors, `show_diff` reply text) are
deliberately untranslated English. `ruff` covers `collins/` and `tests/`
only; `generate.py`'s long lines are expected.

## Footguns

- `AppState.save()` persists every default; a test asserting on a "missing"
  key after a save is wrong.
- Preferences' CLI row and the welcome dialog share `welcome.MARKS` /
  `reason_for` so both judge paths identically, and both ask the service
  for the verdict (`remotecli.check`, asynchronous: a verdict on text the
  box no longer holds is dropped).
- A `Gtk.Settings` change (`gtk-label-select-on-focus` off) lives in
  `app.apply_gtk_settings`; the effort/model pickers and every other
  `Gio.Menu` popover must be hosted by a `Gtk.MenuButton` (a hand-parented one
  measures once, empty).
- The four `.mo` files are pre-fork binaries: their GPL notice dates live in
  the top-level `NOTICE`.

Related: `collins-token-use-and-claude-api` (Token use rows),
`collins-gtk-sharp-edges`, `collins-terminal-tab` (terminal key handling).
