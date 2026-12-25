# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The web interface's pages (`~/specs/collins/mobile-web.md` §3.6): each a
function from a plain dict and a language to the text of a page.

Everything put into a page goes through `_h` (escaped, quotes too) or is markup
written here, and the response headers (`service/web.py`) allow no inline style
and no script: what a page looks like is `CSS`, served as one file. The strings
are the app's own catalogue's, in the language the browser asks for
(`language_for`).

GTK-free, and no `gi` at all.
"""

from __future__ import annotations

import html
import re
from urllib.parse import quote

from . import i18n
from .i18n import N_
from .remotelink import RC_OFF, RC_OFF_MANAGED
from .webauth import DEVICE_NAME_MAX

CSS = """\
:root {
  color-scheme: light dark;
  --bg: #fafafa; --fg: #1d1d20; --dim: #5e5c64; --card: #ffffff;
  --line: #deddda; --accent: #1c71d8; --on-accent: #ffffff;
  --working: #1c71d8; --unread: #26803b; --waiting: #b35c00;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #1d1d20; --fg: #f6f5f4; --dim: #c0bfbc; --card: #2e2e32;
    --line: #46464b; --accent: #78aeed; --on-accent: #1d1d20;
    --working: #78aeed; --unread: #8ff0a4; --waiting: #ffbe6f;
  }
}
* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }
body {
  margin: 0; background: var(--bg); color: var(--fg);
  font: 1rem/1.5 system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
}
main { max-width: 40rem; margin: 0 auto; padding: 1rem; overflow-wrap: anywhere; }
h1 { font-size: 1.5rem; line-height: 1.25; margin: 0.5rem 0 1rem; }
h2 { font-size: 1.125rem; margin: 1.5rem 0 0.5rem; }
a { color: var(--accent); }
li { margin: 0.25rem 0; }
.dim { color: var(--dim); }
.row {
  display: flex; align-items: center; justify-content: center;
  min-height: 56px; margin: 0.5rem 0; padding: 0.5rem 1rem; border-radius: 12px;
  background: var(--accent); color: var(--on-accent);
  font-weight: 600; text-align: center; text-decoration: none;
}
button.row { width: 100%; border: 0; font-family: inherit; font-size: 1rem; }
button.quiet { background: var(--card); color: var(--fg); border: 1px solid var(--line); }
label { display: block; margin: 1rem 0 0.25rem; font-weight: 600; }
input[type="text"] {
  display: block; width: 100%; min-height: 56px; padding: 0.5rem 1rem;
  border: 1px solid var(--line); border-radius: 12px;
  background: var(--card); color: var(--fg); font: inherit;
}
.notice {
  padding: 0.75rem 1rem; border: 1px solid var(--line); border-radius: 12px;
  background: var(--card);
}
nav a { display: inline-block; padding: 0.75rem 0; }
.list { list-style: none; margin: 1rem 0; padding: 0; }
.item {
  display: flex; align-items: center; gap: 0.5rem; min-height: 56px; margin: 0.5rem 0;
  padding-right: 0.5rem; border: 1px solid var(--line); border-radius: 12px; background: var(--card);
}
.open { flex: 1; min-width: 0; padding: 0.5rem 0 0.5rem 1rem; color: inherit; text-decoration: none; }
.name {
  display: -webkit-box; -webkit-box-orient: vertical; -webkit-line-clamp: 2; overflow: hidden;
  font-weight: 600; line-height: 1.3;
}
.facts { display: flex; flex-wrap: wrap; gap: 0 0.75rem; font-size: 0.875rem; color: var(--dim); }
.chip { white-space: nowrap; }
.chip svg { width: 0.5rem; height: 0.5rem; margin-right: 0.35rem; fill: currentColor; }
.working { color: var(--working); }
.unread { color: var(--unread); }
.waiting { color: var(--waiting); }
.item .row { flex: none; width: auto; min-height: 44px; margin: 0; padding: 0.25rem 0.75rem; }
.item .row { font-size: 0.875rem; border-radius: 8px; }
.pages { display: flex; justify-content: space-between; align-items: center; gap: 0.5rem; }
blockquote {
  margin: 0.5rem 0 1rem; padding: 0.75rem 1rem; border-left: 4px solid var(--line);
  background: var(--card); white-space: pre-wrap;
}
.fingerprint {
  display: block; padding: 0.75rem 1rem; border: 1px solid var(--line); border-radius: 12px;
  background: var(--card); font-family: ui-monospace, monospace; font-size: 0.875rem;
}
"""


def language_for(accept: str | None) -> str:
    """The first language of an `Accept-Language` header that the app has, as
    its code; English for none. In the header's own order, since a browser
    writes its first choice first; `q=0` is a language that is not wanted."""
    codes = {code for code, _name in i18n.LANGUAGES if code}
    for tag in (accept or "")[:200].split(","):
        if re.search(r";\s*q=0(\.0*)?\s*$", tag, re.IGNORECASE):
            continue
        match = re.match(r"\s*([A-Za-z]{2,3})(?![A-Za-z])", tag)
        if match and match[1].lower() in codes:
            return match[1].lower()
    return "en"


def _h(text: object) -> str:
    """Escaped, and fit for UTF-8: half a surrogate pair, which a transcript's
    JSON can hold, is a question mark and not a page that cannot be sent."""
    return html.escape(str(text).encode("utf-8", "replace").decode("utf-8"), quote=True)


def _t(lang: str, msgid: str, **args: object) -> str:
    """The string in *lang*, escaped whole, its args included."""
    return _h(i18n.translate(msgid, args or None, lang))


def _page(lang: str, title: str, body: str) -> str:
    """A whole page. *title* is a msgid, *body* markup."""
    return _page_named(lang, _t(lang, title), body)


def _page_named(lang: str, heading: str, body: str, back: str = "") -> str:
    """A whole page with a heading that is markup already, as *body* is, and
    the way back (`_back`) over it."""
    return (
        "<!DOCTYPE html>\n"
        f'<html lang="{_h(lang)}">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{heading} · Collins</title>\n"
        '<link rel="stylesheet" href="/static/app.css">\n'
        f"</head>\n<body>\n<main>\n{back}<h1>{heading}</h1>\n{body}\n</main>\n</body>\n</html>\n"
    )


def _paragraph(lang: str, msgid: str, **args: object) -> str:
    return f"<p>{_t(lang, msgid, **args)}</p>"


def _steps(lang: str, *msgids: str) -> str:
    return "<ol>\n" + "\n".join(f"<li>{_t(lang, msgid)}</li>" for msgid in msgids) + "\n</ol>"


# -- the certificate -----------------------------------------------------------------


def render_cert(model: dict, lang: str) -> str:
    """How a phone comes to trust the certificate. *model*: its `fingerprint`
    as an install screen shows it."""
    parts = [
        _paragraph(
            lang,
            N_(
                "Your phone warns about this site until it trusts the certificate below. Collins made it on "
                "the machine you are connected to. It is valid for this address alone and cannot vouch for "
                "any other site."
            ),
        ),
        f"<h2>{_t(lang, N_('Fingerprint (SHA-256)'))}</h2>",
        f'<code class="fingerprint">{_h(model["fingerprint"])}</code>',
        _paragraph(
            lang,
            N_(
                "Compare it with the one your phone shows when it installs the certificate, and with the one "
                "“collins-service --web-pair” prints on the computer Collins runs on. If they differ, do "
                "not install it."
            ),
        ),
        "<h2>Android</h2>",
        f'<a class="row" href="/collins.crt">{_t(lang, N_("Download the certificate"))}</a>',
        _steps(
            lang,
            N_("Open Settings and search for “CA certificate”."),
            N_("Choose Install anyway, then the file you downloaded (collins.crt)."),
            N_("Close this page and open it again. The warning is gone."),
        ),
        "<h2>iPhone</h2>",
        f'<a class="row" href="/collins.mobileconfig">{_t(lang, N_("Download the profile"))}</a>',
        _steps(
            lang,
            N_("Open Settings, then Profile Downloaded, and install it."),
            N_("Open General, About, Certificate Trust Settings and switch Collins on."),
            N_("Delete any older Collins profile under General, VPN & Device Management."),
        ),
        f'<p class="dim">{_t(lang, N_("Not tested on an iPhone yet."))}</p>',
        f"<h2>{_t(lang, N_('After a change'))}</h2>",
        _paragraph(
            lang,
            N_(
                "A new address, another list of names or a renewal makes a new certificate, and every phone "
                "has to trust it again. Remove the old one then: it is of no more use."
            ),
        ),
    ]
    return _page(lang, N_("Trust this certificate"), "\n".join(parts))


# -- pairing ---------------------------------------------------------------------------

# What the page says over its form, by the model's `notice`.
PAIR_NOTICES = {
    "wrong": N_("That code is wrong, was used already or has run out. Get a new one and try again."),
    "paused": N_("Pairing is paused for a few minutes: too many wrong codes were tried."),
    "full": N_("As many phones are paired as Collins allows. Once one of them is unpaired, get a new code."),
    "unsaved": N_(
        "Collins could not save this phone, so it is not paired. Its log says why. Get a new code to try "
        "again."
    ),
}


def render_pair(model: dict, lang: str) -> str:
    """The form that pairs a phone. *model*: the `code` out of the address, ""
    for one to be typed, and a `notice` (`PAIR_NOTICES`), "" for none."""
    parts = []
    if model["notice"]:
        parts.append(f'<p class="notice">{_t(lang, PAIR_NOTICES[model["notice"]])}</p>')
    parts.append('<form method="post" action="/pair" autocomplete="off">')
    if model["code"]:
        parts.append(f'<input type="hidden" name="code" value="{_h(model["code"])}">')
    else:
        parts += [
            _paragraph(
                lang,
                N_(
                    "Run “collins-service --web-pair” on the computer Collins runs on. It shows a code that "
                    "is good for ten minutes, once."
                ),
            ),
            f'<label for="code">{_t(lang, N_("Pairing code"))}</label>',
            '<input type="text" id="code" name="code" maxlength="32" autocapitalize="characters" '
            'autocorrect="off" spellcheck="false" required>',
        ]
    parts += [
        f'<label for="name">{_t(lang, N_("Device name"))}</label>',
        f'<input type="text" id="name" name="name" maxlength="{DEVICE_NAME_MAX}">',
        f'<p class="dim">{_t(lang, N_("What Collins lists this phone as."))}</p>',
        f'<button class="row">{_t(lang, N_("Pair"))}</button>',
        "</form>",
        f'<p><a href="/cert">{_t(lang, N_("Trust this certificate"))}</a></p>',
    ]
    return _page(lang, N_("Pair this phone"), "\n".join(parts))


# -- projects and sessions -------------------------------------------------------------

# The groups of the list that are no project, by `kind`: their address and name.
# A project is `/p/<its name>`, so none can be taken for them.
SPECIAL_GROUPS = {"fav": ("/favorites", N_("Favorites")), "chats": ("/chats", N_("Chats"))}


def group_path(kind: str, name: str) -> str:
    """The address of a group's page."""
    if kind in SPECIAL_GROUPS:
        return SPECIAL_GROUPS[kind][0]
    return "/p/" + quote(name, safe="", errors="surrogatepass")


