---
name: collins-editor-panel
description: >-
  How Collins' built-in editor panel works: EditorPane (editor.py, GtkSourceView
  5) beside the agent terminal with its file tree (filetree.py), Agent files
  list, quick open (quickopen.py + fuzzy.py), file clipboard (fileclipboard.py),
  the popped-out editor window (editorwindow.py), narrow single-column mode,
  following the session into worktrees, external-change reloading, and the
  GTK-free rules in editorfiles.py and filetypes.py. Use when changing the
  editor, its tree, how files open from the terminal or from the
  open_in_editor tool, cursor placement, pop-out behaviour, or the editor's
  persistence in state.json.
---

# The editor panel

`EditorPane(Gtk.Box)` in `editor.py` is one per `TerminalTab`, living in the
tab's own end slot (it is deliberately **not** a `PanelDock` page). F8 toggles
it; `Ctrl+Shift+O` quick-opens; `Ctrl+S` / `Ctrl+F` inside it save / find via
the `editor.*` bindings in `keybindings`. GtkSourceView 5 is a hard
dependency (the PR page's diffs build on it too); a missing typelib exits with
an install hint (`editor.py` import guard) — `prview` imports GtkSource
*through* `editor` to share that path.

## Anatomy

- **Left column** (`self._left`): the **Agent files** list — the paths the
  session most recently wrote, from `transcript.TranscriptModel.touched_files`'s
  pass (`set_agent_files`) — above the `FileTree`.
- **File column** (`self._editors`): an `Adw.TabBar` + `Adw.TabView` of open
  files (a `GtkSource.View` per file, `_OpenFile` bookkeeping: buffer, monitor,
  dirty state), a search bar, and an image page for pictures
  (guarded by `editorfiles.image_stat_guard` over the service's `fs.stat`,
  shown through `animatedimage.load` of the blob `pictures.fetch` lands:
  `kind=file`, PR-2.7; the page opens on the landing).
- `filetree.FileTree`: a `Gtk.ListView` over a `Gtk.TreeListModel`, lazily
  populated by the service's `fs.list` on first expansion (honours
  `editor_show_hidden_files`; the ignored names come in the same answer;
  see "The tree, quick open and roots" below). Icons and
  colors per extension from `filetypes.py` (bundled `ft-*-symbolic` Octicons;
  color classes defined in `app.py`'s scheme provider, Seti-inspired). Context
  menus (Add to chat, Copy, Cut, Paste, Rename…, Open In…) act through the
  service's `fs.rename` / `fs.paste` (`remotefiles.rename_path` /
  `paste_files`; the rules `projectfiles.rename_target` / `paste_target` /
  `unique_target` / `paste_entries` run there); the clipboard payloads
  (Collins' own `x-collins/copied-files` of `collins://` URIs, and for a
  `local` client `Gdk.FileList`, `text/uri-list`,
  `x-special/gnome-copied-files` for cut) are `fileclipboard.py`'s (see
  "File operations and the clipboard" below). A file
  row (and an Agent files row) also gets the git page's *Open In…* submenu
  (`openwithrows.file_open_with_menu` over the `footer_apps` setting the
  pane relays through `set_footer_apps`, plus *Default app* via xdg-open);
  the tree emits `open-with-request(path, app_id)` and
  (a **local extra**, §3.12: `openwith.file_open_with_entries` answers no
  rows for a client that is not on the service's machine, the tree and the
  Agent files rows append the submenu only when it has items, and
  `_open_file_with` returns early unless `apilink.is_local()`)
  `EditorPane._open_file_with` launches through `openwith.open_file_with`,
  a failure landing in the banner. Probes: `FileTree.open_with_labels`,
  `activate_open_with`, `EditorPane.agent_file_open_with_labels`.
- `quickopen.QuickOpenDialog`: type-ahead over the service's `fs.walk`
  (asked from a background thread, cached per root, the cache dropped by
  the root's `fs.watch kind: dir`, re-walked on every open anyway), scored
  by `fuzzy.py` (subsequence; basename and segment-start hits win).

## Behaviours

**Opening** (`open_file(path, restore_cursor)`): guarded by `is_inside(root)`
and `editorfiles.is_image_path`; everything else about the file is the
service's (below). Language from `guess_language_id` (extension, then the
first line's shebang — `editorfiles.first_line` of the text the service
read; its sibling `fence_language_id` maps a markdown fence's info word —
`python` → `python3`, `bash` → `sh` — for the PR page's code blocks in
`mdwidgets`), switched off above 512 KiB (`should_highlight(size)`); style
scheme from `editor.style_scheme(setting, dark)` (a bare `GtkSource.Buffer`
defaults to the light `classic` scheme — never leave it unset). Cursor
placement on a fresh buffer must re-issue `scroll_to_mark` from a
`PRIORITY_LOW` idle (`_apply_cursor`): line heights are estimates until
validation idles run, so an immediate scroll lands ~line 44 for a target of
602. `open_in_editor` (the MCP tool, the terminal's Ctrl+click on a path,
"Add to chat" in reverse) all land in `MainWindow.open_in_tab_editor`.

