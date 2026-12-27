# New in the ghackett fork of agent-session-manager (GPL-3.0).
"""App-side plumbing for the session MCP tools, kept free of GTK.

Everything the socket service and command builders need that isn't a widget:
the tool table served to sessions, argument validation, the newline-delimited
JSON framing shared with the shim, and the per-instance runtime paths plus
the `--mcp-config` file they point at. The split mirrors `proctree.py` /
`chats.py`: no GTK imports, so CI (which has no typelibs) can test the whole
protocol. The tool *handlers* live with the widgets they drive, in `app.py`.

The shim (`mcp_shim.py`) deliberately imports nothing from this package —
wire constants it shares are mirrored there by hand.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import shlex
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from . import APP_ID, DEBUG_APP_ID, diffmodel, diffnotes
from .claudemodels import EFFORT_LEVELS
from .sessions import worktree_project_root

# One frame on the shim↔app socket never legitimately approaches this; a line
# that does is garbage or an attack, not a tool call. Mirrored in mcp_shim.py.
MAX_LINE = 1024 * 1024

# read_terminal's caps: how much of the panel shells' scrollback one call
# carries. The default is a generous screenful-and-then-some; the maximum is
# where terminal_reply's own frame-budget shrinking takes over anyway.
TERMINAL_DEFAULT_LINES = 200
TERMINAL_MAX_LINES = 2000
TERMINAL_REASON_MAX = 200  # characters of why no terminal could be opened
# How long a shell a terminal tool has just typed into counts as busy, in
# seconds: its foreground says nothing until it has read the line and forked,
# so a second call would type behind the first. It counts for as long as what
# was typed has not been read, too (a shell still starting), up to the second.
TOOL_TYPED_HOLD_S = 1.0
TOOL_TYPED_HOLD_MAX_S = 30.0

# diff_context's cap on the patch text one reply carries (the spec's 200 kB):
# past it the remaining files' patches are left out and the reply says so.
DIFF_CONTEXT_PATCH_BYTES = 200_000

# The most a note's summary or rationale may hold: diffnotes' cap, which
# annotate_diff's schema below states so the two can't drift apart.
NOTE_MAX_CHARS = diffnotes.NOTE_MAX_CHARS

# The longest URL open_in_browser takes: well past any page an agent means
# (a GitHub search, a CI run's log anchor), short of anything a browser or
# a portal would choke on.
BROWSER_URL_MAX = 4096

# What both terminal tools say of a Network terminal (`shell_kind`).
_NETWORK_TERMINALS = (
    "A Network terminal is on the network of the user's own computer, as this "
    "session is; an Ended network terminal has no network at all, and is only "
    "used when named by its number."
)

# The tools Collins serves to sessions, in MCP's own tool shape (the app
# hands these to the shim verbatim for `tools/list`). A tool earns its place
# only if it needs the app — anything the agent can do from its shell stays
# out. Every entry here re-opens the permissions question in the spec:
# capability creep is a security decision, not just a feature decision.
#
# Descriptions are agent-facing English, deliberately untranslated.
TOOLS: list[dict] = [
    {
        "name": "set_session_title",
        "description": (
            "Rename this session in Collins. Sets the user-visible title on "
            "the session's tab and sidebar entry — keep it short, like a good "
            "commit subject, and update it if the work pivots."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "title": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 200,
                    "description": "The new session title.",
                },
            },
            "required": ["title"],
            "additionalProperties": False,
        },
    },
    {
        "name": "open_in_editor",
        "description": (
            "Open a file in this session's Collins editor pane, optionally at "
            "a line — put a file on the user's screen instead of hoping they "
            "click a path in the terminal. The file must be inside the "
            "session's project."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 4096,
                    "description": (
                        "The file to open; a relative path resolves against "
                        "the working directory, then the project root."
                    ),
                },
                "line": {
                    "type": "integer",
                    "minimum": 1,
                    "description": "1-based line to place the cursor on.",
                },
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "show_diff",
        "description": (
            "Open this session's Collins git page — the native diff view "
            "beside the terminal — on a diff, and optionally point it at a "
            "file, a line or a hunk: put a change on the user's screen "
            "instead of pasting a diff or asking them to run git. 'what' is "
            "one of 'unstaged' (the working tree), 'staged' (the index), "
            "'branch' (the current branch against its parent), or a commit — "
            "any ref git resolves: a sha, HEAD~1, a branch or tag name. Reach "
            "for it when the user should look at a change: 'show me what you "
            "did', a review, a commit to walk through, the hunk a test "
            "failure points at. The page is shown without taking the user's "
            "keyboard. The reply names what loaded and, with a file, what was "
            "revealed: the file's hunk count and the hunk the view landed "
            "on (1-based, the number annotate_diff and diff_context use). "
            "Once the page is open, diff_context reads it back, and "
            "annotate_diff / highlight_diff put your notes and marks on it."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "what": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 128,
                    "description": (
                        "'unstaged', 'staged', 'branch', or a commit ref "
                        "(sha, HEAD~2, a branch or tag name) to show."
                    ),
                },
                "file": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 4096,
                    "description": (
                        "A file in that diff to move the view to, as a "
                        "path relative to the repository root (an absolute "
                        "path inside the repository works too). It must "
                        "have changes in the diff being shown."
                    ),
                },
                "line": {
                    "type": "integer",
                    "minimum": 1,
                    "description": (
                        "1-based line number to reveal within 'file', on "
                        "'side' (the new side by default); omit both this "
                        "and 'hunk' to land on the file's first hunk. Needs "
                        "'file'; exclusive with 'hunk'."
                    ),
                },
                "hunk": {
                    "type": "integer",
                    "minimum": 1,
                    "description": (
                        "1-based hunk of 'file' to reveal, in the order the "
                        "diff lists them (diff_context numbers them the same "
                        "way). Needs 'file'; exclusive with 'line'."
                    ),
                },
                "side": {
                    "type": "string",
                    "enum": ["old", "new"],
                    "description": (
                        "Which side 'line' counts on: 'new' (the default — "
                        "the file as it is after the change) or 'old' (the "
                        "file before it; a deleted line only has an old "
                        "number). Needs 'file'."
                    ),
                },
            },
            "required": ["what"],
            "additionalProperties": False,
        },
    },
    {
        "name": "diff_context",
        "description": (
            "Read back what this session's Collins git page is showing — "
            "the diff the user is looking at, so you can talk about the "
            "same hunk: which diff is loaded, the file and hunk the user is "
            "on and any lines they have selected, every file in the diff "
            "with its hunks (1-based, with each hunk's old and new line "
            "ranges — null on a side the hunk has no lines on, like a new "
            "file's old side), and optionally the patch text and the notes "
            "on the page (the user's and yours). Reach for it when the user "
            "says 'this hunk', 'the selected lines', 'what I'm looking at', "
            "or before annotating. The page must be open: show_diff opens "
            "it. The reply is one JSON object; one too large to send is "
            "shrunk (patches, hunk lists, notes, files, the selection's "
            "text, in that order) and carries a 'truncated' key."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "files": {
                    "type": "boolean",
                    "description": (
                        "List every file in the diff with its hunks and "
                        "their ranges (default true)."
                    ),
                },
                "patch": {
                    "type": "boolean",
                    "description": (
                        "Include each file's patch text (default false). "
                        f"Capped at {DIFF_CONTEXT_PATCH_BYTES // 1000} kB in "
                        "total; a truncated reply says so."
                    ),
                },
                "notes": {
                    "type": "boolean",
                    "description": (
                        "Include the notes on the page — id, source ('user' "
                        "or 'agent'), file, side, line, summary, rationale, "
                        "author — and the highlights (default false)."
                    ),
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "annotate_diff",
        "description": (
            "Put notes on this session's Collins git page: a card under the "
            "hunk, anchored to a line, that the user reads beside the code "
            "— review findings, an explanation of a change, a question "
            "about a line. Each note names a file in the loaded diff and "
            "exactly one of a line (1-based, on 'side', new by default) or "
            "a hunk (1-based). The whole batch is checked against the diff "
            "first: a file that isn't in it or a line no hunk carries "
            "refuses the batch, nothing lands, and the reply names the "
            "offender. Reach for it instead of pasting line-by-line "
            "commentary in the terminal. The page must be open on the right "
            "diff (show_diff); with 'focus' the view scrolls to the first "
            "note. The reply lists the note ids (clear_diff_marks removes "
            "them)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "notes": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 100,
                    "description": "The notes to add, 1–100 per call.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "file": {
                                "type": "string",
                                "minLength": 1,
                                "maxLength": 4096,
                                "description": (
                                    "The file, as a path relative to the "
                                    "repository root (or absolute, inside "
                                    "it); it must be in the loaded diff."
                                ),
                            },
                            "side": {
                                "type": "string",
                                "enum": ["old", "new"],
                                "description": (
                                    "Which side 'line' counts on: 'new' (the "
                                    "default) or 'old'."
                                ),
                            },
                            "line": {
                                "type": "integer",
                                "minimum": 1,
                                "description": (
                                    "1-based line on that side; it must be in "
                                    "one of the file's hunks. Exclusive with "
                                    "'hunk'."
                                ),
                            },
                            "hunk": {
                                "type": "integer",
                                "minimum": 1,
                                "description": (
                                    "1-based hunk of the file (the note "
                                    "anchors on its first line). Exclusive "
                                    "with 'line'."
                                ),
                            },
                            "summary": {
                                "type": "string",
                                "minLength": 1,
                                "maxLength": NOTE_MAX_CHARS,
                                "description": (
                                    "The note's headline — one line, what the "
                                    "user should know about that spot."
                                ),
                            },
                            "rationale": {
                                "type": "string",
                                "minLength": 1,
                                "maxLength": NOTE_MAX_CHARS,
                                "description": (
                                    "The longer explanation shown under the "
                                    "summary; plain text, may span lines."
                                ),
                            },
                            "author": {
                                "type": "string",
                                "minLength": 1,
                                "maxLength": 80,
                                "description": (
                                    "Who is speaking, shown on the card — "
                                    "'reviewer', a subagent's name; omit for "
                                    "plain 'Agent'."
                                ),
                            },
                        },
                        "required": ["file", "summary"],
                        "additionalProperties": False,
                    },
                },
                "focus": {
                    "type": "boolean",
                    "description": (
                        "Scroll the view to the first note (default false). "
                        "Never takes the user's keyboard."
                    ),
                },
            },
            "required": ["notes"],
            "additionalProperties": False,
        },
    },
    {
        "name": "highlight_diff",
        "description": (
            "Mark character ranges of lines in this session's Collins git "
            "page — attention marks the user sees in the diff, such as the "
            "identifier a finding is about, the token that changed, every "
            "call site of a function. Each mark names a file in the loaded "
            "diff, a line (1-based on 'side', new by default) and a "
            "[start, end) range in characters of that line's text, with a "
            "tone. Checked whole like annotate_diff: one bad address refuses "
            "the batch and the reply names it. The page must be open "
            "(show_diff). The reply is the count."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "marks": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 500,
                    "description": "The ranges to mark, 1–500 per call.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "file": {
                                "type": "string",
                                "minLength": 1,
                                "maxLength": 4096,
                                "description": (
                                    "The file, as a path relative to the "
                                    "repository root (or absolute, inside "
                                    "it); it must be in the loaded diff."
                                ),
                            },
                            "side": {
                                "type": "string",
                                "enum": ["old", "new"],
                                "description": "'new' (the default) or 'old'.",
                            },
                            "line": {
                                "type": "integer",
                                "minimum": 1,
                                "description": (
                                    "1-based line on that side; it must be in "
                                    "one of the file's hunks."
                                ),
                            },
                            "start": {
                                "type": "integer",
                                "minimum": 0,
                                "description": (
                                    "First character of the range, 0-based, "
                                    "counted in code points of the line's "
                                    "text (without the diff's +/- sign)."
                                ),
                            },
                            "end": {
                                "type": "integer",
                                "minimum": 1,
                                "description": (
                                    "One past the last character; must be "
                                    "greater than 'start' and within the line."
                                ),
                            },
                            "tone": {
                                "type": "string",
                                "enum": ["match", "current", "info", "warning", "error", "dim"],
                                "description": (
                                    "How the range is painted: 'match' (the "
                                    "default), 'current', 'info', 'warning', "
                                    "'error' or 'dim'."
                                ),
                            },
                        },
                        "required": ["file", "line", "start", "end"],
                        "additionalProperties": False,
                    },
                },
                "focus": {
                    "type": "boolean",
                    "description": (
                        "Scroll the view to the first mark (default false). "
                        "Never takes the user's keyboard."
                    ),
                },
            },
            "required": ["marks"],
            "additionalProperties": False,
        },
    },
    {
        "name": "clear_diff_marks",
        "description": (
            "Remove notes and highlights from this session's Collins git "
            "page: the ones annotate_diff and highlight_diff put there, on "
            "every file or one file. Notes the user typed themselves are "
            "kept unless 'user' is true. With neither 'notes' nor "
            "'highlights' given, both are cleared; one given alone names "
            "what to clear ('notes': true — the notes only; 'notes': false "
            "— the highlights only). The reply counts what went."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "file": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 4096,
                    "description": (
                        "Only this file's marks (a path relative to the "
                        "repository root, or absolute inside it); omit for "
                        "every file."
                    ),
                },
                "notes": {
                    "type": "boolean",
                    "description": "Clear the notes (yours; the user's too with 'user').",
                },
                "user": {
                    "type": "boolean",
                    "description": (
                        "Also drop the notes the user wrote (default false)."
                    ),
                },
                "highlights": {
                    "type": "boolean",
                    "description": "Clear the highlights.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "show_image",
        "description": (
            "Show the user an image inline in this session's Collins window — "
            "screenshots, plots, renders, or any picture they asked to see. "
            "This is the default way to put an image in front of the user: "
            "use it whenever they say 'show me', 'let me see', 'display', or "
            "ask for a picture, chart, or screenshot, and any time you'd say "
            "'look at this' without making them click. Prefer it over "
            "delivering the image as a file attachment — send a file only "
            "when the user needs the file itself to keep, download, or open "
            "in another app. Any readable image file works, inside the "
            "project or not, and so does an http(s) URL — Collins fetches "
            "it, so don't spend a download of your own first."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 4096,
                    "description": (
                        "The image to show: a file path, or an http(s) URL "
                        "Collins downloads. A relative path resolves against "
                        "the working directory, then the project root."
                    ),
                },
                "caption": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 300,
                    "description": (
                        "A short caption shown under the image — what the "
                        "user is looking at, or what to notice in it."
                    ),
                },
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
    {
        "name": "notify_user",
        "description": (
            "Send the user a notification from this session, for when you "
            "need them back: a question you're blocked on, or the finish "
            "they asked to be told about. Collins titles it with the session "
            "and clicking it opens this session's tab, so the message only "
            "has to say the thing — 'Tests pass, ready to push?'. It shows "
            "as a card inside Collins when the user is there but in another "
            "session, as a desktop notification when they are away, and "
            "goes straight into their notification history when they are "
            "looking at this very session; the reply says which. It "
            "interrupts whatever they're doing, so don't narrate progress "
            "with it, and don't repeat one the user hasn't come back from."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "message": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 500,
                    "description": (
                        "What to tell the user; a sentence or two, since "
                        "notifications are truncated on most desktops."
                    ),
                },
            },
            "required": ["message"],
            "additionalProperties": False,
        },
    },
    {
        "name": "attach_pr",
        "description": (
            "Attach a GitHub pull request to this session in Collins, so it "
            "shows on the session's footer and sidebar row with live CI "
            "status. Collins links the PRs that appear in this session's own "
            "output automatically — reach for this when one it can't see "
            "belongs here: a PR opened by a subagent, opened outside this "
            "session, or one this session is reviewing rather than authoring."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 300,
                    "description": (
                        "The pull request's full URL, e.g. "
                        "https://github.com/owner/repo/pull/123."
                    ),
                },
            },
            "required": ["url"],
            "additionalProperties": False,
        },
    },
    {
        "name": "start_session",
        "description": (
            "Start a NEW agent session in Collins, in the background, and hand "
            "it a prompt to begin on — a sibling of yours working in parallel "
            "while you keep going. When the user asks for a new session, this "
            "is the tool to use unless they say otherwise. It opens in a tab that never takes the "
            "user's tab selection, keyboard focus, or view: they find it as a "
            "new session row in the sidebar, the same as any session, and it "
            "rings and flashes if it needs them. Returns the new session's id "
            "(and the directory it started in) once the prompt is submitted. "
            "Reach for it to spread a self-contained piece of work to a fresh "
            "agent — an independent change, a long job to babysit, an "
            "exploration to run alongside your own — rather than doing it "
            "inline. The spawned session gets these same Collins tools, so it "
            "can spawn its own; a prompt is required because a session with "
            "nothing to do is a leaked process. A session running inside a "
            "Collins sandbox spawns siblings inside a sandbox that reaches "
            "what this session's did when it was launched, around a home "
            "directory of the sibling's own: the sibling's directory must "
            "then lie inside that sandbox's workspace or one of the "
            "directories it was launched with; nothing written to $HOME "
            "is shared between the two, and a directory the user allows "
            "one of them later is that one's alone."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {
                    "type": "string",
                    "minLength": 1,
                    # The socket frame caps at MAX_LINE (1 MiB); this leaves a
                    # wide margin, and a prompt this long is a design smell
                    # regardless.
                    "maxLength": 50_000,
                    "description": (
                        "The prompt the new session starts on — submitted to "
                        "it the moment its input box is ready, as if typed and "
                        "sent. May be multiple lines; make it self-contained, "
                        "since no one is watching the box to add to it."
                    ),
                },
                "cwd": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 4096,
                    "description": (
                        "The directory to start the session in. Defaults to "
                        "your own current working directory. Must be an "
                        "existing directory; it need not be a project Collins "
                        "already lists — a new one appears in the sidebar for "
                        "it."
                    ),
                },
                "worktree": {
                    "type": "boolean",
                    "description": (
                        "Force starting in a fresh git worktree on or off. "
                        "Omit to use the project's usual setting. Ignored "
                        "outside a git checkout. The result says where the "
                        "session really started, and why if it has no worktree."
                    ),
                },
                "permission_mode": {
                    "type": "string",
                    # The provider's own permission_modes() values, minus
                    # bypassPermissions — handing a sibling that would be
                    # privilege the user never saw, so it is refused in the
                    # handler (the only human gate on this call is your MCP
                    # permission prompt). The enum tracks the sole MCP-serving
                    # provider's modes; the handler re-checks against the live
                    # provider list.
                    "enum": ["plan", "acceptEdits", "bypassPermissions"],
                    "description": (
                        "Permission mode for the new session: 'plan' "
                        "(read-only) or 'acceptEdits'. Omit to inherit your "
                        "own session's current mode. 'bypassPermissions' is "
                        "refused (and never inherited)."
                    ),
                },
                "model": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 80,
                    "description": (
                        "Model for the new session — anything the CLI's "
                        "--model takes: an alias ('opus', 'sonnet', 'haiku') "
                        "or a full model id. Omit to run it on the same model "
                        "your own session is on right now."
                    ),
                },
                "effort": {
                    "type": "string",
                    # The CLI's own --effort levels, weakest first; the same
                    # catalogue the footer's effort menu offers.
                    "enum": list(EFFORT_LEVELS),
                    "description": (
                        "Effort level for the new session — what the CLI's "
                        "--effort takes: 'low', 'medium', 'high', 'xhigh' or "
                        "'max'. Omit to run it at the effort your own session "
                        "is answering at right now (the CLI's default when "
                        "that isn't known)."
                    ),
                },
                "client_network": {
                    "type": "boolean",
                    "description": (
                        "Whether the new session starts able to use the "
                        "network of the user's own machine (the Network box "
                        "of its Client access chip), which runs it in a "
                        "network namespace. Omit to do as your own session "
                        "does, or as the user's setting says when yours can't. "
                        "Pass false for an ordinary session on this machine's "
                        "own network: when the user asks for one, or for work "
                        "the namespace gets in the way of (sudo and other "
                        "setuid programs, ssh's system-wide config). True "
                        "lends it nothing by itself: the user's machine "
                        "passes on what it lends your session."
                    ),
                },
            },
            "required": ["prompt"],
            "additionalProperties": False,
        },
    },
    {
        # The one tool that reads anything back to the agent — including
        # whatever the user typed into their own shells, echoed passwords
        # and all. The user's gates are the CLI's per-session permission
        # prompt and the Preferences switch, same as every tool here; what
        # keeps this one honest is that it only ever reads, and only the
        # calling session's own panel.
        "name": "read_terminal",
        "description": (
            "Read the terminal-panel tabs open alongside this session in "
            "Collins — the plain shells the user runs next to you (the "
            "Ctrl+J panel, tabs titled 'Terminal 1', 'Terminal 2', …). "
            "Returns each one's text, scrollback included: the commands "
            "typed into it, their output, and whatever a still-running "
            "command has printed so far. Reach for it when the user refers "
            "to something in their own terminal — 'the error over there', a "
            "server they left running, a command they tried — instead of "
            "asking them to paste it. Reading is all this does: it cannot "
            "type into a shell, and it says so when no panel terminal is "
            f"open. {_NETWORK_TERMINALS} From a session running inside a Collins sandbox, only "
            "the sandboxed shells (tabs titled 'Sandboxed shell N', running "
            "inside the same sandbox) are readable."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "terminal": {
                    "type": "integer",
                    "minimum": 1,
                    "description": (
                        "Which terminal to read, by the number in its tab "
                        "title ('Terminal 2' → 2). Omit to read all of them."
                    ),
                },
                "lines": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": TERMINAL_MAX_LINES,
                    "description": (
                        "Trailing lines to return per terminal — the end of "
                        "the scrollback, where the latest output is. "
                        f"Defaults to {TERMINAL_DEFAULT_LINES}."
                    ),
                },
            },
            "additionalProperties": False,
        },
    },
    {
        # read_terminal's writing half, and the more consequential one: it
        # types into a shell the user owns. Its guardrails are visibility
        # and consent — the command runs where the user can watch it (the
        # target is revealed, never a hidden strip), a terminal with a
        # command already running is refused rather than typed into, and
        # the CLI's permission prompt plus the Preferences switch gate it
        # like every tool here.
        "name": "run_in_terminal",
        "description": (
            "Type a command into one of this session's terminal-panel tabs "
            "in Collins and run it — visibly, in the user's own split "
            "terminal (the Ctrl+J panel), where they can watch it, interact "
            "with it, and keep the shell afterwards. The terminal is opened "
            "if none exists, and brought on screen if hidden. Reach for it "
            "when the user should own or watch what runs — a dev server, a "
            "REPL, a watch task, anything they asked to have running in "
            "their terminal — not for your own work: ordinary commands "
            "belong in your normal shell tool. Returns as soon as the "
            "command is typed, without waiting for output — follow up with "
            "read_terminal to see how it's going. A terminal busy running "
            f"a command is never typed into. {_NETWORK_TERMINALS} From a "
            "session running inside a Collins sandbox the command runs in a sandboxed shell (a tab "
            "titled 'Sandboxed shell N', inside the same sandbox), never in "
            "the user's own unconfined shell."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 10_000,
                    "description": (
                        "The command to run, typed into the shell with a "
                        "trailing Enter. Multiple lines run in order, one "
                        "Enter per line."
                    ),
                },
                "terminal": {
                    "type": "integer",
                    "minimum": 1,
                    "description": (
                        "Which terminal to type into, by the number in its "
                        "tab title ('Terminal 2' → 2); it must be idle. "
                        "Omit to use the first idle terminal, opening a new "
                        "tab when there is none (or all are busy)."
                    ),
                },
            },
            "required": ["command"],
            "additionalProperties": False,
        },
    },
    {
        # Opens on the *client's* machine, the one the user sits at, which
        # need not be the service's (a window connected over ssh): the
        # description says so, because a localhost URL then names another
        # machine than the agent's, and the reply says so again when it
        # can tell (`browser_reply`). http(s) only (`browser_url_refusal`),
        # checked on the service and again on the client.
        "name": "open_in_browser",
        "description": (
            "Open a web page in the user's default browser, on the machine "
            "the user is sitting at — which may not be the machine you run "
            "on (a Collins window can be connected to this session over "
            "ssh). Reach for it when the user asked to see a page, or when "
            "a page is the thing to look at next: a pull request you "
            "opened, a running dev server, a CI run, a rendered report. It "
            "takes the user's attention away from Collins, so don't open "
            "pages they didn't ask for or that only you need to read — "
            "fetch those yourself. Only http and https URLs open. A "
            "localhost URL reaches the user's machine, not necessarily "
            "yours; the reply says when the two differ."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "url": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": BROWSER_URL_MAX,
                    "description": "The page to open: a full http:// or https:// URL.",
                },
            },
            "required": ["url"],
            "additionalProperties": False,
        },
    },
    {
        # Served on the service from the relay (service.reach), and read
        # only: what a session may use is the user's to switch, on its
        # Client access chip.
        "name": "client_access",
        "description": (
            "Say what this session may use of the machine the user is "
            "sitting at. Call it before running `collins-client`, or when "
            "one was refused. Returns a JSON object: `commands` is whether "
            "`collins-client COMMAND [ARG...]` runs a command on that "
            "machine now, and `device` is that machine's name. `network`, "
            "`ready` and `routes` are the same for that machine's network: "
            "whether its addresses are lent to this session, whether this "
            "session can reach them, and which ones. Everything is off "
            "unless the user turned it on for this session."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
]


# -- client_access ---------------------------------------------------------------


def client_access_reply(reach: dict, serves_commands: bool = True) -> str:
    """client_access's answer: the session's `reach` event (`ReachRelay.
    snapshot`; {} when it has no terminal running) in the tool's words.
    With *serves_commands* False this service hands its sessions no
    `collins-client`, so none can run whatever a window offers."""
    return json.dumps(
        {
            "network": bool(reach.get("net")),
            "ready": bool(reach.get("ready")),
            "routes": list(reach.get("routes") or []),
            "commands": bool(reach.get("exec")) and serves_commands,
            "device": str(reach.get("device") or ""),
        },
        ensure_ascii=False,
    )


# -- open_in_browser -----------------------------------------------------------


def browser_url_refusal(url: str) -> str | None:
    """None when *url* is one open_in_browser opens, else the agent's
    words for why not: an http or https URL with a host, and nothing in it
    a launcher could read as a second argument or a second line (no
    whitespace, no control character). No backslash either (a browser
    reads it as `/`, `urlsplit` does not, so the two would disagree on the
    host) and no `user:pass@` (a page the agent names needs none, and it
    is how a URL disguises its host). Pure, so the service and the client
    hold a call to one rule."""
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in url):
        return "That URL has whitespace or a control character in it; percent-encode it"
    if "\\" in url:
        return "That URL has a backslash in it; percent-encode it"
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        return f"Not a URL Collins can open: {url}"
    if parts.scheme.lower() not in ("http", "https"):
        return "Only http:// and https:// URLs open in the browser"
    if not host:
        return f"That URL has no host: {url}"
    if "@" in parts.netloc:
        return "That URL carries a user name or password; open the page without them"
    return None


def browser_url_is_loopback(url: str) -> bool:
    """Whether *url* names the machine it is opened on (localhost, a
    loopback address): what the reply warns about when that machine is not
    the agent's."""
    try:
        host = (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return False
    if host in ("localhost", "ip6-localhost") or host.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    # An IPv4-mapped IPv6 address is its IPv4 one (`is_loopback` sees
    # through it only on newer Pythons); the unspecified address (0.0.0.0,
    # ::) is where a dev server says it listens, and a browser reaches the
    # machine it runs on through it.
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    return address.is_loopback or address.is_unspecified


# How long the client waits for the desktop to confirm a launch before it
# answers that the page was handed over: a portal's app chooser holds
# `launch_finish` until the user picks, which may outlast the service's
# bound (service.tools.TOOL_BOUND_S, 14 s), whose "no answer" would read
# as a failure and invite a second open.
BROWSER_CONFIRM_S = 8.0

BROWSER_HANDED_OVER = (
    "Handed to the user's desktop to open; it hasn't confirmed yet (it may "
    "be asking them which app to use). Don't open it again."
)
# No client to send the call to (the service), or one with no window left to
# open the page from (the client, `toolclient`).
BROWSER_NEEDS_CLIENT = "No Collins window is open, so there is no browser of the user's to open it in"


def browser_reply(url: str, same_machine: bool) -> str:
    """open_in_browser's success reply: where the page opened, and, when
    the window is on another machine than the session, that a loopback URL
    went to the user's machine and not the agent's."""
    if same_machine:
        return "Opened in the user's browser."
    text = "Opened in the user's browser, on the machine the Collins window runs on (not yours)."
    if browser_url_is_loopback(url):
        text += (
            " That URL is a loopback address, so it reached a server on the "
            "user's machine, not one you started."
        )
    return text


def tool_schema(name: str) -> dict | None:
    """The TOOLS entry named *name*, or None."""
    for tool in TOOLS:
        if tool["name"] == name:
            return tool
    return None


def tool_setting_key(name: str) -> str:
    """The settings key holding the on/off switch for the tool *name*.

    One key per tool rather than a single list: state.DEFAULT_SETTINGS is
    built from TOOLS through this function, so a tool added to the table
    arrives with its own setting, defaulting on, and a tool removed from it
    leaves a dead key behind that nothing reads.
    """
    return f"mcp_tool_{name}"


def default_tool_settings() -> dict[str, bool]:
    """Every tool's switch, all on — state.DEFAULT_SETTINGS folds this in."""
    return {tool_setting_key(tool["name"]): True for tool in TOOLS}


def enabled_tools(is_enabled: Callable[[str], bool]) -> list[dict]:
    """The TOOLS entries *is_enabled* says a session may see.

    What `tools/list` answers with, so a tool switched off is one the agent
    is never told about rather than one it is told about and refused. A
    session already running keeps the list it was handed at startup, which
    is why `run_tool_call` gates calls on the switch too.
    """
    return [tool for tool in TOOLS if is_enabled(tool["name"])]


# The key of the one server in the `--mcp-config` file, and so the prefix of
# every tool name the CLI shows: mcp__collins__<tool>.
SERVER_NAME = "collins"

# What the server's MCP `instructions` say (the initialize reply's field,
# which the shim asks the service for; see `session_instructions`). The CLI
# cuts a server's instructions at 4096 characters (measured, 2.1.332);
# Collins stays well under it.
INSTRUCTIONS_MAX_CHARS = 2000

INSTRUCTIONS_PREAMBLE = (
    "This session runs inside Collins, a desktop app that manages Claude "
    "Code sessions. The user reads it in a Collins tab."
)

# Guidance per tool, sent to no session that is not offered the tool; a part
# may have one more condition of the service's (`session_instructions`).
# Agent-facing English, untranslated, like the tool descriptions. A part
# only ever points a request at its tool: it forbids nothing (a test holds
# the text to that), so a session is never made reluctant to do what it
# would have done anyway. Keep the parts short: nothing shortens the text
# at run time, so one over the shim's limit is dropped whole, and the test
# that every part together fits INSTRUCTIONS_MAX_CHARS is the only guard.
INSTRUCTION_PARTS: tuple[tuple[str, str], ...] = (
    (
        "start_session",
        "When the user asks you to start, open or spawn a new session, or "
        "to hand work to one, they mean a new Collins session: call this "
        "server's `start_session` tool (`mcp__collins__start_session`), "
        "unless they say otherwise. This is only about requests for a "
        "session: when the user asks for a subagent, or you would use one "
        "on your own, use subagents as usual.",
    ),
    (
        "attach_pr",
        "When a pull request becomes part of this session (you open "
        "one, a subagent of yours opens one, or the user hands you one to "
        "work on or review), register it with Collins too: call this "
        "server's `attach_pr` tool (`mcp__collins__attach_pr`) with its "
        "URL, so the user sees it on the session's footer and sidebar row. "
        "Attaching one Collins already shows is harmless.",
    ),
    (
        "client_access",
        "The user can lend this session two things of their own machine, on "
        "its Client access chip in Collins. With Network ticked, addresses on "
        "that machine's networks are reachable directly from this session, by "
        "TCP and by IPv4 address (names are still looked up from here). With "
        "Commands ticked, `collins-client COMMAND [ARG...]` runs a command on "
        "that machine, as the user, with no shell (`collins-client adb "
        "devices`): the way to what Network leaves out, such as finding a "
        "device by name. Both are off unless the user turned them on; this "
        "server's `client_access` tool (`mcp__collins__client_access`) says "
        "which are, and which networks.",
    ),
)


def session_instructions(
    is_offered: Callable[[str], bool], is_told: Callable[[str], bool] | None = None
) -> str:
    """The MCP `instructions` for one session, or "" for none.

    The preamble, then the part of every tool *is_offered* says the session
    may call and *is_told*, when given, says there is a use in telling it
    of. **No part, no text**: the CLI announces a server's
    instructions once per conversation, the first time it sees any, and
    records them (a server never announced is announced at a later launch;
    one already announced never again, whatever it says then). A preamble
    sent alone would spend that one announcement on nothing, and a session
    whose tool is switched on later would never be told.
    """
    parts = [
        text for name, text in INSTRUCTION_PARTS if is_offered(name) and (is_told is None or is_told(name))
    ]
    if not parts:
        return ""
    return "\n\n".join([INSTRUCTIONS_PREAMBLE, *parts])


def disabled_error(name: str) -> str:
    """The agent-facing refusal for a tool the user has switched off. It
    names the group as Preferences does (tokensettings.MCP_TITLE): the
    agent may well relay it."""
    return f"{name} is turned off in Collins (Preferences → Built-in MCP tools)"


# -- the tools of a sandboxed session -----------------------------------------------
#
# Every tool runs on the host, as the user, outside the box of the session
# that called it. So a sandboxed session is offered a list of its own, and
# a short one: the tools that put something in front of the user, and the
# one that says what the user has switched on for the session. The ones
# that read the host back to the agent (the terminal panel, the git page's
# content), that write to it (marks on the git page, commands in a shell)
# or that start another agent are off until the user turns them on — for
# all sandboxed sessions in Preferences, or for one in its Sandboxed chip.
#
# Which list a call is held to is Collins' own reading of the caller: the
# tab the kernel-verified pid of the peer resolves to, whether that tab was
# launched in a box, and which box. Nothing in a call says so, and nothing
# a session sends can change it.

# What a sandboxed session may call unless the user says otherwise.
SANDBOX_DEFAULT_TOOLS: tuple[str, ...] = (
    "set_session_title",
    "open_in_editor",
    "show_diff",
    "show_image",
    "notify_user",
    "attach_pr",
    "client_access",
)


def tool_names() -> tuple[str, ...]:
    """Every tool's name, in the table's order."""
    return tuple(tool["name"] for tool in TOOLS)


def sandbox_tool_setting_key(name: str) -> str:
    """The settings key holding whether sandboxed sessions are offered the
    tool *name* by default — beside `tool_setting_key`, which is whether
    any session is."""
    return f"sandbox_tool_{name}"


def default_sandbox_tool_settings() -> dict[str, bool]:
    """Every tool's default for a sandboxed session: on for
    SANDBOX_DEFAULT_TOOLS, off for the rest — a tool added to the table is
    off inside a box until it is put on that list. state.DEFAULT_SETTINGS
    folds this in."""
    return {
        sandbox_tool_setting_key(name): name in SANDBOX_DEFAULT_TOOLS for name in tool_names()
    }


def tool_overrides(raw: object) -> dict[str, bool]:
    """One box's own switches out of whatever was stored for it: tool name
    → on or off, for names the table has and values that are booleans.
    Anything else is dropped."""
    if not isinstance(raw, dict):
        return {}
    known = set(tool_names())
    return {
        name: on for name, on in raw.items() if name in known and isinstance(on, bool)
    }


def sandbox_tool_enabled(name: str, default: object, overrides: object) -> bool:
    """Whether a sandboxed session is offered the tool *name*: its box's
    own switch when it has one, else the default for sandboxed sessions.
    A name the table doesn't have is never on, and a default that isn't
    `True` is off."""
    if name not in tool_names():
        return False
    own = tool_overrides(overrides).get(name)
    if own is not None:
        return own
    return default is True


def sandbox_disabled_error(name: str) -> str:
    """The agent-facing refusal for a tool this sandboxed session is not
    offered. It names the two places that decide it as the window does —
    the chip's *Session tools*, the Preferences row — since the agent may
    well relay it."""
    return (
        f"{name} is turned off for this sandboxed session in Collins "
        "(the Sandboxed chip → Session tools, or Preferences → Sandbox → "
        "Tools a sandboxed session may call)"
    )


def validate_args(name: str, args: object) -> str | None:
    """An error message when *args* doesn't satisfy *name*'s schema, else None.

    The app re-validates every call: the socket is reachable by any local
    process, so the CLI's own schema enforcement is not a boundary. Only the
    slice of JSON Schema the TOOLS table actually uses is understood here —
    extend this alongside the table, never past it.
    """
    tool = tool_schema(name)
    if tool is None:
        return f"Unknown tool: {name}"
    if not isinstance(args, dict):
        return "Arguments must be a JSON object"
    schema = tool["inputSchema"]
    properties = schema.get("properties", {})
    for key in schema.get("required", ()):
        if key not in args:
            return f"Missing required argument: {key}"
    for key, value in args.items():
        spec = properties.get(key)
        if spec is None:
            return f"Unexpected argument: {key}"
        error = _validate_value(key, value, spec)
        if error is not None:
            return error
    return None


def _validate_value(key: str, value, spec: dict) -> str | None:
    kind = spec.get("type")
    if kind == "string":
        if not isinstance(value, str):
            return f"'{key}' must be a string"
        if len(value) < spec.get("minLength", 0):
            if spec.get("minLength") == 1:
                return f"'{key}' must not be empty"
            return f"'{key}' must be at least {spec['minLength']} characters"
        if len(value) > spec.get("maxLength", float("inf")):
            return f"'{key}' must be at most {spec['maxLength']} characters"
        # An enum-shaped string (start_session's permission_mode) constrains the
        # value to a fixed set. A handler may narrow it further — the enum is
        # the shape, not the whole allowlist.
        choices = spec.get("enum")
        if choices is not None and value not in choices:
            return f"'{key}' must be one of: {', '.join(choices)}"
    elif kind == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            return f"'{key}' must be an integer"
        if value < spec.get("minimum", value):
            return f"'{key}' must be at least {spec['minimum']}"
        if value > spec.get("maximum", value):
            return f"'{key}' must be at most {spec['maximum']}"
    elif kind == "boolean":
        # bool is the one JSON type that is also an int in Python, so it is
        # checked before nothing else can mistake it — and integer above
        # rejects a bool for the same reason.
        if not isinstance(value, bool):
            return f"'{key}' must be true or false"
    elif kind == "array":
        # The batch tools (annotate_diff, highlight_diff): a bounded list of
        # closed objects, each item checked as its own little schema and
        # named by its index in the refusal so the offender is findable.
        if not isinstance(value, list):
            return f"'{key}' must be a list"
        if len(value) < spec.get("minItems", 0):
            return f"'{key}' must hold at least {spec['minItems']} item(s)"
        if len(value) > spec.get("maxItems", float("inf")):
            return f"'{key}' must hold at most {spec['maxItems']} items"
        items = spec.get("items")
        if items is not None:
            for index, item in enumerate(value):
                error = _validate_value(f"{key}[{index}]", item, items)
                if error is not None:
                    return error
    elif kind == "object":
        if not isinstance(value, dict):
            return f"'{key}' must be an object"
        properties = spec.get("properties", {})
        for name in spec.get("required", ()):
            if name not in value:
                return f"'{key}' is missing '{name}'"
        for name, inner in value.items():
            inner_spec = properties.get(name)
            if inner_spec is None:
                return f"'{key}' has an unexpected '{name}'"
            error = _validate_value(f"{key}.{name}", inner, inner_spec)
            if error is not None:
                return error
    return None


# What a permission mode read off a transcript may look like before it is
# trusted onto a command line: the CLI's own mode names, and nothing else.
_MODE_TOKEN_RE = re.compile(r"[A-Za-z]{1,32}")


def inherited_permission_mode(mode: str | None, sandboxed: bool = False) -> str:
    """The permission mode a start_session spawn inherits when its caller
    didn't pick one: the calling session's own current mode, as its
    transcript recorded it.

    Passed through verbatim — the CLI wrote it, the CLI will accept it —
    with two exceptions. Anything that doesn't look like a mode token is
    dropped to "" (the CLI's default) rather than spliced into a command
    line: the transcript is app data, but a file on disk all the same.
    And bypassPermissions caps to acceptEdits: a bypass-mode caller has no
    permission prompt gating this call at all, so inheriting bypass would
    let one unattended session mint others no human ever approved —
    acceptEdits is the strongest mode the tool grants explicitly, so it is
    the strongest one inheritance grants too.

    *sandboxed* lifts the cap: a sibling that will run inside a bubblewrap
    box (sandboxplan) is exactly the session bypass is meant for — the
    box, not the prompt, is what bounds it — so bypass passes through.
    """
    if not mode or not _MODE_TOKEN_RE.fullmatch(mode):
        return ""
    if mode == "bypassPermissions" and not sandboxed:
        return "acceptEdits"
    return mode


# What a model may look like before it is trusted onto a command line: the
# CLI's aliases and ids (claude-opus-4-1-20250805, us.anthropic.…:0), and
# nothing with a shell's punctuation in it. Shared by the explicit argument
# and the inherited transcript value — shlex.quote would keep either safe,
# but a model name that needs quoting is no model name.
_MODEL_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,79}")