def _group_name(lang: str, group: dict) -> str:
    """The name of a group, escaped."""
    special = SPECIAL_GROUPS.get(group["kind"])
    return _t(lang, special[1]) if special else _h(group["name"])


def _back(path: str, name: str) -> str:
    """The link back to *path*; *name* is markup."""
    return f'<nav><a href="{_h(path)}">‹ {name}</a></nav>\n'


def _button(lang: str, action: str, label: str, csrf: str, quiet: bool = False) -> str:
    """A form of one button."""
    return (
        f'<form method="post" action="{_h(action)}">'
        f'<input type="hidden" name="csrf" value="{_h(csrf)}">'
        f'<button class="row{" quiet" if quiet else ""}">{_t(lang, label)}</button></form>'
    )


def _chip(kind: str, text: str) -> str:
    """A dot and a word of state; *text* is markup."""
    dot = '<svg viewBox="0 0 8 8" aria-hidden="true"><circle cx="4" cy="4" r="4"/></svg>'
    return f'<span class="chip {kind}">{dot}{text}</span>'


def _facts(lang: str, session: dict) -> str:
    """When the session last did something, and its chips."""
    parts = [f"<span>{_h(session['subtitle'])}</span>"]
    if session["busy"]:
        parts.append(_chip("working", _t(lang, N_("Working"))))
    elif session["running"]:
        parts.append(_chip("running", _t(lang, N_("Running"))))
    if session["unread"]:
        parts.append(_chip("unread", _t(lang, N_("Unread"))))
    if session["waiting"]:
        parts.append(_chip("waiting", _t(lang, N_("Waiting"))))
    return "".join(parts)


