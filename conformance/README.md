<!--
SPDX-License-Identifier: MIT
Copyright (c) 2026 episode6, Inc.
-->

# The conformance kit

A client that holds a server of the Collins service API to its published
specification: [the service API](../docs/api/index.md), its
[message reference](../docs/api/messages.md), [the terminal
contract](../docs/api/terminal.md) and the [session facts](../docs/api/sessions.md)
page. Run it against `collins-service` or against a server written from those
pages, and it says, check by check, what the server does as the pages say and
what it does not.

Everything here is MIT (see [LICENSE](LICENSE)), like the pages and unlike the
rest of Collins. It is Python 3.12 or newer and the standard library alone; it
imports `collins/api/protocol.py` (the MIT message table) by path and nothing
else of Collins, so it can be copied out of the repository with that one file
beside it as `conformance/protocol.py` (or named by `CONFORMANCE_PROTOCOL` in
the environment). Nothing in it reads Collins' service.

## Running it

```bash
python3 -m conformance <socket path> [options]
```

The socket is the one `collins-service --print-socket` prints, or a server's
own. **Run it against a server that holds nothing of value**: the kit spawns
sessions and shells of its own, writes files in its scratch directory and
under its sessions' directories, posts and removes a notification, uploads
one file, has the server move the transcript of one session of its own to the trash, and reads and writes state (`names`, `favorites`, `archived` for
its own session; a `settings` entry written back to its own value, and
`reach_exec` off and on again). It names
no pty but its own and sends a server that lists `internal` or `debug`
nothing of theirs; still, a person's sessions on the same server see its
rows come and go, so a scratch service is the place for it
(`scripts/run_conformance.py` in the Collins repository makes one). The kit runs on the server's machine: the fake claude it points the
server at is a file the server runs, the scratch directory it makes is one the
server writes in, and the repository it makes for the `git` family is read by
the server. Over an ssh forward, pass `--fake-claude` and `--scratch` as paths
on the server's machine and copy the fake there first.

| Option | What it does |
| --- | --- |
| `--level N` | The highest level to check, 0 to 2 (default 2). |
| `--family F` | Check only this family (repeatable); the default is every family the server lists in its hello. |
| `--skip-family F` | Leave a family out (repeatable). `sandbox` needs bubblewrap. |
| `--fake-claude PATH` | The fake claude, as a path on the server's machine (default: `conformance/fake_claude.py`). |
| `--scratch DIR` | A directory the kit may write in (default: a temporary one, removed at the end). |
| `--replay` | Also write every recorded Claude Code stream under `data/streams/` into a fake session, mark by mark, and compare the server's capture and `takes_prompt` with VTE's reading. |
| `--vte-bytes` | Fail a query the server answers in another terminal's voice. Without it such an answer is a note: the terminal contract says a server should answer with VTE 0.84.0's bytes and is conformant at the wire otherwise; Collins' own CI passes it, since Collins promises those bytes. |
| `--collins-client` | Fail the client reach group when a session has no `collins-client` on its `PATH`. Without it the checks that need a program to ask with are skipped there: the page leaves the way of asking to the server. Collins' own runs pass it, since Collins puts the program there. |
| `--require-cap CAP` | Fail when the server's hello does not list CAP (repeatable). What a server leaves out of `caps` is otherwise skipped, which is right for a server that chose to and hides one that stopped by mistake. Collins' own runs require `shells-kept`, `reach`, `reach-shell`, and `reach-exec` on Linux 6.5 and newer. |
| `--spawn-budget SECONDS` | How long the fake's box may take to take a prompt after the spawn (default 5). The fake's own budget, not a property of the pages. |
| `--with-gh` | Run the `prs` checks that call `gh`: a fetch and a detail of a real pull request of the Collins repository, over the network, holding only that they are answered. |
| `--only TEXT` | Run only the groups whose name holds TEXT: `level 0`, `terminal`, `sessions`, `level 2`, `families`, `client reach`. |
| `--json FILE` | Write the results as JSON too. |
| `-v` | Group headings and a traceback on a crash. |

Every check ends `pass`, `fail` (with what was seen against what was expected)
or `skip` (with the reason). A table closes the run, and the exit status is 1
when any check failed. A `pass` may carry a note: a SHOULD the server did not
meet, a measurement, a word the kit wants on the record.

