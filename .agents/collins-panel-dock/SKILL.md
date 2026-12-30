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
  `page_busy()` (busy → the X confirms), `apply_settings(
  dict)`, optional `page_closed()` (a real close, not a transfer — last chance
  to rescue state), optional `page_retired()` (the whole tab goes and this page
  was not closed: *What a page's free may not do*) and `holds_escape()` (keep Escape from the maximize
  restore). Pages may emit `bell` and `shell-exited`; the strip wires those on
  `page-attached` and unwires on `page-detached`, so they follow a page moved
  with `Adw.TabView.transfer_page`. Strip signals: `empty`, `bell`,
  `page-touched(widget, arrived)`. Shells come from an injected
  `shell_factory(sandboxed=False, reach=False)` (avoids a terminal.py import
  cycle), always called with the keywords — a factory that can't build the
  kind asked for must raise rather than hand back a plain shell under
  that title (the check scripts' fakes take and ignore them).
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
  `page-attached` rather than prevented. The guard outlives every tab, so it
  holds no view, dock or page (`weakly.ref`); nor does the dock hold the last
  page that was in front (`_recent`).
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
A page with `joins_own_kind` (the PR page) skips all of that while another of
its kind is docked: it joins that one's strip, on either side, spare width or
not (`_strip_of_kind`; of several, the one last touched).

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

**What opens by itself never moves the keyboard.** Three things would, and
each has its one answer.

*A selection.* `PanelStrip._selecting(focus, fronted)` goes round every call
that can change the selected tab. `Adw.TabView` selects by itself: the first
page appended to an empty view, whatever `select` says, any page transferred
in (a stowed or maximized page comes back through `take_page(..., focus=)`,
never a bare `transfer_page`), and the neighbour of a page that closes. Quiet,
it keeps `_on_selected`'s queued grab down with the one-shot `_quiet_focus`.

*Adw's own hand-over.* A page that holds the keyboard as it goes behind gives
it to the one coming forward, inside the selection. So a quiet front over the
page being typed in parks the keyboard first, on **the strip itself**
(`Gtk.Root.set_focus(root, strip)`; the strip is not focusable and is no tab
stop otherwise): the tab is fronted, and keys go nowhere until the person
clicks or moves the focus (the user's ruling of 2026-12-22: "bring it to the
front without the keyboard"), also once the covering tab has gone and theirs
is in front again (their ruling of 2026-12-23). From there Tab goes to the row's tab (Left and
Right pick a neighbour, a person's own pick, which gets the keyboard), and
Shift+Tab to what precedes the strip (`do_focus`: a `Gtk.Box` would send it
into its last child, the fronted page). `_on_key` swallows the arrows, on
which `Gtk.Window` moves the focus: to someone still typing at a shell they
are its history. `has_page_focus` counts the strip as its pages, so hiding or
moving it finds the keyboard a new home; it asks the window (`holds_focus`)
and not the pages, which report nothing. Not `set_focus(None)`: arrows and
Tab would start the window over. `holds_focus(widget)` is the question to ask
("is it in there", by the window's word).

*Surgery.* The terminal re-placed under a new paned, or promoted as a strip
collapses, or a lifted page that holds the keyboard transferred, makes GTK
move the focus after the next frame. `with dock.focus_held():` round the
surgery answers it, at every site: the splits of `open_page`,
`_open_panel_terminal` and `_unstow`'s fallback, `maximize_page`,
`restore_maximized`, `_collapse_strip`, `swap_home`, `set_home_position`,
`move_page` and `split_move` (so rotations, *Move to* and drops),
`restore_layout`, and the tab's `_restore_saved_records` and the four that
move a live view between the overlay and a page (`dock_composer`,
`undock_composer`, `dock_attachments`, `undock_attachments`). **A grab queued
behind the surgery does not stand in for it**: which of the grab and GTK's
move comes first is the machine's to say. Grab first, the widget has the
focus already and no link is set; frame first, the keys typed until the grab
go to a `Gtk.Paned`. **Nor may one be left inside a hold**: it moves the
keyboard the hold has just kept, off the row into a tab nobody picked, or
within a page to its first choice (the newest attachment, not the one the
person is on). `_on_selected` queues one for every tab a transfer fronts, so
`transfer_to` and `select_widget` in there get `focus=False` too. Two helpers
do it. `_carrying(widget)` is for the person's move of one tab (`move_page`,
`split_move`, `maximize_page`, `restore_maximized`): it grabs only if the
keyboard was not in the page already, and else keeps it at the very spot.
`_hold_through_swap` is `swap_home`'s, which picks no tab: the keyboard ends
where it was, or on the row if what held it is now behind another tab.
`focus_held` ends in `_hold_focus(root, keep)`, right after the surgery,
before anything else can take the keyboard and never from an idle: a busy
frame clock starves those, and the keys went to the new divider until it ran
(CI on `main`, 2026-12-23, `check_tabless_prs.py`). It sets the focus with
`Gtk.Root.set_focus`, which withdraws GTK's move; not `grab_focus()`, nor
`Gtk.Window`'s `set_focus`, which select an entry's text so that the next key
replaces it. **Setting the focus it already has is not enough** for a widget
that was unparented: no focus moves, so nobody points the new parents at
their child, and Tab, which walks those links down from the window, starts
from the wrong end (Shift+Tab out of the composer went into the shell just
opened, and the next letter with it); and a VTE that was realized again has a
new input method context that never hears `focus_in`, so composing Chinese or
Japanese at the agent stays off. A grab of the widget that already has the
focus is the same no-op, so a `focus=True` path that lifts the page being
typed in needs the hold too (`maximize_page`). So the focus goes to None and
back, inside the call, and GTK sets the links up to the window itself, the
overlay the maximize pane floats in included. Never set links by hand: that
mends Tab and leaves the input method out. A widget with every link in place
was *not* unparented and is spared the trip, which would interrupt an input
method composing there; so holds may nest. The trip fires
`notify::focus-widget` twice: a listener has to take a None (the maximize
trap does nothing on it).

*A page that takes the keyboard by itself* as it comes on screen is answered
last, at the end of `open_page(focus=False)`: `_take_back` moves the keyboard
*out of* the page that opened, and from nowhere else, to where the open found
it (nowhere included, or the row if that is behind the new tab). At once too:
from an idle it would undo the click of a person who went into the page.

A shell that ends closes its tab through `PanelStrip.close_exited`: the
neighbour gets the keyboard from the shell that ended and from nowhere else.
A person's X, chord or menu close is not quiet, and hands it over as ever.

Known: a row or pane that stands on empty after the page being typed in left
it (a page maximized, or put back) keeps its `:focus-within` flag: the page
took the focus along (styling only; nothing here is styled by it). Stowing the
terminal out of a shared row while it has the keyboard gives it to the row's
next page, not to the agent (`_on_selected`'s grab runs after
`hide_panel_terminal`'s). A queued grab does not ask whether its page is still
on screen: Ctrl+J pressed twice before the main loop is idle leaves the
keyboard in the hidden terminal, and a page the user opened just before a
quiet front over it can take it back from the row while hidden.

A page that closes with the keyboard in it is still the window's focus widget,
out of the tree, until the next frame. `_on_strip_empty` withdraws GTK's move
then, and `_collapse_strip` reads "not in this window" as "it was in here", so
the last page of a row closing gives the keyboard to the agent in either
order. That is the one place a widget that has left the window is set as the
focus again, and only because the collapse owes the keyboard a home;
`_hold_focus` refuses one, which would otherwise be held on to for good. Also
when it has nothing to collapse, another page having opened in the strip
meanwhile: whoever withdraws GTK's move owes the keyboard a home on every way
out.

Any unasked-for open (auto-opened PR page, attachments docking itself,
`run_in_terminal`) must go through `focus=False` on both the fresh-page and
already-open (`reveal_page`) branches. Don't reinvent a `quiet` flag. Only a
presented window shows any of this: `check_panel_layout.py` from
`check_quiet_terminal` on, and `check_terminal_tools.py` in the app. Assert
the window's `get_focus()`, the links (`broken_links`, in
`scripts/e2e_focus.py`) *and* that the widget heard of the keyboard since it
was last realized (`Told` there), in both orders of landing and frame
(`landings` there; `check_moves` is a table of every move); never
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

**The Local terminal is no shell**: `localterminal.LocalTerminal`, kind `local`,
the person's own shell on the window's machine, with a child of its own and no
pty of the service's. `shell_pages()` leaves it out, and so do Ctrl+J, the history,
the saved layout and the agent's tools; `terminal_pages()` has both kinds, for what
asks before a running command is ended (`TERMINAL_KINDS`). It goes with its tab.

**The Network terminal is a shell too**, one in its session's client network
(`collins-client-reach`): `PanelTerminal(network=True)`, the title is
*Network N* or *Network N (ended)* (short, or a tab of ordinary width fades out
before the number), `page_state` adds
`"reach": True`, `_restore_node` and `open_running_shell` pass `reach=`, the
strip's menu offers *New network terminal* while `set_network_shell_offer` says
so, and Ctrl+J never binds to one. What differs from the sandboxed one:

- **Its kind is the service's word** (`_take_reach`, after every attach), so it
  can change under a page: `title-changed` has the strip draw the tab again,
  and `_on_page_attached` draws it as well, since it can move while the page is
  in no strip.
- **A page can have no shell and wait** (`_waiting`, `unstarted`): the banner
  says so, `history_source` is the text it was restored with, and `retry_reach`
  starts one when the tab hears of a network (`_sync_network_shells`) or the page
  is mapped. Only a page on screen tries; never call it for a hidden one. The
  terminal tools pass over it (`mcptools.tool_shells`), and never pick one whose
  network is over by themselves (`collins-session-mcp-tools`).
- **A restore can leave one out**: `panellayout.prune(…, keep=)` drops a saved
  page whose shell is gone (`_not_a_gone_network_page`), from the record itself in
  a local window once `panel.list` has answered (`_shells_listed`,
  `reachstatus.drops_gone_page`: a list that failed reads as an empty one), from
  the view alone where the service lists no `reach-shell`.
- `tabguard` bounces every page out of another tab's dock; of this one the person
  is told (`stays_with_its_session`).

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
- **The ordinal is the service's to settle** (`PanelShells.ordinal_for`): the
  `ordinal` a `spawn` asks for stands, 0 included (a restore spawns its pages
  in layout order, so the shell of ordinal 0 may come after the one of 2),
  unless a live shell of the session has it. That one, and a spawn with no
  `ordinal` field, gets the next one above them all (one being closed counts
  for nothing: a tab put away and reopened right after asks for the ordinals of
  the shells it has just closed). The reply's `ordinal`
  says which; one filed under another key later (`panel.key`, the session's id
  bound) moves the same way where its own is taken. With neither a `history` nor
  a `handle` that names a session there is nothing to clash with.
  **The page takes what the reply says** (`PanelTerminal._file_under`: `hist`,
  and `PanelDock.note_ordinal`, which keeps the next one proposed above all it
  has seen): the shell's own exit writes its history under that one, so a
  layout or a history saved under the one asked for names another shell's file.
  A restored page's saved ordinal goes in **before** the spawn
  (`strip.new_shell(hist=…)`).
- **Found again** (`TerminalTab.find_live_shells`, once a tab has opened a
  session, running or resumed, and before `restore_panel_layout`): `panel.list`
  by the session's id, or by the agent pty with none yet; any failure is no
  shells, and a fork or a new chat asks nothing. `restore_layout(…, live)`
  attaches the page saved under a live ordinal (`open_shell(attach=pty)`: the
  pty's grid first, then the attach, whose redraw is the whole scrollback, so
  the saved text is not painted), as the kind the *service* says; a pty gone
  meanwhile falls back to a spawn with the text. What no page took waits in
  `_live_shells` and gets one `_PR_PAGE_SETTLE_MS` later
  (`PanelDock.open_running_shell`: behind what is in front, no focus), or at
  once when the person asks for the panel first (`show_panel`,
  `open_panel_shell`), or Ctrl+J would open a shell beside those found. A
  `--continue` asks when its id is known. **So does every open tab when its
  link comes back** (`MainWindow.reattach_tabs`, **before** its shells
  re-attach, which would spend the mark of *The front*): a shell a page shows,
  by its pty, keeps that page; one opened while the link was down gets one. A
  second ask takes over what the first left waiting, and one that fails lets it
  wait on. `scripts/check_panel_survives.py`.
- **The front** (`_front_found_shell`): the entry with `front`, the shell the
  agent last typed into while no client showed the session, is brought forward
  the same beat after the list, through `reveal_panel_shell`, the road of a run
  with a tab there: its tab selected, a hidden strip shown, no focus. It has a
  timer of its own beside `_found_source`, since `_take_found_shells` calls
  that one off when the layout took every shell, and it opens the pages still
  waiting itself. The layout's own selected tabs are restored first, and it
  wins over them. The mark is the service's, and the attach of the page takes
  it off, so nothing here remembers what was shown: a list that failed brings
  nothing forward, and the mark waits for the next tab if the shell was not
  attached. A tab closed before the beat, or gone with its window
  (`_save_panel_data` closing), calls `settle_front` right before its layout is
  saved, which selects that page there and then: its attach has spent the mark,
  so the layout is what carries it to the next tab. It never opens a page (one
  not attached is marked still). `_drop_front` as the tab goes any other way.
  After a reconnect a terminal used while the link was down comes forward the
  same way. `scripts/check_tabless_tools.py`.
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
  (`PanelShells.last_text`: the live model; for one that has just ended, what
  its exit wrote, since a stopped session's shells go with its agent and the
  window's save as it hears of that comes after; for one gone that wrote
  nothing, nothing) with
  `panelhistory.save_all`'s keep-set, path and cap. The moments are the
  same three (a draft save, the tab's close, the quit), over the app's link:
  at the tab's close its own client is closed already. A close that ends the
  shells does so after the saves, so the write is their last word; for one that
  detaches them the file is the fallback, painted only if the shell is gone by
  the time the tab is back. A reopened shell's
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
- **What ends one is the service's rule** (`service/panelshells.py`, whose
  docstring has it whole; `tests/test_shell_life.py` holds it on real ptys). A
  shell belongs to its session (`PanelShells.of_session`: filed under its id, or
  a panel of its agent pty), and three things end it: its own child or a close
  of it, its session being **stopped** (a client's `close` of the agent pty in
  any mode marks `SessionRecord.stopped`, taken back only by a `close.end` on a
  pty still open, the close called off, and never for a session put away
  (`put_away`), and `_on_pty_exit` ends the shells after that pty) and its session being put away
  (`ServiceCore.end_sessions(…, sessions=)`, whether or not it runs; a trash and
  a delete wait for them). **Not an agent that left by itself**: `force_close`
  marks nothing, because the orphan sweep of a shell alone goes through it too,
  and `ServiceCore.ask` (no client) marks nothing either. What outlives its
  agent is taken over by the session's next one (`take_over`: `handle` and
  `owner`), found meanwhile by `panel.list`. A shell nobody could ever find (no
  key or a draft's, no live owner) gets `SHELL_ORPHAN_HOLD_S` from its last
  detach, from an adoption, from its owner's exit; `judge` is the one place that
  starts and calls off that hold, so call it wherever a key, an owner or an
  attachment moves. A pty adopted with no row (`Pty.unrecorded`, in its row from
  then on) is never judged: it may be an agent.
- **What the window ends** (`MainWindow._on_close_page`): a detach
  (`_detached_pages`) detaches the shells
  (`TerminalTab.detach_panel_ptys`), every other close ends them
  (`release_panel_ptys`, found ones no page shows yet included). For a session
  whose agent left by itself that is the only thing that does.
  `TerminalTab.keeps_shells()` turns the first into the second: no
  `shells-kept`, a new chat, a CLI that has exited, or nothing to find them by.
  **It reads the session's facts and never `_view.pty`**, which `detach_pty`
  has cleared by then. A fork with an id of its own is a session like any other
  (`tab.fork` is off from its first `session` event); one that wears its
  origin's id has no key, and its live agent pty is what its shells are found by.
- **A shell in its session's client network** (a `spawn` with `reach`;
  `collins-client-reach`, "A terminal in the namespace") is a shell of its
  session in all of this: found, taken over, kept and ended as the others are.
  Its namespace is `Pty.reach`, one launch's for good, and its `owner` follows
  the session like any shell's; neither the `history` of its `spawn` nor a
  `panel.key` takes it to another session (`PanelShells.stays`: the reply says
  nothing of it). Nothing tells a shell by
  its owner which network it is in: that is `Pty.reach_fact`, `joined` or
  `ended`, there in `panel.list` and the attach reply.
- **A sandboxed shell holds its box** (`PanelShells._hold_box`, beside the
  agent's own hold), so the box of a session that never got an id is not removed
  under it as the agent goes; the last one out forgets it.
- **The end.** `pty-exited` is `child-exited` (`_on_pty_exited`); the X
  closing a shell page calls `page_closed()` → `release_pty()` (`close`,
  detach, the client closed; idempotent). **Its free ends nothing**: a
  `PanelTerminal` has no handler on its own `destroy`, so a shell's process ends
  by `page_closed` and the tab's `release_panel_ptys`, or is left running by
  `detach_panel_ptys`, and by no other road (*What a page's free may not do*).
  `clear()` asks the service to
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

## What a page's free may not do

A closed page is freed in the close itself, with its strip when it was the last
(`check_widget_leak_panels.py`). The dock holds its strips and pages; a strip has
the dock (`page_mover`), a menu's targets and the tab a menu is on as
`weakly.ref`s, and every handler and callback here goes through `weakly`. So a
page kind that forgets that leaks its strip too. A drag carries the strip and the
page (`PageDrag`), which GTK keeps until the next drag, so its end empties it. The
pointer's half of that no check holds: `realdrag.py` in the spec's assets drags a
tab with XTEST, under Xvfb.

**A terminal's process must not hang on it.** What becomes of it, by the way its
page goes (held by `shell_move`, `local_close` and `check_panel_survives.py`):

| The page | A panel shell | A Local terminal |
| --- | --- | --- |
| moved, rotated, maximized, stowed with Ctrl+J, its tab handed to another window | runs on | runs on |
| closed (the X, a chord, the menu), or `exit` typed | ends | ends |
| its tab put away by a switch, detached, or gone with its window | runs on, found by the next tab | ends |
| its session stopped | ends | ends |

Each end is said by somebody: `page_closed` from the strip's close funnel, or the
tab's `release_panel_ptys` / `detach_panel_ptys` (which end the Local terminals
too). Nothing may rely on the free, whose moment is anybody's to move.

**When the whole tab goes, no page is closed**: the strip's funnel never runs.
`TerminalTab.retire()` calls `PanelDock.retire()`, which first has every sizer say
the size it was still waiting to announce (`PanedSizer.flush`; the capture of the
layout does so too, or a divider let go of within half a second of the switch would
be lost with its tab), then calls the optional **`page_retired()`** on every page,
a stowed and a maximized one included: let go of what outlives you (the PR page the
hub and the style manager, the git page its `git.watch` and the style manager), **end
nothing**. `PanelTerminal` and `LocalTerminal` have none, on purpose: whether their
shell runs on was settled before. A page whose `page_closed` drops a subscription
has both, `page_closed` calling `page_retired`. A tab handed to another window is
not retired; `MainWindow._adopt_page` tells the tab (`moved_to_window`), whose dock
arms a maximized page's focus trap on the window it is in now.

`docktree`'s nodes know their parent weakly: a strong one made the tree a cycle,
and every strip with its terminals waited for the collector. The dock's
`_max_host` is above it and weak too. One road
says nothing at all: a window closed with no tab to drain leaves its shells
attached until the app goes.

## Footguns

- Whether a page holds the keyboard is asked of the window
  (`panelstrip.holds_focus`, `PanelStrip.has_page_focus`), never of the page:
  a widget's `has_focus()` is False in a window that is not active.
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
