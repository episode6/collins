---
name: collins-panel-dock
description: >-
  How the panel area around a session's agent terminal works: the GTK-free
  DockTree of fixed-axis splits (docktree.py), PanelDock realizing it with
  hardened PanedSizers (paneldock.py, panedsizer.py, panelsizing.py),
  PanelStrip tab strips and the duck-typed PanelPage protocol (panelstrip.py),
  Ctrl+J's panel terminal, the join-don't-split and free-split rules, maximize,
  drag-and-drop with drop zones and the tab guard (paneldnd.py, dockzones.py,
  tabguard.py), and layout/scrollback persistence (panellayout.py,
  panelhistory.py). Use when adding a new kind of docked page, changing how
  panels open, split, move, size or persist, or debugging a panel that
  appeared, vanished or lost focus unexpectedly.
---

# The panel dock

Every `TerminalTab` owns one `PanelDock`: the region around the agent
terminal as a binary tree of splits. Leaves are the terminal (exactly one,
never closable) and `PanelStrip`s — `Adw.TabView`-based tab strips of
*pages*. The editor is deliberately **not** a page (it would stack three tab
levels); it keeps its own end slot on the tab.

## The pieces

- `docktree.DockTree` (GTK-free, unit-tested): splits with a fixed
  orientation for life, `a` = start child (left/top), `b` = end child. New
  layouts come from new splits; nothing ever flips an existing paned's axis
  (the lesson of PR 229's clamp bug).
- `paneldock.PanelDock`: mirrors every tree mutation onto real `Gtk.Paned`s,
  each with a `PanedSizer`. Public surface: `open_page(widget, side, focus)`,
  `reveal_page`, `move_page`, `rotate_page`, `swap_home`, `maximize_page` /
  `restore_maximized`, `panel_terminal` / `panel_terminal_showing`,
  `show_home`, `set_home_position`, `capture_layout` / `restore_layout`,
  `capture_shell_texts`.
- `panelstrip.PanelStrip`: a strip of pages implementing the duck-typed
  protocol — `page_kind` (class attr: `shell`, `pr`, `composer`,
  `attachments`, `git`), `page_title()`, `page_icon()`, `grab_page_focus()`,
  `has_page_focus()`, `page_busy()` (busy → the X confirms), `apply_settings(
  dict)`, optional `page_closed()` (a real close, not a transfer — last chance
  to rescue state) and `holds_escape()` (keep Escape from the maximize
  restore). Pages may emit `bell` and `shell-exited`; the strip wires those on
  `page-attached` and unwires on `page-detached`, so they follow a page moved
  with `Adw.TabView.transfer_page`. Strip signals: `empty`, `bell`,
  `page-touched(widget, arrived)`. Shells come from an injected
  `shell_factory(sandboxed=False)` (avoids a terminal.py import cycle),
  always called with the keyword — a factory that can't build the
  sandboxed kind must raise rather than hand back a plain shell under
  that title (the four check scripts' fakes take and ignore it).
- `panedsizer.PanedSizer` + `panelsizing` (pure arithmetic): remembers an
  end-child size per key, re-applies it across settle passes
  (50/150/300 ms) while a gate stays up, cedes to a live user drag
  (`is_recognized()` gesture on the paned), never records a clamp. An unmapped
  paned (a background tab) parks the apply on `map`.
- `paneldnd`: per-tab custom `DragSource`s (native Adwaita tab drags can't be
  seen by our `DropTarget`s), `DropZones` overlay (geometry in `dockzones`),
  guard wiring. `tabguard` (GTK-free policy) bounces native Adwaita tab drops
  that land in a view of the wrong group (session bar / editor / dock) — DnD
  is process-global in libadwaita with no accept API, so it is undone on
  `page-attached` rather than prevented.
- `panellayout`: (de)serialization of the `panel_layout` entry — `mode`
  (shells' home edge), `sizes`, and the split tree with `{"terminal": true}`
  / `{"strip": {open, home, selected, pages}}` / `{"split": "h"|"v", size,
  managed, a, b}` nodes. `validate` drops malformed trees whole; `prune` drops
  page kinds this build can't rebuild; `from_legacy` converts the pre-tree
  shape. A strip saved `open: false` is hidden, not closed.
- `panelhistory`: one plain-text scrollback file per shell under
  `~/.local/state/collins/panel_history/`, keyed by a persistent **ordinal**
  (never renumbered; pages move between strips); `save_all` takes the live
  mapping as an explicit keep-set. The service
  writes it (below).

## The rules

**Join, don't split.** `open_page(side="right"|"below")` lands a page as a
tab in the first strip past the terminal on that side; only an axis with no
strip splits. Five PRs would otherwise shred the dock. Two things still split
an occupied axis, and only where the column is **free**: `_split_is_free`
asks whether the terminal is already wider than `terminal_max_width` (its
`Adw.Clamp` stops growing and centers, so the gutter is unused width) and
whether the column — measured at the width it would really open at, the
app-wide seed else the complement of `DEFAULT_FRACTION` (0.62 is the
terminal's share, so a new column gets 38%) — fits there above
`MIN_SPLIT_SIZE`. Only "right" is gated this way; bottom pages always join.
With no seed a free split needs a ~1950 px terminal (a ~2400 px window).

**Ctrl+J is bound to a terminal, not a strip.** `panel_terminal` is the first
shell opened in the session and, once that closes, the next shell to
*arrive* in any strip. `panel_terminal_showing` is the toggle state — false
when stowed, when its strip is hidden, and when it is a background tab of a
visible strip (press one fronts, press two hides). A terminal alone in its
strip hides the strip; one sharing a row is lifted into `_StowPane` (a
never-shown `Adw.TabView`) so its neighbours stay put. The *home strip* now
only means "which edge the shells sit on / which divider the home size seed
speaks for"; `show_home()` guarantees a shell in it, so a home pointing at a
shell-less strip conjures a second terminal on the old edge.

**Size seeds are scoped by axis, not kind.** `panel_size_{bottom,right}` for
the shells' home strip, `page_panel_size_{bottom,right}` for the strip docked
pages share (`state.panel_size_key(scope, mode)`). A new page kind inherits
the "page" scope — don't invent a size setting. Per-session sizes ride the
serialized tree's `size` field. A page may declare `column_floor` (the dock
spends free gutter past `terminal_max_width` on a column at least that wide,
doubled when the gutter pays — `panelsizing.spare_floor`; the PR page's 320)
and `column_seed` (the least its column *opens* at whether or not the gutter
pays, paid by the terminal if need be — the git page's ~700, what its own
size request used to force before its sidebar became collapsible). Both are
seeds only: a size the sizer recorded from a drag wins (`PanelDock.
_column_floor`).

**Maximize** transfers the page into `_MaxPane` (a bare `Adw.TabView`, no
bar) so it keeps its `Adw.TabPage`; the host rewires `shell-exited`/`bell`
itself, the emptied strip is *not* collapsed (guard in `_collapse_strip`),
and dock-wide walks (`_strip_pages`) re-insert the lifted page for
scrollback saves, busy checks and settings fan-out. The maximized page owns
the keyboard: `grab_terminal_focus` redirects to it, a root focus trap
bounces focus that lands under it, and a CAPTURE-phase bare Escape restores
unless `holds_escape()` (a shell with a running command) says no
(`panelkeys.escape_restores`, GTK-free).

**Quiet opens need two fixes.** One is the strip's one-shot `_quiet_focus`,
which keeps a selection from queueing `grab_page_focus`. It has to be up
round every call that can select, and `Adw.TabView` selects by itself: the
first page appended to an empty view, whatever `select` says, and any page
transferred in. So `add_page` holds it round `append`, and a page that was
lifted out (stowed, maximized) comes back through `PanelStrip.take_page(...,
focus=)`, never a bare `transfer_page`. The other is the unparenting: the
terminal re-placed under a new paned, or a lifted page that holds the
keyboard transferred back, makes GTK move the focus after the next frame.
`_hold_focus(root, keep)` answers it, right after the surgery, before
anything else can take the keyboard: with `Gtk.Root.set_focus`, not
`grab_focus()`, nor `Gtk.Window`'s `set_focus`, which select an entry's text
so that the next key replaces it. **Setting the focus it already has is not
enough** for a widget that was unparented: no focus moves, so nobody points
the new parents at their child, and Tab, which walks those links down from
the window, starts from the wrong end (Shift+Tab out of the composer went
into the shell just opened, and the next letter with it); and a VTE that was
realized again has a new input method context that never hears `focus_in`.
So the focus goes to None and back, inside the call, and GTK sets the links
up to the window. A widget that was *not* unparented (every link in place)
is spared that, since it would interrupt an input method composing there.

`open_page(focus=False)` holds it the same way, right after its split. It
used to put it back from a default idle, which a busy frame clock starves:
the keys went to the new divider until it ran (CI on `main`, 2026-12-23,
`check_tabless_prs.py`). The idle that is left, `_quiet_focus`, only takes
the keyboard back *out of* the page that opened.

Known, not yet done: a page that opens quietly into a tab row that holds the
keyboard still takes it (Adw selects it at once), and gives it back from the
idle to a page now hidden behind it; `reveal_page(focus=False)` and
`show_panel_terminal(focus=False)` joining such a row leave it in the shell;
a page that closes while another has
the keyboard, a shell exiting by itself say, hands it to the tab Adw selects
next to it, through `_on_selected`; and after a quiet open the
`:focus-within` flag may sit on the wrong paned (styling only).

Any unasked-for open (auto-opened PR page, attachments docking itself,
`run_in_terminal`) must go through `focus=False` on both the fresh-page and
already-open (`reveal_page`) branches. Don't reinvent a `quiet` flag. Only a
presented window shows any of this: `check_panel_layout.py`'s
`check_quiet_terminal` and `check_quiet_page`, and `check_terminal_tools.py`
in the app. Assert the
window's `get_focus()` *and* the links (`broken_links` in both); never
`has_focus()`, which is False in a window that is not active.

**Schedule unbidden surgery a beat out.** Opening a page from the idle inside
the footer-chip rebuild cascade segfaulted GTK's Wayland backend;
`_on_hub_pr_attached` uses a 250 ms timeout. A widget `_split_leaf` just
reparented reports `get_width() == 0` until the next layout pass, so two
opens in one frame make the second join.

**The sandboxed shell is a shell.** `PanelTerminal(number, plan_lookup=…)`
runs `$SHELL` inside the session's bubblewrap box (see
`collins-sandboxed-sessions`) with `page_kind` still `"shell"` and a
`sandboxed` attribute: history, busy checks and layout persistence hold
(`page_state` adds `"sandboxed": True`, `_restore_node` passes it to
`strip.new_shell(sandboxed=True)`), the title is *Sandboxed shell N* on
the dock-wide numbering, and Ctrl+J never binds to one
(`_on_page_touched`). `open_shell_page(sandboxed=True)` sits one beside
the last shell page; the strip's tab menu offers *New sandboxed shell*
while `set_sandboxed_shell_offer` says there is a plan.

## Panel shells on the pty server

A `PanelTerminal` (PR-1.8 of the split, spec §3.15; PR-1.9 made it the
only kind) does what the session tab does (see `collins-terminal-tab`,
"The tab on the pty server"): its `terminal` is a
childless `ptyclient.ClientVte` and `_view` a `ClientTerminal` over a pty
of kind `shell` on the service's `PtyServer`, through the shell's **own**
`PtyClient` on the app's link (`terminal._pty_client`, one per shell;
PR-1.12b). `_view` is
the glue, as the tab's.

- **Spawn.** `_service_spawn`: a `spawn` request (`kind` `shell`, the cwd,
  the VTE's grid) and `attach`; the service runs `$SHELL` with its own
  environment and **no** progress declarations (a panel shell never had
  them). It returns once the child has exec'd, so `_child_pid` is set at
  once (the e2e checks read `proctree.process_cwd(shell._child_pid)`) and
  input queued before the spawn is sent straight after. A refusal is fed to
  the widget where a spawn error goes. A sandboxed shell asks with
  `sandbox` and the session's `sandbox_box` (`box_lookup`); the service
  finds the plan by the box (`ServiceCore`'s `sandbox_plan`, over the
  service's `Session`s), spawns
  `providers.sandboxed_shell_argv(plan, $SHELL)` and queues the `cd` into
  the workspace itself; `sandbox_plan` is the pty's `plan`. The client
  still checks `plan_lookup()` first, so "no plan" is the same message and
  the same retry on the next show.
- **The cwd is the service's to judge (D39, PR-2.8).** `_spawn` sends the
  cwd it was given (no `Path.is_dir`); the service starts the shell there
  or, when that is no directory on its machine, in its `$HOME`
  (`core.spawn_cwd`), and the reply's `cwd` is kept as `started_cwd`.
  `_sync_cwd` (the panel shown again, `follow_cwd`'s worktree offer) asks
  `fs.stat` off the main loop and types the `cd` when the answer lands,
  if the shell is still idle and still elsewhere (`_cd_seq` drops an
  older ask); a path that is no directory there types nothing. So the
  `cd` is asynchronous: an e2e check waits for `process_cwd`, and a bare
  `PanelTerminal` with no link (`apilink.current()` None) never moves.
- **Reads go to the service.** `capture_contents()` is the screen model's
  (the `pty.capture` request), `has_running_command()` / `_shell_pid()` /
  the cwd `follow_cwd` and `_sync_cwd` compare against are the pty
  server's (`Pty.has_running_command`, `Pty.shell_pid` with the box's
  inner shell, `Pty.process_cwd` from `/proc`), all through the `pty.info`
  request (PR-1.12a). A shell's
  `spawn` names its tab's session by `handle`, so the service re-files
  its history when that session resolves, and the shell gets its
  **owner**: `Pty.owner`, the agent pty of the session the handle names
  (`ServiceCore._owner_of`; none for a handle that names nobody), in its
  row and read back by an adoption, which is who a program in the shell
  acts for (`find_shell_owner`). A `panel.key` with a `handle` moves it.
  A handle is unique across service lives, so the tab names its shells
  again whenever its session's handle changes
  (`TerminalTab._on_session_event` → `_rekey_panel_shells`): a tab opened
  on a running session learns the handle after its restored shells were
  spawned (`check_detach_reopen.py`). Typing (`run_command`, the
  `cd`, Ctrl+L) is input frames (`_write`); `note()` is a `paint`.
- **The history.** `TerminalTab.save_panel_history`
  hands the service the key and `{ordinal: shell.history_source()}` (the
  pty id, or the widget's text for a shell with no pty) and
  `ServiceCore.write_panel_history` writes each from its model
  (`PtyServer.capture`: the live model; a pty already gone has none, its
  model file removed with its row) with
  `panelhistory.save_all`'s keep-set, path and cap. The moments are the
  same three (a draft save, the tab's close, the quit), and at the tab's
  close the window then ends the shells (`tab.release_panel_ptys()`, after
  the saves), so the write is the shells' last word. A reopened shell's
  saved text is fed to the widget at once and **painted** into the new
  pty's stream right after the attach, before the main loop can read the
  shell's first byte (`_history_paint`, in `TEXT_MAX` pieces); a sandboxed
  shell with no plan yet keeps it for the spawn that finds one.
- **A shell closed by `exit` loses its history.** Its page closes and its
  ordinal drops out of the next save's keep-set. When a shell's child exits
  with its page still open, the service writes the history itself from the
  model (before the model is dropped) under the key `spawn`'s `history` or
  a `panel.key` request gave it; once the page is closed for good the key
  is none, so a closed shell's history goes with it.
- **The end.** `pty-exited` is `child-exited` (`_on_pty_exited`); the X
  closing a shell page calls `page_closed()` → `release_pty()` (`close`,
  detach, the client closed; idempotent), and so do the shell's own
  `destroy` and the tab's (`release_panel_ptys`), for a window closed with
  idle tabs that never sees a close-page. `clear()` asks the service to
  `clear` the shell's model (a fresh one; the modes stay in the tracker),
  re-attaches to be redrawn from it, then sends Ctrl+L.
- **The theme.** `apply_settings` sends the shell's colours as the
  `theme` event (`ClientTerminal.set_term(_service_term(theme, terminal))`,
  the tab's builder shared). The term is the client's (the client's
  `term`, read by its sinks), and a pty's queries are answered from its
  active client's (`PtyServer.pty_term`; the last one seen while none is
  active), so the service answers as this terminal would even beside a
  new-chat screen with no agent pty.

**A closed page stays closed.** `PanelDock.capture_layout` answers None for a
dock with no strip, no size and no shell ever, which is a dock nobody used and
also one whose restored pages were all closed. Only the tab can tell them apart
(`TerminalTab._layout_restored`, set as `restore_panel_layout` accepts a record):
restored and empty is saved as `{"mode": …}`, never restored and empty leaves the
saved layout alone. Every switch away from a session is a save and every switch
back a restore, so a page wrongly kept is back at each look. Restore in the same
call that adds the tab, or a quick switch saves before the layout is there; set
the flag nowhere else. `check_panel_layout.py`'s `saved_records` holds it.

**With no `shells` family** (server-side spec D5) there are no shell pages: the
footer's toggle and the strip's add button are hidden, `show_panel` and
`open_panel_shell` do nothing, and a saved layout's shell, PR, attachments or git
page does not come back when its family is gone (`TerminalTab._restorable_kinds`,
through `panellayout.prune`). That pruned dock is a view and is never written
back: `capture_panel_layout` answers the record it was given (`_layout_record`)
and `save_panel_history` leaves the history alone, so a family-less hello costs no
saved page (ruling 20). A hello that lists the family again brings the record back
with no reopen, a beat later and with the keyboard kept
(`TerminalTab._sync_saved_records`), when the dock is still the view it opened as
with no page in it: `restore_layout` only rebuilds into a fresh dock, so a view
holding a kept page (a git page, a docked composer) or one the person changed keeps
its record until the tab is reopened. A hello that loses a family closes nothing.

## Adding a page kind

1. Implement the protocol on the widget; give it a `page_kind`.
2. Make it persistable only if it can be rebuilt from a small dict:
   `TerminalTab._make_panel_page` is the factory, `panellayout.prune`'s
   allow-list in terminal.py names the kinds, and `page_state()` returns
   what to save (a PR page saves its URL and re-gates it on restore; the
   composer saves nothing but its placement).
3. Open it with `self._dock.open_page(widget, side, focus=...)`; front an
   existing one with `reveal_page`. Provide `page_closed()` if closing loses
   something the tab should keep (the composer hands its text back).
4. Exercise with `scripts/check_panel_layout.py` (real strips, no VTE; the
   saved records at its end in a real App) and
   the sizing checks (`check_panel_resize_save.py`, `check_panel_bg_tab_
   width.py`).

## Footguns

- `PanelTerminal.has_page_focus` is a bare `terminal.has_focus()`, which is
  False under a headless compositor; probes of the focus tier must monkeypatch
  it to a `root.get_focus()` ancestry test (as `PrViewPage` does).
- The rotate shortcut resolves its target by focus, then the `page-touched`
  record (`_recent_page`); the button knows its strip, the keystroke doesn't.
- `panel_tab_drag_handles` rides private `AdwTab` internals; the drag source
  must take Adwaita's `AdwTabBox` gesture out of the chain
  (`set_propagation_phase(NONE)`) rather than race it — `Gtk.DragSource` has a
  100 ms deadband that a flick loses.
- An emptied strip collapses from an idle; space scripted steps ~700 ms apart.
- Hidden ≠ closed: pages in a hidden home strip keep running and are saved.

Related: `collins-terminal-tab`, `collins-composer-and-new-chat`,
`collins-pull-requests`, `collins-gtk-sharp-edges`.
