---
name: collins-gtk-sharp-edges
description: >-
  Verified GTK4 / libadwaita / VTE / GtkSourceView / Pango / GSK / CSS
  behaviours that have bitten Collins and are not specific to one feature:
  measurement and allocation, focus and hit-testing, dialogs and rows,
  popovers and menus, icons and glyphs, CSS animation and rendering, GdkPixbuf
  and images, VTE reads, headless capture and probe traps. Use when writing or
  debugging any widget code in Collins, when a layout, focus, tooltip, icon or
  animation "looks fine in code" but renders wrong, or before reaching for a
  GTK API that has a documented C idiom (it may not hold in PyGObject).
---

# GTK, libadwaita and VTE sharp edges

Each item is something measured on this codebase (GTK 4.22, libadwaita 1.9,
VTE 0.84, PyGObject 3.56 on the dev box; floors are GTK 4.10 / adw 1.5).
Feature-specific traps live in the feature skills; these are the general ones.

## Measurement and allocation

- **`do_size_allocate` on a `Gtk.Box` subclass is never called** — Box
  allocates through its layout manager. React to window resizes via the
  surface's `notify::width/height` (fires for maximize too; `notify::
  default-width` tracks only the floating size). `Gtk.ScrolledWindow` has no
  layout manager, so *its* `do_measure` is a real hook — used to cap a list at
  N rows by summing the first N children (set `propagate_natural_height`,
  return `-1` for baselines).
- **`Gtk.Picture` has no height-for-width**; in a narrow column it asks for
  the full natural height. Subclass with `do_get_request_mode →
  HEIGHT_FOR_WIDTH` + `do_measure`; a ScrolledWindow column allocates children
  their **minimum**, so the minimum must be the real height; `measure(
  VERTICAL, -1)` must report a bound that holds at every width (use a floor
  width) or GTK warns per measure. The slot must be a `Gtk.Box`, not an
  `Adw.Bin` (constant-size layout cuts height-for-width off).
- A `Gtk.Stack` measures as its largest page whichever shows — swap a word for
  a spinner without the button changing width.
- `Adw.BreakpointBin` needs `set_size_request` on **both** axes or it warns
  per allocation; a changed breakpoint condition isn't re-judged without
  `queue_resize()`.
- `Gtk.Label.set_lines(n)` caps lines **per paragraph** (Pango negative
  height); fold multi-paragraph text by truncating the text.
- Expand flags propagate to ancestors that never set their own: a `hexpand`
  icon inside a tile splits the tile's slack.
- A widget reparented this frame reports `get_width() == 0` until the next
  layout pass.
- Screen-size thresholds use `monitor.get_geometry().width` (logical px),
  never × `scale_factor`; `get_monitor_at_surface` is None before realize.
- Allocation happens in the frame clock's `layout` phase; an idle after a
  patch reads **stale** bounds. To re-pin scroll after a rebuild use
  `clock.connect_after("layout", …)` + `request_phase(LAYOUT)`. Conversely a
  `set_value` from inside `notify::upper` (emitted during the viewport's
  allocation) is laid out against already; mark intent there and set from an
  idle. Setting an adjustment to its current value emits nothing.
- `scroll_to_iter` on a fresh text buffer stays at the top (heights are
  estimates until validation idles); re-issue `scroll_to_mark` from a
  `PRIORITY_LOW` idle.
- A `Gtk.TextView`'s natural height counts only the lines it has laid out.
  A whole-buffer write lays out the on-screen lines (the scroller's minimum)
  at once and the rest on an idle at 125 (`GTK_TEXT_VIEW_PRIORITY_VALIDATE`),
  so a grow-with-the-text box sits at its minimum for as long as the app's own
  landings keep that idle from running (seconds, in a busy window). A box
  that must be the right size on its first frame uses `growbox.HeightHold`.
  To recreate the stall, run an always-ready idle at priority 122: frames
  (120) still paint and the layout idle (125) never runs.

## Focus, input, hit-testing

- `grab_focus()` on a `Gtk.Box` subclass stops at a `Gtk.ScrolledWindow`
  child; composites need `do_grab_focus` naming the focusable leaf. Check
  `root.get_focus()`, not the return value; `has_focus()` is False headless.
- A popover's CSS ancestors are those of the button it hangs off, so
  `.tab-footer button` and its `:hover` (`background: none`) reach every button
  in a footer chip's popover: exempt the popover by a class of its own
  (`pr-menu`, `chip-popover`), and render the button hovered
  (`set_state_flags(PRELIGHT)`), since at rest it looks right.
- A synchronous `grab_focus()` inside a popover/menu action is undone when
  the popover closes and restores focus; defer with `GLib.idle_add`.
- `Adw.AlertDialog` focuses its default response — an entry in the extra
  child starts unfocused (`dialog.set_focus(entry)` as it presents); a
  focusable widget at the bottom of a tall extra child makes the dialog
  scroll to it during presentation (create it `can_focus=False`, restore
  later). `Adw.Dialog` hands focus to its first focusable widget on open.
- Presenting a newer dialog on the same host sets `can-focus` / `can-target`
  False on the older dialog's bin; `grab_focus()` inside it returns False
  with every ancestor healthy. `win.get_visible_dialog()` names what is on
  top.
- A selectable `Gtk.Label` selects all on focus (`gtk-label-select-on-focus`,
  default TRUE; off app-wide in `app.apply_gtk_settings`); unparenting the
  focused widget relocates focus **after the next paint** to the first
  focusable child of the emptied container.
- `Gtk.Root.set_focus(root, widget)` puts the focus on any widget, focusable
  or not: a place where keys go nowhere (`PanelStrip._selecting`). From a
  `Gtk.Box` Tab then enters its first child and Shift+Tab its **last** (it
  skips `gtk_widget_real_focus`'s "backward leaves the widget"), and
  `Gtk.Window` moves the focus on the arrows, with and without Ctrl.
- `Adw.TabView` passes the keyboard from the page going behind to the one
  coming forward inside `set_selected_page`, whenever the window's focus
  widget is in the former.
- `Gtk.Shortcut` + `NamedAction` consumes the key only when the action
  activates; a disabled action lets the chord fall through to the focused
  VTE.
- `set_sensitive(False)` takes a widget out of pick, so its tooltip is
  unreachable — wrap it in a sensitive `Gtk.Box` and put the tooltip there.
- GTK4's tooltip machinery ignores popover grabs (tooltips pop behind an open
  menu); `tooltipmute.py` clears `has-tooltip` on the grab's window group via
  emission hooks (hooks cannot veto; `gtk-enable-tooltips` no longer exists).
- Hit-testing stops at a widget's allocation; CSS padding grows the drawn
  background with it. Widen a target at the row with a capture-phase gesture
  (`row-column-click-redirect`). `Gtk.Widget.pick()` in a ListView row's
  indent returns the ListView, not the row's expander — resolve rows from
  coordinates. `GtkButton` claims on release; a non-activatable
  `AdwTabPage` indicator has `can-target=False`.
- A right-click gesture on a header-bar child must `set_state(CLAIMED)` in
  `pressed`. `AdwHeaderBar` wraps a `GtkWindowHandle` whose bubble-phase
  gesture answers any unclaimed secondary press with
  `gdk_toplevel_show_window_menu`; mutter never refuses it, so the
  compositor's window menu (Take Screenshot, Minimize, …) takes the grab
  and the widget's own popover never shows (the Caffeine cup, 570).
- `Gtk.DragSource` refuses to start for 100 ms after the press; a competing
  gesture without that deadband wins a flick. Take the competitor out with
  `set_propagation_phase(NONE)` rather than racing by depth.
- `Gtk.DropTarget.new(GObject.TYPE_INVALID, …)` raises in PyGObject; use
  `Gtk.DropTarget(actions=…)` + `set_gtypes([...])` (order = preference). A
  `Gdk.Drop`'s formats are auto-unioned with deserializable GTypes, so
  `image/png` matches `Gdk.Texture`; connecting `accept` replaces the default
  check. `Gdk.Clipboard.set_texture/set_text` are C-only — build a
  `ContentProvider.new_for_value(GObject.Value(...))`.
- Adwaita tab DnD is process-global with no accept API; undo wrong-group
  drops on `page-attached` (`tabguard`). `AdwTab` widgets sit in the tree in
  creation order — match by the `page` property. `Adw.ViewSwitcher`'s direct
  children are one button per page in page order.
- `Gio.Menu` items have no enabled flag; per-item sensitivity is the
  action's. A `Gtk.PopoverMenu` filled on `show` must live in a
  `Gtk.MenuButton` (hand-parented popovers measure once, empty).
- The same once-only measure bites a sectioned menu built and popped in one
  dispatch: GtkMenuSectionBox adds the separators from a `PRIORITY_DEFAULT`
  idle, so a `popup()` in the same iteration sizes the surface without them
  and the menu scrolls by exactly their height (a three-item menu with a
  scrollbar). Pop hand-built menus through `contextmenu.popup_at` (at the
  pointer) or `popup_from` (off a button), which defer the popup one
  main-loop turn (a zero timeout, never a default idle: CI's Xvfb starves
  those). `check_git_page.py` pops the files menu and asserts its allocated
  height covers its natural one.
- **A widget freed with a popover of ours still on it** (`set_parent`; open, or
  closed a turn ago and not unparented yet). By the widget's class, 31 tried on
  GTK 4.22:

  | The popover's parent | |
  | --- | --- |
  | `Gtk.TextView`, `GtkSource.View`, `Gtk.ListBox`, `Gtk.Stack`, `Gtk.FlowBox` | never returns from its dispose: the app hangs |
  | `Gtk.Box`, `Gtk.Grid`, `Gtk.Overlay`, `Gtk.Fixed` | freed, the popover with it |
  | every other (a row, a list view, a label, a button, a VTE, an `Adw.Bin`) | freed; the popover left for good, "still has children left" |

  So `contextmenu` parents on the nearest of the second line, at the same place
  on screen, and gives the keyboard back to what was clicked, as GTK does for a
  popover on the clicked widget itself, or, when that takes no focus (a row of
  the session sidebar), to what had it before the menu. The menu then outlives
  what it was opened on: whoever drops that calls `contextmenu.close`. **An
  item's action runs after the popover's `closed`** (measured), so a focus given
  back in `closed` leaves the action the last word. A `Gtk.PopoverMenu`
  unparented while it still has the keyboard is never freed (GTK 4.22), which is
  why the keyboard always goes somewhere first.
- `dialog.emit("response", id)` runs the handler but doesn't close an
  `Adw.AlertDialog`; `force_close()` after. An open Adw dialog swallows a
  window close.
- `win.activate_action("name", …)` on a `MainWindow` resolves to
  `Gtk.Widget.activate_action` and silently no-ops without the `win.` prefix.

## Dialogs and rows

- `Adw.AlertDialog` derives width from heading/body, not the extra child —
  ActionRows in it ellipsize their titles; `set_size_request(440, -1)` on the
  extra child.
- An `Adw.Toast`'s own title is one ellipsized line. A wrapping
  `custom_title` label needs `max_width_chars`: the overlay takes the toast's
  height at its natural width, and without it lines past the second are drawn
  outside the toast (`MainWindow.show_toast`).
- `Adw.ComboRow` values get ~130 px; a two-line subtitle leaves ~40 px.
- `Adw.PreferencesGroup.add()` of a non-row child lands in a box below the
  list.
- `Adw.AboutDialog`'s front page shows only icon/name/developer/version chip;
  `comments` is on the Details subpage and parses as Pango markup (escape).
- `Adw.PreferencesDialog.set_search_enabled` matches title+subtitle only;
  `Adw.Dialog` is never user-resizable — set explicit content sizes for
  anything that filters.
- Keycaps: Adwaita's rule is `shortcut > .keycap`; a bare label with the class
  is plain text.
- `Gtk.accelerator_name` spells `<Shift><Control>n`; compare canonical forms.

## CSS and rendering

- The stylesheet in `app.py` is a **bytes literal — ASCII only**.
- An animated property outranks every equal-specificity later rule; exclude
  outranking states from the animation's selector.
- `transform: translateX()` works on arbitrary widgets and animates; negative
  margins never move a widget. Pair with `min-height` / border transitions
  for a collapse. A `Gtk.Revealer` (`SLIDE_DOWN`, `reveal_child=False` at
  construction, flipped from an idle) is what makes a row *arrive*; drop the
  row's `min-height` while `.arriving`, and remember `> revealer > box`
  selectors are permanent.
- GSK fills an **inset** `box-shadow` spread from the center out: use a
  9999 px spread for a full tint, and on a capsule animate `background-color`
  instead, ending on the color the widget will actually show.
- GTK CSS has no `overflow` property.
- Libadwaita ≥ 1.6 paints `.card` from `--card-*-color`; redefining those
  under a class is a complete per-widget light/dark swap (dark card bg is
  translucent — flatten it).
- A widget-level `Gtk.CssProvider` styles only that widget; page-wide font
  scale needs a display-level provider keyed on an ancestor class, and
  percentages compound through inheritance.
- Symbolic icons go through GTK's own minimal SVG parser (≥ 4.14): **strokes
  fill or vanish and transforms are ignored** — bake geometry into filled
  paths. `Gtk.IconTheme.add_search_path` appends; prepend with
  `set_search_path([...])` or installed copies shadow the checkout.
  `lookup_icon(...).get_file().get_path()` says which copy won.
- Centre glyphs on **ink** extents, not the advance, and don't round the
  origin to whole pixels. Icon-beside-label padding reads uneven against a
  hard guide line vs a glyph's side bearing — measure ink in a capture.
- `GtkSource.Buffer` defaults to the light `classic` scheme, not to none.
- VTE's default colors are 75% grey on black under both schemes;
  `get_color_background_for_draw` is the only color getter.
- A `Gtk.DrawingArea` draw function (`set_draw_func`) draws nothing without
  python3-gi-cairo: PyGObject cannot hand it the `cairo.Context`, and says
  `Couldn't find foreign struct converter` on stderr alone. The `.deb` does not
  depend on that package and the CI image has it, so CI cannot tell. Draw in
  `do_snapshot` with `append_color` instead (`websettings.QrCode`).

