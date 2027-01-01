<!--
SPDX-License-Identifier: MIT
Copyright (c) 2026 episode6, Inc.

This document is licensed MIT, not GPL-3.0 like the rest of Collins: see the
License section of index.md. It is written from Claude Code as its users
observe it (its files, its screen, its strings) and from the design
sections of the server-side API spec, not from Collins' source: nothing
here is a copy or a paraphrase of code in collins/service/ or of any other
GPL-licensed file, in words or in structure (an informative paragraph
states the constraints a reading must honour and why, never the steps of
Collins' own reading).

Record of sources. Read for this page: the server-side API spec's design
sections (its required properties, its brief for this page and its
decisions) and its private reading of the service, used as a source of
facts only; the repository's agent guide and the skills on sessions and
the sidebar, the terminal tab, testing, the GPL notices and pull requests;
the author's memory notes on the CLI; real transcripts, read only; the
strings of the installed CLI and its --help; the recorded 2.1.288 terminal
streams under tests/fixtures/streams/; and a headless probe of 2.1.316 on
a bare pty in a throwaway home (three short prompts in all); and the
reviews of the page on its pull request (Claude's, and the Opus 5.5 review
and its verification), which quote and cite the service's code and
measured the service against the page: every number this page gives for
Collins' own reading that is not the spec's comes from them and is
labelled as Collins'. The page's text and its first corrections were
written before its author had read any module of the service or of the
data layer. The author then read, to make the four service fixes: the
service's tracking module (its wiring, feeds and verdicts), the activity
module (the tracker class and its constants), the core's CLI-left edge,
the session module's process and box readings (not its resolver or its
close flows), the hosting module's facts, snapshot and refreshes, the
finish judge, and the process-tree helper's agent walk. The hunks
committed after that were written with those read: the takes_prompt
table and required properties, the busy properties, the submit sign's
measured sentence and the paragraph after the signs, the finished
properties' unread sentence and the
unbound case, the process-facts paragraphs, the resolver's sentence on a
worktree's file, the checklist rows, the form of a switch's output in
the appendix, the wrapper sentence of the agents entry, and this record.
The sentences on what marks the agent process were rewritten later
(2026-11-30) by the author of the fix to the process-tree helper's agent
walk, with that helper read and the live process tree of a session
observed (`ps`, `/proc/<pid>/cmdline`).
Not run: the Collins service. The text was
compared by runs of five or more words against the spec's reading of the
service, the GPL modules' docstrings and comments, the author's memory
notes and the repository's skills, and the runs that were prose were
reworded (2026-11-01); the runs that remain are field names, glyph lists
and commonplace phrases.
The section "Client reach" was added later (2026-12-08) from the wire
section of the client-reach design, used as a source of facts only, by
the author of the service's relay for that family, who had that relay and
the service's API server and core open: the section states what crosses
the wire and what each end owes the other, and its one informative
paragraph labels what is Collins' own. Its rules 1, 2, 3, 8 and 9 were
amended on 2026-12-09 after a review of that relay (an offer that cannot
be read, a serving client's reach channel, which client a command is
asked of, what a close does to bytes still held), by the same author. Its
second informative paragraph, on how a program asks for a command, was
added on 2026-12-22 by the author of the program it names, who had that
program and the service's side of it open; it says what can be seen of
the program from a shell and nothing of how it asks. The paragraph on when an
offer is in force was added on 2026-12-25 by the author of the conformance
kit's checks of connections, who had the service's relay and the program that
routes a session open by then, from those checks run against the service: it
says what a program and a client can see. What the program sees of a close
(under the rule on closing) was added the same day by the same author, with the
same modules open, from those checks and from a program that had ended its own
direction before its stream was cut.
The sentences on a session nothing was sent to (the binding property's
"once" clause and the end of the paragraph on what a reading contends
with) were added on 2026-12-23 by the author of that change to the
service, who had its resolver and pty server open, from a probe of 2.1.357
on a bare pty in a throwaway home: no file with nothing typed, with or
without a `SessionStart` hook, with `-w` and with `--name`. Those on a turn
as a sign of something sent were added the same day by the same author, from
that probe run again for 22 to 30 seconds: with nothing typed one clear and
no other report, and a title starting with `✳`; after a prompt state 3, and
`◐` and `◑` in turn at the title's start with and without the two variables.
No session prompted through Remote Control was observed. The sentences on how
long such a sign has to stand were added later that day by the same author, on
the statement of this page that a starting CLI's report can blip; neither that
probe nor the 2.1.288 recordings shows a blip. The sentence on
several files written just before a turn rests on seven more prompts of that
probe: in four that were timed the file appeared no later than the turn's
first sign, by 20 ms at most, and in two of the others, with a `SessionStart`
hook, its first timestamp was the launch's, 23 seconds before the prompt's.
The sentences on a new session launched with an id of the server's (the
paragraph on the session's id, the end of the first sentence and the paragraph
on `--session-id` under what a reading contends with, the appendix's row for the
flag and the paragraph after its table) were added on 2026-12-24 by the author
of that change to the service, who had its session module and its provider open,
from six one-line turns of 2.1.357 and one of 2.1.358 (that one inside a
bubblewrap sandbox), each in a throwaway home, and from 2.1.358's --help. Those
on a session that leaves that id (the third paragraph of what a reading contends
with, the appendix's `derived-from` record, the clause on `/clear` in its files
entry and the last paragraph on `--session-id`) were added the same day by the
same author, with the same modules open, from an observation of 2.1.358 reported
to that author, not made by them: three launches in a throwaway home, one
one-line turn in all. The sentence on a server that kept such an id across its
own restart (at the end of what a reading contends with) was added that day by
the author of that change to the service, who had its core, its pty server and
its session module open; it says what follows from the name, and nothing was
observed for it.
The paragraph on what archiving, a trash and a delete do to a session that runs
(under the rows' required properties) was added on 2026-12-24 by the author of
that change to the service, who had its core and its pty server open: it states
what a client can rely on and what a reply may name, and none of how the
service does it. The paragraph after it, on the two jobs that stop a background
agent, was added the same day by the author of those jobs, with them open; no
Claude Code was run for it, and what its stop does to a worktree is not
observed, only allowed for.
The sentences on forks (the third paragraph and the third required property of
`session`, the one on the flag at a fork under what a reading contends with,
the appendix's row for it and the clause after its table) and those on a stop
that ended unsure or is refused for a session entering its worktree were added
the same day by the author of those changes to the service, who had its core,
its session module and its background agents open. What the CLI does with the
flag at a fork is from the six turns of 2.1.357 above; no Claude Code was run
for these.
The reason `starting` (in the client reach section, under the `reach` event and
under launching a session that can route) was added on 2026-12-25 by the author
of that change to the service, who had its core and its relay open; it says what
a client is told and what follows, and none of how the service knows.
The section "Session environment" and the sentence that points to it from the
page's opening were added on 2026-12-25 from the wire section of that feature's
design, used as a source of facts only, by the author of the service's side of
it, who had its module, the service's core and its session module open. It says
what a client may send, what a program finds in its environment and when; what is
Collins' own choice is in its one informative paragraph. Which programs have
`reach_session_env`, and a variable whose session id is unknown, were corrected
later that day from an amendment of that design, by the same author, who had that
code and the session launcher's open; so were a line's length and when Collins
knows a session, from the same design.
The section "Panel shells", the sentence that points to it from the page's
opening and the last one of the paragraph on whose a shell is were added on
2026-12-26 from the rule and the wire section of that feature's design, used as
a source of facts only, by the author of the service's side of it, who had that
code, the service's core and its pty server open. It says what a client can rely
on, and none of how the service does it; what is Collins' own choice is in its
one informative paragraph.
The subsection "A terminal in the session's network" (under client reach) and
the sentences that point to it, under `handle`, *Session environment* and *Panel
shells*, were added the same day from the design and the wire section of that
feature's design, used as a source of facts only, by the author of the service's
side of it, who had that code, the service's core and its launcher open. It says
what a client asks for, what it is told and what the shell can reach; what
follows from how Collins does it is in its one informative paragraph.
The sentences on `unseen_command` (under the `item`, its checklist row and
*Without `shells-kept`*) and on `front` (under *Panel shells*) were added later
that day from the wire section of that feature's design, used as a source of
facts only, by the author of the service's side of it, who had that code and the
service's core open. They say what a client is told and when; the tool, its
bound and the period of Collins' look are in the section's informative paragraph.
The section "A prompt being written" and the clause that points to it from the
page's opening were added on 2026-12-29 from the design of that request, used as
a source of facts only, by the author of both of Collins' ends of it, who had that
code open. It says what a client says and when, and what a server may make of it;
what Collins does with it is in its one informative paragraph.
-->

# Session facts

A Level 1 server of [the service API](./index#implementing-a-server) hosts a
Claude Code session on a pty and tells its clients what is going on in it:
the `session` event's fields, and the `item` fields of the session's list
row. This page is the contract behind those fields. The
[message reference](./messages#session) gives each field's type and bounds;
this page gives its **meaning** (what a client may assume), the **required
properties** every server must satisfy, and, informatively, **what a
reading contends with**: the constraints Claude Code and the pty put on
any reading of the fact, with their reasons and the numbers Collins
measured, so that an implementer can build a reading of their own without
reading Collins' code. The
[appendix](#appendix-claude-code-as-observed) collects the facts about
Claude Code itself that such a reading rides on.

Four sections stand apart from the facts. [Client reach](#client-reach) is
the contract of the `reach` family, by which a client lends a session its
network or its machine, [Session environment](#session-environment) that
of the `env` family, the variables a session starts with,
[Panel shells](#panel-shells) that of the shells beside a session: how long
one lives, and how a client finds it again, and
[A prompt being written](#a-prompt-being-written) how a server hears of a
person whose words have not reached the pty.

The companion page, [the terminal contract](./terminal), says what a server does to
a pty's byte stream; this one says what it reads off the session. The split
is deliberate: a client sees the stream through its own terminal, and reads
the facts off these events, never the other way round.

::: warning Stability
What [the specification](./index) says of stability holds here. The facts
below are what the Collins service on `main` does on the day; none of them
is declared stable yet, and the ones that lean on Claude Code's own
behaviour lean on behaviour nobody has promised to keep (the appendix says
so of each). This page lives in the Collins repository for now and may move
to a shared repository once it settles; every link between the MIT pages is
relative, so moving them is copying them.
:::

## What a session is

A **session** is one Claude Code conversation: a process the server started
on a pty it owns, and the transcript file that process writes. The server
starts it in answer to a `spawn {kind: "agent"}` request and assembles the
command itself; a client never sends one. Collins runs the user's
login shell on the pty and types the `claude` command there, newline and
all, as a person would; a server may do that or run the CLI
directly, and the facts below are defined so that either works. Everything
the server knows about the session comes from three places: the pty's
screen (what the CLI has drawn), the server's process table (what runs on
the pty) and the transcript (what the CLI has recorded). Each fact says
which.

The session's **id** is the one Claude Code files it under: the file name of
its transcript, less the `.jsonl` suffix. The CLI mints it, or takes it from the
command line (the appendix's [entry](#j-the-command-line)). Until the CLI writes that file, which
happens at the first submit, the session has no id, so a
fresh spawn is known by the `handle` the spawn reply names until the server
binds it to an id (`session` below). A resumed session has its id from the
start.

## Reading the facts

The `session` event is sent whole to a client when it attaches to the pty,
and after that with only the fields that changed. A field a client has never
received is unknown to it, not false; the message reference marks which
fields a server may leave out, and the Level 1
[conformance](./messages#level-1-sessions-and-terminals) list says which
ones every server sends. A nullable field is null while the fact is not
known yet (`model` before the first reply, `session` before the id is
bound), and absent when the server does not read it at all.

One property is **required of every fact**: an attach's snapshot and every
`session` event after it form **a single series**. A client that attaches
holds, after its snapshot, exactly what a client attached all along holds
after the events, and every later event is a change from that. So a
server must not read a fact once to fill the snapshot and again, apart,
for its change detection: the two readings can differ, and a client told
the odd one out is never corrected, because the change detection sees no
change. What this contends with is that most facts are polled or
re-read, and a polled fact can be misread for a moment (the process
facts below give a case measured in fractions of a millisecond); the
property makes such a misreading cost one poll period at most, where a
snapshot read apart from the series could make it last until the fact
really moves. A server that reads a fact once per period, keeps what it
last sent, sends the difference, and fills the snapshot from what it
last sent, has it. The property holds per field: an event carrying a
field's change may reach an attaching client before its snapshot, and
then carries the value the snapshot repeats, so a client applying what it
receives in order ends holding the right word either way.

Three fields are **one-shots**: `landed`, `reset` and `finished` are sent
as `true` each time the thing happens and never as `false`. A client acts
on each arrival and keeps no state for them. Two arrive without a new
event: an attach's snapshot is itself a read of the transcript, so it can
carry `landed: true`, and the first bind of a fresh spawn sends `reset`
(below). `forked`, of the `internal` family and not described here, is of
the same kind but carries an id rather than `true`.

Fields outside the Level 1 core belong to families and are described with
them in the reference: the sandbox chip's five fields to `sandbox`, `prs`
to `prs`, `attachments` to `tools`, `touched_files` to `files`, the
composer's `entered`, `foreign_paste` and `prompt_block` to `composer`,
and the rest to `internal`. A server that lists none of those families
sends none of those fields.

## The facts

### `takes_prompt`

**Meaning.** Text typed into the pty now lands in the CLI's box, which is
empty, and a carriage return after it submits exactly that text: nothing is
appended to text already in the box, and no menu, dialog or permission
prompt takes the keys instead. It is what a `prompt` request sent with
`when_empty` re-checks before it types (and is refused on when the box
holds text), and what a client reads before it offers a "send" of its own.

It is **not** "the agent is idle". Claude Code empties its box as soon as a
prompt is submitted and keeps it empty, and typeable, throughout the
reply that follows: a prompt typed then is queued by the CLI behind the
turn. A client that wants "working or not" reads `busy`.

**Required.**

- `false` while no agent runs on the pty, by the best reading the server
  has: its process table (`agent_running`, the last reading it sent, so
  that the two facts agree) where it reads one, else whether the pty's
  foreground is a program other than the shell (`running_command`), else
  whether the pty has a child at all. A server that cannot read its
  process table sends `agent_running: null` and is held to the reading it
  has. Where a server reads `agent_running` or `running_command`, a shell
  the agent left behind is not the agent, whatever its prompt draws: a
  prompt typed then lands in the shell.
- the other box facts follow it: `entered` is null and `foreign_paste`
  false while the agent is not running, since a screen with no agent has
  no box to read typed text from (the CLI's hint, drawn before the agent
  is recorded, is not typed text).
- never `true` while the box holds text, a stand-in for a paste included.
- may be `true` while the agent is streaming a reply, since the box is
  empty then; a server is not required to read it `false` mid-turn.
- re-read when `agent_running` flips, not only when the screen settles,
  so the two never disagree for longer than a poll.
- read from the server's own model of the screen, never from a client's
  terminal (the rule of [the terminal contract](./terminal#the-screen-model-of-record-normative)), so that every client
  of one pty reads the same answer.

**What a reading contends with** (informative). The CLI draws its box
with cursor movement and partial repaints, so the byte stream never says
"the box is empty"; the answer is only on the screen, which is why the
required properties put it on the server's screen model. The appendix's
[input box](#c-the-input-box) entry gives the marks of an empty box at
rest. Four other things the screen can show share some of those marks,
and a reading has to tell each from an empty box:

| What the screen can show | What it is | What tells it from an empty box |
| --- | --- | --- |
| the prompt mark with an ordinary space after it | a menu or a permission prompt, which takes the keys | the no-break space, which the box alone has |
| the box's marks and the cursor right after them, with text further along the row | a box holding typed text whose cursor was sent to its start (Ctrl+A) | what the row holds past the cursor, not where the cursor is |
| the box's marks with dim text after them | the CLI's hint, of two kinds (the entry says which) | the dim rendering, which the screen model has to keep per cell and judge against the colours the active client sent; the kind shown at startup also opens with fixed words, the other kind does not, so a reading that matches the words alone answers `false` on every resting session showing the other kind |
| every mark of an empty box, with no agent on the pty | a shell's own prompt (a shell left behind by an exited agent can draw the same mark and space) | the process table, not the screen: the reason the first required property is what it is |

Typed text reaches the cursor's row (the box wraps onto continuation rows
and the cursor stays at the end of the text), so the cursor's row is
enough to read. Collins re-reads it whenever the pty's output settles, and
the field follows the screen within about 50 ms (Collins' settle).

### `busy`

**Meaning.** The server's reading that the agent is working: a turn is in
progress, a tool is running, a sub-process of the agent's is alive. A client
shows it (Collins paints a moving guide line on the row) and does not act on
it beyond that; the edge that matters for notifications is `finished`.

**Required.**

- `true` within 3 seconds of the agent beginning a turn after a `prompt`
  request, or after a carriage return typed into the pty.
- `false` within 10 seconds of the agent's turn ending with no further
  activity: no output, no progress report, no live sub-process of the
  agent's.
- `false` within 10 seconds of the agent's process leaving the pty
  (`running_command` falling), whatever its last progress report said: a
  CLI killed mid-turn, or one that exited on its own, ends busy.
- a fall of `busy` is one of two, and the server says which road it took
  only by its timing. On the quiet road a fall is reported only after no
  sign of work has stood for one second, a sign inside that second
  cancelling the unreported fall, so no fall and no one-shot (`finished`,
  `unread`, a notification) ever follows a shorter quiet. On the turn-end
  road the agent's own report that its turn ended (a progress clear) ends
  `busy` on the agent's word once it has stood the server's grace
  (Collins: 4 s from the clear, the 3 s grace plus the hold), and neither
  output nor a sighting of a process the agent left running takes that
  word back, only a new progress report does; so on this road a fall may
  land with output still flowing and a rise may follow it at once
  (56 ms, measured on the Collins service against a stand-in CLI). A rise
  is never held on either road, so a client that wants a flicker-free
  indicator holds rises itself, which costs it nothing since a rise
  carries no one-shot.
- sent on the `session` event for the pty, and mirrored as the `item`
  field `busy` on every row that stands for the session.

**What a reading contends with** (informative). No single sign of work
meets the three bounds, which is why a reading takes several, each held
for a while of its own. What each sign can and cannot say, from the CLI's
side:

- **The CLI's progress report** (the appendix's
  [progress](#f-progress-reports-and-the-two-environment-variables)
  entry) is the earliest sign and the only one the CLI gives on purpose:
  it starts within half a second of the submit and clears at the turn's
  end. What it does between the two is the version's: the 2.1.288
  recordings hold it through a permission prompt and two tool calls,
  seven turns of 2.1.261 held it through tool loops and permission
  prompts with a flutter of clears in each turn's first seconds, and
  2.1.220 cleared it while a permission prompt waited. So a clear cannot
  end busy at once, or the field flaps on a version that beats, past the
  once-a-second bound; a clear needs a grace (Collins waits 3 seconds for
  the next report). And it is absent for a person who turned it off and
  for a background agent, whose environment the daemon scrubs.
- **Output on the pty** is a sign of a reply, but a weak one: the CLI
  repaints while idle, a resize or a focus report makes it repaint, a
  clear is followed by trailing repaints, and what a server types echoes
  back; so output has to be held for a short window only (Collins: 2 seconds, and the
  server's own writes discounted for a quarter of a second after each
  key) and cannot be the sole sign, since a long tool run prints nothing
  for minutes. Collins stretches the window to a minute while a progress
  report stands, for exactly that case, and ends it when the CLI leaves
  the pty.
- **The spinner column** (the appendix's [spinner](#e-the-spinner-column)
  entry) moves through every tool loop, but one repaint moves it too, so
  it counts only as a streak (Collins samples it every 350 ms and counts
  two changes at most 1.4 seconds apart). A still column says nothing.
- **The process table**: a running tool is a live descendant of the
  agent. The CLI keeps long-lived children from its start (its MCP
  servers), so only descendants beyond that set are a sign, and the set
  has to be learnt before the first turn (Collins gathers it over the
  session's life before the first submit and freezes it there, polls every
  2 seconds, and holds a sighting for 5 seconds).
- **The submit itself**: nothing need be drawn for a moment after a
  carriage return, so a typed carriage return is taken as a sign on its
  own (Collins: 2 seconds). Measured on the Collins service against a
  stand-in CLI, `busy` rose 2 ms after a typed carriage return and within
  0.4 seconds of a `prompt` request, which makes no such mark.
- **A background agent** reports no progress (its environment is
  scrubbed) and runs under the daemon rather than on the pty, so the
  process table says nothing; its spinner is still painted into a pty
  attached to it, and the daemon's own listing (the appendix's
  [agents](#k-claude-agents-json) entry) carries a busy word of its own,
  which Collins polls every 3 seconds.
- **A fresh spawn** paints a welcome that animates, and the progress
  report can blip during it, before any prompt; a reading holds the
  signs off until the first submit, or it reads busy with no turn.

Two things hold any such combination together. A sign that lapses should
not end busy while another still stands, or the readings contradict each
other; Collins keeps one deadline, set by the latest sign, so a lapsed
clear can end the signs' hold while a live child still stands. On the
quiet road the hold keeps such a quiet from counting as a finish; on the
turn-end road the clear's grace, once stood, is not taken back by output
or by a sighting, only by a new report; and the rise that follows a
sighting or output is not held on either road, so a client of Collins
can see `busy` dip after a turn that left a child running (dips of 211
to 1926 ms were measured on the service against a stand-in CLI under the
hold after such a turn, and dips of 37 to 47 ms on the quiet road under
output arriving just past the window; before the hold, falls of 22 to
300 ms, each then a false finish). And a session
going busy again withdraws a finish not yet counted, since the pause was
a tool call's.

### `finished`

**Meaning.** A turn ended that a person has not seen yet: the moment to
notify. One-shot.

**Required.**

- sent at most once per turn for a session bound to its transcript,
  deduplicated against the transcript: a repaint, a resize, a scroll or an
  interrupted turn does not count twice. What counts is a turn the
  transcript confirms, by its stamp moving or, when the confirmation's
  wait runs out, by the file having grown; so a submit the model did not
  answer and a local slash command count.
- before the session is bound there is no transcript to judge by, and a
  fall of `busy` is reported as a finish.
- sent only after `busy` has fallen for the session, and, when it comes,
  within 10 seconds of that fall.
- accompanied by `unread: true` on the `item` of every row that stands for
  the session, except a row whose chain is still busy, one that is
  backgrounding, and one whose status is `background`. Whether a row is
  being looked at is not the server's to know: it sets the flag on every
  such row, and the client that is showing the session takes it off
  (`store.flags {unread: false}`) once it arrives, so a client may see its
  own row's `unread` go `true` and then `false`.
- accompanied by a `notify {kind: "finished"}` event where the server
  serves Level 2.

**What a reading contends with** (informative). Every fall of `busy` is
not a finish, and the CLI's side says why. It repaints while idle, on a
resize and on a focus report, and a repaint is a short burst of output,
so a server that notified on the busy edge alone would flag rows unread
for nothing. Only the CLI writes the transcript, and it writes a turn's
records as the turn closes, a moment after the screen goes quiet, so the
file is the ground truth and a fall of `busy` is judged against what the
file says after that moment, not before it (Collins allows 4 seconds for
the records to land). The appendix's [records](#b-the-records) entry
gives the marks a turn leaves: a turn-duration record, and assistant
records on the main chain. A turn interrupted from the keyboard leaves no
duration record, one prompt can leave several, and one stretch of busy
can cover two of the file's turns, so a reading compares what the file
holds now with what it held at the last counted finish and never counts
marks. A file that grew while the fall was being judged is a turn even
when its new records could not be read in time, since nothing else writes
it. A fall the file never confirms is dropped, and the person is not told.
So an exit that leaves the transcript as it was produces no `finished`,
while one the agent saves on its way out is a grown file and counts.
A session with no transcript bound yet (a fresh spawn before its first
submit) has nothing to judge a finish by, which is why the required
properties have a fall of `busy` reported as a finish until the bind.
The finish, once confirmed, is what sets `unread` and sends the
notification.

### `model`, `effort`, `permission_mode`

**Meaning.** The model the agent is answering with, the effort level it is
running at and the permission mode in force, as the CLI's records report
them. `null` until known. A client shows them (the footer's chips) and
offers to change them: the `switch` request, where the `composer` family
is served, types the CLI's own `/model` or `/effort` command into the box.

**Required.**

- `null` until the transcript says, never a guess from the server's
  configuration (the defaults a client needs for a *new* session come from
  `models.defaults`, a `usage` family request, not from here).
- read from the transcript, so they are the CLI's word and survive a resume.
- a `switch` request (where served) is reflected within one turn: the CLI confirms a
  `/model` or `/effort` it accepted with a line of its own (the appendix's
  [switches](#i-model-and-effort) entry), and a server that reads the
  confirmation reports the change then; one that does not reads the next
  reply's model and effort instead, within the turn after the switch.
- a switch the CLI refused changes nothing.
- the strings are as the CLI writes them: a model id as the record
  carries it (`claude-opus-5-5`), or, between a `/model` command and the
  next reply, the name the command was given (an alias such as `opus`);
  an effort level as the CLI names it (`high`); a permission mode as the
  CLI names it (`auto`, `plan`, …). A client checks them against no list
  of its own.

**What a reading contends with** (informative). The three values are in
the records the appendix's [records](#b-the-records) entry names: the
model and the effort on an assistant record (`message.model`, and the
record's own `effort`), the permission mode on a typed prompt's record
(`permissionMode`) and on the standalone `permission-mode` records the
CLI writes whenever it saves its state (with each request and reply, and
as it exits); the current one is the latest of each, since the CLI
writes them over and over, and a standalone record carries no timestamp,
so latest means last in file order. A mode cycled at the
keyboard between prompts reaches the file at the CLI's next save, which
is the next prompt's at the latest, so a reading that takes the later of
the two records is right from then on. Three things trip a
naive reading: the CLI writes a placeholder model into some synthetic
assistant records, which are not the agent's model; a sub-agent's records
sit in the same file with `isSidechain` true and carry the sub-agent's
model, not the session's; and a switch shows in no assistant record until
the next reply. For the within-one-turn property the appendix's
[switches](#i-model-and-effort) entry gives the two records a local
command leaves: the confirmation line names the effort level, so an
effort picked in the CLI's own menu is readable from it too, while the
model is named only in the command's argument, so a `/model` chosen from
the CLI's own menu is known only when the next reply names it. The tail is
where all of this is, so a reading needs only the end of the file on each
change.

### `agent_cwd`, `agent_running`, `running_command`, `pid`

**Meaning.** The server's reading of its process table for the pty.
`pid` is the process the server started on the pty (in Collins the shell;
a server that runs the CLI directly reports the CLI). `running_command`
says the agent's program, or anything but a shell, runs on the pty: in
Collins, that the pty's foreground is something other than the shell it
started; on a server that runs the CLI as the pty's own process, that the
CLI runs, so it is `true` for the CLI's life there. `agent_running` says
that what runs is a Claude Code agent.
`agent_cwd` is the agent's current directory, which moves when the CLI
enters a worktree, and is what a client's footer and editor follow.

**Required.**

- read by whatever means the server's platform gives (`/proc` on Linux,
  libproc on macOS, a `ps` as a last resort); a server that cannot read
  one of them sends `null` for it or leaves it out, and a client then falls
  back: `agent_cwd` unknown reads as `cwd`; `agent_running` unknown reads
  as `running_command`; `running_command` unknown means a client cannot
  tell whether a graceful close worked and will force the close with
  `close {mode: "kill"}` once its budget runs out.
- `running_command` is the field that decides whether a session is
  **running** on the server: the `item`'s `running`, the pty table's rows
  and the refusal of a second `spawn` for the same session all follow it.
  A server must not report it `true` for a pty whose agent has exited and
  left only the shell.
- `agent_cwd` is an absolute path on the server's machine, refreshed often
  enough that a client hears of a worktree change within a few seconds.
- `agent_running` is re-read at least every 2 seconds while the pty
  lives, so that a wrong reading stands for at most one period; and the
  value a snapshot carries is the value the events last carried (the
  one-series property of [Reading the facts](#reading-the-facts)), so
  that a client attaching mid-run and a client attached all along hold
  the same word.

**What a reading contends with** (informative). When the command is
typed into a shell the agent is not the pty's child but a descendant of
it, found by descent from the pty's child. What marks it is the program
it runs: an executable named `claude` or living in the CLI's install
directory, or the script an interpreter was handed (an npm install, a
wrapper script named after the CLI), and for a wrapper that starts it,
such as a sandbox launcher, the command the wrapper runs. The name
anywhere in a command line is no mark: every Bash tool call the agent
makes runs in a shell whose arguments name the CLI's config directory
(`~/.claude/shell-snapshots/…`), and commands run in a worktree name
`.claude/worktrees/…`, so a reading by name takes the agent's own tool
shells for the agent and sees nothing of the work running under them. The CLI
changes its own directory when it enters a worktree, while the shell's
stays put, so `agent_cwd` is the agent process's own directory: not the
pty's, and not that of a wrapper the agent may run under (the appendix's
[agents](#k-claude-agents-json) entry names the daemon's, and says what a
pty attached to a background agent reports instead). Whether a command runs is readable from the
terminal itself: while nothing runs, the terminal's foreground group is
the shell itself, so `running_command` needs no process walk. Collins
polls every 2 seconds, which is what the refresh property asks, and
reports a change on the next `session` event.

The process table can be misread for an instant, which is why the last
two properties exist. Between the moment a process replaces its program
and the moment the new program's arguments are in place, its command line
reads as empty: Collins measured the gap at about 0.3 ms and never over
1 ms over three hundred launches, when it fixed its own snapshot, and a
reading taken inside it finds no
process named `claude` on the pty. A finished process not yet reaped
reads the same way, so the command line alone does not tell a starting
agent from a dead one. The re-read bounds the damage to one
period. The one-series property is what makes the bound hold for a
client that attaches: Collins once filled an attach's snapshot with a
fresh read of the process facts while its change detection kept its own
last reading, and an attach landing in that window told the client
`false` while the detection held `true`, which no later poll corrected
(one attach in fifteen hundred, with the attach's timing randomised);
that client refused to offer a prompt until the fact really moved. A
server fills the snapshot from what it last sent, and a misread lasts a
poll.

### `session`, `transcript_path`, `landed`, `reset`

**Meaning.** `session` is the session's id, the transcript's file-name
stem; `transcript_path` is the file. Both are `null` for a fresh spawn
until the server has found the transcript the CLI started writing (the
**resolver**), and from then on name it; a `resumed` session has both from
the spawn. `landed` says the server has just read the transcript and the
facts read from it are fresh; it comes with every read, so expect it often,
even from an idle session. `reset` says the server has just pointed the
session at a transcript (the first bind of a fresh spawn, or a new file
in place of the old) and a client drops what it derived from any earlier
one. A move is not a reset: the path changes and the derived facts stand.

A **fork**, a `spawn` of a `session` with `fork: true`, starts with that
session's conversation and is a new session all the same: it has its own
transcript and its own id once its first prompt is submitted, and what is done
to one of the two (an archive, a trash, a rename) is not done to the other.

**Required.**

- the id is the file-name stem of the transcript and nothing else; the
  transcript's own `sessionId` field is not consulted (the appendix's
  [files](#a-the-transcript-directory-and-its-files) entry says why).
- for a fresh spawn, bound within 10 seconds of the CLI writing the
  transcript's first record, with a client attached, once the session has
  been sent something, by any road: one nothing was sent to may stay unbound. A
  server may slow or stop the search while no client is attached, and a
  client re-arms it
  with `resolver.arm` when it shows the tab again; a server with no such
  search answers `resolver.arm` `ok` and ignores it.
- never bound to a transcript another live pty of the server's already
  holds, nor, for a new session, to one that existed before the spawn (a
  directory often holds older sessions); a `continue_recent` spawn binds
  the directory's latest existing transcript, which is its purpose.
- a fork is bound as a fresh spawn is, to a transcript of its own and never to
  that of the session it was forked from. Until then its `session` is `null`;
  its `transcript_path` may name the file it was forked from, whose
  conversation it shows. A server that cannot tell which transcript is the
  fork's (one with a CLI that takes no id for a fork, see below) may name the
  session it was forked from in `session` for as long as the fork runs. The pty
  table's row then names no session, and an archive of that session does not
  end the fork.
- once bound, the `item` for that id appears in the list (a Level 1
  server scans the transcript directory, or at least the one it just
  bound), and the pty table's row names the session.
- `transcript_path` follows the file if the CLI moves it (Claude Code
  moves a transcript into the worktree's directory when a session enters
  one); a move sends the new path and no `reset`, and a file truncated in
  place is re-read, its facts sent as ordinary changes.

**What a reading contends with** (informative). The CLI writes the file only
after the first submit (the appendix's
[files](#a-the-transcript-directory-and-its-files) entry), and names it by an
id of its own unless it was launched with one.

A server can launch it with one: a new session takes `--session-id <uuid>`, and
its transcript has that name (the appendix's [entry](#j-the-command-line)).
Such a server knows the file from the spawn on and binds that one alone, however
many others appear beside it, so for that session it needs neither exclusion of
the required properties, and nothing below about whose a file is. The id is
still no fact of the session until the file exists: a client is told it at the
bind, as ever. A fork takes the flag as well, and is then read as any new
session is. An older CLI without it and a `--continue` are read as follows.

A session launched so can leave its id before it has a file: a `/clear` typed
ahead of any prompt starts a new one, and the file named at the launch never
comes. The new file says what it was cleared from (`derived-from`, in the
appendix's [records](#b-the-records)), so such a server can take, in place of
the file of that name, one whose record names the id through clears alone, and
the session's id is then that file's. A `/resume` there leaves nothing to go by:
the session goes on in the file of the conversation that was picked, which says
nothing of the id. Collins leaves such a session without an id.

Without the flag a server knows the directory, from the working
directory and the encoding rule, and that is where the file will appear.
That directory usually holds older sessions, and two fresh spawns in one
directory would claim the same file: the two exclusions in the required
properties exist for those two facts. A `claude -w` launch moves the
session into the worktree's own directory, and the file can appear as
soon as the worktree does, so in that directory a file's age against the
launch, not its presence at spawn, says whether it is
this session's. A `--continue` launch is the exception the properties
carve out: its file is the directory's newest existing one. The 10-second
bound leaves a poll of a second or two ample margin. A search costs a
directory listing per round, which is why a server may rest it while no
client is attached and `resolver.arm` exists; and a submit is what makes
the file appear, so a submit is a reason to search again. It also says whose a
file is not: one that appears while nothing has been sent to a fresh spawn was
written by another session, or by a `claude` the server never started, and
binding it takes it from its owner. Collins leaves it alone. The keystrokes
that count are a client's or the server's own, not the typed launch and not
what a terminal sends by itself (focus and pointer reports, the answers to
queries). A prompt can also reach the CLI by a road the pty never sees (Claude
Code's Remote Control), so a turn counts as something sent too: a progress
report of 1 to 4 (the appendix's
[entry](#f-progress-reports-and-the-two-environment-variables)) or a title
that starts with a turning glyph, which the CLI sets with its reports off as
well. An idle CLI sends neither, but the report of one that is still starting
can blip with no prompt anywhere (see `busy`), so while nothing else has been
sent a single report is not yet a turn: the sign counts once it has stood for a
moment (Collins: 1 second), which a turn's does. By then the file may exist, so
a search rested until the turn has to take one written just before it for a new
one.
Where several were, one whose first record is older than the turn is another
session's, still being written; one alone is not ruled out by it, since a
`SessionStart` hook's record comes first in the file and carries the time of
the launch. A
pty a server adopts after its own restart with no id recorded has only time
to go on: a transcript whose first record postdates the child's start is its own.
One that launched the session with an id of its own choosing and kept that id
across the restart binds by the name instead, as it would have had it not
restarted.
Once bound, the file is watched and every read is a `landed`; a monitor
alone misses writes on some filesystems, so a poll backs it.

### `cwd`, `handle`, `pty`

`pty` and `handle` are the event's keys: the pty the session runs on and
the server's name for the session, minted at spawn and returned in the
spawn reply, the name a client uses for the session before (and beside)
its id. `cwd` is the directory the pty started in, as the spawn reply
reported it, which may differ from the one the client asked for when that
one does not exist on the server's machine.

A handle names one session for one run of the server and is not given out
again: one a client kept from before the server restarted names nothing,
and the `session` event after the reconnect carries the new one. It also
says whose a shell is. A shell belongs to the session whose `handle` its
`spawn` named, or the last `panel.key` that carried one. A `panel.key` with
a handle the server does not know leaves the shell belonging to nobody; one
with no `handle` changes nothing. When a program in the shell asks for
something that is a session's, the server acts for the session the shell
belongs to, and for a shell that belongs to nobody it does not (in Collins
today: a web page the program opens goes to the browser of that session's
client, while `redirect_browser_opens` is on, and a command it asks for on
the client, [below](#client-reach), is asked of that session's). So a client names its shells
again whenever their session's handle changes. A shell that was started
[in its session's network](#a-terminal-in-the-session-s-network) is the exception:
it stays that session's, whatever handle a `panel.key` names. How long a shell
lives, and what finds it again, is [below](#panel-shells) too.

## The `item`

An `item` is one row of the session list: a session the server found on
disk, with what a client needs to draw it. The snapshot sends one per
session; after that an `item` carries only the fields that changed, and
`removed` set `true` when the row goes away (the transcript was deleted,
or the session was forgotten). The list's order and grouping is the `rows`
event's.

**Meanings.** `session` is the id. `path` is the transcript file. `cwd` is
where the session began, read from the transcript; `resume_cwd` is where a
resume should start, the last directory the transcript records, which
differs from `cwd` for a session that entered a worktree. `project` names
the group the row sits in: the project directory's name, its last path
component (a worktree's row sits under its repository's). `display_name`
is the name to show: a name the person gave the row if they gave one, else
the title the CLI gave, else a title the server made from the first
prompt, else the preview, else the head of the id. `cli_title` is the
CLI's title as its records carry it. `subtitle` is a one-line note under the name (in
Collins, how long ago the session was active). `preview` is the first
prompt's text, cut short. `mtime`, `created` and `size` describe the
transcript: its modification time, when the session began and its size in
bytes. `state` is `""` or `interrupted`, the latter when the transcript's
last turn is one the person cut short (the appendix's
[interruption](#b-the-records) entry). `busy` is the busy tracker's word
for the row. `running` says a live agent pty of the server's runs this
session. `unseen_command`, which the `shells` family adds on a server that lists
`shells-kept`, says that a program runs in the foreground of one of the session's
[panel shells](#panel-shells) while no client is attached to any pty of the
session. `provider` is `claude`. `syncing` marks a row that a newer
transcript is about to replace (a server with no such notion never sends
it). `favorite`, a Level 2 field, is the person's star on the row, written
with `store.favorite`.

**Required.**

- `path` is in the first `item` for a session: a client builds no row
  without it, and the `item`s that follow carry only what changed.
- `status` and `unread` record something a person did in a client, and
  a client writes them with `store.flags`: `status` is what the client
  says (`open` while a tab shows the session, `attention`, `""`; the
  `background` family adds `background`), stored in memory and echoed back
  to every client; `unread` is set `true` by the server on a counted
  finish and cleared by a client's `unread: false` (a client may set it
  `true` too). `busy`, `backgrounding` and `can_background` are refused
  when a client sends them: those are the server's own verdicts.
- `busy` on a row is `busy` of the session that stands for it (or of the
  pty's handle while no row stands for the session yet), and follows the
  same bounds.
- `running` is `true` while a live agent pty of the server's runs the
  session and its `running_command` is `true`, and `false` after the CLI
  exits, even while the shell lives on.
- a server that lists `shells-kept` sets `unseen_command` `true` within 10 s of
  the later of two moments: a program taking the foreground of a shell filed
  under the session's id, and the last client detaching from the session's ptys
  (its agent's and its shells'). It sets it `false` within 10 s of that program's
  end, and at once when a client attaches to the agent's pty or to one of the
  shells: the `item` comes with that `attach`'s reply, a moment before it or
  after. No request writes it: it is the server's own word, and `store.flags` has
  no such field. Any other server never sends it, and a client reads its absence
  as `false`.
- a row for an archived session is not in the snapshot and is not sent
  until a client asks for the archived rows (`store.page-archived`) or
  looks a session up (`store.lookup`), both Level 2; archiving a listed
  row sends `put-away`.
- putting a session away ends it (Level 2). `store.archive` with
  `archived: true`, and `store.archive-project` for every session of the
  project, end each live agent pty that runs the session, whichever client
  asked and whether or not it was archived already; the reply does not wait,
  and a `pty-exited` follows for each pty. A project's archive also ends an
  agent pty whose session the server does not know and whose directory is the
  project's; archiving a session never ends such a pty. Restoring one starts nothing and
  ends nothing. `store.trash` and `store.delete` end those ptys first and
  answer only when they have gone, so a client allows such a reply some
  twenty seconds; with nothing running they answer at once. A session that
  could not be ended keeps its file and is named in the reply (`errors`, or
  a delete's `error`). A server may refuse a transcript the same way when it
  cannot rule out that a running agent is writing it. An agent the CLI runs
  in the background, on no pty of the server's, is not ended by any of these:
  an archive leaves it running, and a trash or a delete of a session the server
  knows to run as one keeps its file and says so. It knows by its last reading of
  the CLI's list: before a first one it knows of no agent, and while the list
  cannot be read, of none that was started since; the file of such a session can
  go.
- stopping such an agent is a job of its own (Level 3: the `background` and
  `jobs` families), and a client starts it **only after the person at it has
  said yes to that very agent**: the CLI may delete the worktree the agent
  worked in, with whatever is not committed there. `job.start` with
  `agent.check` and `args: {session}` answers what to ask with: `job` (the
  CLI's id for the agent, null when none runs), `cwd`, `worktree` (null when it
  works in none), `dirty` (uncommitted changes there; true when the server
  could not look), `shared` (another session works there), `finished` (true when
  all that shares it is an agent that has finished and is still listed) and
  `can_stop`, with the reason in `error` when that is false. With `can_stop` true and `job` null
  there is nothing to stop. `can_stop` says nothing of the others there: a client
  reads `shared` as well before it offers the stop, which is refused while that
  is true. `agent.stop {session}` looks at all of it again and
  stops that one agent, then answers `worktree_removed`. It is `refused` while
  another session works in the worktree (with that `path` in its `args`, and
  `finished: true` for a finished agent alone) and `failed` when the server cannot
  tell, when the CLI has no way to stop it, or when the agent is still listed
  afterwards. `unsure: true` in a failure's `args` says that the CLI was asked and
  that whether the agent stopped is not known (its command did not end in time, or
  the list could not be read after it): a client does not say then that the agent
  still runs. A server never stops one for any other reason or request. From
  that last look until the stop is over a `spawn` in the worktree is `refused`,
  since the directory may go, and so is one that asks for a `worktree` in the same
  repository, since the CLI may hand it that one. A stop that ended `unsure` may
  still be under way in the CLI, so for an agent in a worktree both stay refused
  until a later `agent.check` or `agent.stop` finds the agent over on the CLI's
  list, and for a bounded time at most (Collins: 2 minutes); meanwhile another
  `agent.stop` of that session is `refused` too, with `unsure: true` again. (An
  agent that works in no worktree leaves nothing to hold, and may be asked to
  stop again.) A stop is also `refused`, with `entering: true` in its
  `args`, while a session the server started with a `worktree` in that repository
  is in none yet: the CLI may be about to hand it the agent's. That passes in a
  moment, nothing was asked of the agent, and a client offers to try again
  rather than to go on without the stop.
- the optional fields (`project`, `cli_title`, `provider`, `state`,
  `syncing`) read as absent when a server never sends them.

**What a reading contends with** (informative). A transcript can run to
many megabytes, and a list needs only what the appendix's
[records](#b-the-records) entry places at the file's ends: the first
`cwd`, the first prompt and the first timestamp are in the opening
records, and the title records, the interruption marker and the last
`cwd` are the latest of their kind, so a bounded read of each end (Collins
reads a small prefix and the last 64 KiB) builds the row without parsing
the file. A launch can leave a file of metadata records and no prompt
(the appendix's [files](#a-the-transcript-directory-and-its-files) entry),
which is no row. The person's names, favorites, archives and
order are the server's own state, not the transcript's; `busy` and
`unread` are the session's; `running` is the pty's. The directory is
watched, so a row appears when the CLI writes the file, and a client can
ask for a rescan.

## Client reach

A session runs on the server's machine and reaches what that machine
reaches. With the `reach` family a client can lend a session two things of
its own. Its **network**: the session's TCP connections to subnets the
client names are handed to the client and dialled from there. And its
**machine**: the session runs a command on the client. Both travel as
*streams* the server opens to the client, one stream per connection or
command. Nothing is opened to a client that has not offered it, and what a
client offers it offers per session.

This section is the family's whole contract and is normative for both ends.
The [message reference](./messages#client-reach) gives each message's fields
and bounds, and its [numbers table](./messages#numbers) every limit named
here (`REACH_WINDOW` and the rest). The words MUST and MAY are meant.

Reach is a session's: the pty it speaks of is the agent's own. A panel
shell has none; a server sends no `reach` event for one and ignores an
offer that names one. What a shell can have is a place in its session's
network, [below](#a-terminal-in-the-session-s-network).

### The reach channel

Streams have a connection to themselves. A client that offers anything
opens a third WebSocket beside its primary and its sync channel, with the
same `client_id` and `channel: "reach"` in its hello. The hello is refused
`sequence` when the client has no primary, and a second reach channel
replaces the first, whose streams end with it.

The channel carries `reach.open`, `reach.result`, `reach.credit`,
`reach.close` and the `0x05` binary frames, each way, and nothing else.
That keeps a stream's events and its bytes in one order, and keeps a long
transfer from standing in front of terminal output on the primary. A
server drops one of those events or a `0x05` frame that reaches it on
another connection, refuses any request made on the reach channel
(`sequence`), and drops whatever else arrives there. `reach.offer` and the
`reach` event belong to the primary, and `reach.restart` is a request like
any other. A server reads an offer from the primary and from nowhere else:
one that reaches it on the sync channel grants nothing, and the server
treats it as an offer it cannot read (the offers' rule, below), taking
back what the client had offered for that pty.

A client opens the channel before the first offer in which `net` or `exec`
is true, and keeps it for as long as it keeps the primary. A client with
no reach channel open serves nothing, whatever it has offered (see the
serving client, below).

### The rules

1. **Offers.** A `reach.offer` says what one client will serve for one pty:
   its network (`net`, with the subnets in `routes`) and its machine
   (`exec`). It stands for that client connection and that pty alone, and
   it replaces the offer the client made for the pty before. Until a
   client has said otherwise its offer is `net: false, exec: false`. An
   offer needs no attach: a client makes one for any live agent pty,
   whether it is attached to it, was once, or never will be. A server
   drops an offer that names no such pty. An offer stands until its
   client takes it back (with one that says neither kind), until the
   client's primary closes, or until the pty exits. Detaching from the pty
   changes nothing about it: what a person lends a session, they lend the
   session, and not the terminal they had open at the time. `routes`
   lists IPv4 networks
   written `a.b.c.d/n`, at most `REACH_ROUTES_MAX` of them. A server
   discards an entry that is not such a network (text it cannot parse, a
   value that is no text at all), one with a bit set beyond its prefix,
   and one that shares any address with `0.0.0.0/8`, `127.0.0.0/8` or
   `224.0.0.0/3`; it goes on with the others, and of those it uses the
   first `REACH_ROUTES_MAX`. No offer can therefore hand a session a
   client's loopback. The client's own address on a network it offers is
   inside the offer like any other: a `tcp` open to it is dialled, and
   reaches what listens on that address of the client's device. The
   reference bounds `routes` far more loosely than
   this (`REACH_OFFER_LIST_MAX` entries of any plain value) for one
   reason: so that `net` and `exec` are read whatever the list holds.
   **An offer a server cannot read withdraws.** When a `reach.offer`
   fails the reference's bounds all the same (a switch missing or not a
   boolean, a list past that bound), the server MUST NOT leave the
   client's earlier offer standing: it treats the message as
   `net: false, exec: false` for the pty it names, and for every pty the
   client has offered when the pty cannot be read either. A client that
   meant to stop serving is never kept serving by a message that did not
   parse.

2. **The serving client.** For each of the two kinds a pty has at most one
   serving client. A client *can serve* a kind when its offer for the pty
   includes the kind and its reach channel is open; for
   `exec` its own hello must also have listed `reach-exec` (see what a
   server may ask, next). Whether it is attached to the pty does not come
   into it. The
   serving client is the pty's active client when that client can serve
   the kind. Failing that, it is whichever client that can serve it made
   its offer most recently (offers are ranked by when they were made;
   attaching or detaching moves none). Failing that, there is none. So
   an active client whose reach channel is down does not stand in the
   way of another client that offered, and it serves again, for later
   streams, when its channel is back.
   A stream belongs for its whole life to the client it was opened to:
   when the serving client changes, the streams already open do not move,
   and only streams opened afterwards go to the new one.

3. **What a server may ask.** A server sends `reach.open` to the kind's
   serving client and to nobody else. For `tcp`, `host` is a literal IPv4
   address, never a name, and it lies inside the `routes` that client
   offered. `exec` is asked only of a client whose own hello, on its
   primary, listed `reach-exec`: a server that starts allowing commands
   later asks nothing of the clients it had told otherwise, until they
   say hello again, and it lists `reach-exec` in a client's later
   channels' hellos only if that client's primary hello had it. A
   command's `reach.open` fits one frame with its whole `argv`; a server
   does not ask for one that would not. A server keeps at most
   `REACH_STREAMS_MAX` streams open on one pty, of which at most
   `REACH_EXEC_MAX` are commands.

4. **The answer.** The client replies to each `reach.open` with one
   `reach.result` carrying the same `stream`, and has `REACH_DIAL_S`
   seconds to do it. `ok: true` opens the stream. `ok: false` refuses it,
   with a `reason` from this list: `disabled` (the client is not offering
   this), `policy` (the destination or the command is outside what it
   offered), `refused` and `unreachable` (the dial failed that way),
   `timeout`, `limit` (too many of its own) and `error`. A server reads a
   reason it does not know as `error`. When the time runs out with no
   answer the server takes the stream as refused and tells the client so
   with `reach.close {reason: "timeout"}`.

5. **Bytes.** Once a stream is open each side sends its bytes as `0x05`
   frames on the reach channel. The header's `stream` names the stream,
   and `offset` is how many payload bytes that side had sent on the stream
   before the frame. One frame carries no more than `REACH_FRAME_MAX`
   payload bytes. The receiver does nothing with `offset`: it is there for
   a reader of a trace. A frame naming a stream the receiver does not
   know, or one that has ended, is discarded without a word.

6. **Flow control.** Each direction of each stream has a window. A sender
   MUST NOT have more than `REACH_WINDOW` payload bytes outstanding, that
   is, sent and not yet covered by a `reach.credit` from the other side.
   The receiver credits bytes once it has passed them on (written them to
   the socket or the pipe they were for), and MUST do so no later than the
   moment a quarter of the window is owed. A credit never lifts a sender's
   allowance above the window. A frame that overruns the window ends the
   stream with `reason: "window"`.

7. **Half-closing.** A frame with flag `0x02` (its payload may be empty)
   is its sender's last on the stream: the other direction stays open. On
   a `tcp` stream the receiver shuts down the write side of its socket.
   On an `exec` stream the flag from the server closes the command's
   standard input, and from the client says the command's output is at an
   end. Flag `0x01` marks a payload as the command's standard error; only
   a client sets it and only on an `exec` stream, and a frame carrying it
   anywhere else is discarded. A side that receives bytes on a stream
   after that stream's last frame MAY end the stream (`error`).

8. **Closing.** `reach.close` ends a stream in both directions, whichever
   side sends it, and sending or receiving it again for the same stream
   changes nothing. What the receiver does with stream bytes it has
   taken and not yet passed on depends on the reason. After `eof` or
   `exit`, the two clean ends, it MUST first write out what it already
   holds for the stream, and only then close: the sender of a clean
   close waited for its own side to drain, not for the receiver's, and
   up to a window of the stream's last bytes may still sit with the
   receiver. After any other reason it abandons what it holds and closes
   at once. Either way it sends nothing more on the stream and dials or
   runs nothing more for it. On a `tcp` stream the side that receives a
   close closes its socket, after that flush when the reason is `eof`.
   On an `exec` stream a close from the server ends the command;
   the client, once the command has exited, closes with `reason: "exit"`
   and `code`, the exit status or 128 plus the number of the signal that
   killed it. Until then a command's stream stays open, both directions'
   last frames notwithstanding. The reasons a close may carry: `eof` (both
   directions finished), `reset`, `exit`, `offer`, `detach`, `gone`, `pty`,
   `limit`, `window`, `timeout` and `error`. A close that arrives before
   the answer to `reach.open` counts as a refusal.

   **What the program sees.** After a refusal of `reach.open`, and after a
   close with any reason but `eof`, a server MUST reset the program's
   connection, not end it, for as long as the program has not ended its own
   direction, so that a transfer cut short does not read as a whole one. A
   refused connection is reset after a connect that succeeded. For a program
   that has already ended its own direction and is only reading, a server
   SHOULD do the same and MAY end the connection instead: such a program
   cannot tell a cut from the end unless what it reads says how long it is.
   (Informative: when a stream is cut, Collins ends the connection in that
   last case.)

9. **When the server ends streams itself.** A client's streams on a pty
   end when a new offer from it leaves their kind out, or for a
   connection leaves its address outside the new `routes` (`offer`
   either way), and when the pty exits (`pty`). A detach ends none,
   whether the client asked for it or the server made it by itself: the
   client goes on serving what it was serving. (The reason `detach` is
   kept for a server that did end streams there; one that follows this
   page never sends it.) All of
   a client's streams end when its primary or its reach channel closes;
   the reason is `gone` and no event is sent, there being no connection to
   send it on in order. A reach channel that closes while the primary
   stays leaves the client's offers standing, for the channel it opens
   next: until it opens one the client serves nothing, and the
   `reach` event says so. An offer whose `routes` still hold a
   connection's address leaves that connection alone. And a server whose
   owner stops it asking clients for commands (it no longer lists
   `reach-exec` in a hello) ends every `exec` stream it has open, on
   every pty, at that moment: the reason is `offer`, the close ends each
   command on its client as any close from a server does, and the
   `reach` events say `exec: false` from then on. Connections are not
   touched by it.

10. **The `reach` event.** A server sends the event `reach` to every
    client attached to a session's pty and to every client with an offer
    standing for it, attached or not. It is complete when a client
    attaches and when a client that is not attached first makes an offer
    for the pty, and it is sent again whenever one of its fields moves. A
    client that neither is attached nor offers anything any more hears no
    more of that pty's, its own withdrawal included: one that takes its
    offer back while it is not attached is sent no last event saying that
    it stopped serving. Moves of the two counts
    alone, `streams` (the pty's open streams) and `commands` (those that
    are commands), are batched: no more than one such event per pty every
    500 ms. `ready` says the session was launched able to route to a
    client's network. `reason` says why not: `off` (it was not asked to),
    `starting` (it was, and is on its way: just launched so, or running and
    waiting for a routing it had to come back), `unavailable` (it was asked
    to and this server could not), `failed` (it was launched so and the
    routing never came up or broke), and the empty string
    beside `ready: true`. `starting` ends in one of four ways: with
    `ready: true`; with `failed`; with `off`, when the agent leaves first;
    or with the pty. Once the session's agent has come up a server MUST let
    it stand for a bounded time only (Collins: ten seconds). Before that it
    has no bound: a launch that is held back, or a shell that is slow or
    never runs the agent, reads `starting` for as long as the pty lives. A
    session that reads `failed` can still become ready: its routing may only
    be late, and `ready: true` then follows `failed`. A
    client that reads `starting` offers no restart, which would only start the
    session over. A client takes a reason it does not know for "it cannot
    route". `net` and `exec` say whether a serving client
    exists for the kind, `routes` what the `net` one offered after the
    server's discards, and `device` that client's hello `device` (the
    `net` one's when the two kinds are served by different clients).
    `session` names the session once it has an id.

    `parent` is on one event only. When a program in a session starts
    another session through the server (Collins: the `start_session`
    tool), the new session's first `reach` event carries the starting
    session's agent pty as `parent`, and it goes also to every client
    with an offer standing for that pty. It tells such a client whose
    child this is, so that the client can lend the new session what it
    lends the old one if its person would expect that. The server MUST
    NOT make, copy or widen an offer itself: the new session is served
    nothing until a client offers it something. A client that acts on a
    `parent` does so only while it is lending that pty something, lends no
    more than that (Collins' window leaves the network out for a session
    whose `reason` is `off`, which was launched without it), and leaves
    alone a session it has already made an offer for.

11. **Restarting into it.** A session's network is decided when its CLI
    starts, so an existing session changes by restarting. `reach.restart`
    exits the session's CLI and resumes the same session in the same pty,
    able to route when `ready` is true and plainly when it is false, and
    the server remembers the choice for the session's later resumes. It is
    refused `refused` when the session cannot be restarted (it has no id
    yet, or is a fork whose own id the server does not know, a restart is
    already under way, or, in Collins, it is
    a sandboxed session in the sandbox of the one that started it or is
    attached to a background agent), and when
    `ready: true` is asked of a server whose `service.status` field `reach`
    is anything but `available`. A pty that is gone is `gone`.

12. **The client's duty.** A client is the one place its own network and
    machine are guarded, and MUST guard them without regard to what a
    server asks. It MUST dial only addresses inside the subnets it
    offered, and MUST run a command only for a pty whose offer from it
    says `exec`. It MUST check both again at every `reach.open` (against
    what it is offering at that moment, not what it once offered) and
    answer `policy` or `disabled` otherwise. It MUST show the person at
    its screen that either is on, for as long as it is on, and that holds
    while it shows no terminal of that session: an offer outlives the
    attach, so the sign of it has to as well, and so does a way to end
    it. And when its
    connection to the server drops it MUST end everything: close every
    socket it dialled and end every command it ran.

### Launching a session that can route

Whether a session can route is a property of its launch. A `spawn` may say
`reach: true` or `reach: false`; left out, the server decides (Collins: a
setting for new sessions, and for a resume what the session was last
launched with, which the state key `reach_sessions` records). A server
that cannot launch a session that way does not refuse the spawn: it
launches it plainly, and the session's `reach` event says
`ready: false, reason: "unavailable"`. One that can says `starting` from the
launch on, to every client that attaches meanwhile, until one of the four
ends the `reach` event above names.

`service.status` carries `reach`: the word `available` when this server
can launch such sessions on its machine, and otherwise a sentence saying
why not, for a person to read. A client decides nothing else from it.

Routing and offers are independent. A session launched able to route
reaches only the server's own network until a client offers `net`, and
goes back to that once the serving client is gone. A
session not launched so can still be served commands, which need no
routing.

**When an offer is in force** (informative). The `reach` event says what
is offered, not that the session's routing has caught up with it. For a
short time after an event that grants, a connection to an address just
offered may still leave from the server's own network, as it did before the
offer; a program that needs the client's network tries again. After an event
that takes back, a connection to an address no longer offered is never asked
of the client, and for a short time it may be reset instead of leaving from
the server's own network.

### A terminal in the session's network

A [panel shell](#panel-shells) runs on the server's own network, whatever is
lent to its session. A server that lists `reach-shell` in its `caps` can start
one in the session's network instead, where a program in it reaches what the
session's own programs reach. The name goes with `reach` and names no family.

**Asking for one.** A `spawn` of kind `shell` says `reach: true` and names its
session by `handle`. (For an agent the same field means a launch able to
route.) The server answers in one of two ways:

- it starts the shell in the session's network, and the reply says `reach:
  "joined"`;
- it starts nothing, and refuses the request `refused`. No pty is made, and the
  ordinal the request asked for stays free.

It MUST refuse when the `handle` names no session it runs, or the request has
none; when the session cannot route at that moment, which is when its `reach`
event does not say `ready: true`; and when no client serves the session its
network, which is when that event's `routes` are empty. It MAY refuse for a
reason of its own, a request that asks for the session's sandbox as well among
them. **It MUST NOT start an ordinary shell in its place.** Where the network
turns out to be gone only once the terminal is there, no shell is started in it
either: the terminal says why. A client that wants an ordinary shell after a
refusal asks for one.

A server that does not list `reach-shell` ignores the field, and the shell it
starts is an ordinary one: a client looks for the name before it asks.

**What it can reach.** What its session can, at each moment, and it is lent
nothing itself. A connection it makes to an address in the `routes` in force is
opened on the client that serves the session, under every rule above, with the
session's agent pty as the `reach.open`'s `pty`. An offer taken back is taken
back from the shell as well, which stays where it is and has the network again
once one is lent.

**`joined` and `ended`.** `reach` on the shell's pty says where it stands:
`joined` while the network it was started in lives, and `ended` from the moment
that is over. The attach's reply, every `pty` event of it, `pty.info` and its
entry in `panel.list` carry it, and none of them does for an ordinary shell. The
network is one launch's: it is over when the session's agent leaves, however it
leaves, and when the agent restarts in its pty (`reach.restart` included),
though the session can route again a moment later. A shell that is `ended` runs
on, with no network at all, and **never says `joined` again**: a client that
wants the session's network opens another. A server sends a `pty` event when it
finds the network over, within a few seconds of its end, and none that takes it
back. A restart of the server that keeps its ptys ends no network.

**It is a shell of its session** in everything [Panel shells](#panel-shells)
says: what ends it, its ordinal and its scrollback, how it is listed, and that
it belongs to the session's agent again after a resume, so that a program in it
acts for a session that runs. The resumed agent has another network, and the
shell stays `ended`. In one thing it is held to more: **it stays its session's**.
It is filed under that session's own id, once there is one, whatever `history`
its `spawn` names. A `panel.key` that would file it under another session's id,
or name another session's `handle` for it, or one the server does not know, is
answered as any is and moves nothing of that; its own session's id and handle are
taken, and so is a `history` of null.

*In Collins (informative):* the session and its shells are in a network
namespace of the session's own. A program in there cannot gain privileges, so
`sudo` and anything else that is setuid do not work, and neither does mounting
a FUSE filesystem. `ssh` refuses the files of `/etc/ssh/ssh_config.d`, whose
owner it cannot see from there: `ssh -F` with the person's own file, or with
`/dev/null`, leaves them out. An `ended` shell has no network, the server's own
and the internet included. When the network is found gone after the terminal was
made, the terminal shows a line that says so, waits for Enter and exits with 69;
one that goes in the last moment of the join ends the terminal at once, with
another status and whatever the joining program printed.

**What an implementation contends with** (informative). The two ends meet
a slow reader differently. Toward the client a server stops reading the
session's socket when the window is spent, and resumes on credit; toward
the session it holds back its credit while the socket it writes to is
full, so the client stops in turn. Either way the bound on what sits in
memory per stream is a window each way, not the size of the transfer.
Collins allows a client two seconds beyond `REACH_DIAL_S` before it calls
an answer late, so that a dial the client timed out on its side arrives as
the client's own `timeout` refusal. And it closes a `tcp` stream with
`eof` itself once both directions have sent their last frame and it has
written out what it held; the client that receives that close may still
hold bytes the server sent it, which is why the closing rule has it
write them out before it closes its socket. On the other side Collins hands each
close's reason to the session's end of the stream, which writes on
what it holds after `eof` and `exit` (a command's last output reaches
the session before its exit status does) and drops it after anything
else.

**How a program asks for a command** (informative). The wire leaves open how
something running in a session gets the server to open an `exec` stream, and
a server is free to choose. Collins puts a program named `collins-client` on
the `PATH` of every session and terminal it starts. `collins-client COMMAND
ARG...` runs that command on the serving client with exactly those
arguments; `collins-client --ssh HOST COMMAND...` takes the arguments a
program would give to `ssh`, drops the options and the host, and leaves the
rest to a shell on the client, for tools that can be told which remote shell
to use. Either way the program stands in for the command: its standard
input, output and error are the command's, and it exits with the command's
status. It exits 255, with the reason on its standard error, when the server
could not be reached, when the command was refused, and when the client
ended it before it was done. It serves the terminals that belong to a
session, and refuses in one that belongs to nobody;
[the `handle` paragraph](#cwd-handle-pty) says which is which.

## Session environment

With the `env` family a person says which environment variables a session and
its terminals start with. This section is normative. The
[message reference](./messages#session-environment) gives the two messages'
fields and bounds.

**The lists.** There are three, each a list of lines: the setting
`session_env`, for every session; the setting `reach_session_env`, for a
session [launched able to route](#client-reach) to a client's network; and
the session's own, which `env.get` reads and `env.set` replaces.

**A line** is `NAME=value`. The name is letters, digits and `_`, no digit first,
at most 256 characters; white space before it is ignored. The value is
everything after the first `=`, as it is written, at most 4096 characters, with
no control character but a tab. A whole line, a comment too, is at most 8192
characters. No shell reads it: quotes, `$` and `~` stand for themselves. An
empty line says nothing and need not be kept. A line whose first visible
character is `#` is a comment, kept with the rest and never a variable. When two
lines of a list set one name the later one counts, and a server MAY drop the
earlier. A list sets at most 64 variables, in at most 256 lines and 64 KiB.

**Two tokens** in a value are replaced as a program starts, wherever they stand
and any number of times: `{port}` by the session's port and `{session}` by its
id. No other text in braces means anything, and what a token brings in is not
read again. A variable that asks for the id while the server does not know it is
left out, and so is one that asks for a port when none can be had.

**The port** is a TCP port that nothing on the server's loopback interface
listened on when it was picked, and no other live session's. A server MUST give
a session one port, the same in its agent and in each of its terminals, for as
long as the agent's pty lives, its own restarts included, and SHOULD pick it
only once a variable asks for it. It is a number and not a reservation.
`env.get`'s `port` is the port, 0 while the session has none.

**The order.** `session_env` first, `reach_session_env` over it for a program
that has that list (below), the session's own over both. Over all of them go the
variables the
[terminal contract](./terminal#the-spawn-environment-normative) has the server
set.

**Protected names.** No line sets `HOME`, `USER`, `LOGNAME`, `SHELL`,
`XDG_RUNTIME_DIR`, or a name the server needs for itself, which in Collins is
every name that starts with `COLLINS_` and `NOTIFY_SOCKET`, `INVOCATION_ID` and
`JOURNAL_STREAM`. `PATH` is not protected. A server that puts a directory of its
own on it, such as the one with
[the program that runs a command on a client](#client-reach), MUST keep that
directory in front of what a line says.

**When they are read.** No program that already runs is changed.

- `session_env` and the session's own lines are read as a pty is spawned: the
  agent's, for the agent, and each terminal's, for that terminal. A change
  reaches the next terminal at once, and the agent with its next pty: a CLI that
  is exited and resumed in the pty it has (`reach.restart`, `sandbox.restart`)
  keeps what that pty was given.
- `reach_session_env` is the agent's when, and only when, its CLI was started
  able to route. It is read at each launch of the CLI, one in the same pty
  included: a `reach.restart` that makes the session able to route brings the
  list, one the other way leaves it behind, and a launch asked to be able to
  route that came up plain does not have it.
- A terminal has `reach_session_env` when, as it is spawned, the session was
  launched to be able to route and its `reach` event does not say `failed`; one
  started [in the session's network](#a-terminal-in-the-session-s-network) has it
  always.

A shell that belongs to no session gets none of these variables.

**What is refused, and what is dropped.** `env.set` keeps the lines it can and
answers with them in `lines`, and with those it did not keep in `dropped`, in
the order they were sent, a long one cut short. An empty list forgets the session's own variables. Both
requests answer `gone` for a session the server does not know. A `state.set` of
either setting is all or nothing: one line that would be dropped, or that a
later one replaces, and the write is refused with the setting as it was. A value
may be a secret: a server MUST NOT put one in a refusal, an event other than the
state's own, or a log.

**Whose they are.** The session's own lines are kept by its id and go with its
other records when the session is deleted. A fork is another session and starts
with none of its own.

**How Collins does it** (informative). A session is known once its conversation
exists (`session` is set, or the list has its row); until then both requests
answer `gone`. The launcher that puts the CLI in the session's network hands it
`reach_session_env` as it does so; the shell that the command was typed into,
outside that network, never has the list. For the seconds in which a launch that
came up plain still reads `starting`, a terminal opened then has it and the
agent does not. A name in that list has the value a new terminal would start
with, a line of the session's own over it included. A program keeps the id it
was started with through a `/clear`. A session's own lines follow it to the id a
background hand-over gives it. A sandboxed session has the variables as any
other does, but for the few its sandbox takes away or sets itself (`HOME`, and
an ssh or gpg agent's socket among them). An agent that the CLI's own daemon
runs in the background was started by that daemon, and has the daemon's
environment, not these.

## A prompt being written

**Meaning.** A client can have a box of its own to write a prompt in, where
nothing reaches the pty until the prompt is sent. To the server the session
then looks as if nobody were at it: no input has arrived and the CLI's box is
empty. The `composing` request, of the `composer` family, says that somebody is:
a person has begun to write to this session at this client.

**A client**

- sends it when a person opens such a box, or makes the first change to its
  text (a key, a paste, a drop), whichever comes first; at once, and not
  when the prompt is sent.
- never sends it for text it put in the box by itself: a saved draft it
  restores, or what a `cut` returned. A box that the client raises by itself is
  nobody writing.
- sends it once for a pty on a connection. It says it again on the next
  connection, which may be to another run of the server.
- takes a refusal as no answer, and shows nothing: a server older than the
  request does not know it (`unknown`).

**A server**

- answers it for an agent session's pty with no fields, however often it is said.
- types nothing for it, and changes nothing that it reports about the session.
- may hold back what it would type into the session by itself, for as long as
  the session has this pty. There is no request that takes it back: that the box
  is empty again does not say that the person has gone.

It is no lock. What a client asks to have typed (`prompt`, `send`, `write`) is
typed as ever.

*Informative.* Collins' service types one thing by itself, the message that tells
a session a crash interrupted to go on, and only where a setting asks for it. It
does not send that to a session somebody has begun to write to.

## Panel shells

A **panel shell** is a plain shell that runs beside a session's agent, on a pty
of its own: a build, a server, a prompt in the session's directory. `spawn
{kind: "shell"}` starts one, and its pty is attached to, typed into and closed
as any other. The messages are the `shells` family. This section is about a
server that lists `shells-kept` in its `caps`: there **a shell belongs to its
session, and what a client shows is a view of it**.

**Whose a shell is.** A shell is a session's when it is filed under the
session's id or belongs to the session that runs on an agent's pty. It is filed
under the `history` its `spawn` or the last `panel.key` gave, and it belongs to
the session its [`handle`](#cwd-handle-pty) names. The two come together by
themselves: when a session gets its id, the server files the shells that belong
to it under that id, a shell whose `spawn` names a session that has its id by
then and no `history` is filed under that id at once, and when a session is
resumed, the shells filed under its
id belong to it from then on, so that a program in one of them acts for a
session that runs. A fork is a session of its own, and has none of its origin's.
A client can move a shell to another session, with one exception: a shell
[in its session's network](#a-terminal-in-the-session-s-network) is never filed
under another session's id, nor made to belong to another session, by its `spawn`
or by a `panel.key`.

**What ends one.** Three things, and no other:

1. The shell's own program exits, or a client closes its pty.
2. Its session is **stopped**: a client closes the agent's pty with `close`, in
   any mode, and whether the agent then leaves by itself or is ended because it
   did not. The shells end once the agent's pty has exited, not before. A close
   that its client takes back while the agent still runs, where a server has a
   request for that, stopped nothing.
3. Its session is **put away**: `store.archive`, `store.archive-project`,
   `store.trash` or `store.delete` names it, or its project. That ends its
   shells whether or not the session runs. A trash and a delete answer once they
   are gone, as they do for the agent.

So **an agent that exits by itself, or crashes, ends no shell**. Nor does a
`detach`, a client that goes away, however it goes, or a restart of the server
that keeps its ptys. A client that finds its session's agent gone and wants the
shells gone with it closes each of them. A session that is resumed later finds
them running.

As a shell ends, whatever ends it, the server writes its scrollback under the
key and the ordinal it is filed under, and writes none for a shell filed under
no key. A `panel.history` that arrives just after, and still names the shell's
pty, leaves that file as it is.

**Finding them.** `panel.list` answers with a session's live shells. It names
the session by its id (`session`) or by its agent's pty (`pty`), one of the two:
both, or neither, is `invalid`. The list is the same either way, for a session
that does not run as for one that does. Each entry has the shell's `pty`, its
`ordinal`, whether it runs in the session's sandbox (`sandboxed`), its grid, the
directory it was started in (`cwd`) and whether something runs in its foreground
(`running_command`); a shell started in its session's network says there whether
it is `joined` to it or that has `ended`
([`reach`](#a-terminal-in-the-session-s-network)). `front`, present and `true`
on at most one entry, marks the shell that a tool of the session last typed a
command into while no client was attached to the session; it is gone once a
client has attached to that shell. A client that opens the session brings that
shell's page forward. A server with no such tool never sends it. The entries
come lowest ordinal first, and at most as many as
[`PANEL_SHELLS_MAX`](./messages#numbers) says. An id or a pty the server does
not know is an empty list, and a pty that is alive and no agent's is `refused`. A client that opens a session asks for the list and
attaches to what it finds: the redraw brings back each one's screen and
scrollback.

**Ordinals.** An ordinal tells the shells of one session apart. It names a
shell's scrollback file, and it is how a client finds the shell that one of its
own pages showed before. The server settles it: a `spawn` that names a `history`
or a `handle` gets the `ordinal` it asked for, 0 included, unless a live shell
of the session has that one. A `spawn` that names no `ordinal`, or one that is
taken, gets the lowest number above all of that session's shells, 0 when there
are none. The reply's `ordinal` says which it is. A shell that is filed under
another id later, where its ordinal is taken, gets a new one in the same way,
and `panel.list` says so.

**A shell that no session can find** is the one exception to the rule on what
ends one. Filed under no key, and belonging to no session that runs, it would
run for good with nobody to come back for it. A server may close such a shell
when no client has been attached to it for a long time, and says here how long.

**Without `shells-kept`** nothing is said about how long a shell runs, and it
may be for good. On such a server a client closes its shells itself whenever it
puts their session away or leaves it, and it does not ask for `panel.list`. No
`item` of such a server carries `unseen_command`.

*In Collins (informative):* a shell no session can find is closed 24 hours after
its last client left, counted anew from a restart of the service. One that is
filed under the key of a chat that was never started counts as such a shell once
its window is gone. A close is taken back with `close.end`, sent for a pty
that is still open. A shell opened by the `run_in_terminal` tool, for a session
that no client shows, is a panel shell of that session like any other. It is
that tool that `front` speaks of: it types into an idle shell of the session, or
opens another while the session has fewer than 8. Whether a program runs in the
shells of a session no client shows is looked at every 2 seconds.

## A checklist for a server

The required properties above, gathered for a test to tick off:

| Fact | Property |
| --- | --- |
| `takes_prompt` | false unless the agent runs, by the best reading the server has; `entered` null and `foreign_paste` false then; never true while the box holds text; read from the server's screen model; re-read when `agent_running` flips |
| `busy` | true within 3 s of a prompt; false within 10 s of a turn's end and of the CLI leaving the pty; a fall by the quiet road only after a second with no sign of work, by the turn-end road once the agent's clear has stood the grace; a rise never held |
| `finished` | once per confirmed turn of a bound session (a fall of `busy` before the bind), after `busy` fell and within 10 s of it, with `item.unread` on every row bar a busy chain, a backgrounding row and status `background`; `notify {kind: "finished"}` at Level 2; none for an exit that left the transcript as it was |
| `model`, `effort`, `permission_mode` | null until the transcript says; a `switch` reflected within one turn |
| every fact | the snapshot and the events form a single series: the snapshot carries what the events last carried |
| `agent_cwd`, `agent_running`, `running_command`, `pid` | by the platform's means; null or absent when unreadable; `running_command` false once the agent has exited; `agent_running` re-read at least every 2 s |
| `session`, `transcript_path` | the file-name stem; bound within 10 s of the first record with a client attached; never another live pty's file |
| `landed`, `reset` | one-shots, `true` only |
| `item` | `path` in the first `item`; `status` and `unread` the client's; `running` follows a live pty's `running_command`; archived rows on request; with `shells-kept`, `unseen_command` true within 10 s of a program in a shell and of the last detach, false within 10 s of its end and at once on an attach |

## Appendix: Claude Code as observed

Everything above that the server reads off the CLI rests on how Claude Code
happens to behave: where it writes, what it draws, what it answers. **None
of it is promised by Anthropic.** It is what the program does as its users
see it on their own screens and in their own files, confirmed on the
versions each entry names, and any release may change any of it without
notice. A server must therefore **fail soft** on every entry: when one of
them stops holding, the fact that rode on it goes null, absent or false and
the session carries on; a server never crashes on it, never writes anything
to the CLI's files because of it, and never reports a fact it cannot read as
if it could.

Each entry stands on its own, refers to no other entry, and names the
version it was last confirmed on; the body above links entries and names
the CLI's glyphs and messages only by linking one, so an entry can be
removed without disturbing the rest. 2.1.316 is the CLI installed when
this page was written (re-checked on 2026-11-01, headlessly: a real
`claude` on a bare pty in a throwaway home, with three short prompts sent
in all, where an entry says so); 2.1.288 is the version the recorded
terminal streams in Collins' test fixtures were made with; an earlier
version is named where a fact was last seen on it.

### A. The transcript directory and its files

*Confirmed on 2.1.316.*

Under `~/.claude/projects/` there is a directory for every working
directory the CLI has been run in. The directory's name is the working directory's
absolute path with every character that is not an ASCII letter or digit
replaced by `-`: `/home/me/src/app` becomes `-home-me-src-app`. The encoding
is not reversible (a `-` and a `.` in the path both become `-`), which is
why a session's own directory is read from its transcript rather than from
the directory's name.

Inside, each session is one file named by a UUID with the suffix `.jsonl`,
a JSON object on each line, appended to as the session goes. The UUID is the
session id: it is what `claude --resume` takes, and every record of the
file carries it again as `sessionId`. The file-name stem is the id a
server uses, because the file is the thing that exists before anything
else is known of the session, and because a copy of a transcript made for
a fork carries the original's ids inside while its name is the fork's.

No file exists before the first prompt is submitted: a CLI started and left
at its empty box writes nothing. (A `/clear` counts: the session it begins has
its file at once, before any prompt. Seen on 2.1.358.) A file holding metadata
records only, which some launches leave without a prompt (a `-w` launch's
worktree agent among them), is not a conversation and a list should skip it. A
session that enters a worktree (`claude -w`, or a worktree the CLI
re-enters on resume) has its transcript moved to the worktree's own
directory, `<repo>/.claude/worktrees/<name>` encoded as above, at that
moment.

### B. The records

*Confirmed on 2.1.316.*

A transcript's records are typed by a top-level `type`. The ones a server
reads:

- **The first records are metadata, and they recur.** A file written by
  2.1.316 opens with records such as `last-prompt`, `bridge-session`,
  `mode` and `permission-mode`, which carry a `sessionId` and no
  `timestamp` and no `cwd`. The session's start time and directory are
  read from the first record that carries `timestamp` and `cwd`, not from
  line one. The same group (`last-prompt`, `ai-title`, `mode`,
  `permission-mode`, `atis-latch`, …) is written again whenever the CLI
  saves its state: before each request, after each reply and as it exits,
  so these records are found through the whole file, and the last
  `permission-mode` record is the mode at the last save. A mode cycled at
  the keyboard (shift+tab) writes no record at the keystroke (none within
  5 s on 2.1.316): the next save carries it, and the next typed prompt's
  `user` record carries it too.
- **`user`** records carry the person's prompts and the tools' results.
  Each has `cwd`, `timestamp`, `uuid`, `parentUuid`, `isSidechain`,
  `gitBranch` and `version` (the CLI's version), and `message.content`,
  a string or else a list of parts. A typed prompt's record also
  carries `permissionMode` (`auto`, `plan`, …), the mode in force when it
  was typed; a tool result's record does not.
- **`assistant`** records carry a reply, or one block of one. Each has
  `message.model` (the model id, `claude-opus-5-5`) and, at the record's
  top level, `effort` (`low`, `medium`, `high`, `xhigh`, …). A record the CLI makes
  up locally carries the placeholder model `<synthetic>` and is skipped.
- **The main chain** is the records with `isSidechain` false; sub-agent
  transcripts (sidechains) live in the same file with `isSidechain` true
  and are ignored for the session's model, effort and finishes.
- **A turn's end** is recorded as a `system` record whose `subtype` is
  `turn_duration` (it carries a `durationMs`). One typed prompt can leave
  several (a real transcript holds 14 for one prompt) and an interrupted
  turn leaves none, so they are compared with what was seen before, never
  counted. A `user` record with `isMeta` true is text the CLI injected on
  its own (a message from another session, a caveat, a reminder), not a
  prompt the person typed, though it may carry `permissionMode`.
- **An interrupted turn** leaves a `user` record whose text begins with
  `[Request interrupted by user` (as a string, or as the text of the first
  part of a list). A transcript whose last conversational record is one of
  these is in the `interrupted` state until the next conversational record.
- **A local slash command**, one the CLI handled itself (`/model`, `/effort`,
  `/login`, …) is two `user` records in a row. The first's text is
  `<command-name>`, the command, `</command-name>`, then
  `<command-message>…</command-message>` and
  `<command-args>…</command-args>` (the args element empty when there were
  none); the second's text begins with `<local-command-stdout>` and holds
  what the command printed. The content may be a string or a one-part list.
- **Titles and names.** An `ai-title` record (`aiTitle`) holds the title
  the CLI generated; a `custom-title` record holds one the person set; an
  `agent-name` record holds the name a background agent was given. The
  last of any of them wins. (No transcript on hand, and they span 2.1.285
  to 2.1.316, holds a `custom-title` or an `agent-name` record; the
  2.1.316 program carries both record names.)
- **A session begun by `/clear`** says so in a `derived-from` record, its file's
  third line, after a `mode` and a `session-owner` record and ahead of every
  message:
  `{"type":"derived-from","v":1,"sessionId":"<new>","sessions":[{"type":"claude_code_session","id":"<old>","via":"clear"}]}`.
  After a second `/clear` the record of the third file lists the whole chain,
  the latest first. The files left behind are not written to say so. (Seen on
  2.1.358, with nothing prompted before the `/clear`, when the old session has
  no file at all.)
- **`worktree-state`** records (`worktreeSession`) name the worktree a
  session ran in; **`pr-link`** records (`prNumber`, `prRepository`,
  `prUrl`) name a pull request the session opened or was pointed at;
  a **`relocated`** record (`relocatedCwd`) notes a directory move. None of
  these is needed for the Level 1 facts; Collins reads them for its own
  rows.

The `sessionId` inside the records and the `gitBranch` on them are not
read for any fact on this page.

### C. The input box

*Confirmed on 2.1.316 (classic mode) and 2.1.288 (both modes, from the
recorded streams).*

At rest the input box is three rows on the screen: a full-width rule of `─` (U+2500),
a row that opens with `❯` (U+276F) followed by a **no-break space**
(U+00A0), and another full-width rule. The cursor rests in the third
column of the prompt row, right after the no-break space. Menus and
permission prompts use the same `❯` followed by an ordinary space, which
is what tells the input box from them.

While the box is empty the CLI draws a hint in the rest of the prompt row,
rendered **dim** (SGR 2). It is of two kinds, alike only in the dim
rendering: at startup, one of several fixed sentences, on 2.1.316
`Try "edit <filepath> to..."` or `Try "fix typecheck errors"`, each
opening with `Try "`; and, on a session at rest, a suggestion the CLI
writes for that session in words of its own (`promptSuggestionEnabled`
in `settings.json` turns that kind off when `false`). The 2.1.288
recordings show the startup kind only. Either is drawn in pieces with
cursor movement between words, so a server reads it from its screen
model, not from the byte stream.

The box is `columns − 4` cells wide: two for the prompt mark and the space,
two of right margin. Text that does not fit wraps onto rows that open with
two ordinary spaces; a word is moved down whole, and a word longer than the
row fills it before breaking. A row that keeps trailing space cells was
ended by a typed line break rather than a wrap (the CLI erases to the end
of a wrapped row), though a repaint sometimes removes that cell. When the
text outgrows the screen the box scrolls within its own rows, and nothing
on the screen says that it has.

After a prompt is submitted the box is redrawn empty within about a second
and stays empty, and typeable, while the reply streams above it.

Under the lower rule the CLI prints the permission mode, the effort level
and hints; that row is not part of the box.

### D. Editing the box, and pastes

*Confirmed on 2.1.316.*

- **Keys.** Down moves the cursor to the next row of the box and does
  nothing on the last; Ctrl+E moves it to the row's end and Ctrl+A to the
  box's start; Backspace deletes the character before the cursor and does
  nothing at the box's start. A single Escape interrupts a running turn,
  so it is no key for editing the box.
- **A carriage return submits** when it arrives in a write of its own
  after the text (Collins waits 250 ms between the two). What is known of a
  carriage return inside the same chunk as the text: a four-byte chunk
  ending in one (`/bg` and its Return, the handoff Collins typed that way
  from 2026-07) submits, while a prompt's text with its Return in one
  chunk is left typed, the Return a line break; the threshold between the
  two is unmeasured.
- **Pastes.** Text wrapped in the bracketed-paste markers (`ESC [ 200 ~`
  before, `ESC [ 201 ~` after) is a paste event whatever its size, and so
  is a plain chunk of more than 800 characters. A paste **longer than 800
  characters, or holding three or more line breaks** (counting `\r\n`, `\r` and `\n` each as one), is not put into
  the box as text: the box shows a stand-in, `[Pasted text #1]`, or
  `[Pasted text #1 +3 lines]` when the paste had line breaks, numbered per
  CLI process; the text is kept by the CLI and sent with the prompt. A
  paste of exactly 800 characters, or of two line breaks, lands as text.
  (The allowance of two breaks is the lesser of two and the terminal's
  row count less ten; a terminal of fewer than 12 rows therefore folds at
  fewer breaks.) Two or more bracketed pastes arriving in one write count
  as that many events, each judged on its own. A Backspace right after a
  stand-in removes the whole stand-in.
- **Typing speed.** Keys written to the pty faster than a few milliseconds
  apart are read as one chunk, and a chunk over the limit above is a paste;
  a server that types on a person's behalf spaces its keys or uses a
  bracketed paste.

### E. The spinner column

*Confirmed on 2.1.316 (one prompt sent) and 2.1.288 (the recorded streams).*

While the CLI works it animates a spinner at the left edge of the screen,
below the reply so far and above the box: a glyph from a small set that
varies by version (`✢`, `✶`, `✻`, `✽`, and the plain `·` and `*`, have all
been seen in it) redrawn several times a second, beside a word and the
elapsed time. A reading watches the column for change and matches no
glyph. The terminal's title animates with it (OSC 0,
alternating `◐` and `◑` ahead of the title's text). Motion in that column
over a second or so is a sign of work; a still column is not a sign of
idleness.

### F. Progress reports, and the two environment variables

*Confirmed on 2.1.316 (two prompts sent: one answered in a second, one
with a 12-second tool run) and 2.1.288 (the recorded streams).*

The CLI can report its progress to the terminal with the OSC 9;4 sequence
(`ESC ] 9 ; 4 ; <state> ; <percent> <terminator>`): state 0 clears the
report, 1 to 4 are the terminal-progress states (1 a definite percentage,
2 an error state, 3 indeterminate progress, 4 a pause). The CLI uses state 3 while it
works and 0 when it stops, and on both versions it writes the percent
field **empty**: `ESC ] 9 ; 4 ; 3 ; ESC \` and `ESC ] 9 ; 4 ; 0 ; ESC \`,
so a parser must accept an empty field. Every turn reports 3 once, within
half a second of the submitting carriage return, and 0 once as the turn
ends (measured on 2.1.316 on a turn of one second and one of fifteen),
and the CLI clears the report once at startup. What it does between the
two has varied by version: the 2.1.288 recordings hold state 3 straight
through a permission prompt and two tool calls; on 2.1.261 seven turns
held it through tool loops and permission prompts, with 0 and 3
alternating about ten times a second in a turn's first two or three
seconds; on 2.1.220 a permission prompt cleared it. A reading therefore
gives a clear a grace rather than ending busy on it. It is the earliest
and the most reliable sign of a turn's start and end, and the only one
that comes from the CLI rather than from reading its screen. The setting that turns it off
is `terminalProgressBarEnabled` in `~/.claude.json` (on by default), so a
server still needs the other readings for a person who turned it off.

The CLI emits it only for a terminal it believes can show it, and ends it
with BEL unless the terminal is the one it knows wants ST. Two environment
variables, set for the CLI's process, make it emit the sequence and end it
with ST, which is the form a VTE-based terminal parses:

| Variable | Value | Effect |
| --- | --- | --- |
| `ConEmuANSI` | `ON` | Turns the OSC 9;4 reports on. |
| `TERM_PROGRAM` | `kitty` | The CLI terminates it with ST (`ESC \`) instead of BEL. |

The clears the CLI writes as it exits are an exception on both versions:
they end with BEL even under the two variables (the 2.1.288 recording of
the fullscreen mode ends with two of them around one ST-terminated
clear). A server that parses only ST-terminated sequences does not see
them, so a CLI that leaves mid-turn leaves its last report standing, and
the reading has to end busy from the process table instead (the
`running_command` bound of `busy`). A server that runs the CLI directly
sets the two variables in its environment; one that types the command
into a shell exports them first. They are the
[spawn environment](./terminal#the-spawn-environment-normative) of the
terminal contract. A release that ignores them emits no report, and the
other signs of the busy reading stand alone, which is this appendix's
rule for every entry.

Two side effects of the `kitty` name, both harmless to a VTE-based client,
which ignores them: the CLI terminates its title sequences with ST as well,
and it sends its desktop notifications as kitty's OSC 99 (on 2.1.316, "Claude
is waiting for your input" a minute after a turn ends unattended). The CLI
also sets the terminal's title (OSC 0, OSC 2) as it works and rings the bell
(BEL) when it wants attention; a server forwards all of these to its clients
unchanged.

### G. Leaving a session

*Confirmed on 2.1.316 (the Ctrl+C pair); the `/bg` handoff last observed on
2.1.226, and the 2.1.316 program still carries the command.*

- **Ctrl+C twice**, within a second or two, exits the CLI cleanly: it
  writes its last records and returns to the shell. A first Ctrl+C
  during a turn interrupts the turn instead, and one while the box holds
  text clears it, so a server that wants the exit sends the pair, waits,
  and sends it again if the CLI is still there.
- **`/bg`**, typed as a prompt, hands the conversation to the CLI's
  background daemon and exits the foreground process. The daemon
  continues it as a **new session**: a second transcript, forked from the
  first, whose first record carries the same `uuid` as the original's,
  which is how the two are paired (Collins keeps a chain from the old id to
  the new one and shows the pair as one row). The daemon's own id for the
  agent, the one `claude attach <id>` takes, is in the daemon's listing
  (`claude agents --json`). The daemon is a separate process tree that no
  server owns.
- A session started with `-w` that exits with changes in its worktree
  asks whether to keep the worktree before the shell returns.

### H. Worktrees: the exit dialog and the failure line

*Confirmed on 2.1.288 (the recorded streams) and, the failure line, on
2.1.316 (the program's text).*

- **The exit dialog.** When a session started with `claude -w` is exited
  with changes in its worktree, the CLI draws a menu headed `Exiting
  worktree session`, with a line counting the uncommitted files, two
  options, `1. Keep worktree` and `2. Remove worktree`, and the footer
  `Enter to confirm · Esc to cancel`. Enter takes the highlighted option
  (`❯` with an ordinary space marks it); `1` then Enter keeps the worktree.
  A server driving a graceful close answers it, with keep, before it can
  expect the shell back. A worktree with nothing to keep is removed, with
  its branch, without asking.
- **The failure line.** A `-w` launch that cannot create its worktree
  prints `Error creating worktree:` and the reason to stderr and exits
  with status 1 at once; nothing else is drawn. A server that launched
  with `-w` watches for that line and may retype the command with the
  flag removed.
- The CLI re-enters an existing worktree whenever its directory exists on
  resume, and hands a new `-w` session an unchanged worktree left by an
  earlier one rather than making another.

### I. `/model` and `/effort`

*Confirmed on 2.1.316 (the records and the program's text).*

Typing `/model <id>` or `/effort <level>` into the box and submitting it
changes the session's model or effort without a reply from the model. Each
leaves two `user` records: the command, then its output. The output for
the model opens `Set model to <display name>` (the display name, such as
`Opus 5.5`, not the id, so the id is read from the command's argument
until the next reply's record names it) and continues either
`and saved as your default for new sessions` or `for this session only`;
a `/model` that changes nothing opens `Kept model as`. The output for the
effort opens `Set effort level to <level>` and continues
`(saved as your default for new sessions)` or `(this session only)`,
possibly with more after it. A switch the CLI did not accept prints
another message and leaves both unchanged.

In the saved form the command also **writes the person's defaults** into
`~/.claude/settings.json` (the top-level `model`; the effort under
`modelSettings`); which form a session gets is the CLI's choice. A server
that posts the commands does so on a person's request, never on its own,
since it may be changing their configuration.

### J. The command line

*Confirmed on 2.1.316 (`claude --help`).*

The forms a server uses, all documented by the CLI's own help:

| Purpose | Command |
| --- | --- |
| a new session | `claude` |
| resume a session | `claude --resume <id>` |
| a new session under an id of the server's choosing | `claude --session-id <uuid>` |
| resume as a new session (a fork) | `claude --resume <id> --fork-session` |
| the same under an id of the server's choosing | `claude --resume <id> --fork-session --session-id <uuid>` |
| pick up the directory's latest session | `claude --continue` |
| a new session in a fresh worktree | `claude -w` or `claude --worktree <name>` |
| choose the session's model, effort level and permission mode | `--model <model>`, `--effort <level>`, `--permission-mode <mode>` |
| the server's MCP server, and nothing else | `--mcp-config <file>` and `--strict-mcp-config` |
| open a background agent | `claude attach <id>` |
| a headless run | `claude -p <prompt>` with `--tools ""` to run no tools |

With `--session-id` the transcript is `<uuid>.jsonl`, in the directory any
new session's is and, as ever, only once a prompt was submitted. It goes with
`-w` too, and with `--resume <id> --fork-session`, where it names the fork: the
file of that name appears beside the original's, which is left as it was.
It is refused, with an error and nothing written, beside `--continue` or
`--resume` alone, and for an id that has a transcript already, whether or not its
session still runs. (All of this confirmed on 2.1.357, the naming also on
2.1.358, there inside a sandbox.) A release without the flag does not name it in
`claude --help`, which is where a server can look before it types it.

The id is the one the session starts with, not one it is sure to keep. A
`/clear` moves the CLI to a new id, whose file it writes at once, and a
`/resume` to the id of the conversation picked, whose file it appends to. Done
before anything was prompted, either leaves no file under the id of the launch,
then or later. (Seen on 2.1.358.)

A headless `-p` run does not ask for folder trust; Collins runs its title
and icon generation that way, from a scratch directory of its own, so that
those runs never list as sessions. An id the background daemon still lists
(a finished agent's included) cannot be opened with `--resume`, which the
daemon refuses: such a session is opened with `attach`.

### K. `claude agents --json`

*Confirmed on 2.1.316.*

`claude agents --json` prints a JSON array of the sessions the CLI's
daemon knows and exits; it needs no terminal, but it puts a terminal it is
given into raw mode, so a server runs it with its standard input closed.
Each element has `kind`, `sessionId`, `cwd`, `pid`, `startedAt` (epoch
milliseconds), `name` and `status` (`idle` or `busy`). On 2.1.316 the
array lists interactive sessions too (`kind: "interactive"`); a background
agent's element (`kind: "background"`) also carries an `id`, which is what
`attach` takes (an element on earlier versions carried a `state` too, not
seen on 2.1.316). `--all` includes completed ones. A background agent is
a child of the daemon's `claude bg-pty-host`, not of any pty, and a pty
in which `claude attach` was typed holds that process alone, childless
(seen on 2.1.226): a reading of such a pty's process table sees the
attach and never the agent, so `agent_running` is true by its name and
`agent_cwd` is the directory the attach was typed in. The listing is how a
server tells a session that has become a background agent from one that
has not, and, apart from the agent's spinner, the only busy reading a
server has for one, since the daemon scrubs its agents' environment and
they report no progress.

### L. Folder trust

*Confirmed on 2.1.316.*

The CLI asks `Quick safety check: Is this a project you created or one you trust?`
before its first interactive session in a directory, and records the answer in
`~/.claude.json` under `projects`, keyed by the directory's absolute path,
as `hasTrustDialogAccepted: true`. The answer is inherited by
subdirectories: a session in a directory with a trusted ancestor is not
asked. A `-w` launch checks the worktree's exact directory. Collins writes
that one key, in the same form, before a launch the person confirmed, and
nothing else into the file; a server either does the same or lets the CLI
ask (the dialog is on the pty, and `takes_prompt` is false while it
shows).

### M. The model and effort defaults in `settings.json`

*Confirmed on 2.1.316.*

`~/.claude/settings.json` holds the person's default model as the top-level
`model` key and the default effort per model under
`modelSettings.<model id>.effortLevel`; a top-level `effortLevel` key also
exists in older files and is not what the CLI reads for a model that has
an entry. A `managed-settings.json` under the system's configuration
directory, when present, overrides them. These are the defaults a client
shows for a *new* session (`models.defaults`); they are never a session's
`model` or `effort`, which come from its transcript.