def _action(lang: str, session: dict, csrf: str) -> str:
    """What can be done with a session: its link, or Resume, or nothing."""
    if session["link"]:
        return (
            f'<a class="row" href="{_h(session["link"])}" target="_blank" rel="noopener noreferrer">'
            f"{_t(lang, N_('Open in Claude'))}</a>"
        )
    if session["resumable"]:
        return _button(lang, f"/s/{quote(session['id'], safe='')}/resume", N_("Resume"), csrf, quiet=True)
    return ""


def _item(href: str, name: str, facts: str, action: str = "") -> str:
    """A row of a list; all of it is markup but *href*."""
    return (
        f'<li class="item"><a class="open" href="{_h(href)}"><span class="name">{name}</span>'
        f'<span class="facts">{facts}</span></a>{action}</li>'
    )


def _list(items: list[str]) -> str:
    return '<ul class="list">\n' + "\n".join(items) + "\n</ul>"


# What is said of a word of `remotelink.on_at_startup`. Nothing for "unset": it
# is not off, and what holds then is in no file.
REMOTE_CONTROL_OFF = {
    RC_OFF_MANAGED: N_(
        "Remote Control at startup is switched off by this machine's managed settings, so sessions "
        "started here can't be opened in the Claude app."
    ),
    RC_OFF: N_(
        "Remote Control isn't on at startup, so sessions started here can't be opened in the Claude app. "
        "Turn it on with /config in Claude Code."
    ),
}


