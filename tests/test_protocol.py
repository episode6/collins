"""Tests for collins.api.protocol: the service/client API's message table,
validation, framing, binary header and version window."""

import ast
import copy
import subprocess
import sys
from pathlib import Path

import pytest

from collins.api import protocol as p

# ---- pinned numbers ------------------------------------------------------------


def test_protocol_version_is_pinned():
    """Bumping either is a deliberate act (spec §3.2, D13): a change no
    capability can express. Update this test in the same commit, with the
    reason."""
    assert p.PROTOCOL == 1
    assert p.MIN_PROTOCOL == 1


def test_protocol_window_is_at_most_two_wide():
    """A client speaks the service's protocol or the one before it."""
    assert p.PROTOCOL - 1 <= p.MIN_PROTOCOL <= p.PROTOCOL


def test_transport_numbers_are_the_specs():
    assert p.MAX_FRAME == 1024 * 1024
    assert p.MAX_INCOMING == 16 * 1024 * 1024
    assert p.QUEUE_BYTES == 4 * 1024 * 1024
    assert p.KEEPALIVE_INTERVAL_S == 10
    assert p.KEEPALIVE_PONG_TIMEOUT_S == 10
    assert p.HEADER_SIZE == 16
    assert p.MAX_PAYLOAD == p.MAX_FRAME - 16
    assert p.LOCAL_PROOF_BYTES == 32


def test_capabilities_and_error_codes_are_closed():
    assert p.CAPABILITIES == {
        "local",
        "debug",
        "git",
        "files",
        "prs",
        "sandbox",
        "tools",
        "jobs",
        "usage",
        "background",
        "shells",
        "composer",
        "internal",
        "reach",
        "reach-exec",
        "reach-shell",
        "shells-kept",
        "env",
        "web",
    }
    assert len(p.CAPABILITIES) <= p.CAPS_MAX
    assert p.ERRORS == {
        "unknown",
        "invalid",
        "direction",
        "protocol",
        "sequence",
        "gone",
        "refused",
        "failed",
        "stale",
    }


# Who serves what (server-side spec §3.1 with its §5 rulings), written out
# rather than derived: a type that moves is a deliberate edit here too, and a
# type's family is this table, never its name's prefix.
LEVELS = {
    0: {"hello", "local", "subscribe", "service.status"},
    1: {
        "spawn", "attach", "detach", "pty.info", "pty.capture", "prompt", "write", "paint", "close",
        "store.flags", "state.set", "state.get", "resolver.arm", "pty", "pty-exited", "session", "item",
        "rows", "resize", "focus", "theme", "ack",
    },
    2: {
        "store.rename", "store.regenerate-name", "store.favorite", "store.archive",
        "store.archive-project", "store.trash", "store.delete", "store.refresh", "store.show-archived",
        "store.page-archived", "store.lookup", "store.add-project", "store.keep-projects",
        "store.forget-project", "store.move-project", "store.forget", "store.transcript-tail",
        "store.transcript-export", "trust.check", "trust.grant", "put-away", "forgotten",
        "notify", "notify.post", "notify.remove", "notify.clear", "notify.green", "notify.rekey",
        "notify.test", "seen",
    },
}
FAMILIES = {
    "git": {"git.run", "git.info", "git.sizes", "git.watch", "git.unwatch", "git-changed", "git.plan"},
    "files": {
        "fs.read", "fs.write", "fs.watch", "fs.unwatch", "file-changed", "dir-changed", "fs.stat", "fs.list",
        "fs.walk", "fs.rename", "fs.paste", "fs.mkdir", "fs.names", "fs.dirs", "fs.newdir", "fs.trash",
    },
    "prs": {
        "pr", "pr-status", "pr.set", "pr.fetch", "pr.sweep", "pr.detail", "pr.threads", "pr.blob",
        "pr.action", "pr.comment", "pr.review", "pr.thread", "prs.restore",
    },
    "sandbox": {
        "sandbox", "sandbox.plan", "sandbox.grants", "sandbox.allow", "sandbox.revoke", "sandbox.tools",
        "sandbox.restart", "sandbox.derive", "sandbox.drop", "sandbox.forget",
    },
    "tools": {"tool", "tool-reply", "diff.notes", "diff.set-notes"},
    "jobs": {"job.start", "job.cancel", "job"},
    "usage": {"usage.get", "models.get", "models.defaults", "icon.save"},
    "background": {"store.forward"},
    "shells": {"panel.key", "panel.list", "panel.history", "clear"},
    "composer": {"cut", "cut.cancel", "composing", "draft.restore", "send", "switch", "mention", "composer"},
    "internal": {
        "transcript.update", "transcript.set", "transcript.relocate", "cwd.settle", "shells.follow",
        "finish.witness", "baseline.absorb", "baseline.cmdlines", "restart.worktreeless", "close.nudge",
        "close.end", "shells", "focus.terminal", "service.restart", "cli.check", "pty.show",
    },
    "debug": {
        "debug.session.get", "debug.session.set", "debug.session.call", "debug.screen", "debug.pty",
        "debug.local", "debug.sandbox",
    },
    "reach": {
        "reach.offer", "reach", "reach.restart", "reach.open", "reach.result", "reach.credit",
        "reach.close",
    },
    "env": {"env.get", "env.set"},
    "web": {"web.status", "web.pair", "web.revoke", "web.renew-cert"},
}


def test_every_type_has_the_family_and_level_the_spec_assigns():
    for level, names in LEVELS.items():
        for name in names:
            assert (p.TYPES[name].family, p.TYPES[name].level) == (p.FAMILY_CORE, level), name
    for family, names in FAMILIES.items():
        for name in names:
            assert (p.TYPES[name].family, p.TYPES[name].level) == (family, p.LEVEL_FAMILY), name
    assigned = [name for names in (*LEVELS.values(), *FAMILIES.values()) for name in names]
    assert sorted(assigned) == sorted(p.TYPES)


def test_a_family_is_a_cap_and_a_level_goes_with_its_family():
    # `local`, `reach-exec`, `reach-shell` and `shells-kept` name no family: one
    # is a proof, two say what a `reach` server may ask of a client and where it
    # can start a shell, and one how long a `shells` server keeps a shell.
    no_family = {p.CAP_LOCAL, p.CAP_REACH_EXEC, p.CAP_REACH_SHELL, p.CAP_SHELLS_KEPT}
    assert no_family <= p.CAPABILITIES
    served = {p.FAMILY_CORE} | (p.CAPABILITIES - no_family)
    assert {entry.family for entry in p.TYPES.values()} == served
    assert p.LEVEL_FAMILY == 3
    for entry in p.TYPES.values():
        assert (entry.level < p.LEVEL_FAMILY) == (entry.family == p.FAMILY_CORE), entry.name
    assert set(p.CONFORMANCE_LEVELS) == {0, 1, 2}
    assert set(p.CONFORMANCE_FAMILIES) == served - {p.FAMILY_CORE}


def test_what_a_level_or_family_covers_inside_a_message_exists():
    spawn = p.TYPES["spawn"].request.fields
    assert set(p.SPAWN_CORE_FIELDS) | set(p.SPAWN_SANDBOX_FIELDS) <= set(spawn)
    assert not set(p.SPAWN_CORE_FIELDS) & set(p.SPAWN_SANDBOX_FIELDS)
    assert p.SPAWN_REACH_FIELDS == ("reach",) and "reach" in spawn
    assert not set(p.SPAWN_REACH_FIELDS) & (set(p.SPAWN_CORE_FIELDS) | set(p.SPAWN_SANDBOX_FIELDS))
    assert "provider" in p.SPAWN_CORE_FIELDS
    assert {"sandboxed", "box"} <= set(p.TYPES["pty"].event.fields)
    assert "plan" in p.TYPES["pty.info"].request.reply


# Where every state key and `service.status` field belongs (§3.1), written out
# for the same reason as the types' table.
STATE_KEY_HOMES = {
    1: {"settings", "service_id"},
    2: {
        "names", "generated_names", "cli_titles", "emojis", "favorites", "archived", "archived_at",
        "archived_projects", "project_order", "virtual_projects", "project_worktree", "session_drafts",
        "new_chat_drafts", "expanded_groups", "notifications",
    },
    "sandbox": {
        "project_sandbox", "sandboxed_sessions", "sandbox_grants", "sandbox_project_grants", "sandbox_tools",
    },
    "prs": {"session_prs"},
    "background": {"session_forwards", "pending_detaches"},
    "tools": {"session_attachments", "diff_notes", "pending_diffs"},
    "internal": {
        "process_baselines", "resume_on_start", "ptys", "pty_next_id", "inflight_copies", "service_runs",
        "interruptions", "auto_resumed",
    },
    "reach": {"reach_sessions"},
    "env": {"session_envs"},
}
STATUS_FIELD_HOMES = {
    0: {"version", "protocol", "ptys", "busy", "clients", "started", "pid", "cli", "home", "autostart"},
    "sandbox": {"sandbox", "live"},
    "prs": {"gh"},
    "internal": {"keeper", "keeper_mismatch", "keeper_unread", "keeper_held", "unkept"},
    "reach": {"reach"},
}
SESSION_FIELD_HOMES = {
    1: {
        "pty", "handle", "session", "cwd", "agent_cwd", "pid", "takes_prompt", "agent_running",
        "running_command", "busy", "finished", "model", "effort", "permission_mode", "transcript_path",
        "landed", "reset",
    },
    "sandbox": {"sandboxed", "sandbox_box", "sandbox_plan_path", "defaults_owed", "can_restart"},
    "prs": {"prs"},
    "tools": {"attachments"},
    "files": {"touched_files"},
    "composer": {"entered", "foreign_paste", "prompt_block"},
    "internal": {
        "fork", "forked", "provider", "options", "continue_recent", "resolver_cwd", "initial_command",
        "worktree_launch", "new_chat_prompt", "shells_follow_armed", "closing", "unstarted", "lookup_empty",
        "ledger_armed", "side_panel",
    },
}
ITEM_FIELD_HOMES = {
    1: {
        "session", "path", "cwd", "resume_cwd", "display_name", "subtitle", "preview", "mtime", "created",
        "size", "status", "busy", "unread", "running", "removed", "project", "cli_title", "provider", "state",
        "syncing",
    },
    2: {"favorite"},
    "background": {"background", "backgrounding", "can_background", "forward"},
    "shells": {"unseen_command"},
}


def _conformance_entries():
    yield from p.CONFORMANCE_LEVELS.items()
    yield from p.CONFORMANCE_FAMILIES.items()


def test_every_state_key_has_the_one_home_the_spec_gives_it():
    homes = {home: set(entry.state_keys) for home, entry in _conformance_entries() if entry.state_keys}
    assert homes == STATE_KEY_HOMES
    listed = [key for entry in dict(_conformance_entries()).values() for key in entry.state_keys]
    assert sorted(listed) == sorted(p.STATE_KEYS)


def test_every_status_field_has_the_one_home_the_spec_gives_it():
    homes = {home: set(entry.status_fields) for home, entry in _conformance_entries() if entry.status_fields}
    assert homes == STATUS_FIELD_HOMES
    listed = [name for entry in dict(_conformance_entries()).values() for name in entry.status_fields]
    reply = p.TYPES["service.status"].request.reply
    assert sorted(listed) == sorted(reply)
    assert {name for name, spec in reply.items() if spec.required} == {"version", "protocol"}


def test_every_session_field_has_the_one_home_the_spec_gives_it():
    entries = _conformance_entries()
    homes = {home: set(entry.session_fields) for home, entry in entries if entry.session_fields}
    assert homes == SESSION_FIELD_HOMES
    listed = [name for entry in dict(_conformance_entries()).values() for name in entry.session_fields]
    assert sorted(listed) == sorted(p.TYPES["session"].event.fields)


def test_every_item_field_has_the_one_home_the_spec_gives_it():
    homes = {home: set(entry.item_fields) for home, entry in _conformance_entries() if entry.item_fields}
    assert homes == ITEM_FIELD_HOMES
    listed = [name for entry in dict(_conformance_entries()).values() for name in entry.item_fields]
    assert sorted(listed) == sorted(p.TYPES["item"].event.fields)


def test_what_a_clear_promises_is_the_shells():
    assert p.TYPES["clear"].family == p.CAP_SHELLS
    assert p.TYPES["clear"].summary.startswith("Wipe a shell's screen and scrollback.")
    assert "not promised" in p.TYPES["clear"].summary


def test_the_clients_list_and_the_servers_agree():
    """D3: `OPTIONAL_TYPES` says what a client may leave out and `family`
    what a server may, and this explicit table is where the first list lands
    in the second. "No Collins client sends this" in an entry's text is no
    rule: `sandbox.forget` says it and stays in `sandbox`, being an operation
    of the sandbox host that any client may call."""
    assert {name: p.TYPES[name].family for name in p.OPTIONAL_TYPES} == {
        "composer": "composer",
        "shells": "internal",
        "shells.follow": "internal",
        "panel.key": "shells",
        "panel.list": "shells",
        "panel.history": "shells",
        "focus.terminal": "internal",
        "pty.show": "internal",
        "resolver.arm": p.FAMILY_CORE,
        "transcript.update": "internal",
        "transcript.set": "internal",
        "transcript.relocate": "internal",
        "cwd.settle": "internal",
        "finish.witness": "internal",
        "baseline.absorb": "internal",
        "baseline.cmdlines": "internal",
        "prs.restore": "prs",
        "sandbox.forget": "sandbox",
        "reach.offer": "reach",
        "reach": "reach",
        "reach.restart": "reach",
        "reach.open": "reach",
        "reach.result": "reach",
        "reach.credit": "reach",
        "reach.close": "reach",
        "env.get": "env",
        "env.set": "env",
        "web.status": "web",
        "web.pair": "web",
        "web.revoke": "web",
        "web.renew-cert": "web",
    }
    assert p.TYPES["resolver.arm"].level == 1


def test_the_hello_reply_may_name_the_implementation():
    assert p.IMPLEMENTATION == "collins-service"
    assert p.IMPLEMENTATION_MAX == 64
    spec = p.TYPES["hello"].request.reply["implementation"]
    assert spec.high == 64 and not spec.required
    long = {**REPLIES["hello"], "implementation": "x" * 65}
    assert isinstance(p.validate_response({"re": 1, "ok": True, **long}, "hello"), p.Refusal)
    without = {key: value for key, value in REPLIES["hello"].items() if key != "implementation"}
    assert not isinstance(p.validate_response({"re": 1, "ok": True, **without}, "hello"), p.Refusal)