def valid_model(model: str | None) -> bool:
    """Whether *model* is shaped like something --model would accept."""
    return bool(model) and _MODEL_TOKEN_RE.fullmatch(model) is not None


def inherited_model(model: str | None) -> str:
    """The model a start_session spawn inherits when its caller didn't pick
    one: the calling session's own current model, as its transcript recorded
    it on the last reply — so a mid-run ``/model`` carries over too.

    Passed through verbatim — the CLI wrote it, the CLI will accept it —
    unless it doesn't look like a model token, which drops to "" (no
    --model; the CLI's configured default) rather than being spliced into
    a command line: the transcript is app data, but a file on disk all the
    same.
    """
    return model if valid_model(model) else ""


def inherited_effort(effort: str | None) -> str:
    """The effort level a start_session spawn inherits when its caller
    didn't pick one: the level the calling session's last reply was
    answered at, as its transcript stamped it — so a mid-run ``/effort``
    carries over too.

    Passed through only when it is one of the CLI's own levels
    (EFFORT_LEVELS): anything else — None while no reply has been stamped
    yet, or a level this build doesn't name — drops to "" (no --effort;
    the CLI's configured default) rather than being spliced into a
    command line.
    """
    return effort if effort in EFFORT_LEVELS else ""


# The room a read_terminal reply's text leaves inside one MAX_LINE frame for
# the JSON-RPC envelope around it.
_TERMINAL_REPLY_MARGIN = 16 * 1024