## Images

- `Gdk.Texture.new_from_filename` decodes one frame; GIFs need
  `GdkPixbuf.PixbufAnimation` (deprecated, the only decoder) wrapped as a
  `Gdk.Paintable` whose frame clock stops when nothing draws it
  (`animatedimage.py`); clamp sub-20 ms delays.
- Thumbnails: `Pixbuf.get_file_info` (header only) +
  `new_from_file_at_scale` (scales while decoding, will upscale — only
  narrow). One decode per idle turn.
- Rendering a symbolic headlessly needs `snapshot_symbolic` +
  `Gsk.CairoRenderer` and an explicit `unrealize()`.

## VTE

- Range reads: end column exclusive, columns are cells, trailing typed
  spaces kept, reads stop at the last written cell, `feed()` parsed only
  after the main loop runs.
- Dim (SGR 2) is exported by `get_text_range_format(HTML)` only for the run
  the range starts on, as fg × 2/3.
- Never derive rows from the vadjustment under a repaint-style renderer; read
  the visible screen. Regex matches span soft-wraps.
- Finalizing the widget SIGHUPs the child; an unparented held widget keeps
  parsing output with no window.
- `set_size` before spawn reaches the child's winsize with no allocation;
  an unrealized VTE emits `bell` but rings nothing.