def test_spawn_says_what_the_window_sends_as_its_provider():
    spec = p.TYPES["spawn"].request.fields["provider"]
    assert spec.high == p.SHORT_MAX and not spec.required
    message = {"t": "spawn", "id": 1, "kind": "agent", "cwd": "/srv", "provider": "claude"}
    assert p.validate(message, p.CLIENT).get("provider") == "claude"


def test_the_matched_refusal_sentences_are_the_specs():
    assert p.PTY_GONE_MSGID == "no such pty"
    assert p.ALREADY_RUNNING_MSGID == "This session is already running in the Collins service"
    assert p.FOLDER_GONE_MSGID == "The folder is not there"


def test_seen_cap_mirrors_the_history_cap():
    from collins import notifycenter

    assert p.SEEN_MAX == notifycenter.ROW_CAP


def test_mark_caps_mirror_the_stores_caps():
    from collins import diffnotes

    assert p.NOTES_MAX == diffnotes.MAX_NOTES
    assert p.HIGHLIGHTS_MAX == diffnotes.MAX_HIGHLIGHTS


def test_post_kinds_are_the_notifications_a_client_has_to_make():
    """Not a finished run, the word that archived sessions still run, the web
    interface's, nor the one on interrupted sessions: those are the service's
    to say."""
    from collins import notifycenter

    own = {
        notifycenter.KIND_FINISHED, notifycenter.KIND_ARCHIVED_RUNNING, notifycenter.KIND_WEB,
        notifycenter.KIND_INTERRUPTED,
    }
    assert p.POST_KINDS == notifycenter.KINDS - own


# ---- the table -------------------------------------------------------------------

PHASE_ONE_TYPES = [
    "hello",
    "local",
    "subscribe",
    "attach",
    "detach",
    "resize",
    "focus",
    # PR-1.12a: the session asks its active client for the keyboard.
    "focus.terminal",
    # start_session's sibling, started by the service: shown by the caller's client.
    "pty.show",
    "theme",
    "ack",
    "spawn",
    # PR-1.11: the panel history key moves into the service.
    "panel.key",
    "panel.list",
    "panel.history",
    # PR-1.12a: a panel shell's reads, over the API.
    "pty.info",
    "pty.capture",
    "prompt",
    "switch",
    # PR-1.12a (spec §3.19): the session on the service. The requests a
    # tab makes of its session, the events the session sends, and the
    # e2e probe (D27).
    "write",
    "send",
    "mention",
    "cut",
    "cut.cancel",
    "composing",
    "draft.restore",
    "clear",
    "paint",
    "close",
    "close.nudge",
    "close.end",
    "session",
    "composer",
    "shells",
    "resolver.arm",
    "transcript.update",
    "transcript.set",
    "transcript.relocate",
    "prs.restore",
    "cwd.settle",
    "shells.follow",
    "finish.witness",
    "baseline.absorb",
    "baseline.cmdlines",
    "restart.worktreeless",
    "debug.session.get",
    "debug.session.set",
    "debug.session.call",
    "debug.screen",
    "debug.pty",
    "debug.local",
    "debug.sandbox",
    "state.set",
    "state.get",
    "item",
    # The store's (PR-1.10, spec §3.15): the projection, the archive edge,
    # every mutation the sidebar, the window and Preferences make, and the
    # CLI's folder trust.
    "rows",
    "put-away",
    "forgotten",
    "store.lookup",
    "store.page-archived",
    "store.refresh",
    "store.show-archived",
    "store.rename",
    "store.regenerate-name",
    "store.favorite",
    "store.archive",
    "store.archive-project",
    "store.trash",
    "store.delete",
    "store.forward",
    "store.add-project",
    "store.keep-projects",
    "store.forget-project",
    "store.move-project",
    "store.forget",
    "store.flags",
    # PR-2.6: the transcript's links.
    "store.transcript-tail",
    # PR-2.8: the Markdown export's text.
    "store.transcript-export",
    "trust.check",
    "trust.grant",
    "pty",
    "pty-exited",
    "pr",
    # PR-1.11: the PR hub's status fan-out, its writes and every gh call;
    # the notification history's writes; the job shape; token use; the
    # diff's marks.
    "pr-status",
    "pr.set",
    "pr.fetch",
    "pr.sweep",
    "pr.detail",
    "pr.threads",
    "pr.blob",
    "pr.action",
    "pr.comment",
    "pr.review",
    "pr.thread",
    "notify",
    "notify.post",
    "notify.remove",
    "notify.clear",
    "notify.green",
    "notify.rekey",
    # PR-3.4 (Phase 3, like fs.dirs below: the list is the whole table).
    "notify.test",
    "seen",
    "job.start",
    "job.cancel",
    "job",
    "usage.get",
    "models.get",
    "models.defaults",
    "icon.save",
    "tool",
    "tool-reply",
    "diff.notes",
    "diff.set-notes",
    "sandbox.plan",
    "sandbox.grants",
    "sandbox.allow",
    "sandbox.revoke",
    "sandbox.tools",
    "sandbox.restart",
    # PR-1.12a: a sibling's derived plan, a box let go of, a box forgotten.
    "sandbox.derive",
    "sandbox.drop",
    "sandbox.forget",
    "sandbox",
    # PR-2.1: git over the API (behind the `git` cap).
    "git.run",
    "git.info",
    "git.sizes",
    "git.watch",
    "git.unwatch",
    "git-changed",
    "git.plan",
    "fs.trash",
    # PR-2.3: the editor's files over the API (behind the `files` cap).
    "fs.read",
    "fs.write",
    "fs.watch",
    "fs.unwatch",
    "file-changed",
    # PR-2.4: the tree, quick open and roots (the same `files` cap).
    "dir-changed",
    "fs.stat",
    "fs.list",
    "fs.walk",
    # PR-2.5: file operations (the same `files` cap).
    "fs.rename",
    "fs.paste",
    "fs.mkdir",
    # PR-2.6: the bare root-name links' read (the same `files` cap).
    "fs.names",
    # PR-3.2: the path picker's two, unconfined (the same `files` cap, D60).
    "fs.dirs",
    "fs.newdir",
    # A session's own variables (the `env` cap).
    "env.get",
    "env.set",
    # Client reach (the `reach` cap): the offer, the session's event, the
    # restart, and a stream's four events on the reach channel.
    "reach.offer",
    "reach",
    "reach.restart",
    "reach.open",
    "reach.result",
    "reach.credit",
    "reach.close",
    "service.restart",
    "service.status",
    # The claude CLI is the service's to find and judge (the welcome gate,
    # Preferences' CLI row; the D50 record's item 7).
    "cli.check",
    # The web interface (the `web` cap): how its listener is doing, a code
    # that lets a phone in, a phone put out, and another certificate.
    "web.status",
    "web.pair",
    "web.revoke",
    "web.renew-cert",
]


def test_table_is_exactly_the_phase_one_list():
    """The spec's list for Phase 1 (PR-1.3), and nothing else: a type added
    later lands behind a capability, and lands here on purpose."""
    assert list(p.type_names()) == PHASE_ONE_TYPES


def test_cli_statuses_are_clisetups_verdicts():
    from collins import clisetup

    verdicts = {clisetup.OK, clisetup.MISSING, clisetup.BAD_NAME}
    verdicts |= {clisetup.VERSIONED, clisetup.VERSION_MANAGED}
    assert verdicts == p.CLI_STATUSES


def _forms():
    for entry in p.TYPES.values():
        if entry.request is not None:
            yield entry.name, p.REQUEST, entry.request
        if entry.event is not None:
            yield entry.name, p.EVENT, entry.event


FORMS = [(name, kind) for name, kind, _shape in _forms()]


def _walk(fields, prefix=""):
    for name, spec in fields.items():
        yield prefix + name, spec
        if spec.kind == p.K_OBJ:
            yield from _walk(spec.fields, f"{prefix}{name}.")
        if spec.item is not None and spec.item.kind == p.K_OBJ:
            yield from _walk(spec.item.fields, f"{prefix}{name}[].")


def test_table_shapes_are_sound():
    kinds = {
        p.K_STR,
        p.K_INT,
        p.K_NUM,
        p.K_BOOL,
        p.K_LIST,
        p.K_OBJ,
        p.K_MAP,
        p.K_JSON,
        p.K_JSON_OBJECT,
        p.K_PATH,
        p.K_HOME_PATH,
        p.K_URL,
        p.K_SCALAR,
    }
    for entry in p.TYPES.values():
        assert entry.summary
        assert entry.request is not None or entry.event is not None
        if entry.request is not None:
            assert entry.request.sender == p.CLIENT  # requests only ever go client -> service
            assert entry.request.reply is not None
        if entry.event is not None:
            assert entry.event.sender in p.PEERS | {p.EITHER}
            assert entry.event.reply is None
        for _name, _kind, shape in [f for f in _forms() if f[0] == entry.name]:
            assert not set(shape.fields) & p.ENVELOPE, entry.name
            assert set(shape.one_of) <= set(shape.fields)
            for _path, spec in [*_walk(shape.fields), *_walk(shape.reply or {})]:
                assert spec.kind in kinds
                if spec.kind in (p.K_STR,):
                    assert spec.high is not None, (entry.name, _path)  # every string bounded
                if spec.kind in (p.K_LIST, p.K_MAP):
                    assert spec.high is not None and spec.item is not None
                if spec.kind == p.K_INT:
                    assert spec.low is not None and spec.high is not None


# ---- samples: one valid message per form, every field filled -----------------------

ID = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
BOX = "0123456789abcdef0123456789abcdef"
TERM = {"vte": 8400, "fg": "#c0c0c0", "bg": "#000000", "scheme": "dark", "palette": ["#2e3436"] * 16}
DELIVERY = {
    "path": "/home/u/data",
    "status": "pending",
    "inside": "/home/u/data",
    "linked": True,
    "reason": "bindfs not installed",
}
SANDBOX_TARGET = {"box": BOX, "pty": 7, "handle": "s-4"}
PR_RECORD = {"url": "https://github.com/o/r/pull/1", "number": 1, "title": "Fix it"}
MARKS = {
    "handle": "s-4",
    "session": ID,
    "notes": [{"id": "n1", "path": "a.py", "side": "new", "line": 3, "summary": "Why"}],
    "highlights": [{"id": "h1", "path": "a.py", "side": "new", "line": 3, "start": 0, "end": 4}],
}

SESSION_EVENT = {
    "pty": 7,
    "handle": "s-4",
    "session": ID,
    "fork": False,
    "provider": "claude",
    "options": {"model": "opus", "effort": "", "permission_mode": "", "add_dirs": [], "worktree": False,
                "worktree_name": "", "sandbox": True, "sandbox_plan": "/run/p.json", "sandbox_box": BOX},
    "continue_recent": True,
    "cwd": "/home/u/project",
    "agent_cwd": "/home/u/project/.claude/worktrees/x",
    "pid": 4242,
    "resolver_cwd": "/home/u/project",
    "initial_command": "claude --mcp-config /x/mcp.json",
    "worktree_launch": False,
    "new_chat_prompt": "Fix the build",
    "shells_follow_armed": False,
    "closing": False,
    "sandboxed": True,
    "sandbox_box": BOX,
    "sandbox_plan_path": "/run/p.json",
    "defaults_owed": False,
    "can_restart": True,
    "takes_prompt": False,
    "entered": {"text": "half a thought", "rows_below": 0},
    "prompt_block": "This session isn't at an empty prompt.",
    "unstarted": False,
    "foreign_paste": False,
    "side_panel": {"columns": 67, "of": 159},
    "agent_running": True,
    "running_command": True,
    "model": "claude-opus-5-5",
    "effort": "high",
    "permission_mode": "acceptEdits",
    "transcript_path": "/home/u/.claude/projects/p/" + ID + ".jsonl",
    "prs": [PR_RECORD],
    "lookup_empty": False,
    "touched_files": ["/home/u/project/a.py"],
    "attachments": [{"key": "/home/u/shot.png", "source": "lightbox"}],
    "ledger_armed": True,
    "landed": True,
    "reset": False,
    "busy": True,
    "finished": False,
    "forked": "1f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0",
}