def render_home(model: dict, lang: str) -> str:
    """The projects. *model*: its `csrf` field, `remote_control` (a word of
    `remotelink.on_at_startup`), and the `groups` in order, each with its `kind` and `name`,
    `last` (when something last happened in it, "" for never) and how many of
    its sessions are `running` and `unread`."""
    parts = []
    if model["remote_control"] in REMOTE_CONTROL_OFF:
        text = REMOTE_CONTROL_OFF[model["remote_control"]]
        parts.append(f'<p class="notice">{_t(lang, text)}</p>')
    items = []
    for group in model["groups"]:
        facts = [f"<span>{_h(group['last']) if group['last'] else _t(lang, N_('No sessions'))}</span>"]
        if group["running"]:
            facts.append(_chip("running", _t(lang, N_("{count} running"), count=group["running"])))
        if group["unread"]:
            facts.append(_chip("unread", _t(lang, N_("{count} unread"), count=group["unread"])))
        items.append(
            _item(group_path(group["kind"], group["name"]), _group_name(lang, group), "".join(facts))
        )
    parts.append(_list(items))
    parts.append(_button(lang, "/logout", N_("Unpair this phone"), model["csrf"], quiet=True))
    return _page(lang, N_("Projects"), "\n".join(parts))


def render_group(model: dict, lang: str) -> str:
    """The sessions of a project, or of a group that is none. *model*: `csrf`,
    the group's `kind` and `name`, the `sessions` of this `page` of `pages`
    (`render_session` says what one is)."""
    here, csrf = group_path(model["kind"], model["name"]), model["csrf"]
    parts = []
    if model["kind"] == "proj":
        parts.append(_button(lang, f"{here}/new", N_("New session"), csrf))
    if model["sessions"]:
        parts.append(
            _list(
                [
                    _item(
                        f"/s/{quote(session['id'], safe='')}",
                        _h(session["title"]),
                        _facts(lang, session),
                        _action(lang, session, csrf),
                    )
                    for session in model["sessions"]
                ]
            )
        )
    else:
        parts.append(f'<p class="dim">{_t(lang, N_("No sessions"))}</p>')
    page, pages = model["page"], model["pages"]
    if pages > 1:
        newer = f'<a href="{_h(here)}?page={page - 1}">{_t(lang, N_("Newer"))}</a>' if page > 1 else ""
        older = f'<a href="{_h(here)}?page={page + 1}">{_t(lang, N_("Older"))}</a>' if page < pages else ""
        where = _t(lang, N_("Page {page} of {pages}"), page=page, pages=pages)
        parts.append(f'<nav class="pages"><span>{newer}</span>{where}<span>{older}</span></nav>')
    return _page_named(
        lang, _group_name(lang, model), "\n".join(parts), _back("/", _t(lang, N_("Projects")))
    )