- VTE parses only ST-terminated OSC 9;4; after the CLI's clear the termprop
  is unset (ok=False), not INACTIVE; `termprop-changed` coalesces per batch.

## Threads and the collector

- **The cyclic collector runs on any thread** (the one whose allocation
  fills the young generation), **and nothing in Collins stops it.**
  Measured: twenty `GObject.Object`s in a cycle with their handler's owner,
  dropped on the main thread, were all finalized on a worker that only made
  lists; in the app, the diff view's `Gtk.GestureDrag`s on `collins-api`,
  `git-checkout` and `filetree-list` (6 of 23 runs of
  `check_single_tab.py`, up to 42 objects in one). GTK allows a widget's dispose
  on the main thread alone; no crash has been tied to this.
- **Running the collector from the main loop was tried and taken out**
  (PR 785, 2026-12-27; no trace of it is left in the code): `gc.disable()`
  plus a timer that collects. With full collections it stopped the window
  for a second (below). With one increment a tick (`gc.collect(1)`, all that
  Python 3.14 ever runs by itself), every 1 s or every 100 ms, the main
  thread spent less time on it in all (with a 600-hunk diff, 362 to 637 ms a
  run against the interpreter's 640 to 1021) and its worst pause was longer:
  267 to 336 ms in three runs of four, against 94 to 144, always the same
  increment, after the last page was built. One collection takes all that
  was allocated since the one before, where the interpreter spreads it
  over a thousand. At 100 hunks the two were alike in three runs of four.
  The generational collector of Python 3.13 and older was never measured.
- **A full collection holds the window for as long as its heap is big**:
  with a 600-hunk diff opened eight times (2.3 million objects)
  `gc.collect()` took 0.55 to 1.2 s, with a 100-hunk one 70 to 190 ms, with
  no git page 15 to 30 ms. Python 3.14 (thresholds `(2000, 10, 0)`) never
  runs one by itself. Don't add a `gc.collect()` to a path a person waits
  on.
- **Which cycles nobody can free** (PyGObject 3.56, GTK 4; judged by
  `GObject.weak_ref`). PyGObject shows the collector a wrapper's signal
  closures only while its GObject's `ref_count` is 1, and a GObject that
  something in C holds keeps its Python attributes and its closures alive from
  where the collector cannot look. So a strong path **from anything a widget's C
  side holds back to that widget** is a cycle for good, whatever collects:

  | The handler or reference is strong | |
  | --- | --- |
  | a widget's own signal calls its own method | freed |
  | a controller added to a widget, its handler the widget's method | leaks |
  | a child's signal (at any depth) calls the parent's method, or a lambda that captures the parent | leaks |
  | a child that stores its parent (`self._owner = owner`), no signal at all | leaks |
  | a `Gio.SimpleAction` in a group inserted on the widget; a child's buffer or adjustment | leaks |
  | `set_draw_func`, `add_tick_callback` (on the widget itself too), a list box's funcs, `Gtk.CallbackAction.new`, a `bind_property` transform, a pending `GLib.timeout_add` | leaks |
  | a long-lived emitter (`Adw.StyleManager`) | leaks |
  | plain widgets, no class of ours: a gesture on a label whose lambda captures the label, or is given it as a user argument | leaks |
  | the same reading `gesture.get_widget()` | freed |
  | a popover parented to a widget, its button's lambda capturing the widget | leaks |
  | a plain helper whose method is a child's handler: holding that child / holding the parent | freed / leaks |

  Each of them is freed when the path back is weak, and by its reference count
  alone, in the close itself, when every handler is: that is `collins/weakly.py`,
  and the rule in AGENTS.md. `check_widget_leak.py` (`weakly_live`) builds these
  shapes through it in the running app. A signal that returns neither nothing
  nor a boolean needs `dead=` there: once the owner has gone the handler answers
  that, and with a None PyGObject makes 0 of it and prints a TypeError (a
  `Gtk.DropTarget`'s `enter` and `motion`: `dead=Gdk.DragAction(0)`).
- **A wrapper is not the object.** A wrapper that nothing in Python holds is
  dropped while its GObject lives; the next time Python sees the object it makes
  another, equal (`==`, `hash`) and with the same attributes, and not the same
  `id()`. So **a Python `weakref` to a widget that only its parent holds is dead
  while the widget is on screen**, and a handler through `weakref.WeakMethod`
  silently stops running; `obj.weak_ref()` follows the GObject. And a probe that
  counts wrappers (`weakref.ref`, `gc.get_objects()`) says "freed" of what leaks:
  with a closed git page's handlers cut, no wrapper of its 498 widgets was left
  and 35 of the widgets were.
- **`destroy` fires at the free**, from the widget's dispose, as its last
  reference goes; never at `Gtk.Window.destroy()` for a child something still
  holds (that emits `unmap` and `unrealize`). So a `destroy` hook on a widget that
  leaks never runs, and on one that is freed it runs then, on whichever thread
  dropped the last reference or ran the collector. What must happen goes to the
  widget's explicit end (`page_closed`, the window's close-page handler).
- **A Python function on a signal a widget sends about itself crashes when the
  collector frees that widget** (SIGSEGV; the widget's wrapper younger than the
  function, which is the usual case: the collector has cleared the function by
  then). A lambda, a local function, a `functools.partial`. Those signals:
  `destroy` on every widget, `row-selected` and `selected-rows-changed` on a
  `Gtk.ListBox` with a selection, `page-detached` on an `Adw.TabView` with pages.
  Safe: a bound method, a `do_dispose`, a `weak_ref` callback, any handler on a
  child, an adjustment, a buffer, a gesture or an action, and a widget freed by
  its count. `weakly.connect` connects a slotted object that finds itself emptied
  and answers None, which is safe too. **One small cycle is enough** to turn a
  free by count into one by the collector (a nested function that calls itself
  by name and captures the widget). Hence no handler on `destroy` at all.
- **GtkSourceView 5.18 keeps every `GtkSource.View` whose gutter was drawn**,
  whatever Python does: (1) `gutter->lines`, what the gutter kept of its last
  drawing, holds the view; (2) the gutter's list of renderers is never let go;
  (3) the view's two adjustments are never freed (a `Gtk.TextView`'s are), so a
  handler on one is on an object that lives for good: connect it at `realize` and
  take it out at `unrealize`. A view that was never shown is freed, which is how
  a probe that does not draw misses all this. `sourcegutter.adopt(view)` cuts (1)
  and (2) at `unrealize` (the renderers out, then the empty gutter drawn once; one
  without the other frees nothing) and puts the renderers back at `realize`, for
  a view that only moved. Call it once on every view whose gutter gets a
  renderer. What still grows is one empty dict a view.