SAMPLES = {
    ("hello", p.REQUEST): {
        "protocol": 1,
        "min_protocol": 1,
        "version": "0.2.0",
        "client_id": ID,
        "device": "laptop",
        "locale": "de_DE.UTF-8",
        "term": TERM,
        "channel": "sync",
    },
    ("local", p.REQUEST): {"proof": "ab" * 32},
    ("subscribe", p.REQUEST): {},
    ("attach", p.REQUEST): {"pty": 7, "cols": 120, "rows": 40},
    ("detach", p.REQUEST): {"pty": 7},
    ("resize", p.EVENT): {"pty": 7, "cols": 100, "rows": 30},
    ("focus", p.EVENT): {"pty": 7, "focused": True},
    ("focus.terminal", p.EVENT): {"pty": 7},
    ("pty.show", p.EVENT): {"pty": 8, "cwd": "/home/me/project", "handle": "s-3"},
    ("theme", p.EVENT): {"term": TERM},
    ("ack", p.EVENT): {"pty": 7, "offset": 65536},
    ("spawn", p.REQUEST): {
        "kind": "agent",
        "cwd": "/home/u/project",
        "session": ID,
        "provider": "claude",
        "prompt": "Fix the build\nplease",
        "model": "claude-opus-5-5",
        "effort": "high",
        "permission_mode": "acceptEdits",
        "add_dirs": ["/home/u/other"],
        "worktree": True,
        "worktree_name": "feature-x",
        "sandbox": True,
        "sandbox_box": BOX,
        "reach": True,
        "fork": False,
        "continue_recent": True,
        "jsonl_path": "/home/u/.claude/projects/-home-u-project/" + ID + ".jsonl",
        "sandbox_plan": "/run/user/1000/collins/app/sandbox/plan.json",
        "fork_resolve": False,
        "handle": "s-4",
        "cols": 120,
        "rows": 40,
        "history": ID,
        "ordinal": 2,
    },
    ("panel.key", p.REQUEST): {"pty": 7, "history": ID, "handle": "s-4"},
    ("panel.list", p.REQUEST): {"session": ID, "pty": 7},
    ("panel.history", p.REQUEST): {
        "key": ID,
        "shells": [{"ordinal": 0, "pty": 7, "text": "what the widget shows", "keep": False}],
        "partial": False,
    },
    ("pty.info", p.REQUEST): {"pty": 7},
    ("pty.capture", p.REQUEST): {"pty": 7},
    ("prompt", p.REQUEST): {"pty": 7, "text": "hello\nworld", "focus": False, "when_empty": True},
    ("switch", p.REQUEST): {"pty": 7, "model": "opus", "effort": "max", "composer_open": True},
    ("write", p.REQUEST): {"pty": 7, "text": " @a.py#L2-4 ", "mention": True},
    ("send", p.REQUEST): {"pty": 7, "text": "Fix the build", "composer_open": True},
    ("mention", p.REQUEST): {"pty": 7, "path": "/home/u/project/a.py", "start_line": 2, "end_line": 4},
    ("cut", p.REQUEST): {"pty": 7},
    ("cut", p.EVENT): {"pty": 7, "handle": "cut-3", "state": "seeded", "text": "half a thought"},
    ("cut.cancel", p.REQUEST): {"pty": 7, "handle": "cut-3"},
    ("composing", p.REQUEST): {"pty": 7},
    ("draft.restore", p.REQUEST): {"pty": 7, "text": "a draft\nin two lines"},
    ("clear", p.REQUEST): {"pty": 7},
    ("paint", p.REQUEST): {"pty": 7, "text": "\x1b[1;33m[session manager]\x1b[0m hi"},
    ("close", p.REQUEST): {"pty": 7, "mode": "background", "text": "/bg\r", "force": False},
    ("close", p.EVENT): {"pty": 7, "state": "budget", "phase": "shell"},
    ("close.nudge", p.REQUEST): {"pty": 7},
    ("close.end", p.REQUEST): {"pty": 7},
    ("session", p.EVENT): SESSION_EVENT,
    ("composer", p.EVENT): {"pty": 7, "what": "stash", "text": "kept for the next composer"},
    ("shells", p.EVENT): {"pty": 7, "what": "stale"},
    ("resolver.arm", p.REQUEST): {"pty": 7},
    ("transcript.update", p.REQUEST): {"pty": 7, "discover": True},
    ("transcript.set", p.REQUEST): {"pty": 7, "path": "/home/u/.claude/projects/p/" + ID + ".jsonl"},
    ("transcript.relocate", p.REQUEST): {"pty": 7, "path": "/home/u/.claude/projects/w/" + ID + ".jsonl"},
    ("prs.restore", p.REQUEST): {"pty": 7, "records": [PR_RECORD]},
    ("cwd.settle", p.REQUEST): {
        "pty": 7,
        "cwd": "/home/u/project/.claude/worktrees/x",
        "root": "/home/u/project",
        "judge": True,
    },
    ("shells.follow", p.REQUEST): {"pty": 7, "armed": False},
    ("finish.witness", p.REQUEST): {"pty": 7},
    ("baseline.absorb", p.REQUEST): {"pty": 7},
    ("baseline.cmdlines", p.REQUEST): {"pty": 7},
    ("restart.worktreeless", p.REQUEST): {"pty": 7},
    ("debug.session.get", p.REQUEST): {"pty": 7, "name": "finish_ledger.armed"},
    ("debug.session.set", p.REQUEST): {"pty": 7, "name": "session_id", "value": ID},
    ("debug.session.call", p.REQUEST): {
        "pty": 7,
        "name": "transcript.set_path",
        "args": ["/tmp/t.jsonl"],
        "kwargs": {"discover": True},
    },
    ("debug.screen", p.REQUEST): {"pty": 7},
    ("debug.pty", p.REQUEST): {"pty": 7},
    ("debug.local", p.REQUEST): {"local": False},
    ("debug.sandbox", p.REQUEST): {
        "target": "host",
        "name": "grants",
        "args": [BOX],
        "kwargs": {"seed": False},
    },
    ("state.set", p.REQUEST): {"key": "names", "entry": ID, "value": "A title"},
    ("state.set", p.EVENT): {"key": "settings", "entry": "title_model", "value": {"a": [1, 2.5, None]}},
    ("state.get", p.REQUEST): {"key": "favorites", "entry": ID},
    ("item", p.EVENT): {
        "session": ID,
        "removed": False,
        "project": "/home/u/project",
        "cwd": "/home/u/project",
        "resume_cwd": "/home/u/project/.claude/worktrees/fix",
        "display_name": "Fix the build",
        "cli_title": "Build fix",
        "subtitle": "2 minutes ago",
        "preview": "Fix the build please",
        "provider": "claude",
        "favorite": True,
        "status": "open",
        "state": "waiting",
        "busy": True,
        "unread": False,
        "syncing": False,
        "backgrounding": False,
        "can_background": True,
        "background": "running",
        "running": True,
        "unseen_command": True,
        "mtime": 1790000000.5,
        "created": 1790000000,
        "size": 123456,
        "path": "/home/u/.claude/projects/-home-u-project/" + ID + ".jsonl",
        "forward": "moved",
    },
    ("rows", p.EVENT): {
        "rows": [ID],
        "groups": [{"kind": "proj", "name": "project", "label": "project", "count": 1}],
        "empty": [{"kind": "proj", "name": "kept", "label": "kept", "cwd": "/home/u/kept"}],
        "order": ["kept", "project"],
        "order_changed": True,
        "show_archived": False,
        "total": 3,
        "hidden": 2,
        "size": 4096,
        "projects": ["project"],
        "chats": 0,
    },
    ("put-away", p.EVENT): {"session": ID},
    ("forgotten", p.EVENT): {"session": ID},
    ("store.lookup", p.REQUEST): {"session": ID},
    ("store.page-archived", p.REQUEST): {},
    ("store.refresh", p.REQUEST): {"force": True},
    ("store.show-archived", p.REQUEST): {"show": True},
    ("store.rename", p.REQUEST): {"session": ID, "name": "A better name"},
    ("store.regenerate-name", p.REQUEST): {"session": ID},
    ("store.favorite", p.REQUEST): {"sessions": [ID], "favorite": True},
    ("store.archive", p.REQUEST): {"sessions": [ID], "archived": False},
    ("store.archive-project", p.REQUEST): {"project": "project", "archived": True},
    ("store.trash", p.REQUEST): {"sessions": [ID]},
    ("store.delete", p.REQUEST): {"session": ID},
    ("store.forward", p.REQUEST): {"session": ID, "to": "1f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"},
    ("store.add-project", p.REQUEST): {"cwd": "/home/u/new"},
    ("store.keep-projects", p.REQUEST): {"projects": ["project"]},
    ("store.forget-project", p.REQUEST): {"project": "kept"},
    ("store.move-project", p.REQUEST): {"project": "project", "before": "kept"},
    ("store.forget", p.REQUEST): {"session": ID},
    ("store.flags", p.REQUEST): {
        "session": ID,
        "status": "open",
        "busy": True,
        "unread": False,
        "backgrounding": False,
        "can_background": True,
    },
    ("store.transcript-tail", p.REQUEST): {"session": ID},
    ("store.transcript-export", p.REQUEST): {"session": ID},
    ("trust.check", p.REQUEST): {"path": "/home/u/project"},
    ("trust.grant", p.REQUEST): {"path": "/home/u/project", "scope": "launch"},
    ("pty", p.EVENT): {
        "pty": 7,
        "kind": "agent",
        "session": ID,
        "cwd": "/home/u/project",
        "pid": 4242,
        "cols": 120,
        "rows": 40,
        "sandboxed": True,
        "box": BOX,
        "active": False,
        "sized_for": "desktop",
        "reach": "ended",
        "table": True,
    },
    ("pty-exited", p.EVENT): {"pty": 7, "status": 0, "table": True},
    ("pr", p.EVENT): {
        "session": ID,
        "prs": [{"url": "https://github.com/o/r/pull/1", "number": 1, "extra": {"x": [1]}}],
        "attached": ["https://github.com/o/r/pull/1"],
    },
    ("pr-status", p.EVENT): {
        "url": "https://github.com/o/r/pull/1",
        "status": {"state": "open", "checks": {"pass": 3}},
    },
    ("pr.set", p.REQUEST): {
        "session": ID,
        "prs": [PR_RECORD],
        "base": ["https://github.com/o/r/pull/1"],
    },
    ("pr.fetch", p.REQUEST): {"urls": ["https://github.com/o/r/pull/1"], "invalidate": True},
    ("pr.sweep", p.REQUEST): {
        "targets": [{"session": ID, "prs": [PR_RECORD], "cwd": "/home/u/project"}],
    },
    ("pr.detail", p.REQUEST): {"url": "https://github.com/o/r/pull/1"},
    ("pr.threads", p.REQUEST): {"url": "https://github.com/o/r/pull/1"},
    ("pr.blob", p.REQUEST): {"repository": "o/r", "ref": "a" * 40, "path": "docs/shot.png"},
    ("pr.action", p.REQUEST): {"pr": PR_RECORD, "key": "merge"},
    ("pr.comment", p.REQUEST): {"pr": PR_RECORD, "body": "Looks good"},
    ("pr.review", p.REQUEST): {"pr": PR_RECORD, "verdict": "approve", "body": "Ship it"},
    ("pr.thread", p.REQUEST): {
        "pr": PR_RECORD,
        "thread": "PRRT_kwDOabc123=",
        "body": "Done",
        "resolved": True,
    },
    ("notify", p.EVENT): {
        "notification": ID,
        "kind": "message",
        "session": ID,
        "title": "Fix the build",
        "project": "project",
        "msgid": "Rang the bell ×{count}",
        "args": {"count": 3, "who": "agent", "ok": True, "none": None, "ratio": 0.5},
        "when": 1790000000.25,
        "read": False,
        "count": 3,
        "url": "https://github.com/episode6/collins/releases/tag/v0.1.5",
        "removed": False,
    },
    ("notify.post", p.REQUEST): {
        "kind": "update",
        "session": "",
        "title": "Collins 0.1.5",
        "project": "",
        "msgid": "Collins {version} is out",
        "args": {"version": "0.1.5"},
        "read": False,
        "url": "https://github.com/episode6/collins/releases/tag/v0.1.5",
        "key": "update:0.1.5",
    },
    ("notify.remove", p.REQUEST): {"ids": [ID]},
    ("notify.clear", p.REQUEST): {},
    ("notify.green", p.REQUEST): {"session": ID, "on": True, "title": "Fix", "project": "project"},
    ("notify.rekey", p.REQUEST): {"session": "placeholder-3", "to": ID},
    ("notify.test", p.REQUEST): {"command": "notifier --title Hi"},
    ("seen", p.REQUEST): {"ids": [ID, "green:" + ID], "session": ID, "all": False},
    ("seen", p.EVENT): {"ids": ["update:0.1.5"], "session": ID, "all": True},
    ("job.start", p.REQUEST): {"kind": "clone", "args": {"source": "o/r", "dest": "/home/u/r"}},
    ("job.cancel", p.REQUEST): {"job": "job-3"},
    ("job", p.EVENT): {
        "job": "job-3",
        "kind": "clone",
        "state": "failed",
        "msgid": "The clone failed (exit status {code})",
        "args": {"code": 128},
        "result": {"path": "/home/u/r"},
    },
    ("usage.get", p.REQUEST): {},
    ("models.get", p.REQUEST): {"fetch": True, "refresh": False},
    ("models.defaults", p.REQUEST): {"cwd": "/home/u/project", "model": "claude-opus-5-5"},
    ("icon.save", p.REQUEST): {"cwd": "/home/u/project", "svg": "<svg/>"},
    ("tool", p.EVENT): {
        "call": "call-17",
        "session": ID,
        "handle": "s-4",
        "name": "open_in_editor",
        "arguments": {"path": "/home/u/project/a.py", "line": 3},
        "sandboxed": True,
    },
    ("tool-reply", p.EVENT): {"call": "call-17", "ok": True, "text": "Opened a.py"},
    ("diff.notes", p.EVENT): MARKS,
    ("diff.set-notes", p.REQUEST): MARKS,
    ("sandbox.plan", p.REQUEST): {"box": BOX, "pty": 7, "handle": "s-4"},
    ("sandbox.grants", p.REQUEST): {"box": BOX, "pty": 7, "handle": "s-4"},
    ("sandbox.allow", p.REQUEST): {
        **SANDBOX_TARGET,
        "path": "/home/u/data",
        "scope": "project",
    },
    ("sandbox.revoke", p.REQUEST): {
        **SANDBOX_TARGET,
        "path": "/home/u/data",
        "scope": "session",
    },
    ("sandbox.tools", p.REQUEST): {
        "box": BOX,
        "pty": 7,
        "handle": "s-4",
        "tools": {"show_image": True},
        "reset": False,
    },
    ("sandbox.restart", p.REQUEST): {"box": BOX, "pty": 7, "handle": "s-4"},
    ("sandbox.derive", p.REQUEST): {"box": BOX, "pty": 7, "handle": "s-4", "cwd": "/home/u/project/sub"},
    ("sandbox.drop", p.REQUEST): {"box": BOX, "pty": 7, "handle": "s-4", "plan": "/run/user/1000/plan.json"},
    ("sandbox.forget", p.REQUEST): {"box": BOX, "pty": 7, "handle": "s-4"},
    ("sandbox", p.EVENT): {
        "box": BOX,
        "what": "probe",
        "reason": "bwrap not installed",
        "pty": 7,
        "session": ID,
        "path": "/home/u/data",
        "delivery": DELIVERY,
        "revoked": False,
    },
    ("git.run", p.REQUEST): {
        "cwd": "/home/u/project",
        "builder": "status_argv",
        "args": {},
        "stdin": "",
        "timeout": 5.0,
        "env": "default",
    },
    ("git.info", p.REQUEST): {
        "cwd": "/home/u/project",
        "changes": False,
        "state": True,
        "known_refs": "ab12",
    },
    ("git.sizes", p.REQUEST): {"cwd": "/home/u/project", "paths": ["a.txt"]},
    ("git.watch", p.REQUEST): {
        "cwd": "/home/u/project", "handle": "gitpage-7f", "files": ["a.txt", "src/b.py"], "state": "deadbeef",
        "working_tree": True,
    },
    ("git.unwatch", p.REQUEST): {"handle": "gitpage-7f"},
    ("git-changed", p.EVENT): {"cwd": "/home/u/project", "tree": "t1", "refs": "r1", "state": None},
    ("git.plan", p.REQUEST): {
        "cwd": "/home/u/project",
        "load": "unstaged",
        "path": "a.txt",
        "previous_path": None,
        "parent_target": None,
        "op": "apply-cached",
        "paths": ["a.txt"],
        "patch": "diff --git a/a.txt b/a.txt\n",
        "three_way": False,
        "keys": ["a.txt|deadbeef|0/1"],
    },
    ("fs.trash", p.REQUEST): {"paths": ["/home/u/project/untracked.txt"]},
    ("fs.read", p.REQUEST): {"path": "/home/u/project/a.txt", "max": 1024},
    ("fs.write", p.REQUEST): {
        "path": "/home/u/project/a.txt",
        "text": "one\n",
        "expect_mtime": 1700000000000000,
        "encoding": "utf-8",
        "text_chunked": False,
        "text_bytes": 4,
    },
    ("fs.watch", p.REQUEST): {
        "path": "/home/u/project/a.txt", "kind": "file", "handle": "w1", "mtime": 1700000000000000,
    },
    ("fs.unwatch", p.REQUEST): {"handle": "w1"},
    ("file-changed", p.EVENT): {
        "handle": "w1",
        "path": "/home/u/project/a.txt",
        "mtime": 1700000000000000,
        "size": 4,
        "gone": False,
    },
    ("dir-changed", p.EVENT): {"handle": "w2", "path": "/home/u/project/src"},
    ("fs.stat", p.REQUEST): {"path": "/home/u/project/a.txt", "root": "/home/u/project", "check_empty": True},
    ("fs.list", p.REQUEST): {"path": "/home/u/project/src", "hidden": False, "root": "/home/u/project"},
    ("fs.walk", p.REQUEST): {"root": "/home/u/project", "hidden": True},
    ("fs.rename", p.REQUEST): {
        "path": "/home/u/project/a.txt",
        "target": "/home/u/project/b.txt",
        "root": "/home/u/project",
    },
    ("fs.paste", p.REQUEST): {
        "entries": ["/home/u/project/a.txt", "/home/u/other/c.txt"],
        "target": "/home/u/project/src",
        "cut": False,
        "root": "/home/u/project",
    },
    ("fs.mkdir", p.REQUEST): {"path": "/home/u/project/new", "root": "/home/u/project"},
    ("fs.names", p.REQUEST): {"root": "/home/u/project"},
    ("fs.dirs", p.REQUEST): {"path": "~/src", "hidden": True},
    ("fs.newdir", p.REQUEST): {"path": "/home/u/new"},
    ("service.restart", p.REQUEST): {"when": "idle"},
    ("reach.offer", p.EVENT): {"pty": 7, "net": True, "routes": ["192.168.1.0/24"], "exec": False},
    ("reach", p.EVENT): {
        "pty": 7,
        "session": ID,
        "ready": True,
        "reason": "",
        "net": True,
        "exec": False,
        "device": "laptop",
        "routes": ["192.168.1.0/24"],
        "streams": 2,
        "commands": 1,
        "parent": 5,
    },
    ("reach.restart", p.REQUEST): {"pty": 7, "ready": True},
    ("reach.open", p.EVENT): {
        "stream": 3,
        "pty": 7,
        "kind": "tcp",
        "host": "192.168.1.50",
        "port": 8080,
        "argv": ["git", "status"],
    },
    ("reach.result", p.EVENT): {"stream": 3, "ok": False, "reason": "unreachable"},
    ("reach.credit", p.EVENT): {"stream": 3, "bytes": 65536},
    ("reach.close", p.EVENT): {"stream": 3, "reason": "exit", "code": 130},
    ("env.get", p.REQUEST): {"session": ID},
    ("env.set", p.REQUEST): {"session": ID, "lines": ["EDITOR=vi", "# a note"]},
    ("service.status", p.REQUEST): {},
    ("cli.check", p.REQUEST): {"path": "~/.local/bin/claude"},
    ("web.status", p.REQUEST): {},
    ("web.pair", p.REQUEST): {},
    ("web.revoke", p.REQUEST): {"device": "0123456789abcdef"},
    ("web.renew-cert", p.REQUEST): {},
}