**The fake claude.** The Level 1 checks need the server to run a Claude Code
session, so they point it at `fake_claude.py`: a stand-in that draws the input
box and writes the transcript as the appendix of the sessions page describes,
reports progress with OSC 9;4 under the two environment variables, and takes
the kit's prompts as the scenarios to play (a quiet mid-turn, a clear with
output going on, leaving mid-turn, a session tool called through the MCP
server that the server under test names with `--mcp-config`). Install it as
the `claude` the server finds: for `collins-service`, a copy named `claude` in a directory the
`claude_cli_path` setting names, first on the service's `PATH`
(`scripts/run_conformance.py` in the Collins repository does this for a
checkout's service). The real Claude Code is never started, and no token is
spent.

## What each level proves

**Level 0, the wire.** The hello and the protocol window; `sequence` before
hello; `unknown` for a made-up type; `invalid` on a bound and on an event sent
with an id; the two channels and a reconnect taking a `client_id` over; the
snapshot's events before the `subscribe` reply with the counts matching; the
required fields of `service.status`; the local proof refused with wrong bytes
and accepted with the right ones; every request type answered, and a type of
an unlisted family answered `unknown`; the WebSocket keepalives across 25 s of
idleness; a 1.5 MiB `fs.write` chunked out and the `fs.read` chunked back,
where `files` is claimed. A server that passes Level 0 shows the Collins
window a connected, empty sidebar.

What it does not prove: that the server does anything with a session.

**Level 1, the terminal.** With a probe inside a pty of the server's (a
`shells` pty, or the fake's `probe` prompt): the spawn environment; the grid;
every query of the terminal contract's tables, answered with VTE 0.84.0's
bytes (the DECRQM table and the palette in `data/`), stripped, or passed
through to the attached client unchanged; the tokenizer's cuts; an attach's
redraw frames and `modes`; the active client, resize and focus; `paint`; an
input frame written without an attach; `pty.info`; and the screen model of
record, every published scenario painted into the pty with the server's
`pty.capture` and cursor report held to what VTE showed for the same bytes.

What it does not prove: that the redraw reproduces the screen on a real
terminal. The kit has no terminal; it compares the model's text, which is what
the session facts are read from, and leaves the byte-level comparison to the
implementer's own terminal.

**Level 1, the sessions.** Against the fake: `takes_prompt` within 5 s of the
spawn and false while the box holds text; a prompt that lands; `busy` within
3 s and down within 10 s of the turn's end; one `finished` per turn, through
the idle repaints after it; `unread` on the row and `store.flags` clearing it;
the transcript's model, effort and permission mode; the id bound within 10 s of
the first record, and of two new sessions in one directory never to one file nor
to an older one (whether each has the file its own CLI wrote is a note: the page
does not require it), and of a fork, once it is prompted, its own and never that
of the session it was forked from; a second attach's snapshot holding the series' word; a
`switch` reflected within a turn; the two roads a fall of `busy` takes (a quiet
under a second ends nothing; the agent's clear ends the turn while its output
goes on, and a rise after that fall is no failure); `busy` down within 10 s of
the agent leaving mid-turn; `close {exit}` and `pty-exited`. With `--replay`,
the recorded streams of Claude Code 2.1.288 written into a fake session, the
capture and `takes_prompt` against VTE's reading.

What it does not prove: anything about the real Claude Code. The fake draws
what the appendix describes; a release of the CLI that draws otherwise is the
appendix's to catch, not the kit's.

**Level 2, the store.** A rename and its `names` entry, a favorite, a lookup, an
archive with `put-away` and `store.page-archived`, an archive of a running
session and a trash of one, each ending its pty, a posted notification and
`seen`, folder trust, the transcript's tail and export, a refresh.

**The families.** One short check each: `git` (a scratch repository, `git.info`,
a builder, a builder the server lacks refused `unknown`, an argument of the
wrong type `invalid`), `files` (read, write, `stale`,
list, `fs.stat`'s `empty` of a folder with and without an entry, the chunked
round trip under a session's directory, and a file outside every root read
and watched by a client that has not proved local, its write refused), `prs` (a session's
list written with `pr.set`, with and without `base`; with `--with-gh` a fetch
and a detail too), `sandbox` (a clean refusal of what does not exist), `tools`
(the blob and upload endpoints, and which client a tool call reaches: the
one attached to the session, none once it has detached, or for
`open_in_browser` another subscribed one then), `jobs` (an unknown kind is `invalid`), `usage`
(`models.defaults`), `background` (answered, and `agent.check` and `agent.stop` where no
agent runs), `shells` (a shell pty, `clear`,
`panel.key`; and for a server that lists `shells-kept`, that a session's shell
outlives a detach, its client's connection and an agent that leaves by itself,
is typed into by another client, is the session's again after a resume, and
ends with a session that a client closes, archives or trashes; `panel.list`'s
order, entries and refusals; the ordinals the server settles; and, told to a
client attached to nothing, `unseen_command` true while a command runs in a
shell with nobody attached to the session, and false at an attach to the shell
or to the agent, at the command's end and at the shell's), `composer` (a cut, a draft restored, a send), `env` (a session's
variables round trip, what is dropped, a setting refused for one bad line, and
what two terminals of the session find), `web`
(`web.status`'s shape, and that its parts agree; `web.pair`'s refusal with
nothing listening, or its reply's shape and that the code, the address and the
QR code agree in what can be told; `web.revoke` of no device, and
`web.renew-cert` with the pages switched off, refused; the kit switches nothing
on, uses no code up, unpairs nobody and renews nothing). `internal` and
`debug` are Collins' own and are skipped.

**Client reach.** The `reach` family has a group of its own, against the
Client reach section of the sessions page, with two clients of the kit's on
one fake session. For every server that lists `reach`: the reach channel's
hello, what it refuses and what it drops; the `reach` event, complete at the
attach; an offer granting, replaced, withdrawn, unreadable, sent on another
connection, standing through a detach and with no attach at all, forgotten
with the primary; the subnets discarded; the serving client of each kind; a panel shell without reach;
for a server that lists `reach-shell`, a shell asked for in the network of a
session that has none, or of no session, refused with no pty made;
`reach.restart`'s refusals, and a restart that goes through; a `spawn {reach: true}`
the server cannot do.

Where it lists `reach-exec`, a command's stream too. A program inside the
session runs `collins-client`, the way of asking the page describes for
Collins, and the kit is the client that serves: it reads the ask, sends
output and an exit status of its own choosing and **runs nothing**. Held so:
the ask and whom it goes to, the bytes each way with their offsets and last
frames, both windows and the credit, the exit status and the output before
it, refusals and a late answer, every end of rule 9, the bound on commands,
the batched counts, the session a shell belongs to, and `reach_exec`
switched off. A server without `reach-exec` (Collins on a kernel older than
Linux 6.5, or with commands switched off) gets these skipped, unless
`--require-cap reach-exec` says it should have listed it. The command longer
than a frame is skipped where the server's machine starts no program with that
many bytes of arguments (a small `ulimit -s`): the server was never asked.

Where `service.status`'s `reach` is `available`, connections too, on a session
launched able to route. A program of the session's connects to addresses set
aside for documentation (RFC 5737) and the kit, which **dials nothing**,
answers the ask. Held so: the way to `ready: true`, by a spawn and by a
restart; that a connection is asked of the serving client alone, by its address
and port and only inside that client's networks; the bytes each way, and a
frame with flag `0x01` discarded; each side ending its own direction first; an
offer with fewer networks ending the connections outside them and no other; the
bound on all streams, commands among them; that a program whose connection was
refused or cut reads a reset, and that one which had ended its own direction is
not left waiting (it may read an end, and a note says which), nor one that had
read the client's end and goes on sending, whose writes fail; and that a session restarted
`ready: false` asks for no connection. For a server that lists `reach-shell`, a
shell in the network of a session restarted into one: refused while nobody lends
the session a network, then `joined` in every reply and entry that says so, a
connection of its program asked of the session's client, the shell no other
session's whatever its `spawn` or a `panel.key` names, and `ended`, at its
prompt and for good, once the session has restarted. A server that is not
`available` (its machine makes no network namespace, as in most containers) has
these skipped, one by one, with the server's own reason.

What it does not prove: how soon an offer is in force, for which the page gives
no bound (the kit tries again for up to 5 s and says how often it had to); the
`parent` of a session that another one
started, which the page gives no way to ask for; and rule 12, the client's duty,
which binds the kit here and which no server can be tested for.

## The data

| File | What it is | Where it comes from |
| --- | --- | --- |
| `data/queries.json` | The three tables of the terminal contract in the page's notation. | Written from the page; `tests/test_conformance_data.py` in the Collins repository holds it to the page. |
| `data/decrqm-modes.json` | VTE 0.84.0's DECRQM answer for every mode in its default state. | Measured by `scripts/check_conformance_data.py --write` in the Collins repository (and re-checked by it). |
| `data/vte-palette.json` | VTE's default 256-colour palette as OSC 4 reports it. | The same script. |
| `data/screens/*.json` | Each published synthetic scenario: its bytes, and the capture text and cursor VTE showed. | `scripts/check_termscreen_parity.py --write`, from the goldens under `tests/fixtures/streams/`. |
| `data/streams/` | The recorded Claude Code streams with their marks and goldens, for `--replay`. | Copied by the same script. |

The kit's own tests: `python3 -m unittest discover -s conformance/tests -t .`
from the repository root.

## Reading a failure

A fail names what the kit saw and what the page it tests says, so the first
question is which of the two is wrong. A server that differs from the page
where the page says MUST has a bug; where the page says SHOULD, the kit notes
it and passes; where the page is silent, the kit does not check. A check the
kit cannot make from outside (a `direction` refusal, which no frame a client
sends can draw; a redraw fed to a terminal) is recorded in the check's own
words rather than tested. Collins runs the kit against its own service in CI
(the `conformance` job), so a fail against `collins-service` on `main` is a
finding about the service or the pages, and worth reporting.
