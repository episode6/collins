---
name: collins-pull-requests
description: >-
  How Collins tracks and acts on pull requests through the GitHub CLI: pr-link
  transcript records and the status summary (prstatus.py), the PrStore hub that
  every surface subscribes to (prstore.py), the on-demand detail fetch and the
  native PR page (prdetail.py, prview.py), the stack a PR is in (prstack.py)
  and its rail on the page (prstackrail.py), actions and prompts (practions.py),
  the shared marks, chips and menus (prmenu.py), first-prompt PR attachment
  (prattach.py), the Files view (the native DiffView read-only, prdiff.py) and
  its image blobs (prblobs.py, prfileimages.py),
  body images and avatars, and the gh setup notice (ghsetup.py, ghwelcome.py).
  Use when changing anything that shows or does something with a PR, adding a
  gh field, or debugging a chip, mark or menu that is wrong or stale.
---

# Pull requests

Everything GitHub goes through `gh` — already authenticated, host-aware
(Enterprise included), one transport. Without `gh` a PR is a number and an
empty menu, and a launch that finds `gh` missing or signed out shows the
`ghwelcome` notice until "Don't show this again" (`gh_welcome_dismissed`).
Signed-in-ness is `gh auth token` (local, no network), never `gh auth status`.
The `gh` in question is the service's (PR-1.12d): the service runs
`ghsetup.check` on a thread when a client subscribes (dropping its last
answer first) and `service.status` carries the verdict as `gh` (`ready`,
`missing`, `logged-out`; absent until known); `ghwelcome` polls that from
a worker thread, never runs gh itself. The clone job keeps its own check.

**With no `prs` family** (server-side spec D5) nothing reaches the service
(`remoteprs` answers `NO_PRS` with no round trip) and every surface is empty or
hidden: no records means no chips, marks or menus; the footer's refresh, the
Preferences group and the gh card are hidden; `open_pr_page` does nothing.

## On the service (PR-1.11)

`gh` is authenticated on the service's machine, so every PR read and action
runs there (split spec §3.15). The hub, `prstore.PrStore`, is the service
store's own; `service/prfeed.py`'s `PrFeed` publishes it: a `pr` event per
session with saved PRs in the subscribe snapshot, then one per
``session-changed`` carrying the URLs that joined the list for the first
time (`attached`: the hub's ``pr-attached``, worked out against the list
last published), and a `pr-status` event per ``status-changed`` (the fetch
cache's entry, `prstatus.status_entry`). The UI's `store.pr_store` is the
mirror, `remoteprs.RemotePrStore`: the same three signals and methods, the
**equality guard on both sides** (an identical write sends nothing and
signals nothing; an event that brings the list the mirror holds — the
echo of its own write — emits nothing), writes optimistic (`pr.set`) and
reverted on a refusal (the event after a write the service merged, below, is
no echo: the mirror adopts it). The mirror's `_seen` is the URLs each
session's list has held, and `pr-attached` is only for one not in it: an event
that crossed a write lacks the write's newcomer, and the next names it as new.
An emptied list and a `reset` clear it. A `pr-status` is absorbed into `prstatus`'s cache
(`absorb_entry`; an entry already cached changes nothing, so nothing loops) and
re-emitted. **The subscribe snapshot replays every status the service holds**
(`PrFeed.subscribe`), after the `pr` events: the ones sent while a link was
down are lost, and `known` would lay the client's old entries over the
snapshot's records. Never fold them into the records (the client's equality
guard would then drop the write that saves them), and never clear the client's
cache on a reconnect: a service that just started holds nothing, and its saved
records can be older. Only a switch of service clears it
(`App._switch_now` → `prstatus.forget_statuses`). The gh calls keep their names as `remoteprs` functions —
`perform`, `comment`, `review`, `reply_in_thread`, `set_thread_resolved`
(`pr.action` / `pr.comment` / `pr.review` / `pr.thread`, the PR named by
its record), `fetch_detail` / `fetch_threads` (`pr.detail` /
`pr.threads`: `prdetail.detail_record` / `detail_from_record`, a patch
over `WIRE_PATCH_MAX` crossing as None), `fetch_blob` (`pr.blob`, PR-2.2:
the service checks `prblobs.check`'s gates — the owner a login, the name
GitHub's repository alphabet minus `.` and `..`, the ref a full 40-hex
commit, the path an image inside the tree — and answers the blob GET's URL,
`prblobs.blob_url` → `GET /api/blob?kind=pr&repository=&ref=&path=`,
which `blobcache.fetch` GETs into `~/.cache/collins/blobs/<service id>/`
with `If-None-Match`; the route is `service.prfeed.PrBlobs.blob`, gh's
bytes on a thread with `prblobs.blob_tag`, a matching tag answered `304`
with no gh call — a commit's file never changes; nothing is written on
the service and no path crosses; a file over `prblobs.MAX_BLOB_BYTES`
is `413`, not `404`: gh has no cap of its own, so `gh_bytes` reads the
reply whole, measures it and raises `prstatus.TooLarge`, which
`fetch_bytes` turns into `BlobTooLarge` and the route into the status
whose stand-in says "too large"),
`invalidate` (and `invalidate_all`, several URLs in one `pr.fetch`) and
`sweep` / `resync` (`pr.fetch`, `pr.sweep`) — called from
worker threads as before, except `invalidate`, which a tab's selection
calls on the GTK thread (as the page does after a stack merge, with
`invalidate_all`); a refusal reads as the function's own failure.
On the service every one of them runs on a thread of its own
(`ServiceCore._gh` → `prfeed.handle_gh_later`, a `protocol.Deferred`),
**never on the main loop**: there a `pr.detail`'s seconds of gh stalled
every pty, and the tab switch's `invalidate` queued behind it froze the
window.
The Session's own transcript-driven fetches (`enrich`, `discover_pr`) are
the Session's, which is service code. Avatars stay client fetches; a body's
images are the service's since PR-2.7 (`GET /api/blob?kind=remote`, the
service downloading with `remoteimages`' gates into its own cache).

## Where a PR comes from