REPLIES = {
    "hello": {
        "protocol": 1,
        "min_protocol": 1,
        "version": "0.2.0",
        "service_id": ID,
        "host": "box",
        "implementation": "collins-service",
        "build": "0123456789abcdef0123456789abcdef01234567",
        "caps": ["local"],
        "local_proof": {"path": "/run/user/1000/collins/x/local-proof", "length": 32},
    },
    "local": {},
    "subscribe": {"items": 12, "ptys": 2},
    "attach": {
        "cols": 120, "rows": 40, "active": False, "sized_for": "desktop", "modes": ["?1004h", ">5u"],
        "reach": "ended",
    },
    "detach": {},
    "spawn": {
        "pty": 8, "cols": 120, "rows": 40, "handle": "s-4", "cwd": "/home/u/project", "ordinal": 2,
        "reach": "joined",
    },
    "panel.list": {
        "shells": [
            {
                "pty": 9,
                "ordinal": 2,
                "sandboxed": False,
                "cwd": "/home/u/project",
                "cols": 120,
                "rows": 40,
                "running_command": True,
                "reach": "joined",
                "front": True,
            }
        ]
    },
    "prompt": {},
    "switch": {},
    "mention": {},
    "pty.info": {
        "kind": "shell",
        "child_pid": 4242,
        "shell_pid": 4243,
        "foreground_pgrp": 4243,
        "running_command": False,
        "process_cwd": "/home/u/project",
        "cwd": "/home/u/project",
        "plan": "/run/user/1000/plan.json",
        "cols": 120,
        "rows": 40,
        "reach": "ended",
    },
    "pty.capture": {"text": "$ ls\nREADME.md"},
    "write": {},
    "send": {"sent": True},
    "cut": {"handle": "cut-3"},
    "cut.cancel": {},
    "composing": {},
    "draft.restore": {"restored": True},
    "close.nudge": {},
    "close.end": {},
    "resolver.arm": {},
    "transcript.update": {},
    "transcript.set": {},
    "transcript.relocate": {},
    "prs.restore": {},
    "cwd.settle": {"scope": "auto"},
    "shells.follow": {},
    "finish.witness": {"stamp": [3, 7], "size": 4096},
    "baseline.absorb": {"capturing": True},
    "baseline.cmdlines": {"cmdlines": ["node /x/mcp-server.js"]},
    "restart.worktreeless": {},
    "debug.session.get": {"value": {"a": [1, None]}, "callable": False},
    "debug.session.set": {},
    "debug.session.call": {"value": "ok"},
    "debug.screen": {"rows": ["❯ "], "cursor": [2, 0], "columns": 80, "row_count": 24, "capture": "❯ "},
    "debug.pty": {"child_pid": 4242, "foreground_pgrp": 5151, "shell_pid": 4242, "process_cwd": "/home/u"},
    "debug.local": {},
    "debug.sandbox": {"value": ["/home/u/data"]},
    "clear": {},
    "paint": {},
    "close": {},
    "state.set": {},
    "state.get": {"value": None},
    "store.lookup": {"found": True, "sessions": [{"session": ID, "cwd": "/x"}]},
    "store.page-archived": {"items": 40, "sessions": [{"session": ID, "cwd": "/x"}]},
    "store.refresh": {},
    "store.show-archived": {},
    "store.rename": {},
    "store.regenerate-name": {},
    "store.favorite": {},
    "store.archive": {},
    "store.archive-project": {},
    "store.trash": {"errors": {ID: "Permission denied"}},
    "store.delete": {"error": "No such file or directory"},
    "store.forward": {},
    "store.add-project": {},
    "store.keep-projects": {},
    "store.forget-project": {},
    "store.move-project": {},
    "store.forget": {},
    "store.flags": {},
    "store.transcript-tail": {"links": ["https://example.test/a", "src/a.py:3"]},
    "store.transcript-export": {
        "text": "# A session\n\n_No messages._\n",
        "text_chunked": False,
        "text_bytes": 0,
    },
    "trust.check": {"trusted": False, "root": "/home/u/project"},
    "trust.grant": {"written": True},
    "panel.key": {},
    "panel.history": {},
    "pr.set": {},
    "pr.fetch": {},
    "pr.sweep": {"results": {ID: [PR_RECORD]}},
    "pr.detail": {"detail": {"url": "https://github.com/o/r/pull/1", "files": [{"path": "a.py"}]}},
    "pr.threads": {"threads": [{"id": "PRRT_1", "path": "a.py", "comments": []}]},
    "pr.blob": {"url": "/api/blob?kind=pr&repository=o%2Fr&ref=" + "a" * 40 + "&path=a.png", "error": ""},
    "pr.action": {"error": "gh: Pull request is not mergeable"},
    "pr.comment": {"error": ""},
    "pr.review": {"error": ""},
    "pr.thread": {"error": ""},
    "notify.post": {"notification": ID},
    "notify.remove": {"removed": 1},
    "notify.clear": {"removed": 4},
    "notify.green": {"changed": True},
    "notify.rekey": {"moved": 2},
    "notify.test": {"status": 0, "error": ""},
    "seen": {},
    "job.start": {"job": "job-3"},
    "job.cancel": {},
    "usage.get": {"snapshot": {"bars": [{"label": "5h", "used": 0.4}]}, "kind": "", "error": ""},
    "models.get": {
        "models": [{"id": "claude-opus-5-5", "display_name": "Opus 5.5"}],
        "cached": True,
        "fetched_at": 1790000000.0,
        "failed": False,
    },
    "models.defaults": {"model": "claude-opus-5-5", "effort": "high"},
    "icon.save": {"path": "/home/u/project/project-icon.svg"},
    "diff.set-notes": {},
    "sandbox.plan": {"plan": {"version": 2, "inputs": {"workspace": "/home/u/project"}}},
    "sandbox.grants": {
        "grants": [DELIVERY],
        "launched": ["/home/u/old"],
        "defaults": ["/home/u/data"],
        "tools": {"show_image": True, "notify_user": False},
        "available": {"show_image": True, "notify_user": True},
        "overridden": True,
        "hosted": True,
        "stale": True,
        "can_restart": True,
    },
    "sandbox.allow": {"live": True},
    "sandbox.revoke": {"live": False},
    "sandbox.tools": {"tools": {"show_image": True}},
    "sandbox.restart": {},
    "sandbox.derive": {"plan": "/run/user/1000/plan-2.json", "box": BOX, "reason": ""},
    "sandbox.drop": {},
    "sandbox.forget": {},
    "git.run": {
        "status": 0,
        "stdout": "## main\n",
        "stderr": "",
        "unreachable": False,
        "stdout_chunked": False,
        "stdout_bytes": 8,
    },
    "git.info": {
        "root": "/home/u/project",
        "git_dir": "/home/u/project/.git",
        "branch": "feat",
        "default_branch": "main",
        "github_url": "https://github.com/o/r",
        "index_mtime": 1700000000000,
        "head": "a" * 40,
        "markers": ["MERGE_HEAD"],
        "operation": "merge",
        "refs": "ab12",
        "remotes": ["origin"],
        "heads": {"main": "a" * 40, "feat": "b" * 40},
        "remote_heads": {"origin/main": "a" * 40},
        "changes": {"staged": True, "unstaged": False},
        "state": "deadbeef",
    },
    "git.sizes": {"sizes": {"a.txt": 12, "gone.txt": None}},
    "git.watch": {},
    "git.unwatch": {},
    "git.plan": {
        "applied": True,
        "stdout": "",
        "stderr": "",
        "unreachable": False,
        "three_way": False,
        "conflicts": False,
    },
    "fs.trash": {"trashed": ["/home/u/project/untracked.txt"], "removed": ["/home/u/project/gone.txt"]},
    "fs.read": {
        "text": "one\n",
        "encoding": "utf-8",
        "mtime": 1700000000000000,
        "size": 4,
        "binary": False,
        "text_chunked": False,
        "text_bytes": 4,
    },
    "fs.write": {"mtime": 1700000000000000, "size": 4, "encoding": "latin-1"},
    "fs.watch": {},
    "fs.unwatch": {},
    "fs.stat": {
        "kind": "dir", "size": None, "mtime": 1700000000000000, "inside": True, "path": "/home/u/a",
        "empty": False,
    },
    "fs.list": {
        "entries": [{"name": "a.txt", "kind": "file", "ignored": False}],
        "truncated": False,
        "entries_chunked": False,
        "entries_bytes": 2,
    },
    "fs.walk": {"paths": ["a.txt", "src/b.py"], "truncated": False, "paths_chunked": False, "paths_bytes": 2},
    "fs.rename": {"mtime": 1700000000000000},
    "fs.paste": {
        "results": [
            {
                "source": "/home/u/project/a.txt",
                "target": "/home/u/project/src/a.txt",
                "mtime": 1700000000000000,
                "error": None,
                "message": "",
            },
            {
                "source": "/home/u/other/c.txt",
                "target": None,
                "mtime": None,
                "error": "source_outside",
                "message": "",
            },
        ],
        "results_chunked": False,
        "results_bytes": 2,
    },
    "fs.mkdir": {},
    "fs.dirs": {
        "path": "/home/u/src",
        "entries": [{"name": "collins", "symlink": False}, {"name": "shared", "symlink": True}],
        "truncated": False,
        "entries_chunked": False,
        "entries_bytes": 2,
    },
    "fs.newdir": {"path": "/home/u/new"},
    "fs.names": {
        "names": ["README.md", "pyproject.toml"],
        "truncated": False,
        "names_chunked": False,
        "names_bytes": 2,
    },
    "service.restart": {},
    "service.status": {
        "version": "0.2.0",
        "protocol": 1,
        "ptys": 3,
        "busy": 1,
        "clients": 2,
        "started": 1790000000.0,
        "sandbox": "",
        "live": "bindfs not installed",
        "pid": 4242,
        "gh": "logged-out",
        "cli": "/home/u/.local/bin/claude",
        "home": "/home/u",
        "autostart": "login",
        "keeper": 4243,
        "unkept": 1,
        "keeper_mismatch": 0,
        "keeper_unread": False,
        "keeper_held": 0,
        "reach": "available",
    },
    "reach.restart": {},
    "env.get": {"lines": ["EDITOR=vi"], "port": 40001},
    "env.set": {"lines": ["EDITOR=vi"], "dropped": ["HOME=/x"]},
    "cli.check": {"found": "", "detected": "/home/u/.local/bin/claude", "status": "versioned"},
    "web.status": {
        "enabled": True,
        "listening": True,
        "url": "https://192.168.1.20:7443/",
        "problem": "no-sources",
        "detail": "",
        "cert_sha256": ":".join(["AB"] * 32),
        "cert_expires": 1_800_000_000,
        "cert_replaced": 1_750_000_000.5,
        "devices": [
            {
                "id": "0123456789abcdef",
                "name": "Phone",
                "created": 1_750_000_000.5,
                "last_seen": 1_750_000_100.5,
                "source": "192.168.1.21",
            }
        ],
        "devices_unsaved": False,
    },
    "web.pair": {
        "code": "7K3M-9QXV",
        "url": "https://192.168.1.20:7443/pair?code=7K3M-9QXV",
        "expires": 1_800_000_000.5,
        "qr": ["00000", "01010", "00100", "01010", "00000"],
        "paused": 0,
    },
    "web.revoke": {"revoked": 1},
    "web.renew-cert": {},
}