- **libadwaita 1.9.1 never frees an `Adw.Breakpoint` added to an
  `Adw.BreakpointBin`**, dropped with its bin or removed before; the same calls
  in C leak it too. A strong handler on its `apply` or `unapply` keeps the widget
  for good, and a weak one stays itself. So nothing connects to those: hear the
  bin's `notify::current-breakpoint` and read
  `bin.get_current_breakpoint() is not None` as narrow. Measured at the three
  sites side by side with the breakpoint's own signals: the same sequence, in the
  same turn, for a first showing at either width, a drag, a condition moved with
  `set_condition` and a pane moved to another window. The weak-handlers test
  fails an `apply` or `unapply` connect in a converted module, with no list of
  exceptions.
- **A handler on something the library never frees is not weak enough**, then:
  the adjustments of a `GtkSource.View`, a breakpoint. Hear the owner instead, or
  take the handler off while the widget is out. `check_widget_leak.py` and its
  siblings print how many `weakly` handlers each scenario leaves a round.
- **GTK 4.22.4 never frees a `GtkTextBuffer` in which text was ever selected**
  (a `Gtk.TextView`'s and a `GtkSource.View`'s alike; the view goes). One
  reference is left, and clearing the selection, taking the clipboard's
  selection off or emptying PRIMARY does not give it back; a caret alone costs
  nothing. What it keeps of ours is its own weak handlers and what the buffer
  holds. Nothing works around it.