def render_session(model: dict, lang: str) -> str:
    """One session. *model*: `csrf`, the `group` its page leads back to (`kind`
    and `name`) and the `session`: `id`, `title`, `subtitle`, `preview`, the
    flags `running`, `busy`, `unread` and `waiting`, its `link` ("" for none)
    and whether it is `resumable`."""
    session, group = model["session"], model["group"]
    parts = [f'<p class="facts">{_facts(lang, session)}</p>']
    if session["preview"]:
        parts.append(f"<blockquote>{_h(session['preview'])}</blockquote>")
    if session["running"] and not session["link"]:
        text = N_("It has no Remote Control link, so the Claude app cannot open it.")
        parts.append(f'<p class="dim">{_t(lang, text)}</p>')
    parts.append(_action(lang, session, model["csrf"]))
    back = _back(group_path(group["kind"], group["name"]), _group_name(lang, group))
    return _page_named(lang, _h(session["title"]), "\n".join(parts), back)


def render_coming(model: dict, lang: str) -> str:
    """What a button that does nothing yet answers. *model*: the page it is on,
    `back`."""
    body = f'<p><a href="{_h(model["back"])}">{_t(lang, N_("Back"))}</a></p>'
    return _page(lang, N_("Coming in the next version"), body)


# -- for what went wrong ---------------------------------------------------------------


_ERRORS = {
    400: (N_("Bad request"), N_("Collins could not read what was sent.")),
    403: (N_("Not accepted"), N_("This page is out of date. Open it again and retry.")),
    404: (N_("Page not found"), N_("There is nothing at this address.")),
    405: (N_("Method not allowed"), N_("This page cannot be asked for in that way.")),
    411: (N_("Length required"), N_("The request did not say how long it is.")),
    413: (N_("Too much text"), N_("The request is longer than Collins accepts.")),
    429: (N_("Too many requests"), N_("Wait a moment, then try again.")),
    500: (N_("Something went wrong"), N_("Collins could not answer. Its log says why.")),
}


def render_unpaired(model: dict, lang: str) -> str:
    """Unpaired, but the disk still says otherwise."""
    text = N_(
        "This phone is unpaired, but Collins could not write that down: its log says why. Until it can, "
        "the phone may count as paired again when Collins starts again."
    )
    return _page(lang, _ERRORS[500][0], _paragraph(lang, text))


def render_error(model: dict, lang: str) -> str:
    """The page of an error. *model*: its `status`."""
    title, text = _ERRORS.get(model["status"], _ERRORS[500])
    return _page(lang, title, _paragraph(lang, text))