# The forms either peer sends: the two events of a reach stream that mean the
# same from both ends. Written out, so a third is a deliberate edit.
EITHER_WAY = {("reach.credit", p.EVENT), ("reach.close", p.EVENT)}


def _sender(name, kind):
    """The peer that sends the form; for one either peer sends, the client."""
    entry = p.TYPES[name]
    sender = (entry.request if kind == p.REQUEST else entry.event).sender
    return p.CLIENT if sender == p.EITHER else sender


def _other(sender):
    return p.SERVICE if sender == p.CLIENT else p.CLIENT


def _frame(name, kind, fields, request_id=5):
    if kind == p.REQUEST:
        return p.request(name, request_id, **fields)
    return p.event(name, **fields)


def _shape(name, kind):
    entry = p.TYPES[name]
    return entry.request if kind == p.REQUEST else entry.event


def test_samples_cover_every_form_and_field():
    assert set(SAMPLES) == set(FORMS)
    for (name, kind), sample in SAMPLES.items():
        assert set(sample) == set(_shape(name, kind).fields), (name, kind)
    requests = {name for name, kind in FORMS if kind == p.REQUEST}
    assert set(REPLIES) == requests
    for name, reply in REPLIES.items():
        assert set(reply) == set(p.TYPES[name].request.reply), name


@pytest.mark.parametrize(("name", "kind"), FORMS, ids=[f"{n}:{k}" for n, k in FORMS])
def test_every_form_round_trips(name, kind):
    sample = SAMPLES[(name, kind)]
    frame = p.decode(p.encode(_frame(name, kind, sample)))
    message = p.validate(frame, _sender(name, kind))
    assert isinstance(message, p.Message), message
    assert message.type == name
    assert message.kind == kind
    assert message.id == (5 if kind == p.REQUEST else None)
    assert message.fields == sample


@pytest.mark.parametrize("name", sorted(REPLIES))
def test_every_reply_round_trips(name):
    frame = p.decode(p.encode(p.reply(9, **REPLIES[name])))
    response = p.validate_response(frame, name)
    assert isinstance(response, p.Response), response
    assert response.ok is True
    assert response.re == 9
    assert response.fields == REPLIES[name]


def test_optional_fields_may_be_left_out():
    message = p.validate(p.request("spawn", 1, kind="shell", cwd="/home/u"), p.CLIENT)
    assert isinstance(message, p.Message)
    assert message.fields == {"kind": "shell", "cwd": "/home/u"}
    assert message.get("prompt") is None
    assert message.get("prompt", "") == ""


def test_nullable_fields_take_null():
    message = p.validate(p.event("pty-exited", pty=3, status=None), p.SERVICE)
    assert isinstance(message, p.Message)
    assert message.fields == {"pty": 3, "status": None}
    message = p.validate(p.request("state.set", 1, key="names", entry=ID, value=None), p.CLIENT)
    assert message.fields["value"] is None
    message = p.validate(p.event("item", session=ID, cwd=None), p.SERVICE)
    assert message.fields["cwd"] is None


# ---- bounds: one refusal per bound, derived from the table --------------------------


def _get(container, path):
    for step in path:
        container = container[step]
    return container


def _with(sample, path, value):
    out = copy.deepcopy(sample)
    _get(out, path[:-1])[path[-1]] = value
    return out


def _without(sample, path):
    out = copy.deepcopy(sample)
    del _get(out, path[:-1])[path[-1]]
    return out


def _label(path):
    out = ""
    for step in path:
        if isinstance(step, int):
            out += f"[{step}]"
        else:
            out += f".{step}" if out else step
    return out


DELETE = object()  # a case's value meaning "leave this field out"

_PATTERN_MISSES = {
    p._ID_RE: "-leading-dash",
    p._KEY_RE: "1key",
    p._ARG_KEY_RE: "1",
    p._CAP_RE: "Local",
    p._CODE_RE: "Bad",
    p._COLOR_RE: "#zzzzzz",
    p._HEX_RE: "abc",
    p._LOCALE_RE: "de DE",
    p._TOOL_RE: "Open",
}


def _deep(depth):
    value = 0
    for _ in range(depth):
        value = [value]
    return value


def _spec_cases(path, spec, sample_value):
    """(path, bad value, msgid) for every bound *spec* has."""
    label = _label(path)
    kind = spec.kind
    if not spec.nullable and kind != p.K_SCALAR:
        yield path, None, "{field} must not be null", label
    if kind == p.K_STR:
        yield path, 5, "{field} must be a string", label
        if spec.high is not None:
            yield path, "a" * (spec.high + 1), "{field} must be at most {max} characters", label
        if spec.low == 1:
            yield path, "", "{field} must not be empty", label
        if spec.choices is not None:
            yield path, "nope", "{field} must be one of: {choices}", label
        if spec.pattern is not None:
            miss = _PATTERN_MISSES.get(spec.pattern, "!")
            yield path, miss, "{field} is not well formed", label
    elif kind == p.K_PATH:
        yield path, 5, "{field} must be a string", label
        yield path, "/" + "a" * p.PATH_MAX, "{field} must be at most {max} characters", label
        yield path, "relative/path", "{field} must be an absolute path", label
        yield path, "/with\0nul", "{field} must be an absolute path", label
    elif kind == p.K_HOME_PATH:
        yield path, 5, "{field} must be a string", label
        yield path, "/" + "a" * p.PATH_MAX, "{field} must be at most {max} characters", label
        yield path, "relative/path", "{field} must be an absolute path", label
        yield path, "~user/x", "{field} must be an absolute path", label
        yield path, "~relative", "{field} must be an absolute path", label
        yield path, "~/with\0nul", "{field} must be an absolute path", label
    elif kind == p.K_URL:
        yield path, 5, "{field} must be a string", label
        yield path, "https://" + "a" * p.PATH_MAX, "{field} must be at most {max} characters", label
        yield path, "javascript:alert(1)", "{field} must be an http(s) URL", label
        yield path, "https://x/\n", "{field} must be an http(s) URL", label
    elif kind == p.K_INT:
        yield path, "1", "{field} must be an integer", label
        yield path, True, "{field} must be an integer", label
        yield path, 1.0, "{field} must be an integer", label
        yield path, spec.low - 1, "{field} must be between {min} and {max}", label
        yield path, spec.high + 1, "{field} must be between {min} and {max}", label
    elif kind == p.K_NUM:
        yield path, "1", "{field} must be a finite number", label
        yield path, True, "{field} must be a finite number", label
        yield path, float("nan"), "{field} must be a finite number", label
        yield path, float("inf"), "{field} must be a finite number", label
    elif kind == p.K_BOOL:
        yield path, 1, "{field} must be true or false", label
    elif kind == p.K_LIST:
        yield path, {}, "{field} must be a list", label
        yield path, [sample_value[0]] * (spec.high + 1), "{field} must hold at most {max} items", label
        if spec.low:
            yield path, [], "{field} must hold at least {min} items", label
        yield from _spec_cases((*path, 0), spec.item, sample_value[0])
    elif kind == p.K_MAP:
        yield path, [], "{field} must be an object", label
        first = next(iter(sample_value.values()))
        many = {f"k{index}": first for index in range(spec.high + 1)}
        yield path, many, "{field} must hold at most {max} items", label
        if spec.low:
            yield path, {}, "{field} must hold at least {min} items", label
        if spec.key is not None:
            yield path, {"Not A Key": first}, "{field} has a key that is not well formed", label
        key = next(iter(sample_value))
        yield from _spec_cases((*path, key), spec.item, first)
    elif kind == p.K_SCALAR:
        yield path, [1], "{field} must be text, a number, true, false or null", label
        yield path, "a" * (p.ARG_TEXT_MAX + 1), "{field} must be at most {max} characters", label
    elif kind == p.K_OBJ:
        yield path, [], "{field} must be an object", label
        for name, inner in spec.fields.items():
            if inner.required:
                yield (*path, name), DELETE, "{field} is missing", f"{label}.{name}"
            yield from _spec_cases((*path, name), inner, sample_value[name])
    elif kind in (p.K_JSON, p.K_JSON_OBJECT):
        if kind == p.K_JSON_OBJECT:
            yield path, [], "{field} must be an object", label
            yield path, {"x": _deep(p.JSON_MAX_DEPTH)}, "{field} is nested too deeply", label
            yield path, {"x": [0] * p.JSON_MAX_NODES}, "{field} holds too much", label
        else:
            yield path, _deep(p.JSON_MAX_DEPTH + 1), "{field} is nested too deeply", label
            yield path, [0] * p.JSON_MAX_NODES, "{field} holds too much", label
        yield path, {"x": float("nan")}, "{field} must be a finite number", label
        yield path, {"x": "a" * (p.TEXT_MAX + 1)}, "{field} must be at most {max} characters", label
        yield path, {"x": {1, 2}}, "{field} must be a JSON value", label
        yield path, {"x": {3: 1}}, "{field} must have text keys", label


def _bound_cases():
    for name, kind in FORMS:
        shape = _shape(name, kind)
        sample = SAMPLES[(name, kind)]
        for field_name, spec in shape.fields.items():
            if spec.required:
                yield name, kind, (field_name,), DELETE, "{field} is missing", field_name
            yield from (
                (name, kind, *case) for case in _spec_cases((field_name,), spec, sample[field_name])
            )


BOUND_CASES = list(_bound_cases())


def _case_id(case):
    name, kind, _path, value, msgid, label = case
    shown = "<missing>" if value is DELETE else repr(value)[:12]
    return f"{name}:{kind}:{label}:{msgid}:{shown}"


@pytest.mark.parametrize("case", BOUND_CASES, ids=[_case_id(c) for c in BOUND_CASES])
def test_every_bound_refuses(case):
    name, kind, path, value, msgid, label = case
    sample = SAMPLES[(name, kind)]
    fields = _without(sample, path) if value is DELETE else _with(sample, path, value)
    refusal = p.validate(_frame(name, kind, fields), _sender(name, kind))
    assert isinstance(refusal, p.Refusal), refusal
    assert refusal.error == p.ERROR_INVALID
    assert refusal.msgid == msgid
    assert refusal.args.get("field") == label
    assert refusal.re == (5 if kind == p.REQUEST else None)
    refusal.msgid.format_map(refusal.args)  # every placeholder is filled


def _reply_bound_cases():
    for name, sample in REPLIES.items():
        for field_name, spec in p.TYPES[name].request.reply.items():
            if spec.required:
                yield name, "reply", (field_name,), DELETE, "{field} is missing", field_name
            yield from (
                (name, "reply", *case) for case in _spec_cases((field_name,), spec, sample[field_name])
            )


REPLY_BOUND_CASES = list(_reply_bound_cases())


@pytest.mark.parametrize("case", REPLY_BOUND_CASES, ids=[_case_id(c) for c in REPLY_BOUND_CASES])
def test_every_reply_bound_refuses(case):
    name, _kind, path, value, msgid, label = case
    sample = REPLIES[name]
    fields = _without(sample, path) if value is DELETE else _with(sample, path, value)
    refusal = p.validate_response(p.reply(9, **fields), name)
    assert isinstance(refusal, p.Refusal), refusal
    assert refusal.error == p.ERROR_INVALID
    assert refusal.msgid == msgid
    assert refusal.args.get("field") == label
    assert refusal.re is None
    refusal.msgid.format_map(refusal.args)


def test_bound_cases_reach_every_field():
    """Each field of each form has at least one case: the derivation above
    can't silently skip a kind."""
    reached = {(name, kind, label) for name, kind, _path, _value, _msgid, label in BOUND_CASES}
    for name, kind in FORMS:
        for field_name in _shape(name, kind).fields:
            assert (name, kind, field_name) in reached, (name, kind, field_name)
    reached = {(name, label) for name, _kind, _path, _value, _msgid, label in REPLY_BOUND_CASES}
    for name in REPLIES:
        for field_name in p.TYPES[name].request.reply:
            assert (name, field_name) in reached, (name, field_name)


@pytest.mark.parametrize(
    ("name", "fields"),
    [
        ("switch", {"pty": 1}),
        ("seen", {}),
        ("sandbox.tools", {"box": BOX, "pty": 1}),
        ("pr.thread", {"pr": PR_RECORD, "thread": "PRRT_1"}),
        ("store.flags", {"session": ID}),
    ],
)
def test_one_of_refuses_when_none_is_present(name, fields):
    refusal = p.validate(p.request(name, 1, **fields), p.CLIENT)
    assert isinstance(refusal, p.Refusal)
    assert refusal.error == p.ERROR_INVALID
    assert refusal.msgid == "One of {fields} is required"


def test_seen_event_one_of_refuses_too():
    refusal = p.validate(p.event("seen"), p.SERVICE)
    assert isinstance(refusal, p.Refusal)
    assert refusal.msgid == "One of {fields} is required"


def test_lone_surrogate_text_is_refused():
    """json.loads accepts \\ud800; nothing downstream can encode it."""
    frame = p.decode('{"t":"prompt","id":1,"pty":1,"text":"a\\ud800b"}')
    refusal = p.validate(frame, p.CLIENT)
    assert isinstance(refusal, p.Refusal)
    assert refusal.msgid == "{field} is not valid text"


def test_a_map_key_that_is_not_text_is_refused():
    refusal = p.validate(p.request("sandbox.tools", 1, box=BOX, pty=1, tools={1: True}), p.CLIENT)
    assert isinstance(refusal, p.Refusal)
    assert refusal.msgid == "{field} has a key that is not well formed"