- **A `Gtk.Paned` keeps a child that leaves with a stale focus** (4.22). Its
  `set_focus_child` starts by looking for the window's focus widget under itself;
  when the focus is a widget that has left the tree already (a page closed with
  the keyboard in it), it says "Error finding last focus widget of GtkPaned" and
  returns before it lets go of its focus child. That is one reference to the child
  for good, with no Python in it. So put the focus somewhere real, or on None,
  before the child is unset (`PanelDock._collapse_strip`). The same holds for a
  child that goes **with** the focus in it, on an `AdwTab` that was just closed or
  dragged off: one reference to the child stayed behind every time (counted in
  `g_object_ref`: taken inside `gtk_widget_unparent`, where the window notes what
  the focus went with, and in the moves that were freed given back by the next
  `set_focus`).
- **libadwaita keeps the child of an `Adw.TabView` page that left with the window's
  focus in it** (1.9.1): transferred to another tab view, or closed while it is the
  selected page, one reference stays for good (`vtemove.py` in the spec's assets, with a
  plain button; the same button taken out of a plain box is freed). The focus put on
  None **first** frees it; after is too late. `MainWindow._take_keyboard_from` does it,
  and never before a close that may be called off.
- **A raised exception that a frame of its own traceback still names is a
  cycle**: `raise value` where `value` is a local. Every widget whose method is on
  that stack, or holds one that is, waits for the collector. Drop the local in a
  `finally: del value` (`SocketLink._settle`, whose refusals reach any caller).
