# SPDX-License-Identifier: MIT
# Copyright (c) 2026 episode6, Inc.
#
# Part of the conformance kit for the Collins service API (conformance/),
# licensed MIT like the specification it tests (see conformance/LICENSE),
# unlike the rest of Collins. Standard library only.
"""The families: one short check per family the server claims.

`git`: `git.info` and a builder on a scratch repository. `files`: a read,
a write, a `stale` write, `fs.stat`'s `empty` of a folder with an entry
and of one without, the chunked round trip under a session's
directory, and a client that has not proved local reading and watching a
file outside every root while its write there is refused. `prs`: a list
written with `pr.set`, with and without `base` (a session id of the kit's
own, no GitHub CLI needed), and a fetch and a detail of a real pull request,
skipped unless `--with-gh`. `sandbox`: a clean refusal of what does not
exist. `tools`: the blob and upload endpoints, and which client a tool call
of the fake's reaches: the one attached to the session and never another
that is only subscribed, nobody once it has detached, or for
`open_in_browser` a subscribed client then. `jobs`: an
unknown kind is `invalid`. `usage`: `models.defaults`. `background`:
`store.forward` answered, and the two jobs about an agent where none
runs. `shells`: a shell pty, `clear`, `panel.key`; and where the server lists
`shells-kept`, how long a session's shell lives (a detach, a dropped connection
and an agent that leaves by itself end none; a client's close of the agent and
the session put away do), `panel.list`, the ordinals, and the row's word that a
command runs in a shell of a session no client shows.
`composer`: the cut and the draft's restore on the fake's box. `env`: a
session's variables round trip, the lines that are dropped, a setting with
a bad line, and what two terminals of the session find. `web`:
`web.status`'s shape, and that its parts agree, and `web.pair`. `internal`
and `debug` are Collins' own and are not checked.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time

from .. import client as apiclient
from .. import ws
from ..reporter import CheckFailed, CheckSkipped
from ..runner import COLS, ROWS, TERM, Run
from .level0 import chunk_round_trip, prove_local
from .level2 import a_running_session
from .sessions import pty_ended, spawn_session

CLEAN_REFUSALS = {"refused", "gone", "invalid", "failed", "stale"}


def clean_refusal(reply: apiclient.Reply, what: str) -> None:
    if reply.ok:
        return
    if reply.error == "unknown":
        raise CheckFailed(f"{what}: refused `unknown` by a server that lists the family")
    if reply.error not in CLEAN_REFUSALS or not reply.msgid:
        raise CheckFailed(f"{what}: {reply.describe()}")


def check_git(run: Run, client: apiclient.Client, notes: list[str]) -> None:
    run.need("git")
    repo = os.path.join(run.options.scratch, "repo")
    os.makedirs(repo, exist_ok=True)
    try:
        subprocess.run(["git", "init", "-q", "-b", "main", repo], check=True, capture_output=True, timeout=30)
        env = dict(os.environ, GIT_AUTHOR_NAME="kit", GIT_AUTHOR_EMAIL="kit@example.invalid",
                   GIT_COMMITTER_NAME="kit", GIT_COMMITTER_EMAIL="kit@example.invalid")  # fmt: skip
        with open(os.path.join(repo, "README"), "w", encoding="utf-8") as handle:
            handle.write("kit\n")
        subprocess.run(
            ["git", "-C", repo, "add", "README"], check=True, capture_output=True, timeout=30, env=env
        )
        subprocess.run(
            ["git", "-C", repo, "commit", "-q", "-m", "kit"],
            check=True,
            capture_output=True,
            timeout=30,
            env=env,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise CheckSkipped(f"no git on the kit's machine to make a repository with: {error}") from error
    reply = client.call("git.info", cwd=repo, changes=True)
    if not reply.ok:
        raise CheckFailed(f"git.info: {reply.describe()}")
    if reply.get("root") != repo or reply.get("branch") != "main":
        raise CheckFailed(f"git.info answered root {reply.get('root')!r}, branch {reply.get('branch')!r}")
    reply = client.call("git.info", cwd=run.options.scratch)
    if not reply.ok or reply.get("root") is not None:
        raise CheckFailed(f"git.info outside any repository: {reply.describe()}")
    reply = client.call("git.run", cwd=repo, builder="head_abbrev_argv", args={}, timeout=30)
    if not reply.ok or reply.get("status") != 0 or not (reply.get("stdout") or "").strip():
        raise CheckFailed(f"git.run head_abbrev_argv: {reply.describe()}")
    reply = client.call("git.run", cwd=repo, builder="kit_no_such_builder", args={})
    if reply.ok or reply.error != "unknown":
        raise CheckFailed(
            f"git.run with a builder name the server has no builder for: {reply.describe()}, "
            "expected `unknown` (a named operation a known type selects that the server does not know)"
        )
    reply = client.call(
        "git.run", cwd=repo, builder="log_argv", args={"range_args": ["HEAD"], "limit": "ten"}
    )
    if reply.ok or reply.error != "invalid":
        raise CheckFailed(
            f"git.run with an argument of the wrong type: {reply.describe()}, expected `invalid`"
        )
    resource = "/api/blob?kind=git&repo=" + repo + "&ref=HEAD&path=README"
    status, _, body = ws.http_request(run.options.sock, "GET", resource,
                                      headers={"Collins-Client": client.client_id})  # fmt: skip
    notes.append(f"GET /api/blob?kind=git answered {status}")


def check_files(run: Run, client: apiclient.Client, notes: list[str]) -> None:
    run.need("files")
    directory = run.cwd  # a session's directory: a root the server knows
    reply = client.call("fs.stat", path=directory)
    if not reply.ok or reply.get("kind") != "dir":
        raise CheckFailed(f"fs.stat of the session's directory: {reply.describe()}")
    reply = client.call("fs.stat", path=os.path.join(directory, "kit-missing"))
    if not reply.ok or reply.get("kind") != "missing":
        raise CheckFailed(f"fs.stat of a missing path: {reply.describe()}")
    path = os.path.join(directory, "kit.txt")
    reply = client.call("fs.write", path=path, text="one\n", expect_mtime=None)
    if not reply.ok:
        raise CheckFailed(f"fs.write of a new file: {reply.describe()}")
    mtime = reply["mtime"]
    read = client.call("fs.read", path=path)
    if (
        not read.ok
        or read.get("text") != "one\n"
        or read.get("mtime") != mtime
        or read.get("binary") is not False
    ):
        raise CheckFailed(f"fs.read after the write: {read.describe()}")
    time.sleep(0.05)  # past the file system's timestamp granularity, so the mtime moves
    reply = client.call("fs.write", path=path, text="two\n", expect_mtime=mtime)
    if not reply.ok:
        raise CheckFailed(f"fs.write with the mtime the read answered: {reply.describe()}")
    if reply["mtime"] == mtime:
        notes.append(
            "two writes 50 ms apart share an mtime on this file system: the `stale` case is not checked"
        )
    else:
        stale = client.call("fs.write", path=path, text="three\n", expect_mtime=mtime)
        if stale.ok or stale.error != "stale":
            raise CheckFailed(f"fs.write with a moved mtime: {stale.describe()}, expected `stale`")
        read = client.call("fs.read", path=path)
        if read.get("text") != "two\n":
            raise CheckFailed("a `stale` write changed the file")
    reply = client.call("fs.list", path=directory, hidden=False, root=directory)
    if not reply.ok or not any(e.get("name") == "kit.txt" for e in reply.get("entries", [])):
        raise CheckFailed(f"fs.list of the directory: {reply.describe()}")
    check_stat_empty(client, directory, notes)
    reply = client.call("fs.list", path=os.path.join(directory, "kit-missing"), hidden=False, root=directory)
    if reply.ok or reply.error != "gone" or reply.msgid != run.p.FOLDER_GONE_MSGID:
        raise CheckFailed(
            f"fs.list of a missing folder: {reply.describe()}, expected `gone` with the matched sentence"
        )
    chunk_round_trip(client, os.path.join(directory, "kit-chunked.txt"))
    notes.append(
        "the chunked round trip under the session's directory" + (" (local)" if client.local_proved else "")
    )
    check_read_outside_roots(run, directory, notes)


def check_read_outside_roots(run: Run, directory: str, notes: list[str]) -> None:
    """The API page, under The local proof: `fs.read` and an `fs.watch` of
    `kind: file` read and follow any regular file for every client, while
    a write outside the roots the server knows is refused `refused` to a
    client that has not proved local. The file is made beside the kit in
    a fresh temporary folder, so the check needs the kit on the server's
    machine: a server that answers `gone` for it is on another, and the
    check is noted, not failed."""
    folder = tempfile.mkdtemp(prefix="collins-kit-outside-")
    try:
        real = os.path.realpath(folder)
        if real == os.path.realpath(directory) or real.startswith(os.path.realpath(directory) + os.sep):
            notes.append("the temporary folder is under the session's directory: no read outside the roots")
            return
        path = os.path.join(folder, "outside.txt")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("outside\n")
        remote = run.client("conformance-files-remote")  # sends no proof
        # `fs.stat` says whether a path is inside a root the server knows, for
        # any client: a server with a broad root (a session in `/tmp`, `/`)
        # holds the temporary folder too, and has no outside to check here.
        where = remote.call("fs.stat", path=path)
        if where.ok and where.get("kind") == "missing":
            notes.append("the server does not see the kit's temporary folder: no read outside the roots")
            remote.close()
            return
        if not where.ok or where.get("inside") is not False:
            notes.append("the kit's temporary folder is inside a root the server knows: no read outside them")
            remote.close()
            return
        read = remote.call("fs.read", path=path)
        if not read.ok or read.get("text") != "outside\n":
            raise CheckFailed(f"fs.read of a file outside every root, not local: {read.describe()}")
        watch = remote.call("fs.watch", path=path, kind="file", handle="kit-outside")
        if not watch.ok:
            raise CheckFailed(f"fs.watch of a file outside every root, not local: {watch.describe()}")
        remote.call("fs.unwatch", handle="kit-outside")
        write = remote.call("fs.write", path=path, text="changed\n", expect_mtime=None)
        if write.ok or write.error != "refused":
            raise CheckFailed(
                f"fs.write of a file outside every root, not local: {write.describe()}, expected `refused`"
            )
        with open(path, encoding="utf-8") as handle:
            if handle.read() != "outside\n":
                raise CheckFailed("a refused write outside the roots changed the file")
        notes.append("a file outside the roots read and watched, its write refused (not local)")
        remote.close()
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def check_stat_empty(client: apiclient.Client, directory: str, notes: list[str]) -> None:
    """`fs.stat`'s `empty` (the API page, under The local proof), asked
    with `check_empty`: false for a folder that holds an entry (the
    directory, which holds kit.txt now), true for one that holds none,
    absent for a file, for nothing at all, and when not asked. A server may
    leave `empty` out altogether (one that predates it): noted, not
    failed."""
    full = client.call("fs.stat", path=directory, check_empty=True)
    if not full.ok:
        raise CheckFailed(f"fs.stat of the directory: {full.describe()}")
    if "empty" not in full.fields:
        notes.append("fs.stat answers no `empty`: a server that predates it")
        return
    if full.get("empty") is not False:
        raise CheckFailed(f"fs.stat of a folder holding kit.txt: {full.describe()}, expected `empty: false`")
    folder = os.path.join(directory, "kit-empty")
    made = client.call("fs.mkdir", path=folder, root=directory)
    if not made.ok:
        raise CheckFailed(f"fs.mkdir of an empty folder: {made.describe()}")
    reply = client.call("fs.stat", path=folder, check_empty=True)
    if not reply.ok or reply.get("empty") is not True:
        raise CheckFailed(f"fs.stat of an empty folder: {reply.describe()}, expected `empty: true`")
    hidden = os.path.join(folder, ".kit-hidden")
    if not client.call("fs.write", path=hidden, text="", expect_mtime=None).ok:
        raise CheckFailed("fs.write of a dotted file in the empty folder")
    reply = client.call("fs.stat", path=folder, check_empty=True)
    if not reply.ok or reply.get("empty") is not False:
        raise CheckFailed(
            f"fs.stat of a folder holding only a dotted file: {reply.describe()}, expected `empty: false`"
        )
    unasked = client.call("fs.stat", path=folder)
    if not unasked.ok or "empty" in unasked.fields:
        raise CheckFailed(
            f"fs.stat of a folder without check_empty: {unasked.describe()}, expected no `empty`"
        )
    for path, what in ((hidden, "a file"), (os.path.join(directory, "kit-missing"), "a missing path")):
        reply = client.call("fs.stat", path=path, check_empty=True)
        if not reply.ok or "empty" in reply.fields:
            raise CheckFailed(f"fs.stat of {what}: {reply.describe()}, expected no `empty`")


def check_prs(run: Run, client: apiclient.Client, notes: list[str]) -> None:
    run.need("prs")
    if not run.options.with_gh:
        raise CheckSkipped("--with-gh not given (the checks need the GitHub CLI and the network)")
    # A real pull request of the Collins repository, the kit's own: the check
    # reaches GitHub through the server's `gh`, and holds only that the
    # requests are answered, not what the PR looks like.
    reply = client.call("pr.fetch", urls=["https://github.com/episode6/collins/pull/1"], timeout=60)
    if not reply.ok:
        raise CheckFailed(f"pr.fetch: {reply.describe()}")
    reply = client.call("pr.detail", url="https://github.com/episode6/collins/pull/1", timeout=60)
    clean_refusal(reply, "pr.detail")


def check_pr_lists(run: Run, client: apiclient.Client, notes: list[str]) -> None:
    """`pr.set` as docs/api/index.md (A client's life) has it: what a write
    replaces, and what one with a `base` keeps and leaves out."""
    run.need("prs")
    session = "kit-pr-base"

    def url(number: int) -> str:
        return f"https://example.invalid/kit/repo/pull/{number}"

    def write(numbers: list[int], base: list[int] | None = None) -> int:
        """One `pr.set`; the index its events start at."""
        fields: dict = {"session": session, "prs": [{"number": n, "url": url(n)} for n in numbers]}
        if base is not None:
            fields["base"] = [url(n) for n in base]
        since = len(client.events)
        reply = client.call("pr.set", **fields)
        if not reply.ok:
            raise CheckFailed(f"pr.set of {numbers} with base {base}: {reply.describe()}")
        return since

    def expect(what: str, since: int, numbers: list[int], attached: list[int]) -> None:
        event = client.wait_for(lambda e: e.type == "pr" and e.get("session") == session, 5.0, since)
        if event is None:
            raise CheckFailed(f"{what}: no `pr` event within 5 s")
        got = [record.get("url") for record in event.get("prs")]
        if got != [url(n) for n in numbers]:
            raise CheckFailed(f"{what}: the `pr` event lists {got}, expected pull requests {numbers}")
        news = event.get("attached") or []
        if news != [url(n) for n in attached]:
            raise CheckFailed(f"{what}: `attached` is {news}, expected pull requests {attached}")

    try:
        expect("a first list", write([1, 2]), [1, 2], [1, 2])
        expect("a write without `base` replaces", write([1, 3]), [1, 3], [3])
        # 3 is on the list and not in the base: it joined behind the writer's back.
        expect("a write whose `base` lacks a saved one", write([1, 4], base=[1]), [1, 4, 3], [4])
        expect("a write that drops one of its `base`", write([4, 3], base=[1, 4, 3]), [4, 3], [])
        expect("an empty `base` only adds", write([5], base=[]), [5, 4, 3], [5])
        expect("an empty list", write([]), [], [])
        write([5, 4], base=[5, 4, 3])  # the list left behind the writer's back
        other = run.client("conformance-prs")
        try:
            _reply, snapshot = other.subscribe()
        finally:
            other.close()
        back = [e.get("prs") for e in snapshot if e.type == "pr" and e.get("session") == session]
        if any(back):
            raise CheckFailed(f"a write whose `base` had left the list brought it back: {back}")
    finally:
        client.call("pr.set", session=session, prs=[])  # a refusal here would hide the failure above


def check_sandbox(run: Run, client: apiclient.Client, notes: list[str]) -> None:
    run.need("sandbox")
    status = client.call("service.status")
    reason = status.get("sandbox")
    notes.append("sandbox available" if reason == "" else f"sandbox unavailable: {reason!r}")
    for name, fields in (
        ("sandbox.grants", {"box": "kit-no-such-box"}),
        ("sandbox.plan", {"box": "kit-no-such-box"}),
    ):
        reply = client.call(name, **fields)
        if reply.ok:
            continue
        clean_refusal(reply, name)
    reply = client.call("sandbox.allow", box="kit-no-such-box", scope="session", path="/")
    clean_refusal(reply, "sandbox.allow")


def check_tools(run: Run, client: apiclient.Client, notes: list[str]) -> None:
    run.need("tools")
    headers = {"Collins-Client": client.client_id}
    status, _, _ = ws.http_request(
        run.options.sock, "GET", "/api/blob?kind=kit-no-such-kind", headers=headers
    )
    if status != 404:
        raise CheckFailed(f"GET /api/blob of an unknown kind answered {status}, not 404")
    body = b"the kit's upload\n"
    status, _, data = ws.http_request(
        run.options.sock, "PUT", "/api/upload?name=kit.txt", body=body,
        headers={**headers, "Content-Length": str(len(body)), "Content-Type": "text/plain"},
    )  # fmt: skip
    if status != 200:
        raise CheckFailed(f"PUT /api/upload answered {status}: {data[:200]!r}")
    try:
        answer = json.loads(data)
    except ValueError as error:
        raise CheckFailed(f"the upload's answer is not JSON: {data[:100]!r}") from error
    if (
        not isinstance(answer, dict)
        or not isinstance(answer.get("path"), str)
        or not answer["path"].startswith("/")
    ):
        raise CheckFailed(f"the upload's answer names no path: {answer!r}")
    reply = client.call("diff.set-notes", session="kit-no-such-session", notes=[], highlights=[])
    clean_refusal(reply, "diff.set-notes")
    client.send_event("tool-reply", call="kit-no-such-call", ok=False, text="not here")
    client.pump(0.5)
    status = client.call("service.status")
    if not status.ok:
        raise CheckFailed("the connection after a tool-reply for an unknown call")


TOOL_ANSWER_S = 16.0  # the 14 s a call may wait for its client, and the way back


def check_tool_recipient(run: Run, client: apiclient.Client, notes: list[str]) -> None:
    """index.md, "Which client a tool call goes to"."""
    run.need("tools")
    if not os.path.isfile(run.options.fake_claude):
        raise CheckSkipped("no fake claude")
    # Subscribed after the first and attached to nothing: the window that is
    # open on something else.
    other = run.client("conformance-tools-other")
    other.subscribe()
    clients = {"attached": client, "other": other}
    heard: list[tuple[str, apiclient.Event]] = []

    def listen(who: str, one: apiclient.Client):
        def on_event(event: apiclient.Event) -> None:
            if event.type == "tool":
                heard.append((who, event))
                one.send_event("tool-reply", call=event["call"], ok=True, text=f"kit-answer-{who}")

        one.listeners.append(on_event)
        return on_event

    listeners = {who: listen(who, one) for who, one in clients.items()}
    s = spawn_session(run, client, notes)

    def tool(tag: str, name: str, arguments: dict) -> tuple[str, str]:
        """The fake calls *name*; the (verdict, text) it printed. Read off
        the capture, which needs no attach."""
        heard.clear()
        reply = client.call("prompt", pty=s.pty, text=f"tool {tag} {name} {json.dumps(arguments)}")
        if not reply.ok:
            raise CheckFailed(f"prompt: {reply.describe()}")
        opening = f">> fake-claude tool {tag} "
        deadline = time.monotonic() + TOOL_ANSWER_S
        while time.monotonic() < deadline:
            other.pump(0.05)
            client.pump(0.05)
            for line in s.capture().splitlines():
                if line.startswith(opening):
                    verdict, _, text = line[len(opening) :].partition(": ")
                    if verdict == "missing":
                        raise CheckSkipped(f"the server offers its agents no `{name}`")
                    return verdict, text
        raise CheckFailed(f"the agent had no answer to `{name}` within {TOOL_ANSWER_S:g} s")

    def reached() -> list[tuple[str, str]]:
        return [(who, event.get("name")) for who, event in heard]

    try:
        if not client.wait_until(lambda: s.facts().get("takes_prompt") is True, 15.0):
            raise CheckFailed("the fake's box never came up")
        for name, arguments in (
            ("show_diff", {"what": "unstaged"}),
            ("open_in_editor", {"path": "kit.txt"}),
            ("open_in_browser", {"url": "https://example.com/"}),
        ):
            answer = tool(f"attached-{name}", name, arguments)
            if reached() != [("attached", name)]:
                raise CheckFailed(
                    f"`{name}` with one client attached and another only subscribed reached {reached()}, "
                    "not the attached one alone"
                )
            if answer != ("ok", "kit-answer-attached"):
                raise CheckFailed(f"the agent did not hear the client's `tool-reply` to `{name}`: {answer}")
            handle = heard[0][1].get("handle")
            if handle is not None and handle != s.handle:
                raise CheckFailed(f"the `tool` event's handle {handle!r} is not the session's {s.handle!r}")
        reply = client.call("detach", pty=s.pty)
        if not reply.ok:
            raise CheckFailed(f"detach: {reply.describe()}")
        answer = tool("detached", "open_in_editor", {"path": "kit.txt"})
        if heard:
            raise CheckFailed(
                f"`open_in_editor` of a session no client is attached to reached {reached()}; "
                "the server answers it itself"
            )
        notes.append(f"with nobody attached the agent is told: {answer[1]}")
        answer = tool("browser", "open_in_browser", {"url": "https://example.com/"})
        if len(heard) != 1:
            raise CheckFailed(
                f"`open_in_browser` with nobody attached reached {reached()}, not one subscribed client"
            )
        if answer != ("ok", f"kit-answer-{heard[0][0]}"):
            raise CheckFailed(f"the agent did not hear the client's answer to `open_in_browser`: {answer}")
    finally:
        client.call("close", pty=s.pty, mode="kill")
        for who, one in clients.items():
            one.listeners.remove(listeners[who])
        other.close()


def check_jobs(run: Run, client: apiclient.Client, notes: list[str]) -> None:
    run.need("jobs")
    reply = client.call_on(client.primary, {"t": "job.start", "kind": "kit-no-such-kind", "args": {}})
    if reply.ok or reply.error != "invalid":
        raise CheckFailed(f"job.start of an unknown kind: {reply.describe()}, expected `invalid`")
    reply = client.call("job.cancel", job="kit-no-such-job")
    clean_refusal(reply, "job.cancel")


def check_usage(run: Run, client: apiclient.Client, notes: list[str]) -> None:
    run.need("usage")
    reply = client.call("models.defaults", cwd=run.cwd, timeout=20)
    if not reply.ok:
        raise CheckFailed(f"models.defaults: {reply.describe()}")
    notes.append(f"defaults {reply.fields}")


def check_agent_jobs(run: Run, client: apiclient.Client, notes: list[str]) -> None:
    """The two jobs about a background agent, on a session none runs: nothing
    to stop, and a stop that finds nothing says so. The kit never has an agent
    to stop, since the fake lists none."""
    run.need("background")
    run.need("jobs")
    if not run.known_session:
        raise CheckSkipped("no session of the kit's was bound")

    def outcome(kind: str) -> dict:
        since = len(client.events)
        reply = client.call("job.start", kind=kind, args={"session": run.known_session})
        if not reply.ok:
            raise CheckFailed(f"job.start {kind}: {reply.describe()}")
        job = reply.get("job")
        event = client.wait_for(
            lambda e: e.type == "job" and e.get("job") == job and e.get("state") != "running", 20.0, since
        )
        if event is None or event.get("state") != "done":
            raise CheckFailed(f"{kind} of a session no agent runs: {event}, expected `done`")
        return event.get("result") or {}

    said = outcome("agent.check")
    if said.get("job") is not None or said.get("can_stop") is not True or said.get("shared") is not False:
        raise CheckFailed(f"agent.check of a session no agent runs: {said}")
    if said.get("finished") not in (None, False):
        raise CheckFailed(f"agent.check says `finished` of a worktree nobody shares: {said}")
    said = outcome("agent.stop")
    if said.get("worktree_removed") is not False:
        raise CheckFailed(f"agent.stop of a session no agent runs: {said}")


def check_background(run: Run, client: apiclient.Client, notes: list[str]) -> None:
    run.need("background")
    reply = client.call("store.forward", session="kit-no-such-a", to="kit-no-such-b")
    clean_refusal(reply, "store.forward")
    reply = client.call("close", pty=4000000000, mode="background")
    if reply.ok or reply.error != "gone":
        raise CheckFailed(
            f"close {{mode: background}} of a pty that does not exist: {reply.describe()}, expected `gone`"
        )


def check_shells(run: Run, client: apiclient.Client, notes: list[str]) -> None:
    run.need("shells")
    reply = client.call(
        "spawn", kind="shell", cwd=run.cwd, cols=COLS, rows=ROWS, history="kit-history", ordinal=0
    )
    if not reply.ok:
        raise CheckFailed(f"spawn {{kind: shell}}: {reply.describe()}")
    pty = reply["pty"]
    attach = client.attach(pty, COLS, ROWS)
    if not attach.ok:
        raise CheckFailed(f"attach: {attach.describe()}")
    # The shell's prompt, drawn and quiet, before anything is typed: a line
    # typed earlier sits in the terminal's cooked-mode buffer, echoed on the
    # screen before the shell has read it, and a `clear` sent then runs
    # before the command does. The marker is computed by the shell, so what
    # the kit waits for is the command's output and never the echo of what
    # it typed.
    if not client.wait_quiet(pty, 0.5, 15.0):
        raise CheckFailed("the shell did not draw its prompt and go quiet within 15 s")
    client.send_input(pty, b"echo kit-shell-$((40+2))-marker\r")
    if client.wait_output(pty, b"kit-shell-42-marker", 10.0) < 0:
        raise CheckFailed("the shell did not run what was typed")
    if not client.wait_until(
        lambda: "kit-shell-42-marker" in (client.call("pty.capture", pty=pty).get("text") or ""), 5.0
    ):
        raise CheckFailed("the command's output is not in pty.capture")
    client.wait_quiet(pty, 0.3, 5.0)
    start = client.output_len(pty)
    reply = client.call("clear", pty=pty)
    if not reply.ok:
        raise CheckFailed(f"clear: {reply.describe()}")
    if not client.wait_until(
        lambda: "kit-shell-42-marker" not in (client.call("pty.capture", pty=pty).get("text") or ""), 5.0
    ):
        capture = client.call("pty.capture", pty=pty).get("text") or ""
        received = bytes(client.output[pty])[start:]
        raise CheckFailed(
            "`clear` left the marker in the shell's capture (its contract: wipe the screen and scrollback); "
            f"the client received {received[:120]!r} after the call; the capture's tail: {capture[-200:]!r}"
        )
    reply = client.call("panel.key", pty=pty, history=None)
    if not reply.ok:
        raise CheckFailed(f"panel.key: {reply.describe()}")
    info = client.call("pty.info", pty=pty)
    if not info.ok or info.get("kind") != "shell":
        raise CheckFailed(f"pty.info of the shell: {info.describe()}")
    since = len(client.events)
    client.call("close", pty=pty, mode="kill")
    if client.wait_for(lambda e: e.type == "pty-exited" and e.get("pty") == pty, 15.0, since) is None:
        raise CheckFailed("no `pty-exited` after close {mode: kill} of the shell")


def need_kept_shells(run: Run) -> None:
    run.need("shells")
    if not run.claims("shells-kept"):
        raise CheckSkipped("the server does not list `shells-kept`: how long a shell runs is not said")
    if not os.path.isfile(run.options.fake_claude):
        raise CheckSkipped("no fake claude")


def open_shell(run: Run, client: apiclient.Client, **fields) -> apiclient.Reply:
    """A shell of the client's, attached and at its prompt."""
    reply = client.call("spawn", kind="shell", cwd=run.cwd, cols=COLS, rows=ROWS, **fields)
    if not reply.ok:
        raise CheckFailed(f"spawn {{kind: shell}} with {sorted(fields)}: {reply.describe()}")
    attach = client.attach(reply["pty"], COLS, ROWS)
    if not attach.ok:
        raise CheckFailed(f"attach: {attach.describe()}")
    if not client.wait_quiet(reply["pty"], 0.5, 15.0):
        raise CheckFailed("the shell did not draw its prompt and go quiet within 15 s")
    return reply


def shell_answers(client: apiclient.Client, pty: int, word: str, when: str) -> None:
    """The shell runs what this client types, and the client sees it."""
    start = client.output_len(pty)
    client.send_input(pty, f"echo {word}-$((40+2))-ran\r".encode())
    if client.wait_output(pty, f"{word}-42-ran".encode(), 10.0, start) < 0:
        raise CheckFailed(f"{when}, the shell does not run what is typed into it")


def shells_listed(client: apiclient.Client, **by) -> list[dict]:
    reply = client.call("panel.list", **by)
    if not reply.ok:
        raise CheckFailed(f"panel.list {by}: {reply.describe()}")
    return reply["shells"]


def expect_listed(client: apiclient.Client, shell: int, when: str, **by) -> None:
    entries = shells_listed(client, **by)
    if [entry["pty"] for entry in entries].count(shell) != 1:
        raise CheckFailed(f"{when}, panel.list {by} has {entries!r}, without the shell {shell}")


def pty_is_gone(client: apiclient.Client, pty: int) -> bool:
    reply = client.call("pty.info", pty=pty)
    return not reply.ok and reply.error == "gone"


def check_shells_kept(run: Run, client: apiclient.Client, notes: list[str]) -> None:
    """What ends no shell, then what does (sessions.md, Panel shells): the
    client that opened it detaches and drops; another finds it, attaches and
    types; the agent leaves by itself; the session is resumed and the shell is
    its again; a client closes the agent, and the shell goes after it."""
    need_kept_shells(run)
    s = a_running_session(run, client, notes)
    agents, shell, named = [s.pty], None, None
    try:
        first = run.client("conformance-shells")
        shell = open_shell(run, first, handle=s.handle, history=s.id)["pty"]
        shell_answers(first, shell, "kit-first", "just opened")
        # One that names its session and no `history`: the session has its id,
        # so it is filed under it, and found by it when the agent has left.
        named = open_shell(run, client, handle=s.handle)["pty"]
        expect_listed(client, named, "opened with a handle alone", session=s.id)
        expect_listed(client, shell, "just opened", session=s.id)
        expect_listed(client, shell, "just opened", pty=s.pty)
        reply = first.call("detach", pty=shell)
        if not reply.ok:
            raise CheckFailed(f"detach: {reply.describe()}")
        client.pump(1.0)
        expect_listed(client, shell, "after its client's detach", session=s.id)
        first.attach(shell, COLS, ROWS)
        first.abort()
        client.pump(1.5)
        expect_listed(client, shell, "after its client's connection dropped", session=s.id)
        attach = client.attach(shell, COLS, ROWS)
        if not attach.ok:
            raise CheckFailed(f"attach of the shell from another client: {attach.describe()}")
        if "kit-first-42-ran" not in (client.call("pty.capture", pty=shell).get("text") or ""):
            raise CheckFailed("the shell's screen is not what its first client left")
        shell_answers(client, shell, "kit-second", "attached by another client")

        # The turn that bound the session is over before the one the fake
        # leaves in is asked for.
        if not s.wait_fact("busy", False, 15.0) or not s.wait_fact("takes_prompt", True, 5.0):
            raise CheckFailed("the session's first turn did not end")
        since = len(client.events)
        s.prompt("die")
        if not s.wait_fact("busy", True, 5.0):
            raise CheckFailed("the turn the fake leaves in did not start")
        client.send_input(s.pty, b"\x04")
        if (
            client.wait_for(
                lambda e: pty_ended(e, s.pty)
                or (e.type == "session" and e.get("pty") == s.pty and e.get("running_command") is False),
                15.0,
                since,
            )
            is None
        ):
            raise CheckFailed("the server never reported the fake gone (running_command false or pty-exited)")
        client.pump(1.5)
        expect_listed(client, shell, "after the agent left by itself", session=s.id)
        if not any(pty_ended(e, s.pty) for e in client.events[since:]):
            # Nobody shows the agent's pty any more: whether the server then
            # ends what is left on it is its own affair, and no stop.
            client.call("detach", pty=s.pty)
            client.wait_for(lambda e: pty_ended(e, s.pty), 3.0, since)
        expect_listed(client, shell, "with nobody on the pty the agent left", session=s.id)
        expect_listed(client, named, "opened with a handle alone, after the agent left", session=s.id)
        shell_answers(client, shell, "kit-third", "after the agent left by itself")

        again = spawn_session(run, client, notes, session=s.id)
        agents.append(again.pty)
        if not client.wait_until(lambda: again.facts().get("takes_prompt") is True, 15.0):
            raise CheckFailed("the fake's box never came up in the resumed session")
        expect_listed(client, shell, "after the session was resumed", pty=again.pty)
        expect_listed(client, shell, "after the session was resumed", session=s.id)
        since = len(client.events)
        reply = client.call("close", pty=again.pty, mode="kill")
        if not reply.ok:
            raise CheckFailed(f"close {{mode: kill}} of the agent: {reply.describe()}")
        if client.wait_for(lambda e: pty_ended(e, shell), 20.0, since) is None:
            raise CheckFailed("a client closed the agent's pty, and 20 s later the session's shell runs on")
        ended = [e for e in client.events[since:] if pty_ended(e, shell) or pty_ended(e, again.pty)]
        if ended[0].get("pty") != again.pty:
            raise CheckFailed("the shell ended before the agent's pty had exited")
        if shells_listed(client, session=s.id):
            raise CheckFailed("panel.list still has a shell of the session that was closed")
        shell = named = None
    finally:
        for pty in (*agents, shell, named):
            if pty is not None:
                client.call("close", pty=pty, mode="kill")


def check_shells_put_away(run: Run, client: apiclient.Client, notes: list[str]) -> None:
    """A session put away takes its shells with it, one that does not run
    too, and a trash answers once they have gone."""
    need_kept_shells(run)
    s = a_running_session(run, client, notes)
    shells: list[int] = []
    try:
        since = len(client.events)
        client.call("close", pty=s.pty, mode="kill")
        if client.wait_for(lambda e: pty_ended(e, s.pty), 15.0, since) is None:
            raise CheckFailed("no `pty-exited` within 15 s of close {mode: kill} on the agent's pty")
        shells.append(open_shell(run, client, history=s.id)["pty"])
        expect_listed(client, shells[0], "of a session that does not run", session=s.id)
        reply = client.call("store.archive", sessions=[s.id], archived=True)
        if not reply.ok and reply.error == "unknown":
            raise CheckSkipped("the server serves no store.archive (Level 2)")
        if not reply.ok:
            raise CheckFailed(f"store.archive: {reply.describe()}")
        if not client.wait_until(lambda: pty_is_gone(client, shells[0]), 20.0):
            raise CheckFailed("the session was archived, and 20 s later its shell runs on")
        shells.clear()
        s = a_running_session(run, client, notes)
        shells.append(open_shell(run, client, history=s.id, handle=s.handle)["pty"])
        reply = client.call("store.trash", sessions=[s.id], timeout=30)
        if not reply.ok:
            raise CheckFailed(f"store.trash: {reply.describe()}")
        if not pty_is_gone(client, shells[0]):
            raise CheckFailed("store.trash answered with a shell of the session still up")
        shells.clear()
    finally:
        for pty in (s.pty, *shells):
            client.call("close", pty=pty, mode="kill")


def check_shell_list(run: Run, client: apiclient.Client, notes: list[str]) -> None:
    """`panel.list` (who it knows, its order, an entry's fields, what it
    refuses) and the ordinals the server settles."""
    need_kept_shells(run)
    key = f"kit-shells-{os.getpid()}"  # a session of nobody's: it does not run, and has shells all the same
    opened: list[int] = []

    def shell(asked: int | None) -> int:
        fields = {} if asked is None else {"ordinal": asked}
        reply = open_shell(run, client, history=key, **fields)
        opened.append(reply["pty"])
        if not isinstance(reply.get("ordinal"), int):
            raise CheckFailed(f"the reply of a shell's spawn says no `ordinal`: {reply.describe()}")
        return reply["ordinal"]

    try:
        for by in ({"session": f"{key}-unknown"}, {"pty": 4000000000}):
            if shells_listed(client, **by):
                raise CheckFailed(f"panel.list {by}, which the server cannot know, has shells")
        for asked, expected, why in (
            (4, 4, "the session's first, a free one"),
            (0, 0, "a free 0 below a live shell"),
            (2, 2, "a free one between others"),
            (4, 5, "one that a live shell has"),
            (0, 6, "a 0 that a live shell has"),
            (None, 7, "none"),
        ):
            said = shell(asked)
            if said != expected:
                raise CheckFailed(f"a shell that asked for ordinal {asked} ({why}) got {said}")
        entries = shells_listed(client, session=key)
        if [entry["ordinal"] for entry in entries] != [0, 2, 4, 5, 6, 7]:
            raise CheckFailed(f"panel.list is not lowest ordinal first: {entries!r}")
        by_pty = {entry["pty"]: entry for entry in entries}
        if set(by_pty) != set(opened):
            raise CheckFailed(f"panel.list has the ptys {sorted(by_pty)}, expected {sorted(opened)}")
        entry = by_pty[opened[0]]
        got = {name: entry.get(name) for name in ("cols", "rows", "sandboxed", "running_command")}
        if got != {"cols": COLS, "rows": ROWS, "sandboxed": False, "running_command": False}:
            raise CheckFailed(f"the entry of a plain shell at its prompt: {entry!r}")
        if any("reach" in entry for entry in entries):  # of a shell in its session's network alone
            raise CheckFailed(f"`reach` in the entry of an ordinary shell: {entries!r}")
        fronts = [entry["front"] for entry in entries if "front" in entry]
        if fronts not in ([], [True]):
            raise CheckFailed(f"`front` is not `true` on one entry at most: {entries!r}")
        client.send_input(opened[0], b"sleep 60\r")

        def running() -> bool:
            entries = {entry["pty"]: entry for entry in shells_listed(client, session=key)}
            return entries[opened[0]]["running_command"] is True

        if not client.wait_until(running, 5.0):
            raise CheckFailed("running_command is not true while a command runs in the shell")
        reply = client.call("panel.list", pty=opened[0])
        if reply.ok or reply.error != "refused":
            raise CheckFailed(f"panel.list of a shell's own pty: {reply.describe()}, expected `refused`")
        for fields in ({"session": key, "pty": opened[0]}, {}):
            reply = client.call("panel.list", **fields)
            if reply.ok or reply.error != "invalid":
                raise CheckFailed(f"panel.list with {sorted(fields)}: {reply.describe()}, expected `invalid`")
    finally:
        for pty in opened:
            client.call("panel.key", pty=pty, history=None)
            client.call("close", pty=pty, mode="kill")


def check_shell_unseen(run: Run, client: apiclient.Client, notes: list[str]) -> None:
    """The `item`'s `unseen_command`, as a client that is attached to nothing
    hears it: a program in the foreground of a session's shell, and no client
    on the session's agent nor on a shell of its."""
    need_kept_shells(run)
    s = a_running_session(run, client, notes)
    shell = None
    watcher = run.client("conformance-unseen")
    try:
        reply, _snapshot = watcher.subscribe()
        if not reply.ok:
            raise CheckFailed(f"subscribe: {reply.describe()}")

        def says(value: bool) -> bool:
            # Absent reads as false.
            return bool(watcher.item_facts(s.id).get("unseen_command", False)) is value

        def becomes(value: bool, seconds: float, when: str) -> None:
            if not watcher.wait_until(lambda: says(value), seconds):
                raise CheckFailed(f"{when}, `unseen_command` is not {str(value).lower()} after {seconds:g} s")

        def call(name: str, **fields) -> None:
            reply = client.call(name, **fields)
            if not reply.ok:
                raise CheckFailed(f"{name}: {reply.describe()}")

        def run_sleep() -> None:
            client.send_input(shell, b"sleep 600\r")
            if not client.wait_until(
                lambda: client.call("pty.info", pty=shell).get("running_command") is True, 10.0
            ):
                raise CheckFailed("the shell did not run what was typed into it")

        shell = open_shell(run, client, handle=s.handle, history=s.id)["pty"]
        # With the agent alone in its prompt, and nobody there: that is no
        # command in a shell.
        call("detach", pty=s.pty)
        call("detach", pty=shell)
        watcher.pump(3.0)
        if not says(False):
            raise CheckFailed("`unseen_command` is true with the session's one shell at its prompt")
        client.attach(shell, COLS, ROWS)
        run_sleep()
        watcher.pump(3.0)
        if not says(False):
            raise CheckFailed("`unseen_command` is true while a client is attached to the shell")
        call("detach", pty=shell)
        becomes(True, 10.0, "a command running in the shell, and the last client detached")
        for pty, what in ((shell, "the shell"), (s.pty, "the agent's pty")):
            attach = client.attach(pty, COLS, ROWS)
            if not attach.ok:
                raise CheckFailed(f"attach to {what}: {attach.describe()}")
            becomes(False, 2.0, f"a client attached to {what}")
            call("detach", pty=pty)
            becomes(True, 10.0, f"the client detached from {what} again")
        client.send_input(shell, b"\x03")
        becomes(False, 10.0, "the command ended")
        run_sleep()
        becomes(True, 10.0, "another command running, with no client attached")
        call("close", pty=shell, mode="kill")
        shell = None
        becomes(False, 10.0, "the shell closed")
    finally:
        for pty in (s.pty, shell):
            if pty is not None:
                client.call("close", pty=pty, mode="kill")


def check_composer(run: Run, client: apiclient.Client, notes: list[str]) -> None:
    run.need("composer")
    if not os.path.isfile(run.options.fake_claude):
        raise CheckSkipped("no fake claude")
    s = spawn_session(run, client, notes)
    try:
        if not client.wait_until(lambda: s.facts().get("takes_prompt") is True, 15.0):
            raise CheckFailed("the fake's box never came up")
        text = "a draft the composer lifts out"
        client.call("write", pty=s.pty, text=text)
        if not client.wait_until(lambda: s.facts().get("takes_prompt") is False, 5.0):
            raise CheckFailed("takes_prompt stayed true with text in the box")
        # "A prompt being written": answered for a session's pty, as often as it
        # is said, and it types nothing and clears nothing.
        for _ in range(2):
            reply = client.call("composing", pty=s.pty)
            if not reply.ok:
                raise CheckFailed(f"composing: {reply.describe()}")
        since = len(client.events)
        reply = client.call("cut", pty=s.pty)
        if not reply.ok or not reply.get("handle"):
            raise CheckFailed(f"cut: {reply.describe()}")
        handle = reply["handle"]
        event = client.wait_for(
            lambda e: e.type == "cut" and e.get("handle") == handle and e.get("state") != "pending",
            10.0,
            since,
        )
        if event is None:
            raise CheckFailed("no `cut` event for the handle within 10 s")
        if event.get("state") != "seeded" or event.get("text") != text:
            raise CheckFailed(f"the cut's event: state {event.get('state')!r}, text {event.get('text')!r}")
        if not client.wait_until(lambda: s.facts().get("takes_prompt") is True, 5.0):
            raise CheckFailed("the box did not come up empty after the cut")
        reply = client.call("draft.restore", pty=s.pty, text=text)
        if not reply.ok or reply.get("restored") is not True:
            raise CheckFailed(f"draft.restore: {reply.describe()}")
        if not client.wait_until(
            lambda: text in s.capture() and s.facts().get("takes_prompt") is False, 10.0
        ):
            raise CheckFailed("the restored draft is not back in the box")
        client.send_input(s.pty, b"\x03")
        client.wait_until(lambda: s.facts().get("takes_prompt") is True, 5.0)
        reply = client.call("send", pty=s.pty, text="sent by the composer")
        if not reply.ok or reply.get("sent") is not True:
            raise CheckFailed(f"send: {reply.describe()}")
        if client.wait_output(s.pty, b"fake-claude got: sent by the composer", 10.0) < 0:
            raise CheckFailed("the fake never saw the composer's send")
    finally:
        client.call("close", pty=s.pty, mode="kill")


ENV_LINES = [
    "KIT_PLAIN=two  words $HOME {other}",
    "",
    "# a comment",
    "KIT_AGAIN=first",
    "KIT_AGAIN={session}",
    "KIT_PORT={port}",
    "PATH=/kit/bin:/usr/bin:/bin",
]
ENV_DROPPED = [
    "no equals sign", "1KIT=x", "KIT-DASH=x", "KIT_CONTROL=a\x1bb", "KIT_LONG=" + "x" * 4097,
    "HOME=/kit", "USER=kit", "LOGNAME=kit", "SHELL=/kit", "XDG_RUNTIME_DIR=/kit",
]  # fmt: skip


def shell_environment(run: Run, client: apiclient.Client, handle: str) -> tuple[int, dict[str, str]]:
    """A new terminal of the session *handle* names, and its variables: the
    terminal's shell writes them to a file of the kit's."""
    reply = client.call("spawn", kind="shell", cwd=run.cwd, cols=COLS, rows=ROWS, handle=handle)
    if not reply.ok:
        raise CheckFailed(f"spawn {{kind: shell}} with the session's handle: {reply.describe()}")
    pty = reply["pty"]
    attach = client.attach(pty, COLS, ROWS)
    if not attach.ok:
        raise CheckFailed(f"attach: {attach.describe()}")
    if not client.wait_quiet(pty, 0.5, 15.0):
        raise CheckFailed("the shell did not draw its prompt and go quiet within 15 s")
    path = os.path.join(run.options.scratch, f"env-{pty}")
    # The variables the shell was started with, whatever its own start-up
    # files made of them since.
    client.send_input(
        pty, f"/bin/cat /proc/$$/environ > '{path}'; echo kit-env-$((40+2))-done\r".encode()
    )
    if client.wait_output(pty, b"kit-env-42-done", 10.0) < 0:
        raise CheckFailed("the shell did not run what was typed")
    with open(path, "rb") as fh:
        data = fh.read().decode("utf-8", "replace")
    os.unlink(path)
    return pty, dict(item.split("=", 1) for item in data.split("\0") if "=" in item)


def check_env(run: Run, client: apiclient.Client, notes: list[str]) -> None:
    """The lines (sessions.md, Session environment): read, replaced, dropped
    and forgotten; a setting all or nothing; and with `shells`, what the
    session's terminals find."""
    run.need("env")
    for name, fields in (("env.get", {}), ("env.set", {"lines": ["KIT_SECRET=kit-secret"]})):
        reply = client.call(name, session="kit-no-such-session", **fields)
        if reply.ok or reply.error != "gone":
            raise CheckFailed(f"{name} of a session that does not exist: {reply.describe()}, expected `gone`")
    s = spawn_session(run, client, notes)
    ptys: list[int] = []
    try:
        if not client.wait_until(lambda: s.facts().get("takes_prompt") is True, run.options.spawn_budget):
            raise CheckFailed("the fake's box never came up")
        s.prompt("a turn for the variables")
        if not client.wait_until(lambda: isinstance(s.facts().get("session"), str), 12.0):
            raise CheckFailed("the session was not bound")
        s.id = s.facts()["session"]
        reply = client.call("env.get", session=s.id)
        if not reply.ok or reply["lines"] != [] or reply["port"] != 0:
            raise CheckFailed(f"env.get of a session with no variables: {reply.describe()}")
        reply = client.call("env.set", session=s.id, lines=[*ENV_LINES, *ENV_DROPPED])
        if not reply.ok:
            raise CheckFailed(f"env.set: {reply.describe()}")
        said = reply["dropped"]
        if len(said) != len(ENV_DROPPED) or not all(
            whole.startswith(line) and (line == whole or len(whole) > 4096)
            for line, whole in zip(said, ENV_DROPPED, strict=True)
        ):
            raise CheckFailed(f"env.set dropped {said!r}, expected {ENV_DROPPED!r} (a long one cut short)")
        kept = [line for line in reply["lines"] if line and line != "KIT_AGAIN=first"]
        if kept != [line for line in ENV_LINES if line and line != "KIT_AGAIN=first"]:
            raise CheckFailed(f"env.set kept {reply['lines']!r} of {ENV_LINES!r}")
        read = client.call("env.get", session=s.id)
        if not read.ok or read["lines"] != reply["lines"]:
            raise CheckFailed(f"env.get does not say what env.set kept: {read.describe()}")
        if not os.path.exists("/proc/self/environ"):
            notes.append("what a terminal finds is read off /proc, which this machine has not")
        elif run.claims("shells"):
            found = []
            for _ in range(2):
                pty, env = shell_environment(run, client, s.handle)
                ptys.append(pty)
                found.append(env)
            port = client.call("env.get", session=s.id).get("port")
            if not isinstance(port, int) or not 0 < port < 65536:
                raise CheckFailed(f"env.get's port once a variable asked for one: {port!r}")
            expected = {"KIT_PLAIN": "two  words $HOME {other}", "KIT_AGAIN": s.id, "KIT_PORT": str(port)}
            for env in found:
                got = {name: env.get(name) for name in expected}
                if got != expected:
                    raise CheckFailed(f"a terminal of the session has {got!r}, expected {expected!r}")
                if "kit" in (env.get("HOME") or "").split("/") or not env.get("PATH", "").endswith(
                    "/kit/bin:/usr/bin:/bin"
                ):
                    raise CheckFailed(f"a terminal's PATH is {env.get('PATH')!r}")
        else:
            notes.append("what a terminal finds needs `shells`, which the server does not list")
        for value in (["KIT_A=1", "HOME=/kit-secret"], ["KIT_A=1", "KIT_A=2"]):
            reply = client.call("state.set", key="settings", entry="session_env", value=value)
            if reply.ok or reply.error == "unknown":
                raise CheckFailed(f"state.set of session_env to {value!r}: {reply.describe()}")
            if "kit-secret" in f"{reply.msgid} {reply.args}":
                raise CheckFailed("the refusal of a setting repeats a value")
        reply = client.call("env.set", session=s.id, lines=[])
        if not reply.ok or reply["lines"] != [] or client.call("env.get", session=s.id)["lines"] != []:
            raise CheckFailed(f"env.set of an empty list: {reply.describe()}")
    finally:
        for pty in (*ptys, s.pty):
            client.call("close", pty=pty, mode="kill")


def check_web(run: Run, client: apiclient.Client, notes: list[str]) -> None:
    """The reference, under Family `web`: what `web.status` answers, and how
    its fields hang together. The settings are left as they are: switching the
    pages on opens a network port on the server's machine."""
    run.need("web")
    reply = client.call("web.status")
    if not reply.ok:
        raise CheckFailed(f"web.status: {reply.describe()}")
    numbers = (int, float)
    for name, kind in (
        ("enabled", bool),
        ("listening", bool),
        ("url", str),
        ("problem", str),
        ("detail", str),
        ("cert_sha256", str),
        ("cert_expires", numbers),
        ("devices", list),
        ("devices_unsaved", bool),
    ):
        value = reply.get(name)
        if not isinstance(value, kind) or (kind is numbers and isinstance(value, bool)):
            raise CheckFailed(f"web.status: `{name}` is {value!r}: {reply.describe()}")
    replaced = reply.get("cert_replaced", 0)
    if not isinstance(replaced, numbers) or isinstance(replaced, bool):
        raise CheckFailed(f"web.status: `cert_replaced` is {replaced!r}")
    enabled, listening, url = reply["enabled"], reply["listening"], reply["url"]
    if listening != url.startswith("https://") or (url and not listening):
        raise CheckFailed(f"web.status: `listening` is {listening} and `url` {url!r}")
    if not enabled and (listening or reply["problem"]):
        raise CheckFailed(f"web.status: switched off, and {reply.describe()}")
    if listening and re.fullmatch(r"[0-9A-F]{2}(:[0-9A-F]{2}){31}", reply["cert_sha256"]) is None:
        raise CheckFailed(f"web.status: listening with the fingerprint {reply['cert_sha256']!r}")
    for device in reply["devices"]:
        missing = [k for k in ("id", "name", "created", "last_seen", "source") if k not in device]
        if missing:
            raise CheckFailed(f"web.status: a device without {missing}: {device!r}")
    notes.append(f"enabled {enabled}, listening {listening}, problem {reply['problem']!r}")


def check_web_pair(run: Run, client: apiclient.Client, notes: list[str]) -> None:
    """The reference, under Family `web`: `web.pair` is refused with nothing
    listening, and otherwise answers a code. The code is left unused: using it
    would pair the kit with somebody's server."""
    run.need("web")
    status = client.call("web.status")
    if not status.ok:
        raise CheckFailed(f"web.status: {status.describe()}")
    asked = time.time()
    reply = client.call("web.pair")
    if not status["listening"]:
        args = reply.args
        if reply.ok or reply.error != "refused" or args.get("reason") != "not-listening":
            raise CheckFailed(f"web.pair with nothing listening: {reply.describe()}")
        if args.get("problem") != status["problem"]:
            raise CheckFailed(f"web.pair: {args.get('problem')!r}, and web.status {status['problem']!r}")
        notes.append("refused: nothing listens")
        return
    if not reply.ok:
        raise CheckFailed(f"web.pair: {reply.describe()}")
    code, url, qr = reply.get("code"), reply.get("url"), reply.get("qr")
    if not isinstance(code, str) or re.fullmatch(r"[0-9A-Z]{4}-[0-9A-Z]{4}", code) is None:
        raise CheckFailed("web.pair: `code` is not XXXX-XXXX")
    if not isinstance(url, str) or not url.startswith(status["url"]) or code not in url:
        raise CheckFailed("web.pair: `url` is not under web.status's with the code in it")
    if not isinstance(qr, list) or not qr or any(
        not isinstance(row, str) or len(row) != len(qr) or set(row) - {"0", "1"} for row in qr
    ):
        raise CheckFailed("web.pair: `qr` is not a square of 0 and 1")
    if any("1" in row for row in (qr[0], qr[-1])) or any(row[0] == "1" or row[-1] == "1" for row in qr):
        raise CheckFailed("web.pair: `qr` has no light border")
    expires, paused = reply.get("expires"), reply.get("paused")
    if not isinstance(expires, (int, float)) or isinstance(expires, bool) or expires <= asked:
        raise CheckFailed(f"web.pair: `expires` is {expires!r}")
    if not isinstance(paused, int) or isinstance(paused, bool) or paused < 0:
        raise CheckFailed(f"web.pair: `paused` is {paused!r}")
    notes.append(f"a code for {expires - asked:.0f} s, paused {paused}")


def check_web_changes(run: Run, client: apiclient.Client, notes: list[str]) -> None:
    """The reference, under Family `web`: the two requests that change
    something, as far as they are refused. Somebody's phones stay paired and
    their certificate stays."""
    run.need("web")
    status = client.call("web.status")
    if not status.ok:
        raise CheckFailed(f"web.status: {status.describe()}")
    reply = client.call("web.revoke", device="no-such-device")
    if reply.ok or reply.error != "invalid":
        raise CheckFailed(f"web.revoke of an id that is no device's: {reply.describe()}")
    notes.append("web.revoke refused")
    if status["enabled"]:
        return
    reply = client.call("web.renew-cert")
    if reply.ok or reply.error != "refused" or reply.args.get("reason") != "not-listening":
        raise CheckFailed(f"web.renew-cert with the pages switched off: {reply.describe()}")
    notes.append("web.renew-cert refused")


def run_families(run: Run) -> None:
    r = run.reporter
    r.group("families")
    client = run.client("conformance-families")
    client.subscribe()
    client.send_event("theme", term=TERM)
    client.local_proved = prove_local(run, client)
    checks = (
        ("git", "git.info and a builder on a scratch repository", check_git),
        (
            "files",
            "fs.read, fs.write, stale, fs.list, fs.stat empty, the chunked round trip, "
            "a read outside the roots",
            check_files,
        ),
        ("prs", "pr.set and its base", check_pr_lists),
        ("prs", "pr.fetch and pr.detail", check_prs),
        ("sandbox", "a clean refusal of what does not exist", check_sandbox),
        ("tools", "GET /api/blob, PUT /api/upload, diff.set-notes, tool-reply", check_tools),
        ("tools", "which client a tool call goes to", check_tool_recipient),
        ("jobs", "job.start of an unknown kind is invalid", check_jobs),
        ("usage", "models.defaults", check_usage),
        ("background", "store.forward and close {mode: background} answered", check_background),
        ("background", "agent.check and agent.stop of a session no agent runs", check_agent_jobs),
        ("shells", "a shell pty, clear, panel.key", check_shells),
        ("shells", "what ends a session's shell, and what does not", check_shells_kept),
        ("shells", "a session put away takes its shells with it", check_shells_put_away),
        ("shells", "panel.list and the ordinals", check_shell_list),
        ("shells", "a command in a shell of a session no client shows", check_shell_unseen),
        ("composer", "composing, cut, draft.restore, send on the fake's box", check_composer),
        ("env", "env.get, env.set, and what a session's terminals find", check_env),
        ("web", "web.status, and that its parts agree", check_web),
        ("web", "web.pair, refused with nothing listening", check_web_pair),
        ("web", "web.revoke and web.renew-cert, refused", check_web_changes),
    )
    for family, name, check in checks:
        label = f"{family}: {name}"
        if not run.claims(family):
            r.skip(label, f"the server does not list `{family}`")
        elif not run.wants_family(family):
            r.skip(label, f"`{family}` left out by the options")
        else:
            r.run(label, check, run, client)
    for family in ("internal", "debug"):
        if run.claims(family):
            r.skip(f"{family}", "the Collins service's own; no published contract to check")
    client.close()