**The files are the service's** (split-service spec §3.23, PR-2.3). The
pane opens no file and writes none: `GtkSource.File`, `FileLoader` and
`FileSaver` are gone, and every path is a path on the service's machine.
`collins/remotefiles.py` (GTK-free) is the client's end, `collins/service/
files.py` the service's:

- `_start_load` asks `fs.read` from a worker thread (`_off_main`: a daemon
  thread, the answer landed at `GLib.PRIORITY_DEFAULT`) and `_on_loaded`
  fills the buffer outside the undo history (`_fill`), keeping the reply's
  `mtime` and `encoding` on the `_OpenFile`. The guards moved with the
  read: the service refuses a path that is not a regular file and one over
  5 MiB (`protocol.FILE_TEXT_MAX`); the **write** (and a directory watch)
  is also refused outside every root it knows (`files.Confinement`, the
  roots' names on the main loop and the resolving on the worker: a live
  session's cwd, a store session's cwd or project root, anything for a
  `local` client), while the read and a file watch are unconfined, for the
  **read-only view** (`open_file(read_only=True)`, `_OpenFile.read_only`:
  the inside-the-root guard skipped, never editable, `_save` / `_do_save`
  write nothing, a `gone` marks nothing modified, persisted as the editor
  state's `read_only` list) that a window that is not local opens for a
  clicked file outside every tab's project (`win.view-in-editor`), and flags `binary` (a NUL anywhere
  in the bytes: `GtkSource.Buffer.set_text` stops at one, so a sniff of the
  first 8 KiB let a later NUL cut the buffer short and a save write the
  cut; `_on_loaded` refuses a NUL in the text too, `editorfiles.holds_nul`)
  and `latin-1` (bytes that are not UTF-8, written back the
  same way). A refusal's words come translated through
  `remotefiles.refusal_words` into the banner; a fresh open closes its tab,
  a reload keeps it. `load_id` still makes a superseded read (a rename's)
  a no-op (`editorfiles.load_applies`: the generation gate, with `_shut`
  and the page still open). `_retarget_open` re-watches the file under its
  new path in every case, loading or not: `_on_loaded` re-watches only a
  fresh open, so a rename during a *reload* once left the watch on the old
  name, which reported the file deleted, dirtied the buffer and lost the
  mtime (the Fable review of PR 609).
- `_fill` holds the buffer's text as LF lines and keeps the file's own
  line ending as `opened.newline` (`editorfiles.fill_text`; the rule is
  Collins' own: the majority of CRLF, LF and CR, the first seen on a tie.
  `GtkSource.File`'s newline type took the first line ending it met, so
  the one difference is a mixed file whose majority is not its first
  ending: the old saver wrote the first, this writes the majority),
  stripping the final newline when the buffer's
  implicit trailing newline is on (what `FileLoader` did); `_do_save`
  writes every line ending as the file's and puts the final one back
  (`editorfiles.save_text`, what `FileSaver` did: a CRLF file edited
  stays CRLF throughout; the first split version left LF lines among its
  CRLF ones), so a file shows no empty last line and a save adds a
  missing final newline. `_fill` also marks
  the buffer `filled` and makes the view editable: until then a save is
  refused ("still loading") and nothing can be typed, so a Ctrl+S or a
  close-flow Save during the first read never writes an empty buffer over
  the file.
- `_do_save` sends `fs.write` with the buffer's text and `expect_mtime`:
  Ctrl+S (`_save`) expects the mtime of the last read or write, and a file
  that moved underneath is refused `stale` by the service with **nothing
  written** — `_on_saved` raises the "changed on disk" dialog, whose
  Overwrite saves again with `expect_mtime` null. `save_all` and the close
  flows' Save pass null from the start (the user's explicit consent, as
  before). Saves are serialized: one asked for while one is in flight
  waits (`save_again`) and goes from `_on_saved` expecting the mtime that
  save answered, so two quick Ctrl+S never raise the dialog. The service
  writes as `FileSaver` did (`service/files.write_file`): in place for a
  hard link, a read-only directory or another owner's file, else by a temp
  file beside it with the old mode and one `os.replace`, a new file under
  the umask; a read-only file of the user's own is refused Permission
  denied, never swapped out; the compare runs right before the write, and
  the reply's mtime is the written descriptor's. A save whose encoding
  differs from the read's (latin-1 that could not carry the text) is told
  in the banner. A buffer past `protocol.FILE_TEXT_MAX` characters is
  refused before the request with a banner naming the limit (the
  validator's words were "text must be at most 5242880 characters"). The
  stale dialog's Cancel settles the parked `pending_change`, so the change
  that made the save stale still raises the Reload banner. Known gap: a
  write whose reply lands after `remotefiles.CALL_TIMEOUT_S` (60 s) did
  land on disk, but the client keeps the old mtime and the dirty flag, so
  the service's `file-changed` for it reads as a change (a Reload banner
  over the user's own saved text) and the next Ctrl+S asks before
  overwriting; nothing is lost either way.
- `_watch_external_changes` installs `fs.watch kind: file` under a handle
  the client mints (`remotefiles.Watcher`), seeded with `opened.mtime`:
  the service's first stat (on a thread) is compared against the seed, so
  a write between the read and the watch is a `file-changed` at once;
  `watcher.update(handle, mtime)` after each fill and save keeps the seed
  a reconnect's `reset` re-sends. The listener is the bound method
  `_on_file_changed` (held weakly by the watcher, by its GObject and not its
  Python wrapper: `remotefiles._held_weakly`; `_watched` maps handle →
  `_OpenFile`), so a pane dropped without `shutdown` is not kept alive by
  its watches. `_teardown_page` unwatches one file; `EditorPane.shutdown`
  every one (`TerminalTab.release_editor`, called where the window closes
  a tab for good and when the window itself is destroyed) — without it
  every watch, and through it the pane, outlived its tab; `shutdown` sets
  `_shut`, so a read or write that lands after it fills nothing and
  installs no watch (a restored tab closed soon after its files
  reopened). The service's
  `Gio.FileMonitor` debounces 300 ms, stats on a thread and pushes
  `file-changed {handle, path, mtime, size, gone}` once per burst whose
  stat moved. `_check_external` judges it against `opened.mtime` and
  `size`: a clean buffer reloads silently (cursor kept), a dirty one is
  told (Reload), `gone` marks the buffer dirty and says so. An event that
  arrives while a save or load is in flight waits (`pending_change`) for
  the reply's mtime, so the editor's own write never reads as a change.
  The link is installed on every hello (`App._install_file_transport`), and
  every `fs.*` asks `apilink.has(CAP_FILES)` before it goes: against a service
  without it nothing is sent and every open's banner says "This service has
  no files" (`remotefiles.NO_FILES`). A reconnect (`remotefiles.reset()` in
  `App._on_connected`) re-sends every live watch. The agent rewrites these
  files constantly, so this path is exercised more than manual saves are.
  Known gap: keystrokes typed during a silent reload's round trip are
  replaced by the disk's text when the reload lands (`_on_loaded` with
  `reload=True` fills without a `get_modified()` check, as the old
  `FileLoader` reload did; the window is a socket round trip now).
- A text over the 1 MiB frame cap crosses as `TAG_BLOB` chunks either way
  (`protocol.split_request` / `split_reply`, the `text_chunked` /
  `text_bytes` fields), so a 5 MiB file saves.
- `check_editor_save.py` drives all of it against a scratch service through
  `e2e_service.harness_link()` plus `remotefiles.install(link)`; a widget
  check that opens files needs the same two lines, or every open lands in
  the banner with "Not connected to the service".

**The tree, quick open and roots are the service's** (split-service spec
§3.23, PR-2.4). The directory reads moved out of `editorfiles` into
`collins/projectfiles.py` (`list_entries`, `list_dir`, `walk_files`,
`repository_root`, `is_inside`, `follow_scope`, `FollowScope`), which the
service runs; the client reaches them only through requests
(`remotefiles.stat_path` / `list_dir` / `walk_root`, blocking, called from a
worker through `remotefiles.off_main`, which lands at
`GLib.PRIORITY_DEFAULT`; the names avoid `stat` / `walk`, which the
pathless walker reads as `Path` methods):

- `fs.list {path, hidden, root}` answers the entries in the tree's order
  (`kind` `file`, `dir`, or `symlink` — a link to a folder inside the root,
  shown as a folder and never expanded; a link out of the root is not
  listed), each marked `ignored` by one check-ignore the service runs in
  the folder (`gitinfo.ignored_names`, which used to run on the main loop
  per listing), at most 5000 and `truncated`. Confined to a root the
  service knows (`files.Confinement`, on the worker) and to the root it
  names. A name that is not UTF-8 on disk (`Path.iterdir` surrogate-
  escapes it) is not listed, and the walk inherits the rule: no `fs.*`
  request can name it (`protocol._check_text` refuses a lone surrogate),
  and one such name made the whole `fs.list` reply invalid, blanking the
  folder for the tab's life and refusing every `fs.walk` over it (the
  Fable review of PR 611). `list_entries` logs the count once per
  directory; the check-ignore run only ever sees the names listed, so
  its stdin crossing as text needs no bytes field (PR 608's nit 8).
- **`Gtk.TreeListModel` calls the children function for every directory row
  it binds**, to draw the expander, and drops the model it gets (measured:
  one call per bound row, two more per expansion). So `_create_children`
  returns the node's own store (`_Node.children`, made once) and costs
  nothing; the listing and the watch start in `_open_dir`, from the row's
  `notify::expanded` (hooked in `_on_bind`) or from `reveal`. The old code
  listed every visible folder on bind and paired its monitor with a store
  the model then dropped, so a subfolder's live refresh never landed.
- An expanded folder holds `fs.watch kind: dir` (handle → path in
  `_watched`; the bound method `_on_dir_changed` is the listener, held
  weakly by the watcher): the service's `monitor_directory`, debounced
  300 ms into one `dir-changed {handle, path}` per burst, and the tree lists
  again (`_list`: one listing per folder in flight, a change meanwhile
  re-lists once it lands; `_epoch` turns over with the root). The root is
  watched too (it is the folder always open). Only what is on screen holds
  a watch: a collapse drops the folder's and every folder's under it
  (`_close_dir`, parked in `_parked`, the rows kept; GTK collapses the rows
  under a collapsed one, so they come back closed), and a re-expansion
  watches and lists it again (`_open_dir`). The service bounds watches per
  client (`files.MAX_WATCHES_PER_CLIENT`, 4096: every tab's open files,
  expanded folders and quick-open roots share it). `_splice` keeps the node
  of every entry still there (a dimming change is `_Node.set_dim`, in
  place), so a folder expanded inside a refreshed one stays expanded; a
  folder that left the listing is forgotten (its store and watch). A
  listing refused `gone` with `protocol.FOLDER_GONE_MSGID` empties the
  folder's rows and forgets it (the root keeps its store and watch: GLib
  polls a monitored path that went missing every 4 s, so a root removed
  and made again is reported `created` within that, listed again, and
  its monitor goes on reporting writes — probed 2026-10-12); one
  refused any other way (no service, no `files` cap) leaves the rows, and
  the reconnect lists every folder shown again (`_on_reconnect`, through
  `remotefiles.Watcher.on_reset`), so a pane made while the service was
  unreachable fills in. `forget_dir`, `set_root` and `shutdown` (from
  `EditorPane.shutdown`) unwatch.
- On the service, `fs.list`, `fs.walk` and every `fs.watch` are confined
  on the worker (`files.Confinement`: the roots' names read on the main
  loop, `allows` resolving on the worker, as `fs.read` / `fs.write` and
  PR 609's file watch do); `fs.list`'s client-named `root` is held to the
  known roots too. A watch is installed when its confinement lands
  (`Files._installing`, PR 609's registry of in-flight installs: an
  `fs.unwatch` first, a newer watch of the handle or the client going away
  wins, the older landing installs nothing and is refused `gone`; pinned
  in both landing orders), the per-client bound
  is checked before the worker is spent, against the installed and the
  pending (a reconnect re-sends every live watch at once; the same handle
  again is a replacement), and one Gio cannot make a monitor for is
  refused `failed`. A walk also stops queueing folders at
  `projectfiles.WALK_DIRS_CAP` (50 000). Recorded, not fixed (the Fable
  review of PR 611, nits 4 and 6): `_open_dir` sends the listing before
  the watch, on two connections, so a file created between the listing's
  `iterdir` and the monitor is missed until the folder's next change
  (the close is to list from the watch's ok, or relist once when the
  watch lands after the listing); and every pending watch is its own
  thread, so a reconnect's re-send of thousands starts thousands at once
  (a small pool or a batched confinement would be kinder).
- `reveal(path)` is a walk that waits: it goes as far as the rows already
  listed, expands and opens the next folder, and resumes from each
  listing's landing (`_continue_reveal`); a newer reveal or a re-root
  replaces it.
- `fs.walk {root, hidden}` answers at most 20 000 relative paths; the walk's
  `paths`, the listing's `entries` and `fs.names`' `names` are
  `protocol.CHUNKED_JSON_FIELDS`, as `fs.paste`'s `results` is (past a
  frame they travel as their JSON in `TAG_BLOB` frames).
- `fs.stat {path, root}` answers the kind a symlink names (`symlink` only
  for a dangling one, `missing`), a file's size, the mtime and `inside`
  (of *root*, or of every root the service knows); it is unconfined.
  `TerminalTab.ask_can_open_in_editor(path, then)` is `can_open_in_editor`
  over it (the window's `_open_in_editor` asks each tab's root in turn on
  one worker; `open_in_editor` and `show_image` defer their tool reply;
  a clicked path or image and an attachment wait for the answer). A
  picture's ask goes through `TerminalTab.ask_image_open`: the lightbox
  shows one at a time and two asks close together (the gallery's arrow
  twice, two Ctrl+clicks) land in either order, so the tab numbers them
  (`editorfiles.LatestAsk`) and an older landing presents nothing; a
  remote attachment, never asked, takes a number too, and the
  `show_image` tool's ask is the same ordered one (its superseded
  landing resolves the tool reply as not shown). `open_in_editor` is
  not in the sequence: it opens a tab, not the lightbox, and a user's
  image click must not cancel it. The
  Agent files list (`set_agent_files`: one pass of stats in flight, the
  latest paths kept), a fresh open (the load's worker refuses one outside
  the root; a reload is not confined, so a file a re-root left open
  outside goes on reloading), an image page (`editorfiles.
  image_stat_guard`; the on-disk `image_guard` went when PR-2.7 put the
  lightbox on the blob GET) and
  the git page's file-row menu (`GitSidebar._file_on_disk`; the
  right-click asks off the main loop, the e2e probes block) all ask it.

**File operations and the clipboard are the service's** (split-service
spec §3.23, PR-2.5, D35). The rename and paste rules moved out of
`editorfiles` into `projectfiles.py` with the directory reads
(`RenameError` / `PasteError` are re-exported for the editor's messages,
and `rename_name_error`, the pure name check, for the client to run
first); nothing in `editor.py`, `filetree.py` or `fileclipboard.py`
touches the disk.

- `fs.rename {path, target, root}` (`EditorPane._rename` →
  `remotefiles.rename_path` on a worker through `_off_main`): the name is
  checked on the client (`editorfiles.rename_name_error`: empty or
  path-shaped → the banner, unchanged → nothing, no round trip), the rest
  on the service (`projectfiles.rename_entry`: the entry is there, the
  target is the same directory's — a rename never moves things elsewhere,
  a paste of a cut does — the name is free, a broken symlink counts as
  taken, both resolve inside *root*: a rename across roots or through a
  link out is `outside`). A refusal carries the rule as its `reason`
  (`protocol.FS_RENAME_REASONS`; `remotefiles.rename_reason` turns it
  back into a `RenameError` for `_rename_error_message`); a failure
  (permissions) comes with the OS's words. The reply's `mtime` is the
  renamed file's (null for a folder): `_retarget_open(old, new, mtime)`
  re-keys the open tabs as before and takes that mtime for the file at
  `new` when it differs, then re-watches, so the next save expects the
  file as it is. Then `forget_dir` / `refresh_dir` / `reveal` in that
  order (the tree's listings are asynchronous).
- `fs.paste {entries, target, cut, root}` (`_paste` → `remotefiles.
  paste_files`, landing in `_pasted`): `projectfiles.paste_entries` on the
  service, a copy or a move for a cut, never over anything (a taken name
  lands as "name (copy)", `unique_target`), a folder never into itself.
  Each source is confined on the worker: a client that is not `local`
  may name a source only inside a root the service knows
  (`PasteError.SOURCE_OUTSIDE`, per entry — the rest of the clipboard
  still lands; a source inside *another* known root is fine: the one
  clipboard moves a cut from project B's tree into project A's, D43); a
  `local` client may paste anything, and the service does the copy. The
  reply's `results` are one `remotefiles.PasteOutcome` per entry (source,
  target, error, message, and the landed file's `mtime`; paths as
  strings; a `CHUNKED_JSON_FIELD`, since a thousand deep paths echoed
  twice pass a frame; there is no `placed` list, D42); `_pasted`
  refreshes the tree, re-keys an open file a cut moved
  (`_retarget_open(old, new, mtime)`, which also takes back the "was
  deleted" mark a `file-changed {gone}` set when the service's watch saw
  the file leave its old path before the paste answered — for the moved
  entry itself with the reply's mtime, and for an open file *inside* a
  moved or renamed folder with the mtime it expected before the `gone`,
  `_OpenFile.gone_mtime`, since the move kept it; the re-watch seeds the
  service with it, so a file that really differs is told at once. The
  claim "clean when the `gone` came" (`gone_marked`) dies with the first
  change to the buffer's text (`_on_buffer_changed`), with a fill
  (`_fill`) and with a save landing (`_on_saved`), so an edit typed while
  a move ran, or after a deleted file was saved again, is never shown as
  saved; the mtime is restored for a dirty buffer too, so its next save
  keeps its stale check, and the "was deleted" banner is withdrawn either
  way), spends the cut
  (`_spend_cut`: what failed stays on the clipboard, still cut) and names
  a failure in the banner. `paste_files` sends the clipboard in slices of
  `protocol.FS_PASTE_MAX` (1000), one request each, and joins the
  outcomes (a slice refused before anything landed raises as one
  request's would; one refused after something landed ends the batching
  with its entries and the unsent ones as `FAILED` outcomes carrying the
  refusal's words), and waits `PASTE_TIMEOUT_S` (a day: a guard, not a
  deadline; the link's death ends the wait sooner) rather than
  `CALL_TIMEOUT_S`, since a folder copy takes as long as it takes and the
  sync channel pipelines the other calls (D41).
- **Placement is exclusive (D44), under held directories (D47)**:
  "never over anything" holds against every writer, not only Collins'
  own requests — the agent writes in the same folders, and a symlink
  planted at a name, or swapped in for a folder on the way to it, must
  not carry a read or a write anywhere. The rule in `projectfiles`:
  **the service never names a path again once it has lost its hold on
  it.** `rename_entry`, `paste_entries` and `make_directory` keep their
  path signatures and their path pre-checks (`rename_target`,
  `paste_target`, `_exists`: the cheap refusals), then each opens the
  directory it works in (`_open_dir`: `O_PATH|O_DIRECTORY`, which asks
  search permission only, so a folder that can be entered but not
  listed — `0300`, another user's `0711` home — takes a rename, a mkdir
  and a paste from or into it as before the split; an `O_PATH`
  descriptor takes every `dir_fd=` call but cannot be listed or
  `fchmod`ed, which only a tree's own folders are, opened `O_RDONLY`;
  links followed on the way in, since a symlinked root is legitimate),
  reads
  where that descriptor really is from `/proc/self/fd/<fd>`
  (`_held_path`; None for a removed directory, and a folder really
  named "x (deleted)" is told apart by inode) and confines *that*: the
  destination and a rename's directory inside the request's root
  (`held_inside`, the kernel's answer compared as it stands, never
  resolved again), a paste source's parent through `source_allowed`
  (`service/files.py`'s `source_confinement`, asked twice per source:
  the resolved source, then the held parent, each compared with
  `held_inside` too and never through `is_inside`, which would resolve
  it again; the rule is "a source whose parent directory is inside a
  known root", so a root itself is no source for a client that is not
  `local`, which no tree row or menu names). From there every create,
  open, stat, rename, unlink and `rmtree` is `(dir_fd, name)`, and every
  descriptor is closed in a `finally`, after any undo that needs it.
  **The copy** (`_copy_entry`): a link as a link (`os.symlink` under
  `dir_fd`, pinned `O_PATH|O_NOFOLLOW`); a file by opening the source
  `O_NOFOLLOW|O_NONBLOCK` (read only when it is a regular file, so a
  FIFO, a device or a link swapped in after the stat is `failed`) and
  the target `O_WRONLY|O_CREAT|O_EXCL|O_NOFOLLOW`, the bytes by an
  `os.sendfile` loop with a read-write loop as shutil's fallback
  (`_copy_bytes`), then the metadata **on the destination descriptor
  before it is closed, never by path** (`_copy_metadata`: the xattrs by
  descriptor with `shutil._copyxattr`'s swallow set, then `fchmod`, then
  `utime(fd, ns=)` — `copy2`'s parity, and that order because a file
  made read-only first would silently lose its `user.` xattrs;
  `copystat` followed a link swapped in at the target). A tree is an
  fd-relative walk (`_copy_tree`, `_walk`: `os.scandir(fd)`, each kind
  from `os.stat(name, dir_fd=…, follow_symlinks=False)`, each
  directory's metadata on its descriptor after its entries, errors
  collected per entry and raised as `shutil.Error`); `shutil.copytree`
  is gone, since it walks and stats by path. **Every directory of the
  new tree, the top and each subdirectory, is built under a temporary
  name nothing can guess and landed exclusively** (D53, the Fable
  review's S1: `_temp_name` is `.collins-<24 hex>`, made and opened
  under the held parent by `_make_temp_dir` — a `mkdir` then an open
  *by the final name* let a directory swapped in between be opened,
  written into and `fchmod`ed, which `O_NOFOLLOW` only refuses for a
  link — then `_land_in_place`: `renameat2(RENAME_NOREPLACE)` onto the final name,
  the placeholder path where the flag is not supported). So a
  half-copied tree is never visible under its final name, `EEXIST` at
  the landing is the next "(copy N)" with the built tree renamed there
  and never walked again (`_paste_one`'s `next_name`), and a tree copy
  that fails partway (a `RecursionError`, a refused swap, `EMFILE` at
  the top, a failed landing: anything once the temporary directory is
  held that is not an error entry) is removed through its own
  descriptor (`_remove_tree(..., ours=True)`), nothing left at any name:
  the temporary name was the service's alone, so whatever was put inside
  it meanwhile goes with it. **A walk that finished with error entries
  lands short of them** (the Fable review of 2026-10-18, S1: a FIFO or
  a socket in the tree, an unreadable file, a link planted at a
  subdirectory's name): `_copy_tree` raises the `shutil.Error` *after*
  the landing, so the tree is there under its final name without those
  entries, with its metadata, the entry `failed` with the list, as
  `copytree` landed it before the split; a cut across filesystems then
  keeps both halves (`_move_by_copy` raises before the source removal).
  The one `OSError` of the walk that is *not* an error entry is a
  refused swap (`_NotOurs`), which is raised through every level so a
  stranger's directory never lands inside the new tree under a hidden
  name. The banner's words for a tree are the first entry's rule and
  name plus a count ("Not a regular file: pipe (and 2 more)",
  `_error_words`), never the list's repr with two paths per entry (nit
  5). `ours` is the undo's alone: each directory
  is `fchmod`ed 0700 **through its descriptor** before it is emptied,
  because the walk gave it its source's mode and a folder copied from a
  0555 one would otherwise refuse the `unlink`s inside it and the whole
  `.collins-<hex>` tree would stay, one more per retry; a subdirectory
  copied from a folder readable only through its group or other bits
  (another user's `0075`, now the service's own with no owner read bit)
  is opened `O_PATH`, made 0700 through that descriptor's
  `/proc/self/fd` link and opened again (`_open_ours`; nit 3 of the
  2026-10-18 review); a move's source
  removal never passes it (a read-only source folder is "failed, both
  halves kept", as `shutil.rmtree` left it). **What the temporary name
  guarantees, exactly:** it is unguessable, not unobservable (a listing
  or an inotify watch of the destination reads it the moment it is
  made), and `mkdir` then the open by name are still two calls. So
  `_make_temp_dir` checks what the descriptor holds before a byte goes
  through it: it must be empty (a `scandir` of the descriptor; the
  owner is deliberately not compared, since sshfs without `idmap` or a
  squashing NFS export presents another owner for what the service
  itself makes, and a refused directory being non-empty by definition
  means a refusal leaves no litter of the service's own). Anything else
  fails the entry
  (`_NotOurs`, "Not the folder this copy made"), is never written into,
  chmodded or landed, and is never emptied either: it is left where the
  swap put it, and when that was a subdirectory's temporary name inside
  the tree, the undo spares it by inode (`_WalkErrors.spare`) and
  leaves the temporary directories around it standing. What is not
  closed: an *empty directory* swapped for the empty one just made is
  used as the copy's own, the same user's or another user's put there
  by a deliberate race by someone who can write to the destination
  (D46's accepted class). When the open after the
  `mkdir` fails (`EMFILE`), the directory is `rmdir`ed by name under the
  held parent (only an empty one goes). **What can leave a
  `.collins-<hex>` name behind:** a refused swap, as above; a link or a
  file swapped onto the name before the open (the open refuses it
  `ENOTDIR`, the `rmdir` by name cannot remove it, and it is not the
  service's to remove: D46's class, nit 2 of the 2026-10-18 review); and
  a service that ends mid-copy (a restart or an upgrade during a long
  paste, D41 and D52's `KillMode=process`): the half-built tree stays
  under its hidden temporary name, hidden files off never shows it, git
  sees it as untracked — until the next service starts: since PR-3.6 the
  top temporary directory of every tree copy is recorded as it is made
  (`paste_entries`'s *inflight* recorder, `ServiceCore.inflight_copies`
  over `state.json`'s `inflight_copies` row, landed on the main loop
  before the walk writes a byte) and cleared when the tree lands or its
  undo removes it, and `ServiceCore.remove_inflight_copies` at start
  removes exactly those trees (`projectfiles.remove_inflight`: a
  `.collins-<hex>` directory, never a link, through its descriptor as the
  undo would) and nothing else; a sweep by name was rejected (§8). A
  leftover is a copy that did not finish and is safe to delete. **It does
  not spread:** the walk
  leaves every `.collins-<24 hex>` name of a source out of a copy
  (`_TEMP_NAME_RE`; S2 of the same review), so another paste's tree
  still being built in the folder, or a killed service's leftover, is
  never carried into the new tree as a hidden permanent folder; a cut's
  source removal still takes it with the source. The service raises its
  soft `RLIMIT_NOFILE` to the hard limit (at most 65536) at start
  (`service/main.py`'s `raise_descriptor_limit`, nit 1): the walk holds
  two descriptors per level, and systemd's 1024 default failed a tree
  some 500 levels deep "Too many open files"; the ceiling is now the
  interpreter's recursion limit, one failed entry. (Linux answers
  `ENOTDIR`, not `ELOOP`, for a link opened `O_DIRECTORY|O_NOFOLLOW`:
  an error entry either way, nothing followed.) **A move** (a cut's paste, and a
  rename; `_move_exclusive`) is `renameat2(src_fd, name, dst_fd,
  newname, RENAME_NOREPLACE)` through `ctypes` (`_rename_noreplace`, the
  symbol looked up once at import, a NUL in either name `ValueError`
  before the call): `rename`'s own semantics for a file, a directory, a
  link, a FIFO alike, no ownership or read permission needed, the inode
  kept; `EEXIST` is the name taken, `EINVAL` / `ENOSYS` / `ENOTSUP` or
  no such symbol take the placeholder path (`_move_by_placeholder`: a
  file's target created `O_CREAT|O_EXCL|O_NOFOLLOW`, **its descriptor
  held across the `os.rename`** that replaces it; a directory's
  `os.mkdir` then `os.rename`, `ENOTEMPTY` meaning someone put something
  in it, so it stays and the name counts as taken), `EXDEV` from either
  takes the copy path (`_move_by_copy`: the exclusive copy with its
  source and destination descriptors held, then the source removed as
  `shutil.move` does, only while the source name still holds the inode
  that was copied — else the name is left and the move counts as done;
  a file by `unlink` under the held parent, **a tree through the
  descriptor held on it** — D53, the Fable review's R1: `_remove_tree`
  is an fd-relative `rmtree`, `os.scandir(fd)`, `unlink` and recursive
  `O_DIRECTORY|O_NOFOLLOW` opens under it, each emptied directory and
  the top `rmdir`ed by name only under `_holds`, since `rmdir` removes
  an empty directory and nothing else; `shutil.rmtree(name, dir_fd)`
  looked the name up again, so a stranger's tree renamed onto it
  between the check and its own lookup was removed and the move
  reported done). The reply's `mtime` is read from a descriptor the
  operation held (`_held_mtime` of the copy's `dfd`) or under the held
  directory right after a `renameat2`, which hands back no descriptor
  (`_landed_mtime`: a stat by name under the hold, two syscalls after
  the rename), and never by path after the holds close (nit 1: a file
  the agent wrote over the landed name in between gave the editor the
  stranger's mtime); `rename_entry_mtime` and `PasteOutcome.mtime`
  carry it in nanoseconds, `service/files.py` divides for the wire. The placeholder path has one accepted limit: on a
  filesystem without `RENAME_NOREPLACE`, a `rename` that succeeds
  replaces whatever was swapped over the placeholder between its
  creation and the rename (a window between two of the service's own
  calls, narrower than the check-then-rename of before the split).
  Accepted the same way (D48): a copied link's pin is opened after its
  `symlink()` (no call makes a link and returns a descriptor; two
  syscalls, the class of the undo's own `lstat`-then-`unlink` gap), and
  the walk holds two descriptors per level, so a tree hundreds of levels
  deep meets `EMFILE` under a 1024 limit. Known and left: without
  `/proc` every rename, mkdir and paste fails (the macOS port will want
  `F_GETPATH`); a tree deeper than the interpreter's recursion limit
  raises `RecursionError`, which fails that entry alone (`FAILED`, the
  built tree removed) and leaves the request's other outcomes standing
  (nit 4; `copytree` raised at a lower depth); a destination renamed
  while held is reported by its old path; a source replaced before its
  `unlink` is reported as moved; a destination so deep that every
  "(copy N)" is `ENAMETOOLONG` is `no_room` (nit 2: the banner says
  "too many copies, or the path is too long"); `rename(2)` answers
  `EINVAL` for a directory moved into its own descendant too, which the
  `INTO_ITSELF` pre-check refuses and, raced past, the placeholder path
  fails cleanly (nit 3, the comment at `_NOT_HERE_ERRNOS`).
  **What a failed operation leaves** (D46): only what the operation
  made, only while it still holds it, and only when it holds nothing of
  anyone else's. "Holds" is a descriptor kept open across the step that
  may fail: `_undo` compares `(st_dev, st_ino)` of `fstat(fd)` with
  `lstat(name, dir_fd=…)` and unlinks only a match — a held descriptor
  pins the inode, so its number cannot be handed to something swapped
  over the name (ext4 hands a just-freed number straight back; a stat
  tuple was a guess both ways). Undone: a file placeholder whose rename
  failed, a file copy that failed once its target was made (no partial
  file under a "failed" banner), a file or link copied across whose
  source could not then be unlinked (`failed` with the `unlink`'s words,
  the source intact, nothing at the destination, a retry the same; a
  source that vanished instead is the move done, the copy kept), a tree
  copy that failed partway (through its descriptor, D53: nothing at any
  name, `message` is `shutil.Error`'s list, a retry lands as "tree"
  again). Not undone: a directory placeholder with something in it, a
  tree whose source removal fails (both halves kept).
  `EEXIST` at a paste's target is the next name of `unique_target`'s
  sequence (`paste_entries`' loop; `no_room` after the hundredth), at a
  rename's it is `exists`. **No lock** serializes the operations: two
  requests cannot land one name, and a lock would hold every client's
  rename behind a long copy. The tests in `test_projectfiles.py` make
  each race deterministic by patching the step before it (`paste_target`,
  `rename_target`, `unique_target`, `os.scandir`, `os.mkdir`,
  `os.fchmod`, `os.lstat`, `os.unlink`, `os.rename`, `_holds`,
  `_land_in_place`, `_walk`, `_close`) to swap or plant
  something, assert what is on disk afterwards and that the count of
  open descriptors is what it was, and run the move matrix on the real
  primitive, on the placeholder path (`_rename_noreplace` patched to
  False) and on the copy path (the primitive patched to `EXDEV`). A
  patched `os` call there receives a *name* and a `dir_fd`, not a path.
- `fs.rename` is `_move_exclusive` too (the inode kept; `exists` when
  the name was taken between the check and the rename), the request's
  `root` is confined on the worker like `fs.list`'s (never `allowed` on
  the main loop), a target name with surrounding whitespace is refused
  `not_a_name` (the dialog's trimming is the client's, before the
  request), and `fs.mkdir` takes a folder called `~` (`name_error`, the
  pure name check `rename_name_error` and `make_directory` share).
- `fs.mkdir {path, root}` (`remotefiles.make_dir`; `projectfiles.
  make_directory`): one folder inside the root, never over anything; the
  refusal's `reason` is one of `protocol.FS_MKDIR_REASONS`. The tree has
  no caller yet; the path picker does not use it either (D60: a non-local
  client is refused outside every known root): it has `fs.newdir {path}`
  and `fs.dirs {path, hidden}` of its own, unconfined, the same
  `make_directory` with the parent as its root and a folders-only listing
  (`dirs_reply`). A confined request never carries a field that unconfines
  it. `files.roots` counts the store's virtual projects since PR-3.2.
- **The clipboard** (`fileclipboard.set_files` / `has_files` /
  `read_files`, each taking a `remotefiles.ClipboardScope` or reading the
  link's: its hello's `service_id` and its `local` proof): Copy and Cut
  always put Collins' own `x-collins/copied-files` payload on the
  clipboard (the GNOME payload's shape — the operation, then one
  `collins://<service id>/<path>` URI per line, `editorfiles.collins_uri`)
  and the paths as plain text; only a `local` client adds the `file:`
  payloads (`Gdk.FileList`, `text/uri-list`, `x-special/gnome-copied-files`),
  since a `file:` URI names a file on the client's machine. Reading
  prefers Collins' own payload (`editorfiles.parse_copied_files(text,
  service_id, local)`: another service's URIs are dropped; `file:` URIs
  only when local), then — local only — the GNOME payload and GDK's file
  list; a payload that yields no path falls through to the next format
  (`read_files`' attempts chain), so a local client beside another local
  Collins still reads the `file:` formats the same clipboard carries.
  `has_files` judges the formats alone, so another service's payload does
  not grey Paste out; the read yields nothing (when not local). A hostile
  line `urlsplit` refuses is dropped, not raised, and a name that is not
  UTF-8 round-trips byte for byte (`collins_uri` / `path_from_collins_
  uri`). PR-2.8's `app.local` gate takes `local` over from the link's
  flag.
- `check_filetree_ops.py` drives all of it against a scratch service:
  the rename with the file open (key, mtime, watch), the renamed folder,
  the refusals, Copy / Paste / Cut through the service, the spent cut,
  the empty clipboard, the non-local scope's formats and reads, `fs.mkdir`.

**Markdown preview** (`mdpreview.MarkdownPreview`): every text page is a
`Gtk.Stack` (`_OpenFile.stack`) of the source's scroller and, once asked for,
the preview. The footer's `_preview_btn` shows for
`editorfiles.is_markdown_path` alone and `_sync_status` puts it where the
active file is; `_set_preview` is the one switch. The text drawn is the
buffer's (unsaved edits included), redrawn `_PREVIEW_DELAY_MS` after a change
while shown, the scroll position kept because the column is swapped with no
layout in between. The renderer is the PR page's (`mdblocks` / `mdwidgets`)
under a file's rules: `parse_blocks(soft_breaks=False)`,
`split_front_matter` as a yaml code block, no `refs`, no `page_url` (the "N
more rows" words then name no GitHub), `MAX_CHARS` and a budget of its own;
images follow `pr_inline_images`. Relative links and images are text. The
find bar and a `path:line` open switch back to the source, as does a rename
away from Markdown. `editor.py` imports `mdpreview` lazily: `mdwidgets` takes
GtkSource from `editor`. Not saved with the session.

**Following the session** (`request_root` / `offer_root`): the tab's cwd tick
calls `_maybe_follow_editor`, whose scope is the service's (`cwd.settle`,
sent with no wait and landing on the main loop: `projectfiles.follow_scope`
after the settling; with no `internal` nothing is asked and the pane follows
`agent_cwd` once per move); `plan_reroot` decides which
open files map to the new root (`renamed_path`), given the counterparts the
service says are files (`reroot_counterparts`, stat'ed with the new root's
`is_dir` on a worker: `request_root` → `_reroot_checked`, superseded by a
newer request). A move queued while the follow dialog was up is judged
again by `cwd.settle` with `judge: true` (`set_follow_judge`, the tab's
`session.judge_cwd`; a pane with no session, or a service with no `internal`,
only offers). Panel shells get
the same offer to `cd` (`_maybe_offer_shells_follow`).

**A closed file is freed, and so is a pane that went** (`check_widget_leak_tab.py`,
`editor_file`). Every handler goes through `weakly`, a worker's landing is a
`weakly.callback` (it does nothing once the pane or the file has gone), each view
is given to `sourcegutter.adopt` once, and a menu hand-parented by
`contextmenu` is held by `weakly.ref` alone. The Agent files' row menu is closed
where the list is made again and the tree's where its file leaves the listing or
the root changes: a list row freed with an open popover hangs the app.

**Narrow mode** (`editor_narrow_width`, default 500, 0 = never): an
`Adw.BreakpointBin` around the paned with one `Adw.Breakpoint`
(`max-width: Npx`) flips `_narrow` (heard on the bin's
`notify::current-breakpoint`, never on the breakpoint, which libadwaita never
frees); `editorfiles.pane_layout(narrow,
n_pages, picker_requested)` says which single column shows, with a back button
in `Adw.TabBar.set_start_action_widget`. The switch is `set_visible` on one
paned child (a `Gtk.Paned` gives its whole allocation to its only visible
child and keeps `position`). The bin needs `set_size_request` on **both**
axes or it warns per allocation; `queue_resize()` after the setting changes,
since a changed condition isn't re-judged on its own. `notify::n-pages` (not
`close-page`, which fires before the page is gone) returns to the picker on
the last close.

**Pop-out** (`editorwindow.EditorWindow`): the live pane is **reparented**
into an `Adw.ApplicationWindow` — buffers, cursors, dirty state and monitors
all survive; one editor per tab, in one place at a time. `state.editor_pops_
out(monitor_width, limit)` decides at every path that *newly* opens the editor
(`MainWindow._editor_opens_popped_out`): monitors at most
`editor_pop_out_screen_width` **logical** px wide (default 1600; geometry ×
scale is the spec-sheet number nobody thinks in) open popped out. The
headerbar dock-back button and the footer icon bring the panel back open; the
WM close button docks it back closed. Hidden main windows hide their pop-outs
and restore them on `notify::visible`.

**Persistence**: `capture_editor_state` / `restore_editor_state` →
`AppState.set_editor_state` (open paths, active path, cursors; a popped-out
pane counts as open). A hidden pane with no file answers None, "nobody used it",
only in a tab that restored no state: one that did (`_editor_restored`) saves it
as closed, or the files would be back at the next open. A file that fails to load
closes its page and so leaves the saved list, in a hidden pane too
(`check_panel_layout.py`'s `saved_records`). A session can be left before its
files have loaded (every switch saves): `cursor_positions` answers the place a
buffer's first load will go to (`pending_cursor`) while it is not `filled`, never
its mark, which is at the top. `editor_width` is a `PanedSizer` seed — the first-show
race that poisoned it (`notify::position` from the reveal's relayout before
the apply idle) is why every sized paned uses the hardened sizer.

## Close and quit

Dirty buffers are part of every close gate: `_ask_editor_then_tab_close`
(Save / Don't Save / Cancel — Cancel aborts the whole action) on tab close,
`_ask_save_editors` on quit, and `_close_tab_direct` for the no-dialog paths
(`_close_ok` is blanket consent for the *session* only). Any new discard-on-
close state joins all three.

## Footguns

- `grab_focus()` on a `Gtk.Box` subclass stops at a `Gtk.ScrolledWindow`
  child (not focusable, no `grab_focus_child`), so `FileTree.grab_focus()` did
  nothing for a long time; composite widgets need `do_grab_focus` naming the
  focusable leaf. Probe with `window.get_focus()`, not the return value.
- `Gtk.Widget.pick()` at a tree row's indent or trailing space returns the
  ListView, not the row's `TreeExpander`; one gesture on the ListView and
  `FileTree._row_at` (compare `compute_bounds` against y, with the 2 px seam
  below each row) is the hit-test.
- A synchronous `grab_focus()` inside a context-menu action doesn't stick
  (the closing popover restores focus); defer with `GLib.idle_add`, and for a
  target in another window re-select the tab and `present()` the root first.
- The `@path#L2-4` mention: the CLI parses line ranges but not columns; round
  partial selections outward to whole lines. Paths with spaces need quotes,
  not backslashes.
- `GtkSource.View` widget-level CSS styles only that widget; page-wide font
  changes need a display-level provider keyed on an ancestor class.
- The `.deb`/RPM/AUR pull `gtksourceview5` in; only a source checkout can hit
  the missing-typelib exit.

Related: `collins-terminal-tab`, `collins-panel-dock`,
`collins-gtk-sharp-edges`, `collins-testing` (`check_editor_narrow.py`, `check_editor_preview.py`,
`check_editor_save.py`, `check_filetree.py`, `check_filetree_ops.py`), `collins-session-mcp-tools` (the API's message
table in `api/protocol.py`: the `fs.*` types).