# ---- unknown fields, unknown types, the envelope -----------------------------------


def test_unknown_fields_are_dropped_at_every_depth():
    message = p.validate(
        p.request(
            "hello",
            1,
            protocol=1,
            version="0.2.0",
            client_id=ID,
            term={**TERM, "cursor": "#ffffff"},
            future_field={"anything": [1, 2]},
        ),
        p.CLIENT,
    )
    assert isinstance(message, p.Message)
    assert "future_field" not in message.fields
    assert message.fields["term"] == TERM


def test_unknown_fields_in_list_items_are_dropped():
    reply = {**REPLIES["sandbox.grants"], "grants": [{**DELIVERY, "mounted_by": "x"}]}
    response = p.validate_response(p.reply(1, **reply), "sandbox.grants")
    assert response.fields["grants"] == [DELIVERY]


def test_a_pending_delivery_leaves_inside_out():
    """Delivery.inside is "" while a grant is pending; the wire omits it."""
    pending = {"path": "/home/u/data", "status": "pending", "reason": "bindfs not installed"}
    message = p.validate(p.event("sandbox", box=BOX, pty=7, delivery=pending), p.SERVICE)
    assert isinstance(message, p.Message)
    assert message.fields["delivery"] == pending
    refusal = p.validate(
        p.event("sandbox", box=BOX, pty=7, delivery={**pending, "inside": ""}), p.SERVICE
    )
    assert refusal.msgid == "{field} must be an absolute path"


def test_free_json_is_kept_whole():
    """A free JSON value (state, PR records, tool arguments) is bounded, not
    shaped: its receiver re-validates it."""
    record = {"url": "https://github.com/o/r/pull/1", "future": {"deep": [True]}}
    message = p.validate(p.event("pr", session=ID, prs=[record]), p.SERVICE)
    assert message.fields["prs"] == [record]


@pytest.mark.parametrize("sender", [p.CLIENT, p.SERVICE])
def test_an_unknown_request_type_is_refused_with_unknown(sender):
    refusal = p.validate({"t": "editor.open", "id": 12, "path": "/x"}, sender)
    assert refusal == p.Refusal(12, "unknown", "Unknown message type: {type}", {"type": "editor.open"})
    assert refusal.to_message() == {
        "re": 12,
        "ok": False,
        "error": "unknown",
        "msgid": "Unknown message type: {type}",
        "args": {"type": "editor.open"},
    }


def test_an_unknown_event_type_is_refused_with_nobody_to_answer():
    refusal = p.validate({"t": "tree-changed", "cwd": "/x"}, p.SERVICE)
    assert isinstance(refusal, p.Refusal)
    assert refusal.error == p.ERROR_UNKNOWN
    assert refusal.re is None
    assert refusal.to_message() is None


@pytest.mark.parametrize(
    ("message", "msgid"),
    [
        ([], "A message must be a JSON object"),
        ("hello", "A message must be a JSON object"),
        ({"id": 1}, "A message needs a type"),
        ({"t": 5, "id": 1}, "A message needs a type"),
        ({"t": "Hello", "id": 1}, "A message needs a type"),
        ({"t": "x" * (p.TYPE_MAX + 1), "id": 1}, "A message needs a type"),
        ({"re": 1, "ok": True}, "A response needs the request it answers"),
        ({"t": "detach", "id": True, "pty": 1}, "The id must be an integer between 0 and {max}"),
        ({"t": "detach", "id": -1, "pty": 1}, "The id must be an integer between 0 and {max}"),
        ({"t": "detach", "id": 2**53, "pty": 1}, "The id must be an integer between 0 and {max}"),
        ({"t": "detach", "id": 1.0, "pty": 1}, "The id must be an integer between 0 and {max}"),
        ({"t": "detach", "id": None, "pty": 1}, "The id must be an integer between 0 and {max}"),
        ({"t": "detach", "id": "1", "pty": 1}, "The id must be an integer between 0 and {max}"),
    ],
)
def test_a_broken_envelope_is_refused(message, msgid):
    refusal = p.validate(message, p.CLIENT)
    assert isinstance(refusal, p.Refusal)
    assert refusal.error == p.ERROR_INVALID
    assert refusal.msgid == msgid
    refusal.msgid.format_map(refusal.args)


def test_request_ids_span_their_range():
    for request_id in (0, p.REQUEST_ID_MAX):
        message = p.validate(p.request("detach", request_id, pty=1), p.CLIENT)
        assert isinstance(message, p.Message)
        assert message.id == request_id


def test_a_request_without_an_id_is_refused():
    refusal = p.validate(p.event("prompt", pty=1, text="hi"), p.CLIENT)
    assert refusal == p.Refusal(None, "invalid", "{type} is a request and needs an id", {"type": "prompt"})


def test_an_event_with_an_id_is_refused_and_answered():
    refusal = p.validate(p.request("resize", 4, pty=1, cols=80, rows=24), p.CLIENT)
    assert refusal == p.Refusal(4, "invalid", "{type} is an event and takes no id", {"type": "resize"})


def test_validate_needs_a_known_sender():
    with pytest.raises(ValueError):
        p.validate(p.request("detach", 1, pty=1), "phone")


# ---- direction --------------------------------------------------------------------


def test_the_forms_either_peer_sends_are_the_two_of_a_reach_stream():
    either = {(name, kind) for name, kind, shape in _forms() if shape.sender == p.EITHER}
    assert either == EITHER_WAY
    for name, kind in EITHER_WAY:
        frame = _frame(name, kind, SAMPLES[(name, kind)])
        for peer in (p.CLIENT, p.SERVICE):
            message = p.validate(frame, peer)
            assert isinstance(message, p.Message), (name, peer, message)
            assert message.fields == SAMPLES[(name, kind)]
    with pytest.raises(ValueError):
        p.validate(p.event("reach.close", stream=1), p.EITHER)  # a sender is always one peer


ONE_WAY_FORMS = [form for form in FORMS if form not in EITHER_WAY]


@pytest.mark.parametrize(("name", "kind"), ONE_WAY_FORMS, ids=[f"{n}:{k}" for n, k in ONE_WAY_FORMS])
def test_a_form_from_the_wrong_peer_is_refused(name, kind):
    sender = _sender(name, kind)
    wrong = _other(sender)
    refusal = p.validate(_frame(name, kind, SAMPLES[(name, kind)]), wrong)
    assert isinstance(refusal, p.Refusal)
    assert refusal.error == p.ERROR_DIRECTION
    assert refusal.args == {"type": name, "peer": wrong}
    assert refusal.re == (5 if kind == p.REQUEST else None)


def test_state_set_goes_both_ways_in_its_two_forms():
    sample = SAMPLES[("state.set", p.REQUEST)]
    assert isinstance(p.validate(p.request("state.set", 1, **sample), p.CLIENT), p.Message)
    assert isinstance(p.validate(p.event("state.set", **sample), p.SERVICE), p.Message)
    assert p.validate(p.event("state.set", **sample), p.CLIENT).error == p.ERROR_DIRECTION


# ---- responses ----------------------------------------------------------------------


def test_a_refusal_response_validates():
    frame = p.refuse(3, "refused", "Can't allow {path}: {reason}", {"path": "/x", "reason": "no"})
    response = p.validate_response(p.decode(p.encode(frame)), "sandbox.allow")
    assert response == p.Response(
        3,
        False,
        {},
        error="refused",
        msgid="Can't allow {path}: {reason}",
        args={"path": "/x", "reason": "no"},
    )


def test_a_refusal_with_a_newer_code_is_kept():
    response = p.validate_response(p.refuse(3, "rate-limited", "Slow down"), "prompt")
    assert response.ok is False
    assert response.error == "rate-limited"
    assert response.args == {}


@pytest.mark.parametrize(
    ("frame", "msgid"),
    [
        ({"re": 1}, "{field} must be true or false"),
        ({"re": 1, "ok": 1}, "{field} must be true or false"),
        ({"re": 1, "ok": False, "msgid": "x"}, "{field} is missing"),
        ({"re": 1, "ok": False, "error": "Bad Code", "msgid": "x"}, "{field} is not well formed"),
        ({"re": 1, "ok": False, "error": "refused"}, "{field} is missing"),
        ({"re": 1, "ok": False, "error": "refused", "msgid": ""}, "{field} must not be empty"),
        (
            {"re": 1, "ok": False, "error": "refused", "msgid": "x", "args": {"a": [1]}},
            "{field} must be text, a number, true, false or null",
        ),
        (
            {"re": 1, "ok": False, "error": "refused", "msgid": "x", "args": {f"a{i}": 1 for i in range(33)}},
            "{field} must hold at most {max} items",
        ),
        ({"re": 1, "ok": True, "cols": 80, "rows": 24}, "{field} is missing"),
        ({"re": "1", "ok": True}, "A response needs the request it answers"),
        ({"re": -1, "ok": True}, "A response needs the request it answers"),
        ({"t": "attach", "re": 1, "ok": True}, "A response needs the request it answers"),
        ([], "A response needs the request it answers"),
    ],
)
def test_a_broken_response_is_refused(frame, msgid):
    refusal = p.validate_response(frame, "attach")
    assert isinstance(refusal, p.Refusal)
    assert refusal.re is None
    assert refusal.msgid == msgid


def test_unknown_reply_fields_are_dropped():
    response = p.validate_response(p.reply(1, **REPLIES["cut"], extra=1), "cut")
    assert response.fields == REPLIES["cut"]


def test_validate_response_needs_a_request_type():
    with pytest.raises(ValueError):
        p.validate_response(p.reply(1), "item")
    with pytest.raises(ValueError):
        p.validate_response(p.reply(1), "nonsense")


def test_builders_take_fields_named_like_their_parameters():
    assert p.event("tool", name="open_in_editor")["name"] == "open_in_editor"
    assert p.request("x", 1, name="n", request_id=2) == {"t": "x", "id": 1, "name": "n", "request_id": 2}
    assert p.reply(1, re_id=3) == {"re": 1, "ok": True, "re_id": 3}


def test_response_id():
    assert p.response_id({"re": 4, "ok": True}) == 4
    assert p.response_id({"re": True, "ok": True}) is None
    assert p.response_id({"t": "x", "re": 4}) is None
    assert p.response_id("x") is None


# ---- versions --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("own", "own_min", "peer", "peer_min", "agreed"),
    [
        (1, 1, 1, 1, 1),
        (2, 1, 1, 1, 1),  # an upgraded client keeps talking to the old service
        (1, 1, 2, 1, 1),  # ...and the old service agrees
        (3, 2, 1, 1, None),  # too far apart
        (1, 1, 3, 2, None),
        (2, 2, 2, None, 2),  # a peer naming no minimum speaks only its own
        (2, 1, 1, None, 1),
        (3, 3, 2, None, None),
    ],
)
def test_negotiate(own, own_min, peer, peer_min, agreed):
    assert p.negotiate(own, own_min, peer, peer_min) == agreed
    if peer_min is not None:
        assert p.negotiate(peer, peer_min, own, own_min) == agreed  # both sides agree


def test_negotiate_refuses_an_inverted_window():
    assert p.negotiate(1, 1, 1, 2) is None
    assert p.negotiate(1, 2, 1, 1) is None


# ---- JSON framing --------------------------------------------------------------------------


def test_encode_is_compact_and_keeps_unicode():
    assert p.encode({"t": "prompt", "id": 1, "text": "ü"}) == '{"t":"prompt","id":1,"text":"ü"}'