def _terminal_tail(text: str, lines: int) -> str:
    """The last *lines* lines of one terminal's dump.

    The dump ends in the screen's unused rows, so trailing whitespace goes
    first — the tail should spend itself on output, not blanks.
    """
    return "\n".join(text.rstrip().split("\n")[-lines:])


def _terminal_section(number: int, busy: bool, text: str, kind: str = "Terminal") -> str:
    state = "command running" if busy else "idle"
    return f"── {kind} {number} ({state}) ──\n{text or '(empty)'}"


def terminal_reply(sections: list[tuple], lines: int) -> str:
    """The read_terminal reply: each of *sections* — (tab-title number,
    has-a-running-command, full scrollback dump[, its kind: `shell_kind`,
    "Terminal" when left out]) — tailed to *lines* lines under a header naming
    the terminal by kind and number.

    Guaranteed to fit one wire frame: an oversize reply doesn't degrade, it
    closes the shim's connection (see mcpserver._send), so after the line
    tail the reply is measured as it will be encoded — JSON escaping can
    multiply a dump full of control bytes — and every tail keeps halving,
    oldest half dropped first, until the frame takes it. Should the halving
    run dry — every tail already empty, the headers alone over budget, which
    takes tens of thousands of tabs — the reply is cut off outright rather
    than looped on: a section count that absurd is its own answer, and the
    guarantee this function exists for is "returns, and fits".
    """
    tails = [
        (number, busy, _terminal_tail(text, lines), *kind) for number, busy, text, *kind in sections
    ]
    budget = MAX_LINE - _TERMINAL_REPLY_MARGIN
    while True:
        reply = "\n\n".join(_terminal_section(*tail) for tail in tails)
        if len(json.dumps(reply).encode("utf-8")) <= budget:
            return reply
        if not any(text for _number, _busy, text, *_kind in tails):
            # Headers only by now, so every character is ASCII or "─" and
            # encodes in at most 6 bytes (─) — a sixth of the budget
            # in characters always fits it.
            return reply[: budget // 6]
        tails = [
            (number, busy, text[(len(text) + 1) // 2 :], *kind)
            for number, busy, text, *kind in tails
        ]


# -- the diff tools -------------------------------------------------------------
#
# The GTK-free half of show_diff, diff_context, annotate_diff, highlight_diff
# and clear_diff_marks: the handlers in app.py read the page's face
# (GitPage.context() hands back a DiffContext), and everything that turns
# the agent's arguments into the store's specs or the page's state into a
# reply lives here so the unit suite can pin it. The batch rule — a whole
# batch refused before anything lands, the reply naming the offender — is
# diffnotes.MarkStore's (resolve_anchor over diffmodel.locate); note_specs /
# highlight_specs only shape the arguments and refuse what can't be a path.

# The room a diff_context reply leaves inside one MAX_LINE frame for the
# envelope: the same margin as read_terminal's.
_DIFF_REPLY_MARGIN = _TERMINAL_REPLY_MARGIN

# The agent-facing refusal every diff tool but show_diff shares when the
# page isn't up: it names the tool that opens it.
PAGE_NOT_OVER_A_REPO = "The git page isn't over a repository: open one with show_diff first"
PAGE_NOT_OPEN = "The git page isn't open in this session — call show_diff to open it on a diff"


@dataclass(frozen=True)
class DiffContext:
    """What the git page shows, read off its face in one go (GitPage.
    context()): the Loaded and its breadcrumb, the files of the load, the
    file and hunk the reader is on (the hunk 0-based, None when none), the
    line selection as DiffView.selection() gives it — (path, hunk index,
    first, last) inclusive indexes into the hunk's lines — and every note
    and highlight the page holds."""

    loaded: object
    breadcrumb: str
    files: tuple[diffmodel.File, ...]
    path: str | None = None
    hunk: int | None = None
    selection: tuple[str, int, int, int] | None = None
    notes: tuple[diffnotes.Note, ...] = ()
    highlights: tuple[diffnotes.Highlight, ...] = ()


def _hunk_entry(hunk: diffmodel.Hunk) -> dict:
    # A side the hunk has no lines on (a new file's old side, `-0,0`) is
    # null: the view pads such a side to one row (diffmodel.hunk_range),
    # but no address a note or highlight can give lands there.
    return {
        "hunk": hunk.index + 1,
        "header": hunk.header,
        "old": list(diffmodel.hunk_range(hunk, diffmodel.OLD)) if hunk.old_count else None,
        "new": list(diffmodel.hunk_range(hunk, diffmodel.NEW)) if hunk.new_count else None,
    }


def _side_span(lines: Sequence[diffmodel.Line], side: str) -> list[int] | None:
    numbers = [line.new if side == diffmodel.NEW else line.old for line in lines]
    known = [n for n in numbers if n is not None]
    return [min(known), max(known)] if known else None


def _current_entry(context: DiffContext) -> dict | None:
    if not context.path:
        return None
    entry: dict = {"file": context.path}
    file = diffmodel.find_file(context.files, context.path)
    if file is not None and context.hunk is not None and 0 <= context.hunk < len(file.hunks):
        entry.update(_hunk_entry(file.hunks[context.hunk]))
    return entry


def _selection_entry(context: DiffContext, text: bool = True) -> dict | None:
    if context.selection is None:
        return None
    path, index, first, last = context.selection
    file = diffmodel.find_file(context.files, path)
    if file is None or not (0 <= index < len(file.hunks)):
        return None
    lines = file.hunks[index].lines
    if not (0 <= first <= last < len(lines)):
        return None
    chosen = lines[first : last + 1]
    entry = {
        "file": path,
        "hunk": index + 1,
        "lines": len(chosen),
        "old": _side_span(chosen, diffmodel.OLD),
        "new": _side_span(chosen, diffmodel.NEW),
    }
    if text:
        entry["text"] = "".join(f"{_SIGNS.get(line.kind, ' ')}{line.text}\n" for line in chosen)
    else:
        entry["text_omitted"] = True
    return entry


_SIGNS = {diffmodel.ADD: "+", diffmodel.DEL: "-", diffmodel.CONTEXT: " "}


def _file_entry(file: diffmodel.File, hunks: bool = True) -> dict:
    entry: dict = {
        "path": file.path,
        "kind": file.kind,
        "additions": file.additions,
        "deletions": file.deletions,
    }
    if hunks:
        entry["hunks"] = [_hunk_entry(hunk) for hunk in file.hunks]
    else:
        entry["hunk_count"] = len(file.hunks)
        entry["hunks_omitted"] = True
    if file.previous_path is not None:
        entry["previous_path"] = file.previous_path
    if file.untracked:
        entry["untracked"] = True
    return entry


def _note_entry(note: diffnotes.Note) -> dict:
    entry = {
        "id": note.id,
        "source": note.source,
        "file": note.path,
        "side": note.side,
        "line": note.line,
        "summary": note.summary,
    }
    if note.rationale:
        entry["rationale"] = note.rationale
    if note.author:
        entry["author"] = note.author
    return entry


def _highlight_entry(mark: diffnotes.Highlight) -> dict:
    return {
        "id": mark.id,
        "file": mark.path,
        "side": mark.side,
        "line": mark.line,
        "start": mark.start,
        "end": mark.end,
        "tone": mark.tone,
    }


def _context_object(
    context: DiffContext,
    files: bool,
    patch: bool,
    notes: bool,
    patch_budget: int,
    hunks: bool = True,
    selection_text: bool = True,
) -> dict:
    reply: dict = {
        "loaded": context.loaded,
        "breadcrumb": context.breadcrumb,
        "current": _current_entry(context),
        "selection": _selection_entry(context, text=selection_text),
    }
    if files:
        entries = [_file_entry(file, hunks=hunks) for file in context.files]
        if patch:
            spent = 0
            truncated = False
            for file, entry in zip(context.files, entries, strict=True):
                size = len(file.patch.encode("utf-8"))
                if truncated or spent + size > patch_budget:
                    truncated = True
                    entry["patch_omitted"] = True
                    continue
                entry["patch"] = file.patch
                spent += size
            if truncated:
                reply["patch_truncated"] = (
                    f"the patches stop at {patch_budget // 1000} kB; call diff_context per "
                    "file (or read the files) for the rest"
                )
        reply["files"] = entries
    if notes:
        reply["notes"] = [_note_entry(note) for note in context.notes]
        reply["highlights"] = [_highlight_entry(mark) for mark in context.highlights]
    return reply


def diff_context_reply(
    context: DiffContext,
    files: bool = True,
    patch: bool = False,
    notes: bool = False,
    patch_budget: int = DIFF_CONTEXT_PATCH_BYTES,
) -> str:
    """The diff_context reply: one JSON object (hunks numbered 1-based, as
    the tools' `hunk` arguments count them). The patches stop at
    *patch_budget* bytes with a note; and whatever the options, the reply
    fits one wire frame — an oversize one is shrunk step by step (the
    patches go first, then the hunk lists, then the notes, then the file
    list, then the selection's text), each step saying so under
    `truncated`, rather than closing the connection (see mcpserver._send).

    The measure is the reply as the frame carries it — the string
    JSON-escaped once more inside `{"id", "ok", "message"}` (encode_message
    dumps with ensure_ascii, so every quote, newline and non-ASCII
    character grows on the wire) — with _DIFF_REPLY_MARGIN left for the
    envelope, as terminal_reply measures its own."""
    budget = MAX_LINE - _DIFF_REPLY_MARGIN
    asked = (files, True, patch, notes, True)
    steps = [
        asked,
        (files, True, False, notes, True),
        (files, False, False, notes, True),
        (files, False, False, False, True),
        (False, False, False, False, True),
        (False, False, False, False, False),
    ]
    for step in steps:
        step_files, step_hunks, step_patch, step_notes, step_text = step
        reply = _context_object(
            context,
            step_files,
            step_patch,
            step_notes,
            patch_budget,
            hunks=step_hunks,
            selection_text=step_text,
        )
        if step != asked:
            reply["truncated"] = "the reply was too large; some of what was asked for was left out"
        text = _framed(reply, budget)
        if text is not None:
            return text
    # Every step but the bare object is bounded by the parser's caps (a
    # path, a breadcrumb, a hunk header): this is a placeholder, not a path
    # the tests can reach, but it still answers with a JSON object.
    return json.dumps({"loaded": context.loaded, "truncated": "the reply was too large to send"})


def _framed(reply: dict, budget: int) -> str | None:
    """*reply* as the tool returns it when its frame fits *budget*, else
    None: the text is measured as encode_message will escape it, and the
    text measured is the text sent."""
    text = json.dumps(reply, ensure_ascii=False, indent=1)
    return text if len(json.dumps(text).encode("utf-8")) <= budget else None


def _index_word(prefix: str, index: int, entry: dict) -> str:
    where = entry.get("file")
    return f"{prefix}[{index}]" + (f" ({where})" if isinstance(where, str) else "")


def note_specs(
    entries: Sequence[dict], resolve_path: Callable[[str], str | None]
) -> list[diffnotes.NoteSpec] | str:
    """annotate_diff's `notes` as NoteSpecs, or the refusal naming the
    first entry that can't be one: a file that can't be a path in the
    diff (*resolve_path* — gitloads.diff_file_path against the repository
    — answers None), or both / neither of line and hunk. The rest of the
    validation (the file in the diff, the line in a hunk) is the store's,
    against the loaded diff; the schema has already checked the shapes."""
    specs: list[diffnotes.NoteSpec] = []
    for index, entry in enumerate(entries):
        word = _index_word("notes", index, entry)
        path = resolve_path(entry["file"])
        if path is None:
            return f"{word}: 'file' must be a path inside the repository"
        if ("line" in entry) == ("hunk" in entry):
            return f"{word}: give exactly one of 'line' and 'hunk'"
        specs.append(
            diffnotes.NoteSpec(
                path,
                entry["summary"],
                rationale=entry.get("rationale"),
                author=entry.get("author"),
                side=entry.get("side"),
                line=entry.get("line"),
                hunk=entry.get("hunk"),
            )
        )
    return specs


def highlight_specs(
    entries: Sequence[dict], resolve_path: Callable[[str], str | None]
) -> list[diffnotes.HighlightSpec] | str:
    """highlight_diff's `marks` as HighlightSpecs, or the refusal (as
    note_specs); the range against the line is the store's check."""
    specs: list[diffnotes.HighlightSpec] = []
    for index, entry in enumerate(entries):
        word = _index_word("marks", index, entry)
        path = resolve_path(entry["file"])
        if path is None:
            return f"{word}: 'file' must be a path inside the repository"
        specs.append(
            diffnotes.HighlightSpec(
                path,
                entry["line"],
                entry["start"],
                entry["end"],
                side=entry.get("side"),
                tone=entry.get("tone"),
            )
        )
    return specs


def annotate_reply(ids: Sequence[str]) -> str:
    noun = "note" if len(ids) == 1 else "notes"
    return f"Added {len(ids)} {noun}: {', '.join(ids)}."


def highlight_reply(count: int) -> str:
    return f"Added {count} highlight{'' if count == 1 else 's'}."


CLEAR_NOTHING = "Nothing to clear: 'notes' and 'highlights' are both false"


def clear_targets(args: dict) -> tuple[bool, bool] | str:
    """clear_diff_marks' (notes, highlights) from its arguments, or the
    refusal: neither given clears both; one given alone means that kind —
    `notes: true` the notes only, `notes: false` everything but the
    notes; both false is nothing to do, refused rather than answered
    with an empty "Cleared"."""
    notes, highlights = args.get("notes"), args.get("highlights")
    if notes is None and highlights is None:
        return True, True
    if notes is None:
        notes = not highlights
    elif highlights is None:
        highlights = not notes
    if not notes and not highlights:
        return CLEAR_NOTHING
    return bool(notes), bool(highlights)


def clear_reply(notes: int | None, highlights: int | None, path: str | None) -> str:
    parts = []
    if notes is not None:
        parts.append(f"{notes} note{'' if notes == 1 else 's'}")
    if highlights is not None:
        parts.append(f"{highlights} highlight{'' if highlights == 1 else 's'}")
    where = f" from {path}" if path else ""
    if not parts:
        return f"Nothing cleared{where}."
    return f"Cleared {' and '.join(parts)}{where}."


_NO_HUNK_WORDS = {
    diffmodel.KIND_BINARY: "it is binary",
    diffmodel.KIND_TOO_LARGE: "it is too large to show",
    diffmodel.KIND_MODE: "only its mode changed",
    diffmodel.KIND_RENAME: "it was renamed without a change",
}


def hunk_refusal(path: str, hunk: int, file: diffmodel.File | None) -> str | None:
    """Why show_diff can't reveal 1-based *hunk* of *path*: the file has
    fewer (or none — a placeholder, a pure rename). None when it can."""
    if file is None:
        return f"{path} isn't in that diff"
    count = len(file.hunks)
    if count == 0:
        return f"{path} has no hunks in that diff ({_NO_HUNK_WORDS.get(file.kind, 'nothing to show')})"
    if hunk > count:
        return f"{path} has {count} hunk{'' if count == 1 else 's'} in that diff, not {hunk}"
    return None


def reveal_reply(
    breadcrumb: str,
    path: str | None = None,
    side: str = diffmodel.NEW,
    line: int | None = None,
    hunk: int | None = None,
    file: diffmodel.File | None = None,
    revealed: int | None = None,
    holds_line: bool = True,
) -> str:
    """show_diff's reply: what loaded, and with *path* what was revealed —
    the *line* (on *side*) or the 1-based *hunk* asked for, the file's hunk
    count and the 1-based hunk the view landed on (*revealed*, 0-based as
    the view counts). A *line* no hunk holds (*holds_line* False) says the
    nearest hunk stands in."""
    lines = [f"Loaded {breadcrumb} in the session's git page."]
    if path is None:
        return lines[0]
    count = len(file.hunks) if file is not None else 0
    landed = f"hunk {revealed + 1} of {count}" if revealed is not None and count else None
    if count == 0:
        why = _NO_HUNK_WORDS.get(file.kind, "no hunks") if file is not None else "no hunks"
        lines.append(f"Revealed {path} ({why}).")
    elif line is not None:
        lines.append(f"Revealed {path}, line {line} ({side} side): {landed or 'no hunk'}.")
        if not holds_line:
            lines.append(
                f"Line {line} ({side} side) isn't in a changed region of that diff; "
                "the nearest hunk is shown."
            )
    elif hunk is not None:
        lines.append(f"Revealed {path}, hunk {hunk} of {count}.")
    else:
        lines.append(f"Revealed {path}: {landed or f'{count} hunks'}.")
    return "\n".join(lines)


class DeferredResult:
    """A tool call whose answer isn't ready yet.

    Handlers return one of these instead of `(ok, text)` when finishing the
    call means work that must not run on the main loop — today only
    `show_image` fetching a URL. The service holds that connection's reply
    until `resolve` is called (from the main loop, once the worker is done),
    which keeps the read → reply → read invariant intact: the session waits
    on its own call and nobody else's is delayed.

    `resolve` may be called at most once meaningfully — the first answer
    wins, so a late arrival can't overwrite a timeout's, and a worker that
    resolves twice is a bug that stays quiet on the wire.
    """

    def __init__(self) -> None:
        self._result: tuple[bool, str] | None = None
        self._watcher: Callable[[bool, str], None] | None = None

    @property
    def resolved(self) -> bool:
        return self._result is not None

    def result(self) -> tuple[bool, str] | None:
        """The ``(ok, text)`` it resolved with, None while it hasn't."""
        return self._result

    def resolve(self, ok: bool, text: str) -> None:
        if self._result is not None:
            return
        self._result = (ok, text)
        if self._watcher is not None:
            self._watcher(ok, text)

    def watch(self, callback: Callable[[bool, str], None]) -> None:
        """Call *callback* with the result — now if it's already in, else as
        soon as it lands. One watcher: the connection waiting on the reply."""
        self._watcher = callback
        if self._result is not None:
            callback(*self._result)


# What a handler (and so `run_tool_call`) answers with: the result, or the
# promise of one.
ToolResult = tuple[bool, str] | DeferredResult

# The identity error every tool shares: the caller's /proc ancestry reached
# no open tab (a daemon-hosted bg job, a chat session, a tab since closed).
NOT_FROM_TAB_ERROR = "This claude process wasn't launched from a Collins tab"
# What run_in_terminal's reply ends with when no client shows the session.
RAN_UNSEEN = (
    " No Collins window shows this session right now; the terminal is in its panel when one opens it."
)


# -- the sandbox policy ------------------------------------------------------------
#
# The MCP socket is bound into a sandboxed session's box, so every tool is
# reachable from inside one. Collins knows which tabs are sandboxed, and
# run_tool_call hands that flag to each handler, which applies a policy
# rather than trusting the caller: the three tools below reach the host, and
# under bypassPermissions no prompt stands between the agent and them.
#
# - run_in_terminal / read_terminal target only *sandboxed* panel shells
#   (`bwrap <the session's plan> -- $SHELL`, see terminal.PanelTerminal): the
#   user's own Ctrl+J shell runs unconfined, and a channel that runs commands
#   outside the box is an escape hatch whatever the file policy says.
# - start_session inherits the parent's box, always (sibling_sandboxed), with
#   the parent's exact plan (sandboxplan.derive_plan) — and its cwd must lie
#   inside that plan's workspace or a grant (sandboxplan.plan_reaches).


def shell_kind(sandboxed: bool, network: bool = False, ended: bool = False) -> str:
    """What the terminal tools call a shell, before its number: the kind in
    its tab's title, or for a Network terminal the feature's whole name, with
    its state in front once its network is over. That one has no network at
    all, so neither road's run_in_terminal picks it by itself."""
    if sandboxed:
        return "Sandboxed shell"
    if network:
        return "Ended network terminal" if ended else "Network terminal"
    return "Terminal"


def tool_shells(shells: list, sandboxed: bool, plan: str | None = None) -> list:
    """The panel shells a session's read_terminal / run_in_terminal may see:
    all of them for an unsandboxed session, and for a sandboxed one only
    the shells that run inside its box (a `sandboxed` attribute on the
    page). A sandboxed session never gets a handle on the user's own
    shell — its scrollback is host output and its commands run unconfined.

    *plan* is the session's current sandbox plan, and narrows that again to
    the shells running in the box the session itself runs in: a shell keeps
    the box it spawned in (`sandbox_plan`), which a *Restart to apply*
    leaves behind — it may still hold a directory the user has revoked
    since. A shell that hasn't spawned yet (None) takes the session's plan
    when it does, so it counts. Omitted, no box is singled out.

    A Network terminal whose page has no shell in it (`unstarted`: it waits for
    the session's network) is none to read or type into: what was typed would
    run whenever that one starts. Nor is a page whose shell the service refused
    to start (`spawn_refused`), for either caller: what was typed would never
    run."""
    shells = [shell for shell in shells if not getattr(shell, "spawn_refused", False)]
    if not sandboxed:
        return [shell for shell in shells if not getattr(shell, "unstarted", False)]
    boxed = [shell for shell in shells if getattr(shell, "sandboxed", False)]
    if plan is None:
        return boxed
    return [
        shell for shell in boxed if getattr(shell, "sandbox_plan", None) in (None, plan)
    ]


def no_terminal(reason: str) -> str:
    """run_in_terminal's answer when no shell could be started. *reason* is the
    service's sentence, which can hold a path or an error's words: made one
    short line, for the agent alone and never for markup."""
    reason = "".join(char if char.isprintable() else " " for char in reason).strip()[:TERMINAL_REASON_MAX]
    said = "Collins couldn't open a terminal in this session"
    return f"{said}: {reason}" if reason else said


def sibling_sandboxed(parent_sandboxed: bool, project_default: bool) -> bool:
    """Whether a start_session sibling runs inside a sandbox: always when
    its parent does — an unsandboxed sibling from a sandboxed parent is
    never possible, whatever the settings say — and otherwise per the
    project's default for new sessions, like any new session."""
    return bool(parent_sandboxed) or bool(project_default)


def sibling_cwd_refusal(reason: str) -> str:
    """The start_session reply when a sandboxed parent asks for a sibling
    in a directory its box doesn't reach."""
    return (
        f"start_session from a sandboxed session: {reason}. A sibling's "
        "sandbox reaches what its parent's does, so it has to start inside "
        "that sandbox's workspace or one of its allowed directories."
    )


def start_session_reply(
    session_id: str,
    actual: str,
    *,
    asked: bool | None,
    wanted: bool,
    is_git: bool,
    flag_ran: bool,
    no_network: bool = False,
) -> str:
    """What a start_session call answers once its session has resolved, read
    off what happened rather than what was planned.

    *actual* is where the agent runs now; *asked* the tool's own `worktree`
    argument (None when omitted) and *wanted* what that came to with the
    project's default. *is_git* is the service's answer about the launch
    directory, False when nothing asked. *flag_ran* is whether the session's
    own options still carry the worktree flag: the service clears it when the
    CLI refused to cut one and the session started again without it, or when a
    sandbox couldn't reserve the directory.

    The launch directory is never a managed worktree (the tool collapses it to
    the project root), so "in a worktree" is a look at *actual* alone, and needs
    no comparison of two paths this process cannot resolve. The flag having run
    with no move to show for it is reported as just that: neither "you have a
    worktree" nor a reason is known, and an agent told either may edit the
    wrong tree.

    *no_network*: `client_network: true` was asked for and the service could not
    launch the session so, which is said after the rest."""
    text = _started_where(session_id, actual, asked, wanted, is_git, flag_ran)
    if no_network:
        text += (
            " It could not be started able to use the user's network, so it runs "
            "on this machine's own network only."
        )
    return text


def _started_where(
    session_id: str, actual: str, asked: bool | None, wanted: bool, is_git: bool, flag_ran: bool
) -> str:
    started = f"Started session {session_id}"
    in_worktree = worktree_project_root(actual) is not None
    if flag_ran:
        if in_worktree:
            return f"{started} in a fresh worktree at {actual}."
        return (
            f"{started} with the CLI's worktree flag, but its working directory "
            f"still reads {actual}: it may be sharing that tree, so check before "
            "relying on it being isolated."
        )
    if not in_worktree:
        if wanted and is_git:
            return f"{started} in {actual} — a worktree couldn't be created, so it shares the tree."
        if asked and not is_git:
            return (
                f"{started} in {actual} — a worktree was requested but this "
                "isn't a git checkout, so it shares the tree."
            )
    return f"{started} in {actual}."


def run_tool_call(
    tool: str,
    args: object,
    find_tab,
    handlers,
    is_enabled: Callable[[str], bool] | None = None,
    is_sandboxed: Callable[[object], bool] | None = None,
    is_offered: Callable[[object, str], bool] | None = None,
) -> ToolResult:
    """One tool call's skeleton: validate, check the switch, resolve identity,
    check what this caller is offered, run the handler.

    The branching lives here, GTK-free, so CI can pin its order and error
    strings; app.py supplies the halves that need widgets or settings —
    `find_tab()` (the pid→tab ancestry walk, returning None for a caller no
    tab owns), `handlers` (tool name → callable taking (found_tab, args,
    sandboxed) and returning (ok, message), or a `DeferredResult` when the
    answer needs a worker thread), `is_enabled` (the Preferences switch;
    omitted means every tool is on) and `is_sandboxed(found)` (whether the
    calling tab runs inside a box; omitted means never). Validation runs
    first and unconditionally: the socket is reachable by any local
    process, so the CLI's own schema enforcement is not a boundary. The
    switch comes next — it is a property of the tool, not of the caller,
    and a session that was handed the tool before it was switched off is
    refused here rather than acted on. Identity comes last, so a bad call
    fails the same way whoever makes it, leaking nothing about what tabs
    exist. The sandbox flag is Collins' own reading of the tab, never the
    caller's word, and every handler gets it: the policy is theirs to
    apply (see the sandbox policy notes above).

    `is_offered(found, tool)` is the caller's own list — a sandboxed
    session's, by its box (see the notes above SANDBOX_DEFAULT_TOOLS) —
    asked once the caller is known and before any handler runs: a tool the
    session isn't offered is refused here whatever list it was handed at
    its launch. Omitted means every caller is offered every tool.
    """
    error = validate_args(tool, args)
    if error is not None:
        return False, error
    if is_enabled is not None and not is_enabled(tool):
        return False, disabled_error(tool)
    found = find_tab()
    if found is None:
        return False, NOT_FROM_TAB_ERROR
    if is_offered is not None and not is_offered(found, tool):
        return False, sandbox_disabled_error(tool)
    handler = handlers.get(tool)
    if handler is None:  # a TOOLS entry whose handler hasn't landed
        return False, f"Unknown tool: {tool}"
    sandboxed = bool(is_sandboxed(found)) if is_sandboxed is not None else False
    return handler(found, args, sandboxed)


def encode_message(message: dict) -> bytes:
    """One wire frame: compact JSON plus the terminating newline.

    Raises ValueError when the encoding exceeds MAX_LINE — the sender's bug
    to surface, never to put on the wire for the peer to choke on.
    """
    data = json.dumps(message, separators=(",", ":")).encode("utf-8") + b"\n"
    if len(data) > MAX_LINE:
        raise ValueError("message exceeds the frame limit")
    return data


def decode_message(line: bytes | str) -> dict:
    """The dict encoded in one wire frame.

    Raises ValueError for an over-long line, malformed JSON, or a JSON value
    that isn't an object — the caller treats any of those as a broken peer.
    """
    if isinstance(line, str):
        line = line.encode("utf-8")
    if len(line) > MAX_LINE:
        raise ValueError("message exceeds the frame limit")
    message = json.loads(line)
    if not isinstance(message, dict):
        raise ValueError("message is not a JSON object")
    return message


def runtime_dir(app_id: str) -> str:
    """The per-instance directory holding the socket (and, for generated app
    ids, the config — see `config_dir`).

    Keyed by app id, not per-run: the real app reuses a stable path across
    restarts (so a long-lived session's shim can reconnect after Collins
    comes back), while capture harnesses — which generate fresh app ids —
    stay fully isolated from it and from each other. The socket lives here
    unconditionally: XDG_RUNTIME_DIR is guaranteed user-private, and its
    paths stay short of the kernel's ~107-byte unix-socket limit (see
    mcpserver.start), which paths under the home directory may not.
    """
    base = os.environ.get("XDG_RUNTIME_DIR") or tempfile.gettempdir()
    return os.path.join(base, "collins", app_id)


# The app ids a user's real instances run under: the installed app and the
# start-debug checkout. Everything else — the screenshot harness mints a
# fresh com.episode6.Collins.E2E.<run> id per capture — is a throwaway
# whose files should die with the boot, so this is an allowlist (a prefix
# match would claim the E2E ids too).
STABLE_APP_IDS = frozenset({APP_ID, DEBUG_APP_ID})


def config_dir(app_id: str) -> str:
    """Where this instance's mcp.json lives.

    A stable id gets a persistent directory under the user's data dir: the
    CLI daemon records the `--mcp-config` path verbatim in a background
    job's respawn flags (~/.claude/jobs/<id>/state.json), and a path on
    tmpfs dangles after a reboot until Collins happens to run again — a job
    respawned in that window would launch pointing at a file that doesn't
    exist. Nothing in the file is runtime-scoped (it names the interpreter,
    the shim module, and the socket path, all stable), and `write_config`
    rewrites it on every launch anyway. Generated ids keep the runtime dir:
    their sessions are as disposable as the id, and persistent directories
    for them would only accumulate.
    """
    if app_id in STABLE_APP_IDS:
        base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
        return os.path.join(base, "collins", app_id)
    return runtime_dir(app_id)


def socket_path(app_id: str) -> str:
    return os.path.join(runtime_dir(app_id), "mcp.sock")


def reach_socket_dir(app_id: str) -> str:
    """The client reach socket's own directory. Every sandboxed session's box
    is given it whole, read-only (sandboxplan), so nothing else is ever put
    in it: no plan, no proof, no config."""
    return os.path.join(runtime_dir(app_id), "sock")


def reach_socket_path(app_id: str) -> str:
    """The socket a program of a session asks for a client's help on
    (service.reachserver)."""
    return os.path.join(reach_socket_dir(app_id), "reach.sock")


def config_path(app_id: str) -> str:
    return os.path.join(config_dir(app_id), "mcp.json")


def package_parent() -> str:
    """The directory the shim imports `collins` from — its PYTHONPATH in
    the config, and what a sandboxed session's plan binds read-only so the
    shim resolves inside the box (see sandboxplan)."""
    return str(Path(__file__).resolve().parent.parent)


def _stdio_servers(app_id: str) -> dict:
    """The stdio MCP servers Collins configures, as mcp.json's mcpServers
    value. One definition shared by `write_config` and
    `infrastructure_cmdlines`, so what the CLI is told to spawn and what the
    busy-tracking poll knows to ignore can never drift apart."""
    return {
        SERVER_NAME: {
            "type": "stdio",
            "command": sys.executable,
            "args": ["-m", "collins.mcp_shim"],
            "env": {
                "COLLINS_MCP_SOCKET": socket_path(app_id),
                "PYTHONPATH": package_parent(),
            },
        },
    }


def infrastructure_cmdlines() -> frozenset[str]:
    """The cmdlines (as /proc renders them: argv space-joined) of the server
    processes the CLI spawns because Collins asked it to.

    These are the CLI's plumbing, alive for a session's whole life, and must
    never read as "the agent left something running" — the busy poll unions
    them into every baseline it applies (see MainWindow's process poll), which
    also covers sessions from before their baseline was ever captured. The
    env block plays no part: it doesn't appear in a cmdline.
    """
    return frozenset(
        " ".join([server["command"], *server["args"]])
        for server in _stdio_servers("").values()
        if server.get("type") == "stdio"
    )


def write_config(app_id: str) -> str | None:
    """Write the `--mcp-config` file and return its path, or None on failure.

    Best-effort like trust.py's config write: a failure just means launched
    commands go out without the flag, exactly as they did before the feature.
    The command is derived from the running interpreter and package location
    so it resolves for every install shape — system package, editable
    checkout, debug instance — without guessing at PATH.
    """
    config = {"mcpServers": _stdio_servers(app_id)}
    path = Path(config_path(app_id))
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(path.parent, 0o700)
        tmp = Path(str(path) + ".tmp")
        tmp.write_text(json.dumps(config, indent=2), encoding="utf-8")
        tmp.replace(path)
        return str(path)
    except OSError:
        return None


# -- the browser redirect (browser_shim) ----------------------------------------

# The directory under config_dir holding the two opener scripts, and their
# names (browser_shim.XDG_OPEN / OPEN_URL, mirrored: the opener imports
# nothing from here).
BROWSER_BIN_DIR = "browser-bin"
BROWSER_SCRIPTS = ("xdg-open", "collins-open-url")


def browser_bin_dir(app_id: str) -> str:
    return os.path.join(config_dir(app_id), BROWSER_BIN_DIR)


def browser_script(app_id: str) -> str:
    """One opener script's text: a shell script that execs the service's
    interpreter on `collins.browser_shim` with the socket's path ahead of
    its own arguments. `-I` so neither the project's directory (the shell's
    cwd) nor its environment can put another `collins` in front of the
    package; the package's parent goes on `sys.path` by hand instead."""
    program = (
        "import sys; sys.path.insert(0, sys.argv.pop(1)); "
        "from collins.browser_shim import main; sys.exit(main())"
    )
    words = [sys.executable, "-I", "-c", program, package_parent(), socket_path(app_id)]
    return (
        "#!/bin/sh\n"
        "# Written by Collins: sends a session's browser opens to its\n"
        "# open_in_browser tool (collins/browser_shim.py). Rewritten at every\n"
        "# service start.\n"
        f'exec {" ".join(shlex.quote(word) for word in words)} "$@"\n'
    )


def write_browser_bin(app_id: str) -> str | None:
    """Write the opener scripts (`BROWSER_SCRIPTS`, each `browser_script`)
    into `browser_bin_dir` and return it, or None on failure: best-effort
    like `write_config`, a failure only meaning the shells spawn without
    the redirect."""
    directory = Path(browser_bin_dir(app_id))
    text = browser_script(app_id)
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(directory, 0o700)
        for name in BROWSER_SCRIPTS:
            path = directory / name
            tmp = directory / (name + ".tmp")
            tmp.write_text(text, encoding="utf-8")
            os.chmod(tmp, 0o700)
            tmp.replace(path)
        return str(directory)
    except OSError:
        return None


def browser_environment(env: dict[str, str], bin_dir: str) -> dict[str, str]:
    """*env* with the redirect in it: *bin_dir* first on `PATH` (its
    `xdg-open` shadows the desktop's), `BROWSER` its `collins-open-url`,
    and what the opener needs to undo both for its fallback
    (browser_shim.BIN_ENV / FALLBACK_ENV)."""
    out = dict(env)
    # Another instance's redirect (a service started from a redirected
    # shell: start-debug, a check) is replaced, not stacked: its directory
    # leaves PATH and its record of the shell's BROWSER is kept, so the
    # fallback never resolves to an opener of either (browser_shim).
    foreign = out.get("COLLINS_BROWSER_BIN")
    rest = [
        entry
        for entry in out.get("PATH", "").split(os.pathsep)
        if entry and entry not in (bin_dir, foreign)
    ]
    out["PATH"] = os.pathsep.join([bin_dir, *rest])
    opener = os.path.join(bin_dir, BROWSER_SCRIPTS[1])
    previous = out.get("BROWSER")
    if not previous or os.path.basename(previous) != BROWSER_SCRIPTS[1]:
        # A Collins opener's (this one's or another's) record stands.
        out.pop("COLLINS_BROWSER_FALLBACK", None)
        if previous:
            out["COLLINS_BROWSER_FALLBACK"] = previous
    out["BROWSER"] = opener
    out["COLLINS_BROWSER_BIN"] = bin_dir
    out.pop("COLLINS_BROWSER_REDIRECTED", None)
    return out


# -- the client command (reachexec) -----------------------------------------------

# The directory under config_dir a session's PATH starts with, and the
# command in it.
REACH_BIN_DIR = "reach-bin"
REACH_COMMAND = "collins-client"


def reach_bin_dir(app_id: str) -> str:
    return os.path.join(config_dir(app_id), REACH_BIN_DIR)


def reach_script() -> str:
    """The text of `collins-client` as a session's shells find it: the
    service's interpreter on `reachexec.py` by its path, so that whatever
    `collins` the shell could import plays no part, with `-I` against the
    shell's cwd and environment."""
    words = [sys.executable, "-I", os.path.join(package_parent(), "collins", "reachexec.py")]
    return (
        "#!/bin/sh\n"
        "# Written by Collins: runs a command on the machine of the window\n"
        "# whose user allowed this session that\n"
        "# (collins/reachexec.py). Rewritten at every service start.\n"
        f'exec {" ".join(shlex.quote(word) for word in words)} "$@"\n'
    )


def write_reach_bin(app_id: str) -> str | None:
    """Write `collins-client` into `reach_bin_dir` and return that
    directory, or None on failure: best-effort like `write_config`, a
    failure only meaning the shells spawn without the command."""
    directory = Path(reach_bin_dir(app_id))
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(directory, 0o700)
        path = directory / REACH_COMMAND
        tmp = directory / (REACH_COMMAND + ".tmp")
        tmp.write_text(reach_script(), encoding="utf-8")
        os.chmod(tmp, 0o700)
        tmp.replace(path)
        return str(directory)
    except OSError:
        return None


def reach_environment(env: dict[str, str], bin_dir: str | None, socket: str) -> dict[str, str]:
    """*env* with `collins-client` in it: *bin_dir* first on `PATH`,
    `COLLINS_REACH_SOCKET` the *socket* it asks on and `COLLINS_REACH_BIN`
    the directory, for the next instance down to know it by.

    What another instance left (a service started from a session's shell:
    start-debug, a check) goes first: its directory off `PATH`, both of its
    variables. With no *bin_dir* that is all, so a service that serves no
    commands never hands its sessions the other one's."""
    out = dict(env)
    foreign = out.pop("COLLINS_REACH_BIN", None)
    out.pop("COLLINS_REACH_SOCKET", None)
    if not bin_dir and not foreign:
        return out
    rest = [
        entry
        for entry in out.get("PATH", "").split(os.pathsep)
        if entry and entry not in (bin_dir, foreign)
    ]
    if bin_dir:
        rest.insert(0, bin_dir)
        out["COLLINS_REACH_SOCKET"] = socket
        out["COLLINS_REACH_BIN"] = bin_dir
    if rest or "PATH" in out:
        out["PATH"] = os.pathsep.join(rest)
    return out