- **`run_dispose()` is no teardown.** On a shown `Gtk.Picture` it drops the
  paintable twice (a use after free, and a segfault), it looped for ever on a
  `GtkSource.View` with a popover parented to it, it leaves the controllers'
  handlers, and it misses what is two levels down.
- **What is freed so far**, there and then: the rows a sidebar rebuild drops, a
  closed git page (100 hunks: 22,000 objects and 34 MB before), the hunks a
  reload drops, the git page's commit and list dialogs, every other panel page
  (a pull request, a shell, a Local terminal, the composer's and the
  attachments') and the strip its last page leaves, a file closed in the editor,
  and a session's tab with all of these in it. `PENDING` in
  `scripts/widgetleak.py` is empty and asserted so. A closed window is not
  freed. The tab guard and the dock's
  record of the last page in front hold nothing any more.
- On Python 3.14 a young collection does not free young garbage in such a
  cycle at once (twenty collections freed none, two hundred all): a test
  of "the collector freed it" needs a full `gc.collect()`; a test of "the
  collector ran here" reads `gc.callbacks`.

## Headless capture and probes

- The in-process render (`WidgetPaintable` → `render_texture`) never includes
  popovers (own `Gtk.Native`): render the window first (a grab makes the
  window snapshot None), snapshot the *popover* not its child, from a ~700 ms
  timeout, filtering on `get_mapped()`, with `set_autohide(False)` so a
  grabbing popup maps at all; composite the PNGs by the anchor's
  `compute_point`.
- In-process renders paint the whole tree and can't show on-screen-only
  artifacts (damage-region clipping); for a real frame own
  `org.gnome.SettingsDaemon.MediaKeys` on the headless shell's private bus and
  call `org.gnome.Shell.Screenshot`.
- Under CI's Xvfb, default-idle callbacks never run; under the headless GNOME
  Shell, clipboard claims need focus first. `Gio.UnixSocketAddress` silently
  truncates paths over 107 bytes.
- `Adw` dialogs render in snapshots; the About dialog's subpages are reached
  with `push_by_tag("details")`.

Related: `collins-testing`, `capture-screenshots`, and the per-feature skills.