def test_encode_refuses_an_oversized_frame():
    p.encode({"t": "paint", "id": 1, "pty": 1, "text": "a" * (p.MAX_FRAME - 100)})
    with pytest.raises(ValueError):
        p.encode({"t": "paint", "id": 1, "pty": 1, "text": "a" * p.MAX_FRAME})
    with pytest.raises(ValueError):  # bytes, not characters
        p.encode({"text": "ü" * (p.MAX_FRAME // 2 + 1)})


def test_encode_refuses_what_json_cannot_carry():
    with pytest.raises(ValueError):
        p.encode({"x": float("nan")})
    with pytest.raises(ValueError):
        p.encode({"x": "\ud800"})


def test_decode_takes_text_and_bytes():
    assert p.decode('{"t":"subscribe","id":3}') == {"t": "subscribe", "id": 3}
    assert p.decode(b'{"t":"subscribe","id":3}') == {"t": "subscribe", "id": 3}


@pytest.mark.parametrize(
    "frame",
    [
        "[1]",
        '"x"',
        "{",
        '{"x": NaN}',
        '{"x": Infinity}',
        '{"x": -Infinity}',
        b"\xff\xfe",
        "[" * 100_000 + "]" * 100_000,
    ],
)
def test_decode_refuses_a_broken_frame(frame):
    with pytest.raises(ValueError):
        p.decode(frame)


def test_decode_refuses_an_oversized_frame():
    big = '{"x":"' + "a" * p.MAX_INCOMING + '"}'
    with pytest.raises(ValueError):
        p.decode(big)
    with pytest.raises(ValueError):
        p.decode(big.encode())


# ---- the binary header ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tag", "flags", "stream", "offset"),
    [
        (p.TAG_OUTPUT, p.FLAG_REDRAW, 1, 0),
        (p.TAG_OUTPUT, p.FLAG_REDRAW | p.FLAG_REDRAW_END, 7, 123456789),
        (p.TAG_INPUT, 0, 42, 2**40),
        (p.TAG_BLOB, 0, 0, 0),
        (p.U8_MAX, p.U8_MAX, p.U32_MAX, p.U64_MAX),
    ],
)
def test_header_round_trips(tag, flags, stream, offset):
    data = p.pack_header(tag, flags, stream, offset)
    assert len(data) == 16
    assert p.unpack_header(data) == p.Header(tag, flags, stream, offset, 0)


def test_header_is_big_endian_in_the_specs_order():
    data = p.pack_header(0x01, 0x02, 0x0A0B0C0D, 0x0102030405060708)
    assert data == bytes.fromhex("01 02 0000 0a0b0c0d 0102030405060708")


def test_header_reports_reserved_and_never_refuses_it():
    data = bytes.fromhex("01 00 beef 00000001 0000000000000000")
    assert p.unpack_header(data).reserved == 0xBEEF


@pytest.mark.parametrize("size", [0, 1, 15])
def test_a_short_header_is_refused(size):
    with pytest.raises(ValueError):
        p.unpack_header(bytes(size))
    with pytest.raises(ValueError):
        p.unpack_frame(bytes(size))


@pytest.mark.parametrize(
    ("tag", "flags", "stream", "offset"),
    [
        (p.U8_MAX + 1, 0, 1, 0),
        (-1, 0, 1, 0),
        (1, p.U8_MAX + 1, 1, 0),
        (1, 0, p.U32_MAX + 1, 0),
        (1, 0, -1, 0),
        (1, 0, 1, p.U64_MAX + 1),
        (1, 0, 1, -1),
        (True, 0, 1, 0),
        (1, 0, 1.0, 0),
    ],
)
def test_pack_header_refuses_out_of_range(tag, flags, stream, offset):
    with pytest.raises(ValueError):
        p.pack_header(tag, flags, stream, offset)


def test_frames_carry_their_payload():
    frame = p.pack_frame(p.TAG_OUTPUT, p.FLAG_REDRAW_END, 3, 99, b"\x1b[0mhi")
    header, payload = p.unpack_frame(frame)
    assert header == p.Header(p.TAG_OUTPUT, p.FLAG_REDRAW_END, 3, 99)
    assert payload == b"\x1b[0mhi"
    assert p.unpack_frame(p.pack_header(p.TAG_INPUT, 0, 3, 0)) == (p.Header(p.TAG_INPUT, 0, 3, 0), b"")


def test_pack_frame_refuses_an_oversized_payload():
    assert len(p.pack_frame(p.TAG_BLOB, 0, 1, 0, bytes(p.MAX_PAYLOAD))) == p.MAX_FRAME
    with pytest.raises(ValueError):
        p.pack_frame(p.TAG_BLOB, 0, 1, 0, bytes(p.MAX_PAYLOAD + 1))


def test_unpack_frame_refuses_over_the_incoming_cap():
    with pytest.raises(ValueError):
        p.unpack_frame(bytes(p.MAX_INCOMING + 1))


@pytest.mark.parametrize(
    ("tag", "sender", "error"),
    [
        (p.TAG_OUTPUT, p.SERVICE, None),
        (p.TAG_OUTPUT, p.CLIENT, "direction"),
        (p.TAG_INPUT, p.CLIENT, None),
        (p.TAG_INPUT, p.SERVICE, "direction"),
        (p.TAG_BLOB, p.CLIENT, None),
        (p.TAG_BLOB, p.SERVICE, None),
        (p.TAG_REACH, p.CLIENT, None),
        (p.TAG_REACH, p.SERVICE, None),
        (0x04, p.CLIENT, "unknown"),
        (0x06, p.CLIENT, "unknown"),
        (0x00, p.SERVICE, "unknown"),
    ],
)
def test_check_frame_enforces_tag_and_direction(tag, sender, error):
    refusal = p.check_frame(p.Header(tag, 0, 1, 0), sender)
    if error is None:
        assert refusal is None
    else:
        assert refusal.error == error
        assert refusal.re is None
        refusal.msgid.format_map(refusal.args)


def test_check_frame_wants_a_pty_for_terminal_bytes():
    assert p.check_frame(p.Header(p.TAG_OUTPUT, 0, 0, 0), p.SERVICE).error == p.ERROR_INVALID
    assert p.check_frame(p.Header(p.TAG_INPUT, 0, 0, 0), p.CLIENT).error == p.ERROR_INVALID
    assert p.check_frame(p.Header(p.TAG_BLOB, 0, 0, 0), p.CLIENT) is None


def test_check_frame_wants_a_stream_for_reach_bytes():
    for peer in (p.CLIENT, p.SERVICE):
        refusal = p.check_frame(p.Header(p.TAG_REACH, 0, 0, 0), peer)
        assert refusal.error == p.ERROR_INVALID and refusal.re is None
        refusal.msgid.format_map(refusal.args)
        assert p.check_frame(p.Header(p.TAG_REACH, p.FLAG_REACH_EOF, 1, 0), peer) is None
        assert p.check_frame(p.Header(p.TAG_REACH, 0, p.U32_MAX, p.U64_MAX), peer) is None


def test_only_the_client_marks_reach_bytes_as_stderr():
    """A command runs on the client, so its stderr only ever comes from
    there: the flag on a frame from the service is invalid, with or without
    the end-of-stream flag beside it."""
    assert p.check_frame(p.Header(p.TAG_REACH, p.FLAG_REACH_ERR, 4, 0), p.CLIENT) is None
    both = p.FLAG_REACH_ERR | p.FLAG_REACH_EOF
    assert p.check_frame(p.Header(p.TAG_REACH, both, 4, 0), p.CLIENT) is None
    for flags in (p.FLAG_REACH_ERR, both):
        refusal = p.check_frame(p.Header(p.TAG_REACH, flags, 4, 0), p.SERVICE)
        assert refusal.error == p.ERROR_INVALID
        refusal.msgid.format_map(refusal.args)


def test_reach_numbers_are_the_specs():
    assert p.CAP_REACH == "reach" and p.CAP_REACH_EXEC == "reach-exec"
    assert p.CHANNEL_REACH == "reach"
    assert p.CHANNELS == {"primary", "sync", "reach"}
    assert p.TAG_REACH == 0x05  # 0x04 is left free
    assert (p.FLAG_REACH_ERR, p.FLAG_REACH_EOF) == (0x01, 0x02)
    assert p.REACH_FRAME_MAX == 64 * 1024
    assert p.REACH_WINDOW == 256 * 1024
    assert p.REACH_FRAME_MAX <= p.MAX_PAYLOAD and p.REACH_FRAME_MAX <= p.REACH_WINDOW // 4
    assert (p.REACH_STREAMS_MAX, p.REACH_EXEC_MAX, p.REACH_ROUTES_MAX) == (64, 8, 32)
    assert p.REACH_OFFER_LIST_MAX == 256 and p.REACH_OFFER_LIST_MAX > p.REACH_ROUTES_MAX
    assert p.REACH_DIAL_S == 10
    assert (p.REACH_ARGV_MAX, p.REACH_ARG_MAX) == (256, 32 * 1024)
    assert p.REACH_KINDS == {"tcp", "exec"}


def test_a_shell_in_its_sessions_network_is_joined_or_ended_and_starts_joined():
    """`reach-shell`: the fact is told wherever a client meets the pty, and a
    message without it is an ordinary shell's, so nothing older is misread."""
    assert p.CAP_REACH_SHELL == "reach-shell" and p.PROTOCOL == p.MIN_PROTOCOL == 1
    entry = p.TYPES["panel.list"].request.reply["shells"].item.fields["reach"]
    told = (
        p.TYPES["attach"].request.reply["reach"], p.TYPES["pty.info"].request.reply["reach"],
        p.TYPES["pty"].event.fields["reach"], entry,
    )  # fmt: skip
    for spec in told:
        assert spec.choices == {"joined", "ended"} and not spec.required
    started = p.TYPES["spawn"].request.reply["reach"]
    assert started.choices == {"joined"} and not started.required


def test_what_runs_unseen_is_the_servers_own_word_and_needs_no_new_cap():
    """`unseen_command` and `front` ride on `shells-kept`; a client that writes
    the first has it dropped, or is `invalid` when it writes nothing else."""
    assert p.PROTOCOL == p.MIN_PROTOCOL == 1
    front = p.TYPES["panel.list"].request.reply["shells"].item.fields["front"]
    field = p.TYPES["item"].event.fields["unseen_command"]
    assert not front.required and not field.required
    assert "unseen_command" not in p.TYPES["store.flags"].request.fields
    message = {"t": "store.flags", "id": 3, "session": "sid-1", "unseen_command": True}
    alone = p.validate(dict(message), p.CLIENT)
    assert isinstance(alone, p.Refusal) and alone.error == p.ERROR_INVALID
    beside = p.validate({**message, "status": "open"}, p.CLIENT)
    assert isinstance(beside, p.Message)
    assert beside.get("status") == "open" and beside.get("unseen_command") is None


def test_a_reach_open_names_a_literal_address_never_a_name():
    def opened(**fields):
        return p.validate(p.event("reach.open", stream=1, pty=2, kind="tcp", **fields), p.SERVICE)

    assert isinstance(opened(host="10.0.0.7", port=22), p.Message)
    assert isinstance(opened(host="255.255.255.255", port=65535), p.Message)
    for host in ("nas.local", "localhost", "10.0.0.7:22", "10.0.0", "::1", " 10.0.0.7", "10.0.0.7\n"):
        assert opened(host=host, port=22).error == p.ERROR_INVALID, host
    for port in (0, 65536):
        assert opened(host="10.0.0.7", port=port).error == p.ERROR_INVALID
    # A stream is a nonzero u32, as the binary header carries it.
    for stream in (0, p.U32_MAX + 1):
        refusal = p.validate(p.event("reach.open", stream=stream, pty=2, kind="tcp"), p.SERVICE)
        assert refusal.error == p.ERROR_INVALID
    assert p.validate(p.event("reach.open", stream=1, pty=2, kind="udp"), p.SERVICE).error == p.ERROR_INVALID


def test_a_reach_offer_must_say_both_switches():
    """An offer with a switch left out is dropped, never read as on."""
    whole = {"pty": 7, "net": False, "exec": False}
    assert p.validate(p.event("reach.offer", **whole), p.CLIENT).fields == whole
    for missing in ("net", "exec", "pty"):
        partial = {k: v for k, v in whole.items() if k != missing}
        assert p.validate(p.event("reach.offer", **partial), p.CLIENT).error == p.ERROR_INVALID


def test_a_reach_offers_routes_are_held_loosely_so_its_switches_are_read():
    """An offer the table refuses is an offer (or a withdrawal) lost whole,
    so `routes` passes anything a server can clean: more entries than it
    uses, entries that are no network, entries that are no text. What the
    server says back is held to the networks themselves."""
    whole = {"pty": 7, "net": False, "exec": False}

    def offered(routes):
        return p.validate(p.event("reach.offer", **whole, routes=routes), p.CLIENT)

    many = ["10.0.0.0/8"] * (p.REACH_ROUTES_MAX + 1)
    for routes in (
        ["not a network"],
        ["1" * 19],
        ["2001:db8:1234:5678::/64"],
        many,
        [None, 7, True, 1.5, "10.0.0.0/8"],
        ["x" * p.ARG_TEXT_MAX],
        ["10.0.0.0/8"] * p.REACH_OFFER_LIST_MAX,
    ):
        assert offered(routes).fields == {**whole, "routes": routes}, routes
    # What is still refused is refused whole, and a server reads that as a withdrawal.
    for routes in (
        ["10.0.0.0/8"] * (p.REACH_OFFER_LIST_MAX + 1),
        [["10.0.0.0/8"]],
        [{"cidr": "10.0.0.0/8"}],
        ["x" * (p.ARG_TEXT_MAX + 1)],
        "10.0.0.0/8",
        {"0": "10.0.0.0/8"},
    ):
        assert offered(routes).error == p.ERROR_INVALID, routes
    # The `reach` event names networks and nothing else.
    said = p.TYPES["reach"].event.fields["routes"]
    assert (said.high, said.item.kind, said.item.high) == (p.REACH_ROUTES_MAX, p.K_STR, p.REACH_ROUTE_MAX)
    assert p.validate(p.event("reach", pty=1, routes=many), p.SERVICE).error == p.ERROR_INVALID
    assert p.validate(p.event("reach", pty=1, routes=["1" * 19]), p.SERVICE).error == p.ERROR_INVALID
    assert p.validate(p.event("reach", pty=1, routes=[7]), p.SERVICE).error == p.ERROR_INVALID


def test_the_stream_events_and_the_restart_come_from_their_peers():
    assert p.validate(p.event("reach.offer", pty=1, net=True, exec=False), p.SERVICE).error == "direction"
    assert p.validate(p.event("reach", pty=1), p.CLIENT).error == "direction"
    assert p.validate(p.event("reach.result", stream=1, ok=True), p.SERVICE).error == "direction"
    assert p.validate(p.event("reach.open", stream=1, pty=1, kind="exec"), p.CLIENT).error == "direction"
    restart = p.validate(p.request("reach.restart", 4, pty=1, ready=True), p.CLIENT)
    assert isinstance(restart, p.Message) and restart.fields == {"pty": 1, "ready": True}
    assert p.validate(p.request("reach.restart", 4, pty=1), p.CLIENT).error == p.ERROR_INVALID


def test_the_reach_settings_state_key_and_optional_types_are_listed():
    assert p.SERVICE_SETTINGS["reach_new_sessions"].kind == "boolean"
    assert p.SERVICE_SETTINGS["reach_exec"].kind == "boolean"
    key = p.STATE_KEYS["reach_sessions"]
    assert (key.form, key.writable) == ("map", False)
    reach = {name for name, entry in p.TYPES.items() if entry.family == p.CAP_REACH}
    assert reach <= set(p.OPTIONAL_TYPES)
    assert len({p.OPTIONAL_TYPES[name] for name in reach}) == 1
    assert p.TYPES["spawn"].request.fields["reach"].kind == p.K_BOOL
    assert not p.TYPES["spawn"].request.fields["reach"].required
    assert p.TYPES["service.status"].request.reply["reach"].high == p.ARG_TEXT_MAX


# ---- GTK-free, stdlib only ------------------------------------------------------------------------

_ALLOWED_IMPORTS = {"__future__", "json", "math", "re", "struct", "collections.abc", "dataclasses"}


def test_protocol_imports_only_the_standard_library():
    """Spec §4: nothing in collins/api/protocol.py imports GTK; both halves
    of the split import it, so it imports nothing of Collins either."""
    source = Path(p.__file__).read_text()
    imported = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "no relative imports"
            imported.add(node.module)
    assert imported <= _ALLOWED_IMPORTS


def test_importing_protocol_loads_no_gi():
    code = (
        "import sys; import collins.api.protocol; "
        "print(any(m == 'gi' or m.startswith('gi.') for m in sys.modules))"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=True,
        cwd=Path(__file__).resolve().parent.parent,
    )
    assert result.stdout.strip() == "False"


# -- the byte fits: an event at every bound still frames (PR-1.12a review) ---------------------

HEAVY = "\x01"  # six bytes once JSON-escaped: the heaviest a character gets in a frame


def _heavy(n: int) -> str:
    return HEAVY * n


def _heavy_path(n: int = p.PATH_MAX) -> str:
    return "/" + HEAVY * (n - 1)


def test_fit_text_bytes_keeps_the_longest_prefix_that_frames():
    assert p.fit_text_bytes("abc", 100) == "abc"
    fitted = p.fit_text_bytes(_heavy(1000), 6 * 100 + 2)
    assert fitted == _heavy(100) and p.json_bytes(fitted) == 602
    assert p.json_bytes(p.fit_text_bytes("ü" * 1000, 1001)) <= 1001
    assert p.fit_text_bytes("abc", 1) == ""


def test_the_byte_measures_do_not_raise_on_a_lone_surrogate():
    """A stash text with a lone surrogate (a torn paste) is measured, not
    raised on: the fit runs before the event's own validation, which is
    where such text is refused. `encode` still refuses it."""
    torn = "ab\ud800cd"
    assert p.json_bytes(torn) == 3 + 3 + 3  # quote + "ab", the surrogate's three, "cd" + quote
    assert p.fit_text_bytes(torn, 1000) == torn
    assert p.fit_text_bytes(torn * 100, 20).startswith("ab")
    assert p.fit_list_bytes([{"k": torn}], 1000) == [{"k": torn}]
    with pytest.raises(ValueError):
        p.encode({"text": torn})


def test_fit_list_bytes_keeps_the_longest_prefix_that_frames():
    items = [{"k": _heavy(10)} for _ in range(10)]
    one = p.json_bytes(items[0])
    assert p.fit_list_bytes(items, 2 + 3 * one + 2) == items[:3]
    assert p.fit_list_bytes(items, 10_000) == items
    assert p.fit_list_bytes(items, 1) == []
    assert p.fit_list_bytes([], 1) == []


def _full_bound_session_event() -> dict:
    """A `session` event with every foreign-content field at its bound,
    spelled in the heaviest character a frame carries, and the service's
    own identity fields at their realistic maxima (an options record with
    ADD_DIRS_MAX paths of PATH_MAX ASCII characters)."""
    handle = "s" + "9" * 127
    record = {"url": "https://github.com/o/r/pull/1", "number": 1, "title": _heavy(10_000)}
    attachment = {"key": _heavy_path(), "kind": "image", "caption": _heavy(10_000)}
    return {
        "t": "session",
        "pty": p.U32_MAX,
        "handle": handle,
        "session": handle,
        "fork": True,
        "provider": _heavy(p.SHORT_MAX),
        "options": {
            "model": "m" * p.MODEL_MAX,
            "effort": "e" * p.SHORT_MAX,
            "permission_mode": "p" * p.SHORT_MAX,
            "add_dirs": ["/" + "d" * (p.PATH_MAX - 1)] * p.ADD_DIRS_MAX,
            "worktree": True,
            "worktree_name": "w" * p.NAME_MAX,
            "sandbox": True,
            "sandbox_plan": "/" + "s" * (p.PATH_MAX - 1),
            "sandbox_box": BOX,
        },
        "continue_recent": True,
        "cwd": _heavy_path(),
        "agent_cwd": _heavy_path(),
        "pid": p.PID_MAX,
        "resolver_cwd": _heavy_path(),
        "initial_command": _heavy(p.PATH_MAX),
        "worktree_launch": True,
        "new_chat_prompt": _heavy(p.PREVIEW_MAX),
        "shells_follow_armed": True,
        "closing": True,
        "sandboxed": True,
        "sandbox_box": _heavy(p.ID_MAX),
        "sandbox_plan_path": _heavy_path(),
        "defaults_owed": True,
        "can_restart": True,
        "takes_prompt": True,
        "entered": {"text": _heavy(p.PREVIEW_MAX), "rows_below": p.MAX_ROWS},
        "prompt_block": _heavy(p.MSGID_MAX),
        "unstarted": True,
        "foreign_paste": True,
        "side_panel": {"columns": p.MAX_COLS, "of": p.MAX_COLS},
        "agent_running": True,
        "running_command": True,
        "model": _heavy(p.MODEL_MAX),
        "effort": _heavy(p.SHORT_MAX),
        "permission_mode": _heavy(p.SHORT_MAX),
        "transcript_path": _heavy_path(),
        "prs": p.fit_list_bytes([record] * p.PRS_MAX, p.SESSION_LIST_BYTES["prs"]),
        "lookup_empty": True,
        "touched_files": p.fit_list_bytes([_heavy_path()] * 64, p.SESSION_LIST_BYTES["touched_files"]),
        "attachments": p.fit_list_bytes([attachment] * 1000, p.SESSION_LIST_BYTES["attachments"]),
        "ledger_armed": True,
        "landed": True,
        "reset": True,
        "busy": True,
        "finished": True,
        "forked": handle,
    }


def test_a_session_event_at_every_bound_frames():
    """The review's finding: `pasted_back` x 256 x TEXT_MAX and a free
    `attachments` list could pass MAX_FRAME, which the socket's sender
    raises on — the event lost, the mirror stale. With the paste-back
    record out of the event and the lists fitted to their byte budgets,
    the worst event validates and frames."""
    event = _full_bound_session_event()
    checked = p.validate(dict(event), p.SERVICE)
    assert isinstance(checked, p.Message), getattr(checked, "msgid", None)
    assert set(checked.fields) == set(event) - {"t"}
    assert "pasted_back" not in p.SESSION_FIELDS and "paste_back_pending" not in p.SESSION_FIELDS
    frame = p.encode(event)  # raises over MAX_FRAME
    assert len(frame.encode("utf-8")) <= p.MAX_FRAME
    # Each list is as full as its budget allows and the budget bit: the
    # fit was exercised, not dodged.
    for name, budget in p.SESSION_LIST_BYTES.items():
        items = event[name]
        assert items and p.json_bytes(items) <= budget, name
        assert p.json_bytes(items + [items[0]]) > budget, name


def test_a_cut_event_at_its_bound_frames():
    """A seed of TEXT_MAX characters is over the frame once escaped
    (`hosting.CutSink._tell` cut it by characters); fitted by bytes to
    EVENT_TEXT_BYTES it frames with the event's other fields at their bound."""
    text = p.fit_text_bytes(_heavy(p.TEXT_MAX), p.EVENT_TEXT_BYTES)
    assert len(text) < p.TEXT_MAX and p.json_bytes(text) <= p.EVENT_TEXT_BYTES
    event = {"t": "cut", "pty": p.U32_MAX, "handle": "c" + "9" * 127, "state": "seeded", "text": text}
    assert isinstance(p.validate(dict(event), p.SERVICE), p.Message)
    assert len(p.encode(event).encode("utf-8")) <= p.MAX_FRAME
    stash = {"t": "composer", "pty": p.U32_MAX, "what": "stash", "text": text}
    assert isinstance(p.validate(dict(stash), p.SERVICE), p.Message)
    assert len(p.encode(stash).encode("utf-8")) <= p.MAX_FRAME
    # A plain text that frames is kept whole: the bound bites only when it must.
    plain = "a" * (p.EVENT_TEXT_BYTES - 2)
    assert p.fit_text_bytes(plain, p.EVENT_TEXT_BYTES) == plain


def test_split_reply_does_not_serialise_a_field_that_alone_passes_the_frame(monkeypatch):
    """Nit 10 of PR 608's review: `split_reply` dumped the whole reply to
    measure it before chunking, a second serialisation of a 64 MiB stdout
    on the service's main loop. A field longer than the frame is chunked
    without the measure; a reply that might fit is still measured once."""
    import json

    dumps: list[int] = []
    real = json.dumps

    def counting(value, **kwargs):
        dumps.append(len(str(value.get(p.CHUNKED_FIELD, ""))) if isinstance(value, dict) else -1)
        return real(value, **kwargs)

    monkeypatch.setattr(json, "dumps", counting)
    big = {"re": 3, "ok": True, p.CHUNKED_FIELD: "x" * (p.MAX_FRAME + 1)}
    frames, slim = p.split_reply(big)
    assert frames and slim["stdout_chunked"] and slim["stdout_bytes"] == p.MAX_FRAME + 1
    assert all(size <= 64 for size in dumps), dumps  # only the slim reply's encode measured the field
    del dumps[:]
    small = {"re": 3, "ok": True, p.CHUNKED_FIELD: "y" * 100}
    assert p.split_reply(small) == ([], small)
    assert len(dumps) == 1


def test_a_walks_paths_and_a_listings_entries_chunk_as_json():
    """PR-2.4: 20 000 deep paths take a walk's reply past a frame; the
    list travels as its JSON in TAG_BLOB frames and joins back as the
    list."""
    paths = [f"src/{'deep/' * 20}file{index:05d}.py" for index in range(p.FS_WALK_MAX)]
    reply = {"re": 9, "ok": True, "paths": paths, "truncated": False}
    frames, slim = p.split_reply(reply)
    assert frames and "paths" not in slim and slim["paths_chunked"] is True
    data = b"".join(p.unpack_frame(frame)[1] for frame in frames)
    joined = p.join_reply(slim, data)
    assert joined["paths"] == paths and "paths_chunked" not in joined
    assert p.join_reply(slim, data[:-1]) is None
    assert not isinstance(p.validate_response(joined, "fs.walk"), p.Refusal)
    # A chunked list field whose JSON is not a list is refused at the join.
    odd = b'{"a": 1}'
    assert p.join_reply({**slim, "paths_bytes": len(odd)}, odd) is None


def test_a_pastes_results_chunk_as_json_at_the_tables_bound():
    """PR-2.5 (D42, M2 of PR 613's review): FS_PASTE_MAX results, each
    echoing a source and a target at PATH_MAX with a message at its bound,
    are far past a frame; the list travels as its JSON in TAG_BLOB frames
    and validates back as the reply."""
    results = [
        {
            "source": "/" + "s" * (p.PATH_MAX - 1),
            "target": "/" + "t" * (p.PATH_MAX - 1),
            "mtime": 1700000000000000,
            "error": None,
            "message": "m" * p.ARG_TEXT_MAX,
        }
        for _ in range(p.FS_PASTE_MAX)
    ]
    reply = {"re": 9, "ok": True, "results": results}
    frames, slim = p.split_reply(reply)
    assert frames and "results" not in slim and slim["results_chunked"] is True
    assert len(frames) > 1 and all(len(frame) <= p.MAX_FRAME for frame in frames)
    data = b"".join(p.unpack_frame(frame)[1] for frame in frames)
    joined = p.join_reply(slim, data)
    assert joined["results"] == results and "results_chunked" not in joined
    assert not isinstance(p.validate_response(joined, "fs.paste"), p.Refusal)
    assert p.join_reply(slim, data[:-1]) is None
    # `pr.sweep`'s `results` is a map, never chunked: a reply past a frame
    # with only that field raises as it did.
    with pytest.raises(ValueError):
        p.split_reply({"re": 9, "ok": True, "results": {str(i): [] for i in range(300_000)}})


def test_a_paste_results_error_is_an_open_string():
    """S5 of PR 613's review: a string the service sends is bounded and
    mapped by the receiver, never `choices`: a newer service's rule does
    not fail the whole reply after the files moved."""
    result = {"source": "/p/a", "target": None, "mtime": None, "error": "newer_rule", "message": ""}
    checked = p.validate_response({"re": 9, "ok": True, "results": [result]}, "fs.paste")
    assert not isinstance(checked, p.Refusal) and checked.fields["results"][0]["error"] == "newer_rule"
    too_long = {"re": 9, "ok": True, "results": [{**result, "error": "x" * (p.SHORT_MAX + 1)}]}
    assert isinstance(p.validate_response(too_long, "fs.paste"), p.Refusal)
    assert "placed" not in p.TYPES["fs.paste"].request.reply


def test_fs_names_chunks_as_json_like_a_walks_paths():
    """PR-2.6 review: 5000 names of 255 characters are past a frame."""
    names = [f"{index:05d}-{'n' * 249}" for index in range(p.FS_NAMES_MAX)]
    reply = {"re": 4, "ok": True, "names": names, "truncated": False}
    assert not isinstance(p.validate_response(reply, "fs.names"), p.Refusal)
    frames, slim = p.split_reply(reply)
    assert frames and "names" not in slim and slim["names_chunked"] is True
    data = b"".join(p.unpack_frame(frame)[1] for frame in frames)
    assert p.join_reply(slim, data)["names"] == names
    assert "names" in p.CHUNKED_JSON_FIELDS and "names" in p.CHUNKED_FIELDS


# -- the path picker's two (PR-3.2, D60) -----------------------------------------------------


def test_the_pickers_two_ride_the_files_cap_and_take_the_services_home():
    """`fs.dirs` and `fs.newdir` (D60): behind CAP_FILES with no PROTOCOL
    bump (PR-2.5's precedent), a `~`-led path taken as `fs.stat`'s, and
    no `root` field: a request is confined or it is not."""
    assert p.CAP_FILES in p.CAPABILITIES

    def refused(name: str, path: str, **fields) -> bool:
        message = {"t": name, "id": 1, "path": path, "hidden": False, **fields}
        return isinstance(p.validate(message, p.CLIENT), p.Refusal)

    for name in ("fs.dirs", "fs.newdir"):
        kind = p.TYPES[name]
        assert "root" not in kind.request.fields
        assert kind.request.fields["path"].kind == p.K_HOME_PATH
        assert not refused(name, "~")
        assert not refused(name, "/srv/p")
        assert refused(name, "~other/x")
        assert refused(name, "relative")
    # `hidden` is required.
    assert isinstance(p.validate({"t": "fs.dirs", "id": 1, "path": "/srv"}, p.CLIENT), p.Refusal)


def test_fs_dirs_rows_are_bounded_names_and_a_symlink_flag():
    row = p.TYPES["fs.dirs"].request.reply["entries"].item
    assert set(row.fields) == {"name", "symlink"}
    assert p.TYPES["fs.dirs"].request.reply["entries"].high == p.FS_LIST_MAX
    long = {**REPLIES["fs.dirs"], "entries": [{"name": "x" * (p.FS_NAME_MAX + 1), "symlink": False}]}
    assert isinstance(p.validate_response(p.reply(1, **long), "fs.dirs"), p.Refusal)
    no_flag = {**REPLIES["fs.dirs"], "entries": [{"name": "x"}]}
    assert isinstance(p.validate_response(p.reply(1, **no_flag), "fs.dirs"), p.Refusal)
    assert "entries" in p.CHUNKED_JSON_FIELDS  # chunked past a frame, as fs.list's


def test_debug_local_is_a_debug_request():
    assert p.TYPES["debug.local"].request.fields["local"].kind == p.K_BOOL