Claude Code appends a `pr-link` record to the transcript the moment a PR URL
shows up in tool output (`prstatus.parse_pr_link`), re-emitting it on
resume/compact; `transcript.TranscriptModel` keeps **every** distinct PR in
first-seen order. Two more sources: `prattach` reads each *new* session's
first prompt for `/pull/` URLs — only that form of the grammar session titling
parses (`titles.pr_url_references`, not `pr_references_all`): "PR 1" and
`owner/repo#12` were dropped after prompts about *opening* PR 0 / PR 1 / PR 2
attached the repository's real, unrelated PRs 0, 1 and 2 — resolving each
with `gh pr view` off the main thread (a URL attaches unverified when gh
can't answer); and the `attach_pr` MCP tool. The backlog at launch is never
re-read.

## The hub (`prstore.PrStore`, reachable as `store.pr_store`)

Two halves, one owner:

- **Status by URL** lives in `prstatus._statuses`; every write funnels through
  `_put`, and `prstatus.add_listener` callbacks fire only on an actual change
  — **on the fetching worker thread**. `PrStore` is the app's one listener,
  hops to the main loop, and re-emits `status-changed(url)`.
- **Session → PRs** (`state.json` `session_prs`, oldest first) has `PrStore`
  as sole reader/writer (`records` / `prs` / `set_records` / `set_prs` /
  `attach`), emitting `session-changed(session_id)` on a real change and
  `pr-attached(session_id, url)` once per PR per session. **The equality guard
  is the loop-breaker**: an identical write is swallowed (no disk, no signal),
  so subscribers may write back what they adopted. `state.get/set_session_prs`
  is persistence-only — never call it from UI code.

**A fetch lands with `refresh`, never `set_prs`.** `gh` takes seconds, and a PR
can join the session meanwhile. `refresh(session_id, asked, prs)`
(`prstore.merge_refreshed`; both hubs have it) lays the answer over the list as
it is now: what joined since stays, what was forgotten stays gone, what the
fetch found by itself goes last. The sweep (`_prs_swept`) used to write back the
list it had asked about: the newcomer was dropped, and with a tab open the next
read brought it back as `pr-attached` a second time, page and all. A row's menu
(`sidebar._prs_fetched`) did the same only for a row a rebuild had taken out: one
in the list drops its answer when the list moves (`_on_hub_session_changed`
begins another of its `_PrFetches`), and `do_unroot` disconnects that. Such a row
is freed by then, and its fetch lands in the hub alone. `check_tabless_prs.py`
holds both back until a PR is saved.

**Every write from the window carries `base`**, the URLs of the mirror's list
at the write, and the service merges (`PrFeed.set_records` →
`prstore.merge_written`): a saved PR in neither `base` nor the write joined
since and stays, last; one of `base` no longer saved left (a forgotten session)
and is not written back; the rest is the writer's, and over `PRS_MAX` the
newest are kept. `call` and events ride two sockets, so a `pr.set` can be
answered before an event sent ahead of it lands, and any of the three writers
(the sweep, a row's menu, the tab's save) then replaced a list it had not seen.
The two merges cover different gaps: `merge_refreshed` the seconds of the
fetch, `merge_written` the hop. Without `base` (a window from before it, another
client) the write replaces, and a service from before it drops the field and
replaces too, until it is restarted.

**Who saves what a session finds.** A `Session` on the service collects the
PRs (`_collect_prs`: restored, the transcript's links, `attached_prs`, a
branch lookup's); `attach_pr` only adds to that. Saving the list is the tab's
while a client has one, and the service's while none has
(`ServiceCore.has_tab`, `_tab_client`). `set_records` replaces the whole
list, so whoever writes must first have restored what is saved, or PRs the
transcript never names are deleted. All three parts exist twice:

| | with a tab (`terminal.py`) | with none (`hosting.SessionRecord`) |
| --- | --- | --- |
| restore | `restore_prs` at the open and the resolve | `ServiceCore.restore_saved_prs` from `transcript_reset` (before the read it leads to) and `session_resolved`, also with a tab attached |
| adopt what somebody else saved | `_on_hub_session_changed` | `saved_prs_changed`, off the hub's `session-changed` |
| save, only when it moved | `_remember_prs`, `_saved_pr_records` | `_save_prs`, `_written_prs` (None while a tab has it) |

- Both save what the footer shows: the newest `MAX_PR_CHIPS` (20).
- A session with no id is skipped everywhere, and so is one with `fork` on (a
  fork that wears its origin's id, with a CLI that has no `--session-id`). Any
  other fork keeps a list of its own from its bind, which starts with the
  `pr-link` records copied from its origin's transcript. Those are announced as
  new to it (`pr-attached`) and open no page: `TerminalTab._inherited_pr` asks, at
  the announcement and for a page owed, whether the URL was on the saved list of
  `ClientSession.fork_origin`, the id the tab was opened to fork. That list is
  taken once, at the first ask (`ClientSession.inherits`): a PR the origin picks up
  later is news to the fork, and an origin whose list this window does not hold
  yet has nothing on it, so each inherited page opens once. Chips, marks and the
  saved list are untouched. A tab opened later over a running fork is an
  attach and has no `fork_origin`: a fork put away before its first prompt,
  reopened from its row and then prompted opens them. So does one shown by
  another window or by a window started since, and one bound with no tab open
  (as pages owed): each inherited PR once.
- A read lands the list with the restored PRs merged in
  (`Session._apply_update` reads it back off `tracked_prs`), or a restore that
  came during the read would be undone by its save, and the PRs announced as
  new again a second later.
- A bare link (no title) never blanks the title and state a restored PR has
  (`_merge_restored`): a session that gets its id after its first read tracks
  the transcript's links before its saved list comes back.
- A session is adopted from the keeper before the store exists, so its restore
  reads `state.get_session_prs`, where the hub keeps the list.
- `_written_prs` is a guard beside the hub's own: a list `forget_session`
  emptied is not written back by a read that found nothing new. It is kept
  through a transcript reset for the same reason (the next read finds the same
  links), and an empty landing, a read that failed after one, saves nothing.
  One forgotten
  while a tab was attached does come back at the first read after the detach.

**Status with no tab.** The service polls every live session's PRs, tab or no
tab (`Session._poll`, `_enriched`: the TTL and the probes below). The finish
edge asks at once: `TerminalTab.note_run_finished` with a tab,
`SessionRecord.run_finished` (from `ServiceCore._announce_finished`) with none.
A session with no live pty (ended, or a /bg agent nobody attached to) is read
by nothing but the sweeps.

**Pages owed.** `pr-attached` fires at the save, when a session with no tab
has nowhere to open a page. `App._note_owed_pr_page` keeps the URL in
`prowed.OwedPrPages` (GTK-free, in memory, cleared at a reconnect) when the
session runs, no window has its tab and `open_pr_panel_on_attach` is on; the
window takes the session's where it restores a tab's PRs
(`_open_owed_pr_pages`) and `TerminalTab.open_owed_pr_pages` opens them as
`_on_hub_pr_attached` does, one a beat (`_PR_PAGE_SETTLE_MS`) after another. A
tab put away part-way drops the rest; `_put_away` asks the pty client, since a
timer that holds the tab keeps it from being destroyed and its hub connected. A subscribe's snapshot carries no `attached`, so
neither a launch nor a reconnect owes pages for old PRs.
`check_tabless_prs.py` walks it, a service restart included.

Subscribers: sidebar rows connect in `__init__` and disconnect in `do_unroot`;
tabs via `set_pr_store` (from `window._add_tab`), disconnected in
`TerminalTab.retire` (tabs survive unroot when moving windows); a page in its
`page_retired`, which `page_closed` calls too. `PrViewPage.sync_summary()` must
stay a pure `prstatus.known()` read — a fetch there loops
fetch → absorb → hub. Session retitling after PRs (`pr_title_sessions`) rides
`session-changed`. Never reintroduce per-surface relays (`prs-changed`,
`pr-status-changed`, `sidebar.prs_updated` were all removed).

## Status (`prstatus.py`, GTK-free)

`PullRequest` carries number, url, title, state (`OPEN`/`DRAFT`/`MERGED`/
`CLOSED`), check counts, mergeability, `unresolved` (newest non-minimized
comment is someone else's — gh's per-comment `viewerDidAuthor`),
`claude_replied` / `pushed_since` (the "Ask Claude for a review" gate:
Claude comments as one of `prstatus._CLAUDE_LOGINS` — `claude`, `claude-code`,
`claude-bot`, compared lowercased with any `[bot]` suffix stripped; gh reads
list fields one page of 100 deep, oldest first, so a full page reads as
"can't say"), and derived `badge` / `settled`. `to_record` / `from_record` persist the **whole** status
— **stale beats blank**: a grey "nothing known" mark on cold start is the
least accurate answer, so saved marks paint until the launch sweep
(`refresh_prs_on_launch`, ~2.5 s after the first scan) replaces them.

Fetch policy: the CLI's own `~/.claude/gh-pr-status-cache.json` is trusted
only while its mtime is under 5 min (a free warm start; only FleetView
refreshes it). Otherwise one `gh pr view --json <_GH_FIELDS>` per PR with a
60 s TTL (600 s once settled; 5 min backoff after an error). Only `merged`
skips a fetch; closed PRs refetch so a reopen shows. While a live PR has
pending checks, 10 s **probes** — `gh api` on the head commit's check-runs with
`If-None-Match` — fill the gap: GitHub answers `304` free of the rate limit
until something changes (`gh api -i` exits 1 on a 304; read the status line).
`enrich()` may schedule gh and is worker-only; `known()` is the main-loop
read. The transport `_gh` is argv-only with timeouts, a URL gate
(`_FETCHABLE`), bounded error text and a missing-gh latch; `gh_bytes` is the
one undecoded call (image blobs).

**Field superset rule:** `prdetail.fetch` hands its `gh pr view` reply to
`prstatus.absorb`, so a page load *is* a status fetch. Any field added to
`prstatus._GH_FIELDS` must also be added to `prdetail._GH_DETAIL_FIELDS`, or
every page load overwrites that field with its empty value (the auto-merge
button once flipped back on load). `gh pr view --json` has no PR-level
`viewerDidAuthor`; `viewer_login()` (`gh api user`, memoized, failures not
remembered) answers "is this mine".

## Marks, chips and menus (`prmenu.py`)

One mark everywhere: `prmenu.status_icon` = a base GitHub icon (grey draft /
green open / purple merged / red closed; grey also = nothing fetched) with a
badge at the bottom-left ranked **failed > conflicting > pending >
unresolved > passed**; merged/closed (`settled`) suppress badges. Sidebar rows
aggregate a session's list with `combined_icon` (base = least settled, badge
= loudest live problem). A PR page's *tab* takes a GIcon, not a widget, so
`mark_icon(pr, dark, scale)` rasterizes the same mark into a `Gdk.Texture`
(a GIcon) with a `Gsk.CairoRenderer` realized for the display — colors
straight from `MARK_COLORS` (app.py's scheme CSS paints those same shades
onto the `.pr-*` classes), cached per state/badge/scheme/scale; the page
re-emits `title-changed` on the style manager's `notify::dark` and on its own
`notify::scale-factor` so the strip re-reads it. The badge glyphs are Octicons drawn as filled paths
(`circle-fill-symbolic` is in-repo: Octicons' dot vanishes at 8 px). Footer
chips (`terminal._build_pr_chip`; `PrChipRow` measures overflow into an
ellipsis menu) and the row mark open the same popover list: left click asks
what to *do* (actions submenu from `practions.actions_for`), right click
opens the browser; a mark for one PR is the reverse. The list refreshes
before it shows for a tabless session.

## Actions (`practions.py`, GTK-free)

`actions_for(pr, …)` is deliberately narrow: a draft is asked to be marked
ready; an open PR merges now or arms auto-merge (and one armed offers the way
out); review goes through a comment (`@claude review`), offered only while
Claude didn't comment last on unmoved code; red CI, conflicts and unanswered
comments become **prompts sent to the session** (`CI_PROMPT` etc.,
`inject_prompt`; only while `takes_prompt`). `header_actions` are the page's
buttons; `alternate_actions` is what a right-click on that button offers
instead (close, merge-and-archive, ready+merge combos — `READY_MERGES` run
`pr ready` first and stop on failure; a draft handed a stack, any stack and
any place in it, gets no `READY_MERGE_ARCHIVE`: the user's decision, taken
literally; "handed" is `_header_stack()`, so before the page's first detail
lands, and while the stack question is unanswered, the row is still there). Merges confirm unless `confirm_merges` is off; closing always
asks, and so does a merge whose `Confirm.always` is set (one question sets
it, below: `confirmation` is the one place that knows). `perform(key, pr)` is the `gh` call;
`comment` / `review` / `reply_in_thread` / `set_thread_resolved` (GraphQL) back
the page's composer. Never re-draft a PR the user marked ready. A comment or
a reply not sent yet lives in the page alone, so `PrViewPage.unsent()` keeps the
session's tab open through a switch (`TerminalTab.unsent_text`).

**The stack's three** (`STACK_MERGE`, `STACK_MERGE_ARCHIVE`,
`STACK_REBASE`; all need the `gh stack` extension, `PrStack.extension`).
`stack_rebase_action(pr, prompt_block)` is a prompt like `REBASE`
(`STACK_REBASE_PROMPT`, the popover's PR named in it) and never reaches
`perform`. `stack_merge_action(stack, index, repository)` is built only
where `prstack.mergeable_through(stack, index)` is True, and its
`Confirm` says what the merge lands: `prstack.merge_span` (the open
entries up to `index`) by number (`Merge 3 pull requests?`, or
`Merge #55 into main?` for a span of one, there being no `ngettext`).
**Over members hidden below the rail** (`stack.hidden_below > 0`) that
span is only the shown part: `gh stack merge N` also lands whichever of
the members below `entries[0]` are still open, and the page has neither
their numbers nor their states. They do not block the merge (the user's
decision; they did until PR-4 of the stack-rail work), so the question
must not undercount and must not invent (`_stack_merge_heading`,
`_stack_merge_body`): the heading counts nothing (`Merge the stack up to
#55?`, also for a shown span of one), the body reads `Merges #54, #55
and every open pull request lower in the stack into main …`, then `3
more pull requests sit below the ones this page shows; it cannot name
them.` (its own string for 1), then the branch-protection sentence. A
hidden member that is a draft or closed is the extension's refusal (exit
5, its words naming the PR), shown and followed by the re-read like any
other; the button is offered again afterwards, the page still not seeing
that member. Whoever states a stack merge's reach reads `hidden_below`
beside `merge_span`.
`STACK_MERGE_ARCHIVE` (`stack_merge_archive_action`, *Merge stack and
archive session*) is `MERGE_ARCHIVE`'s twin: the same question with the
archive said (`… and archive this session?`, the plain variant's archive
sentence and `Merge & archive` button), the same `gh stack merge` as far
as `perform` is concerned, and the archive the app's, after it
(`MERGE_ARCHIVES` holds it, so `_ActionBar._landed`'s last step runs the
host's `archive` on success only). **From a PR that is not the top of
its stack it asks another question** (`_above_warning`; the user's
decision): the merge stops at the page's entry and the session is
archived with the rest open. Not the top is `prstack.open_above(stack,
index)` not empty (a shown `OPEN` or `DRAFT` entry above; merged and
closed ones are nothing left open) or `prstack.hidden_above(stack) > 0`
(unseen, so maybe open). The heading is `#55 is not the top of its
stack`, the body leads with `#56, #57 above it stay open after this
merge.` (its own string for one), then `N more pull requests sit above
the ones this page shows; it cannot name them.` when some are hidden
above (its own string for 1, no number invented), then `The session is
archived with the rest of the stack unmerged.`, then the top's body
unchanged; the button reads `Merge & archive anyway`, still the merge
green. Its `Confirm.always` is True, so `confirmation` puts it up **even
with `confirm_merges` off**: that setting is consent to merging, not to
archiving a session over the open half of its stack. At the top of the
stack the archive variant follows the setting like any merge, and the
plain stack merge is the same from any position. **The plain
`MERGE_ARCHIVE` warns the same way** (the user's second decision):
`alternate_actions` passes `merge_archive_action(pr)` through the same
`_not_the_top(action, stack, index)` whenever it is handed a stack and
an index inside it, so a stacked PR whose button stayed the plain merge
(bottom of what is left, no extension, a draft or closed one below, the
merge behind a held auto-merge) gets the heading, the warning sentences,
then its own body, `Merge & archive anyway` and `always`. There is no
auto-merge-and-archive and no ready-merge-archive on a stacked draft, so
every merge-and-archive a stacked page offers goes through
`_not_the_top`; a new one must too. The merges without an archive never
warn. One known limit: `hidden_above` also counts an entry a gate
dropped from the middle, so a real top of such a stack is warned once
too often. `STACK_MERGES = (STACK_MERGE,
STACK_MERGE_ARCHIVE)` is what `perform` runs through `gh stack merge`,
what `remoteprs.perform` waits longer for and what `_ActionBar` holds
the rail for. `MERGE_LIKE = (*MERGES, *STACK_MERGES)` is what confirms
as a merge and wears the merge green (`confirmation`, the bar's button
class and the dialog's `MERGE_CONFIRM_CSS`); `MERGES` stays what
`perform` runs through `gh pr merge`, and what `_lands_below` annotates.
`header_actions(pr, stack, index)` swaps the page's one button to the
stack merge (`Merge stack`) inside the branch that offers a merge, when
the extension is there, `mergeable_through` holds and an **open** entry
sits below **or members are hidden below** (`_stack_takes_the_button`):
a plain `gh pr merge` on a stacked PR lands it in the branch below it,
a hidden member may be open, and the stack merge is right whether or not
one is (with none it lands the shown span in the base, as the plain
merge of the bottom unmerged PR would). Everything else keeps today's
button (a draft, the bottom unmerged PR of a stack shown to its bottom,
a draft or closed PR below, no extension), and `alternate_actions(pr,
can_archive, stack, index)` then leads with what the button would have
said without a stack, every plain merge in that list saying where it
lands (`_lands_below`: a second tooltip line and a first sentence of the
question naming the open PR below and the base the merge does not
reach; label, heading and key unchanged; where no shown entry below is
open and the button was handed over for hidden members, the words are
"May land in the branch of a pull request below it" and name no
number). **The archive row in that list is the stack's**, in the plain
one's place and never beside it (a plain merge-and-archive there
archived the session on a merge into the branch below): offered whenever
`can_archive`, whatever the page's own checks say, the stack merge being
itself a merge that happens now. Only the header's right-click has it;
the rail's popovers do not. The menus pass no stack.

**How the stack merge runs** (`practions._stack_merge`, reached as
`perform(key, pr)` for a `key in STACK_MERGES` behind `perform`'s URL
gate; no cwd crosses the wire and `pr.action` is unchanged, `key` being
a free short string):
`gh stack merge <number> --yes <method>`, the number, repository and host
all read off the **URL** (never the record's `number`, which nothing
checks against it), the method `merge_method`'s. The command names its PR
by number, and gh picks the repository for a number by its own rules
(`GH_REPO`, then a `gh repo set-default` mark, then `upstream` before
`origin`), which are not Collins': so the run is **pinned with
`GH_REPO=<host>/<owner>/<name>`** (host-qualified: it wins over an
inherited `GH_HOST` too) and runs in **an empty temporary directory**
with `GIT_CEILING_DIRECTORIES` set to its parent. Outside a checkout the
extension writes nothing and takes no lock; inside one it writes
`gh-stack.lock` files into `.git` and gives up after 5 s when a session's
`gh stack rebase` holds them, and the service's own cwd is a checkout
under `./start-debug`. `stdin=""` is an empty pipe, so no stream is a
terminal. It runs for `_STACK_MERGE_TIMEOUT_S` (180 s; GitHub merges
asynchronously and the extension polls, 7 to 8 s measured), a timeout
answering "did not finish … GitHub may still complete it" rather than
"couldn't run gh" (`gh_run(timeout_message=)`). A refusal is gh's stderr
**as it is** (the extension's `✗` and `Merging …` lines; never parsed).
`prstatus._gh(env=, raise_timeout=)` and `gh_run(cwd=, timeout=, env=,
timeout_message=)` exist for this call: `env` is laid over a **copy** of
`os.environ` built at the call (never written there: gh calls run on many
threads, and a `GH_REPO` in the process would repoint every one that
names no repository), and with no `env` none is passed. **The client
waits longer for this one action**: `remoteprs.perform` passes
`timeout=practions.STACK_MERGE_CALL_TIMEOUT_S` (210 s) to the link for
the `STACK_MERGES` and nothing for every other key; the link's 10 s
default would report a failure for a merge that then lands.

## The page (`prdetail.py` → `prview.py`)

`prdetail.fetch(url)` is four gh calls (more on a run's first load): `gh pr
view --json` with the full field list, a paginated GraphQL query for review
threads (the only way to anchors and resolution), `gh pr diff` (capped;
over the cap or on failure the load degrades to stat-only files) and the
stack query (below). Everything
parsed is repository content: tolerant parsing, bounded strings, http(s)-only
URLs, refs must be 40-hex commits (`_oid`).

**The client keeps the details it read** (`remoteprs.fetch_detail` →
`cached_detail`, by URL, the 16 most recently used, for the app's life): a
page dies with its tab, and a window shows one session tab, so a page's own
copy is gone at every switch. `PrViewPage._on_map` draws the kept detail
whatever its age, and fetches unless `detail_is_current`: under
`DETAIL_FRESH_S` (60 s), no `details_moved` since it was *asked for*, and its
summary equal to `prstatus.known`'s. `details_moved` is called by every
action (`remoteprs._action`, failed ones too; a stack merge calls `all_details_moved`)
and by `App._on_run_finished`, tab or no tab. Anything new that changes a PR
must call it. `forget_details` goes with `forget_statuses` at a switch of
service. A check that builds a second page for a URL gets the first one's
detail: call `remoteprs.forget_details()` for a page that starts from nothing.

**The stack a PR is in** rides the detail (`prstack.py`, GTK-free,
`tests/test_prstack.py`). After the diff, `fetch` asks `prstack.fetch(url)`:
one plain `gh api graphql` (`PullRequest.stack`; no extension needed to
read) answering three ways, `(True, stack)`, `(True, None)` for "in no
stack" and `(False, None)` for "couldn't ask" (no gh, offline, a GitHub
without the field). `PullRequestDetail.stack` / `stack_known` hold it, and
`detail_record` writes the key three ways too: a record, null, or **absent**
when unknown (what a service from before stacks sends as well), so a page
keeps what it shows on an unanswered question. `parse` and `from_record`
gate every entry as repository content: a PR page on the page's own host
and `owner/name` (ignoring case) whose number matches its URL, a state of
`OPEN` / `DRAFT` (GraphQL's `OPEN` with `isDraft`) / `MERGED` / `CLOSED`,
a bounded title; sorted by position (`[0]` nearest the base), duplicates
dropped, cut to `MAX_ENTRIES` around the page's own PR (`size` keeps
GitHub's count); a stack without the page's PR or with fewer than two
entries is no stack. URL numbers are compared as text against a
`fullmatch` (never `int()` on a URL: a 4300-digit one raises), and the
base `fullmatch`es `_BRANCH` (a `$` lets a trailing newline through).
**Where the unshown members are**: `hidden_below` is how many sit below
`entries[0]`, read off GitHub's positions (1 nearest the base, merged
entries keeping theirs) as the lowest kept position less one, whoever left
them out (the cut to the top window, GitHub's own `first:100`, a gate that
dropped the bottom entry), capped so `size >= len(entries) +
hidden_below`; `hidden_above(stack)` is the rest of `size`, an entry
dropped from the middle counted there. The rail reads those two for its
`+N` labels, never `size` against `len(entries)`. `from_record` is
stricter than `parse`: a bad entry, a duplicate, too many entries, or a
`size` / `hidden_below` that is not an int (absent included) rejects the
whole record, which the detail then reads as unknown; both ints are
clamped as `parse` clamps them. A known stack gets
`extension` from `prstack.extension_installed()` (`gh stack --version`,
a yes memoized for the process, a no re-asked after 60 s), and
`_enrich_neighbours` asks the status cache about every neighbour (never
the page's own): a **live** one (open or draft) gets a `prstatus.enrich`,
so its status arrives through the ordinary TTL'd fetch and `pr-status`
event rather than from the stack query (which asks no mergeability on
purpose: merged entries report `CONFLICTING`); and one whose cached state
is not the stack's (`_cache_disagrees`: a string state that differs; no
entry, a `None` state or a failed fetch is no disagreement) is
`prstatus.invalidate`d and enriched **now**, whatever the stack calls it
and whatever its TTL. The stack was asked a moment ago, so where the two
differ the cache is the stale one: a neighbour cached open that has
since merged would otherwise keep its open mark for the service's life
(the cache's state overrides the seed's in `prstatus._applied`), and a
settled entry's ten-minute TTL would hold a reopened one. The fix is the
cache, never the rail: the rail and every other surface showing that URL
are corrected by the same `pr-status`.

**The stack's statuses ride the reply.** A `pr-status` is sent only when
a cache entry *changes*, so a window started (or reconnected) after the
service fetched the stack's PRs would never hear of them. The service's
`handle_gh` adds `record["stack_statuses"] = prdetail.stack_statuses(url,
detail.stack)` to a stacked `pr.detail` reply (not in `detail_record`,
which stays a pure function of the dataclass): each entry's
`prstatus.status_entry`, keyed by the request's `url` for the page's own
entry (it may differ in case from the stack's copy) and `entry.url` for
the rest, leaving out keys with nothing cached and neighbours
`_cache_disagrees` about (their refetch is on its way). The client's
`remoteprs.fetch_detail` calls `prdetail.fill_stack_statuses(record, url,
detail.stack)`, which looks up only the stack's own keys in the foreign
dict and puts each through `prstatus.absorb_entry(…, only_missing=True)`:
**fill, never overwrite** (a URL with any stamp, a failed fetch's `None`
included, is left alone), since an event and a reply ride different
sockets and the reply's copy can be older; no `status-changed` is
emitted, the page's `_landed` → `_sync_stack` → `sync()` reads the filled
entries on the same thread order. `detail_from_record` ignores the key;
an older service sends none.
`mergeable_through` / `merge_span` are the merge arithmetic, over the
kept entries alone: `hidden_below` enters neither (what sits below
cannot be seen, so it is not judged; a draft there is gh's refusal when
the merge runs), and `merge_span` is the whole of what a merge lands
only when `hidden_below` is 0 (the question says so when it is not, see
the stack's actions above);
`entry_pr` is the seed `prstatus.known` fills.

**The stack rail** (`prstackrail.StackRail`, a vertical `Gtk.Box`,
`.pr-stack-rail`) is the page's content's first child: `PrViewPage` sets
`[rail, column]` in a horizontal box as the `Adw.ToolbarView`'s content,
so it sits under the header and switcher, beside both views. `_landed`
calls `_sync_stack` after `_sync_files`: `stack_known` False leaves the
rail as it is (an unanswered question is not "no stack"), a known `None`
hides it and `load(None, …)`s it, a stack `load`s it and shows it; a
failed fetch touches nothing. Layout, top to bottom: a dim `+N` for
`prstack.hidden_above` (hidden at 0), a `ScrolledWindow` (`NEVER` /
`AUTOMATIC`, propagating its natural width **and height**, not
`vexpand`) of nodes **top of the stack first** with a
`.pr-stack-link` connector between each two, a connector and a `+N` for
`hidden_below`, a connector and the base branch (6 chars, ellipsized;
hidden when `base` is ""). Everything is **packed from the top** and
nothing expands, so the rows under the nodes sit one connector under the
bottom node and the rest of the rail's height is empty; a stack taller
than the rail scrolls, and then those rows are at its foot. The rail's
vertical minimum is the same either way (the scrolled window's own), so
a stacked page's load moves no divider and no window. A node is a flat `Gtk.Button`
(`.pr-stack-node`, `.pr-stack-current` on the page's own; 40 x 46) of
`prmenu.status_icon` over the bare number. `load` patches by entry URL
through `keyedslots.BoxSlots` with a None value per key, so a node whose
PR is still in the stack **keeps its widget** whatever moved (focus and an
open popover survive a refetch); an equal `PrStack` only `sync`s.
`sync()` is a pure `prstatus.known` read per node through
`StackRail.entry_pr` (what the page's popover and click read too), the
mark swapped only when the `PullRequest` it draws moved, a cache entry
without a state given the stack's own back. That is the only case the
stack's state is drawn over the cache's: where the two name different
states the rail draws the **cache's**, as every other surface does
(the service's neighbour rule puts the cache right). The tooltip is the
title over `prstack.status_line(pr)` (`describe` without the title and the
repository: `#56 · Open pull request · 1 passed, 2 failed`); the page's own node is looked
up under the page's URL, which may differ in case from the stack's copy
(every comparison of a URL with the stack's goes through
`prstack.index_of`, owner and name ignoring case, never `==`). A refetch
that drops a node pops its open popover down first. The page's
`_on_hub_status_changed` calls `sync` for any URL among the rail's entries (the neighbours' statuses come from the
`enrich` the service's detail fetch schedules). A primary click on a
neighbour is `PrViewPage._open_stack_entry`: the host's `view_pr` (the
tab's `open_pr_page`; None does nothing) on a `GLib.timeout_add(0, …)`,
since it is dock surgery asked from a click inside the dock. A
right-click, the menu key (or Shift+F10) or a click on the page's own node opens
`_stack_popover`, popped by `contextmenu.popup_from` (`RIGHT`; it hangs on the
box around the node, and `StackRail.popover_of(node)` finds it):
the title, one dim line of `prstack.status_line(pr)` (the tooltip's
second line, so the two cannot drift), *Open* (not on the page's own) and
*Open on GitHub*. Under them (`_stack_popover_actions`), with
`stack.extension`: *Merge up to N* (`suggested-action`) where
`mergeable_through(stack, index)`, and *Rebase stack* while any entry is
live, greyed with `prompt_block()` on a sensitive wrapper's tooltip;
without it, while any entry is live, one dim line (*Stack actions need
the gh stack extension.*) and no disabled button. A stack with
`hidden_below` offers the same as any other (its question differs, see
the stack's actions).
**Every place runs the merge through `_ActionBar`'s one path**: the
popover calls `_ActionBar.run(pr, action)` with the popover's own
PullRequest (the stack and index sampled again at the click), the header
its `STACK_MERGE` button, and the header's right-click its
`STACK_MERGE_ARCHIVE` row with that button as the one that spins
(everything here that says "stack merge" is `key in
practions.STACK_MERGES`); `_running` is the one gate (a popover's merge
pressed while another of the page's actions is in flight leaves its
popover open and does nothing, `_ActionBar.running`: the bar would drop
it), the header's button
spins when it is showing, and the rail is insensitive
(`StackRail.set_busy`, told through the bar's `on_stack_busy`) from the
start of the run until `_release`: at the landing when it failed, at the
page's re-read when it worked. `PrViewPage._stack_acted` follows **any**
outcome in place of `_acted`, and is `_acted` with more marked due:
`remoteprs.invalidate_all` (one `pr.fetch`, one blocking round trip on
the GTK thread) for every live entry of the rail's stack (GitHub
retargets the PR above a merged span, so more than the span moved) and
the page's own URL, then the host's refresh and the page's. After a
failure too, once the error dialog is up and with the bar already let
go: the client cannot tell a refusal from a timeout or a lost reply, and
the merge may have landed. The marks follow through the service's
neighbour rule: after a merge every merged entry is one the stack and
the cache disagree about. The header reads the stack through
`_header_stack` (the landed detail's when `stack_known`, else the one the
rail still shows, so an unanswered stack question does not put the plain
merge back beside a rail that offers the stack's). The current node is scrolled into view from the frame clock's
`layout` phase after the first showing and whenever it changes. The rail
asks for 53 px; a 320 px page with it shown measures 320 and lays out
with no GTK warning (`check_pr_stack_rail.py` holds it to that, beside
the patching, the labels, the hub, the popovers, the stack's actions
(pressed against the `pr_action` stub of `scripts/e2e_stubs.py`, which
stands in for `practions.perform` in the service: never a real gh; the
question over hidden members; the archive variant on a host whose
`archive` records the call, archived after a landing and never after a
refusal) and the click that opens a page in a real `PanelDock`).

`PrViewPage` (`page_kind="pr"`,
docked beside the terminal) has Conversation and Files views under an
`Adw.ViewSwitcher` (its direct children are the per-page buttons; right-click
opens that view on github.com); loads on first show, Refresh, throttled
re-map, and the hub's news; **patches in place** (`_Slots`, keyed rows) so
folds, expansion and scroll survive, re-pinning scroll from the frame clock's
`layout` phase (an idle reads stale bounds). Failures keep the last content
under a banner. Font scale is a display-level provider keyed on
`.pr-view-page` (`pr_font_scale`); buttons and popovers take the inverse
to stay at the app's size, **once**: a popover and a button inside a popover are held at what they inherit,
or each would shrink again (at 120% a button in a node's popover came out
at 9 px; `check_pr_stack_rail.py` measures it). Busy buttons swap to a spinner in a
`Gtk.Stack` and stay held until the re-read lands on **both** branches
(`_landed`); a forced fetch colliding with one in flight is re-issued. Before
`_rebuild` clears a box, focus inside it is parked on the scroller
(`_park_focus`), and `gtk-label-select-on-focus` is off app-wide, or the
description selects itself.

**The Files view is the git page's `DiffView` in its review shape**
(`diffview.DiffView(review=True)`, `PrViewPage.diff_view`; the git page's
skill has the view). `prdiff.diff_files` (GTK-free, `tests/test_prdiff.py`)
turns `detail.files` into `diffmodel.File`s: each stanza parsed alone (bare
hunks get a `diff --git` header for the path, gh's `change_type` picking
`/dev/null` sides), a None patch or one that parses to nothing a
`KIND_TOO_LARGE` placeholder with gh's counts, the PR's path kept, a
duplicate key dropped. `_sync_files` hands them to `DiffView.load` with
`("pr", url, base_oid, head_oid, inline_images)` as the Loaded (so a push
or the setting is news for a picture, an identical reply is not), **no
context reader** (no gap rows: the patch is all there is) and
`image_previewer=self._image_preview` (`prfileimages.preview` of the
matching `PrFile`); the view patches by stable key, so an untouched hunk
keeps its widget, selection and notes across a refetch, and a changed one
drops its notes. A file over `_LARGE_PATCH_LINES` hunk lines lands folded
with its hunk views unbuilt the first time it is seen (`load(defer=)`,
`_seen_paths`) — the old section's lazy buffer, kept, since a few
multi-thousand-line files built at once would wedge the main loop. The
keyboard in a thread card's reply box turns the view's `git.*` chords
and its Escape off (`DiffView.on_footer_focus`), so the reply types. Review threads hang in each file's
`DiffView.file_footer(path)` (outside the body, so a folded file still
shows them), patched per file by thread id in `_footer_slots` — rebuilt
when the footer box changes identity (the file's section went);
`file_thread_cards(path)` lists them. The list's row click is
`DiffView.reveal(path, focus=False)`. `apply_settings` follows the git
page's Preferences (`gitloads.Options.from_settings`, `diffview.apply_font`,
the keybindings), and the page inserts its own `git` action group with the
read-only chords alone (hunk / file / cursor / note walks, `c`, `E`, `?`),
disabled while a note editor is open. Notes are the view's `MarkStore`,
for the page's life — not mirrored to the service and not seen by the
agent's diff tools (those read the git page). `check_pr_page_patch.py`
walks it: no staging button, the Copy / Add note menu, a note on a
selection kept across refetches and dropped with its changed hunk.

**Bodies are markdown blocks.** Two modules, the parse/render split the
codebase uses everywhere:

- `mdblocks.py` (GTK-free; GLib only, unit-tested in
  `tests/test_mdblocks.py`) runs markdown-it-py's `gfm-like` preset — the
  one preset, pinned by a unit test: `gfm-like2` exists only on 4.1+, and
  the code runs on both Ubuntu's 3.0.0 and Fedora/Arch's 4.2.0 — behind an
  import latch (`available()`), and folds the token stream into frozen
  dataclasses (`Text(markup, source)`, `Heading`, `CodeBlock`, `Table`,
  `Quote(kind)`, `ListBlock`/`ListItem(check)`, `Details`, `ImageRow`,
  `Rule`), each carrying its `source`, nesting capped at `MAX_DEPTH` (6).
  Inline runs become Pango markup through a walker with an open-tag stack
  (well-formed by construction): hrefs escaped and gated to http(s); a
  linkify link kept only when its visible text starts with `http://`,
  `https://` or `www.` (GitHub's autolink rule — markdown-it's fuzzy
  linkify would link `example.com`, and is switched off in `_load`, being
  quadratic, so `www.` autolinks come from `mdblocks.link_www`, a linear
  pass over text tokens); `<img>`, `<br>`, `<sub>`, `<sup>`,
  `<kbd>` honoured and every other tag escaped literal (a `<br>` alone on
  its line — an HTML block — is dropped). An image inside a link is its
  alt text, the author's link kept (an anchor in an anchor is markup a
  label can't honour); a paragraph that is only a linked image is an
  `ImageRow`, the link dropped for the lightbox. `line_cost` estimates
  what each block draws; `cut_block` is the front of a list or table that
  fits a budget (the preview cut a paragraph gets from `body_head`).
- `mdwidgets.py` turns blocks into widgets under a `Budget` of ~400
  leaves — a list's items and a table's rows count too — and past it the
  remaining blocks are one plain label of their source
  (`mdwidgets.rest_source`), never dropped. What the page hands in travels
  as trailing keywords through `build` / `build_one` / `_list` / `_quote`
  and into a `DetailsExpander`: `page_url` (the body's own place on
  GitHub, for the "more on GitHub" links), `scheme` (the code views'), and
  through `prview` also `refs`.

`prview._segments` picks the block walk (`_fill_blocks`) or the fallback
ladder: `available()` False → `split_body` + `md_to_pango` for every body;
a body `parse_blocks` raises on → that body alone; bad markup on a label →
escaped source (GTK 4's `set_markup` blanks a label on bad markup instead
of raising, so a `try/except GLib.GError` around it guards nothing).
`_fill_blocks` spends the fold's character and line budgets per block
(`line_cost`), cuts the overrunning *paragraph* on its source with
`body_head` and re-renders the front through `mdblocks.render_inline`
(`set_lines` + ellipsize on that label alone), shows the front of an
overrunning list or table through `cut_block`, and leaves any other block
that doesn't fit whole for "Show more"; what the widget budget leaves over
takes the one-label shape (`_rest_head`).

A `Table` is a `Gtk.Grid` of selectable cell labels (header bold under
`.pr-md-th`, `xalign` per the delimiter row's colons, each cell wrapping
past 60 chars) inside `mdwidgets._TableScroller` — sideways scrolling
only, natural height, `hscroll-policy` NATURAL on the viewport — so the
page body never scrolls sideways; `mdblocks.cap_table` squares the rows to
the header and trims to `TABLE_MAX_ROWS` (50) × `TABLE_MAX_COLUMNS` (8),
and what it cut (plus what the widget budget stopped — a row spends one
leaf) is a dim "N more rows on GitHub" link to `page_url`
(`mdwidgets._link_label`). **A cell that is nothing but images is an
`mdblocks.ImageCell`** (`images`, plus the `markup` of its alt-text
anchors, what `cell_markup` answers and what a preview cut or a page
without pictures shows): the folder's `_cell` makes one under the same
`_only_images` rule an `ImageRow` paragraph uses, only in a table of at
most `TABLE_IMAGE_MAX_COLUMNS` (3) columns, for at most
`TABLE_IMAGE_MAX_PER_CELL` (3) images, and only within the body's
`MAX_BODY_IMAGES` budget — past any of those the cell is its anchors, as
every image in a cell was before. `mdwidgets._table` takes the page's
`image_row` builder and puts the slot it returns in a `.pr-md-image-cell`
box wearing `.pr-md-td`; a table with one (`mdblocks.table_has_images`)
is a **fit** table: the grid is `halign FILL`, the viewport keeps its
default `hscroll-policy` MINIMUM so the grid takes the panel's width (the
`BoundedPicture`s' minimum is 0 and they scale to their columns, text
cells wrap), and `_TableScroller(fit=True)` measures the grid's height at
the width the parent offers rather than the grid's natural width — the
scroller answers `HEIGHT_FOR_WIDTH` so the parent column offers one. A
picture never grows past its `<img width=>` or `pictures.MAX_HEIGHT`, so a
wide panel leaves a before/after pair at its asked size. Measured
headless: a 500 px window draws a 300-wide pair at 238 px each, a 1000 px
one at 300 each.

A `CodeBlock` is `mdwidgets.CodeBlockView`, a `Gtk.Overlay` holding a
read-only `GtkSource.View` (`.view`, `.pr-md-code`) in its own
`AUTOMATIC/NEVER` scroller (`.pr-md-code-scroller`, natural height) built
like the Files view's patch view — no cursor, monospace, 6/4 px margins,
no line numbers. A right-click (a `GestureClick` claimed in the CAPTURE
phase, ahead of the text view's own context menu) copies the block's whole
text (`.text`, `copy()`) and shows the `.pr-md-copied` OSD pill over the
top-right corner for `copylabel.FLASH_MS`; the tooltip says so. The buffer
holds `CODE_CAP` (20 000) characters; past it, `code_view` adds a
"N more lines on GitHub" link (`.pr-md-code-more`). The language is the
fence's info word through `editorfiles.fence_language_id` (`python`/`py` →
`python3`, `js`/`ts`/`jsx`/`tsx` → `js`, `bash`/`zsh`/`shell`/`console` →
`sh`, `suggestion` → plain), else the word itself when
`LanguageManager.get_language` knows it, else plain. The style scheme is
the page's — `PrViewPage._body_scheme()` = `editor.style_scheme(setting,
dark)` — and `_apply_scheme` restyles every live code view with
`mdwidgets.restyle_code(page, scheme)` when the setting or the app's
light/dark changes; an unopened `DetailsExpander` gets its `scheme`
attribute refreshed so a fence built later wears the current one.

**GitHub references** are a post-pass over `text` tokens alone
(`mdblocks.link_refs`, called from the walker's `_text` — never for a
`code_inline` token, never while a `link` entry is on the open-tag stack,
so an author's own link text and a link the http(s) gate refused both
stay theirs; the text between references goes through `link_www`, so both
passes share one token): `#123` and `owner/repo#123` → `/issues/N` (GitHub forwards a
PR's number), `@user` → the profile, a lowercase 7–40 hex word with at
least one digit and one letter → `/commit/`, with GitHub's boundaries (not
on the tail of a word, `&`, `/`, `#`, `@`, `.` or `-`; not followed by a
word character, `/` or `-`; logins on `mdblocks.LOGIN_RE`, the gate
`avatars` shares). Every URL is built from a `mdblocks.RepoContext` —
`repo_context(repository, host, head)` holds each part to its shape
(owner/name, a hostname, a 40-hex oid or "") — that `PrViewPage._refs()`
makes from the PR's own `repository`, its URL's host and the detail's
`head_oid`, threaded as `refs` beside `page_url` and `scheme` through
`_body_label` / `_folded_body` / `_segments` / `_fill_blocks` /
`_cut_markup` / `_ThreadCard` into `parse_blocks` and `render_inline`;
None means no reference links. With a head, `mdblocks.relative_href` turns
a relative link destination (`docs/a.md`, `./b.md`; no scheme, leading
slash, fragment, query or `..` step — percent-decoded too) into
`/blob/<head>/<path>` before the gate — never a linkify token, which is a
domain not a path.

A `Details` is `mdwidgets.DetailsExpander`, a `Gtk.Expander` whose label
widget is its own wrapping label (`summary_label`,
`.pr-md-details-summary`; GTK's built-in expander label neither wraps nor
ellipsizes, and a one-sentence summary set the page's minimum width)
wearing the summary (`_("Details")` when there is none;
`mdblocks.summary_text` strips tags, reads the author's entities back,
folds whitespace and cuts at `SUMMARY_MAX` (300) before its one escape, so
it is set with `use_markup`), collapsed unless the tag said `open`. A
`<details open>` builds its children at construction against the body's
own `Budget` — the attribute is the author's, so what it shows counts like
any other block; only a reader's click builds on the first
`notify::expanded` with a fresh `Budget`, with whatever `image_row` /
`page_url` / `scheme` the page handed the expander. An alert `Quote` is
the quote column wearing `.pr-md-alert` and `.pr-md-alert-<kind>` under a
`.pr-md-alert-head` row of GitHub's Octicon for the kind
(`alert-note/tip/important/caution-symbolic`, the warning one the conflict
mark's `alert-symbolic`) and the translated title; the bar and the head
take the kind's color from app.py's CSS — the note the accent in `_CSS`,
tip/warning/caution/important the passed green, pending yellow, failed red
and merged purple of `_SCHEME_CSS`. Images render via `bodyimages` /
`pictures` (`BoundedPicture` measures height-for-width in a `Gtk.Box`
slot; the picture is `pictures.fetch`'s default, `kind=remote`, decoded
from the blob cache through `blobcache.read`); changed images render before/after from `prblobs` (`gh api
…/contents/{path}?ref=<sha>` with the raw media type, `prblobs.fetch_bytes`
on the service, reached through `pr.blob`'s URL and the blobcache; a
binary file *does* get a "Binary files differ" patch, so `patch is None`
means over-cap).
Avatars are `github.com/<login>.png`, logins gated to GitHub's username
alphabet.

## A page that closes

It is freed there and then (`pr_close` in `check_widget_leak_panels.py`), so
nothing of it may count on staying: its handlers go through `weakly`, its reads
land with `weakly.callback` and do nothing once it has gone, and
`page_closed` takes it off the style manager and the hub. **What was being
written finishes**: a merge, a comment, a review, a reply and a resolved thread
hand their worker `_until_landed(widget, landed)` (`weakly.landing`), which keeps
the page until gh has answered, so the PR is still marked due and a
merge-and-archive still archives. A new write goes the same way, and lands at
`PRIORITY_DEFAULT`.

**The tab may have gone by then as well**, put away by a switch. So what an
`ActionHost` does *after* an action goes by the session's id and round the tab:
`refresh` is `RemotePrStore.reread(session_id)` (the session's list asked for again
on a thread, the marks following by the hub's signals), `archive` is
`App.archive_session_now(session_id)` (the window that shows the session, else the
main one; its questions and its Undo as ever; nothing for one archived by hand
meanwhile). What it asks *before* one (`prompt_block`, `has_changes`,
`confirm_merges`, `send_prompt`, `view_pr`) stays weak to the tab, and answers as
`prmenu.NO_HOST`'s with it gone. The page asks for its host through `_host()`,
which remembers the last one that had a tab: `_until_landed` asks as the write
starts, so its landing has the session's.

## Footguns

- Never send a `pr.set` from the window other than through
  `RemotePrStore.set_records`, and never build its `base` from anything but
  the mirror's list at the write: a URL in `base` that the writer had not seen
  reads as a PR it dropped on purpose.
- A `base` with one URL the protocol does not take would have the whole write
  refused and reverted. `prstatus._FETCHABLE` ends in `$` and has no bound, so
  `from_record` passes a trailing newline and any length: `prstore.record_urls`
  leaves those out.
- Redirecting `XDG_CONFIG_HOME` does **not** reliably hide gh's credentials
  (keyring); force `ghsetup.check` in captures of the notice — in the
  service's process (an e2e stub), since the check runs there.
- The auto-opened PR page (`open_pr_panel_on_attach`, on by default) opens on a 250 ms
  timeout with `focus=False`; from the chip cascade's idle it segfaulted.
- `prstatus`'s listener registry is module-global; the test suite's autouse
  fixture clears it — assert `scheduled == []` too when a test stubs
  `_schedule`.
- `prview` imports GtkSource *through* `editor` for the friendly-exit path.
- Merge-and-archive rides `MainWindow.archive_session` (always archives, via
  the normal close flow — can be declined), never the toggling row action.
- The e2e env has no gh: stage `session_prs` records in `state.json` to render
  marks and badges.
- `gh stack merge` is tried by hand only against a private scratch
  repository made for it (one stack there conflicts on purpose: the
  refusal fixture), never against `episode6/collins` and never from a
  test. Unit tests stub `prstatus.subprocess.run`, `shutil.which` and
  `prstack.extension_installed`; the e2e check stubs `practions.perform`
  whole (`pr_action`).
- `scripts/check_pr_page_focus.py` finds the description as a `Gtk.Label`
  whose text starts with "First" and `check_pr_page_patch.py` counts column
  children: paragraphs must stay individually selectable labels, and no
  block widget may add a `Gtk.Button` with a `Gtk.Box` child (how the focus
  check finds the fold's toggle). `check_pr_body_blocks.py` asserts on the
  `pr-md-*` CSS classes — keep them when restyling.
- A `Gtk.ScrolledWindow` measures its child's height at width -1, which a
  height-for-width grid of wrapping labels answers with its height at its
  *minimum* width — a two-row table with one long cell came out four
  thousand pixels tall. `mdwidgets._TableScroller.do_measure` reports the
  grid's height at the grid's natural width instead (what `halign START`
  in the viewport allocates it). The widths were never the problem; the
  viewport's default `hscroll-policy` of MINIMUM was, which the table sets
  to NATURAL so the grid scrolls rather than squeezes. Two prices, both
  harmless: GTK logs "Trying to measure GtkGrid for height of N, but it
  needs at least M" (the grid's height at its minimum width is taller than
  the one the scroller reports), and chaining up to
  `Gtk.ScrolledWindow.do_measure` from Python hands back zero baselines —
  return -1 for both or GTK warns of "a horizontal baseline".
- An `<img>` alone on its line is a CommonMark HTML *block* (type 7), not an
  `html_inline`: `mdblocks._html_lines` turns such lines into image rows. A
  `Text.source` is the inline token's content (indents and `>` stripped),
  not the mapped lines — `parseInline` on the cut front would otherwise
  render the markers literally; container sources *are* the mapped lines.
- `<details>` openers are paired with their `</details>` html_blocks in
  one stack pass per `fold` call (`mdblocks._details_closes`), never by a
  forward scan per opener: prdetail's 100 000-char cap admits nine thousand
  unmatched openers, and a scan each was 24 s on the main loop. An opener
  with no close, or closed inside its own block, renders literal.
- Task lists and alerts are text-token detectors (`[ ] `/`[x] ` as the first
  text of an item's first paragraph; `[!NOTE]` + softbreak as a quote's), and
  the detector mutates the token it strips — parse each body once.
- The `gfm-like` preset's linkify runs with `fuzzy_link` and `fuzzy_email`
  on, and both are quadratic per paragraph (markdown-it-py 3.0.0 /
  linkify-it-py 2.0.3: 50 KB of `www.a.com ` parsed in 6 s, 20 KB of
  `a@b.com ` in 4 s — inside prdetail's cap, on the main loop under
  `_rebuild`). `mdblocks._load` sets both False right after constructing
  the parser (`md.linkify` exists on 3.0.0 and 4.2.0); `http(s)://`
  autolinks are unaffected, `www.` ones come back from `link_www` (the
  same linear text-token pass shape as the reference links), and emails
  are never linked. A unit test pins the bound.
- markdown-it's `text_join` folds escapes and entities into the text token,
  so `\#123` and `&#35;123` reach `link_refs` as `#123` and link where
  GitHub would show them literal; a `javascript:` destination is refused by
  markdown-it outright, so `[#7](javascript:…)` is plain text in which `#7`
  links. Neither is worth a token-level detour.
- A right-click on a `GtkSource.View` pops the text view's own context
  menu unless a `GestureClick` for `BUTTON_SECONDARY` claims it in the
  CAPTURE phase (`CodeBlockView`, and the git page's hunk views the same
  way). Under the headless shell the clipboard claim it makes can be
  dropped until the window has seen input: `check_pr_body_blocks.py`
  copies until `clipboard.is_local()`.
- The alert titles, "Details", "Right-click to copy" and the "more … on
  GitHub" counts have no `po/generate.py` entries yet — English until the
  release-cut translation refresh, which must pick them up.

Related: `collins-sessions-and-sidebar`, `collins-terminal-tab`,
`collins-panel-dock`, `collins-gtk-sharp-edges`.
