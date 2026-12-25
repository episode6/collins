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

from . import i18n
from .i18n import N_
from .webauth import DEVICE_NAME_MAX

CSS = """\
:root {
  color-scheme: light dark;
  --bg: #fafafa; --fg: #1d1d20; --dim: #5e5c64; --card: #ffffff;
  --line: #deddda; --accent: #1c71d8; --on-accent: #ffffff;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #1d1d20; --fg: #f6f5f4; --dim: #c0bfbc; --card: #2e2e32;
    --line: #46464b; --accent: #78aeed; --on-accent: #1d1d20;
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
    return html.escape(str(text), quote=True)


def _t(lang: str, msgid: str, **args: object) -> str:
    """The string in *lang*, escaped whole, its args included."""
    return _h(i18n.translate(msgid, args or None, lang))


def _page(lang: str, title: str, body: str) -> str:
    """A whole page. *title* is a msgid, *body* markup."""
    heading = _t(lang, title)
    return (
        "<!DOCTYPE html>\n"
        f'<html lang="{_h(lang)}">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f"<title>{heading} · Collins</title>\n"
        '<link rel="stylesheet" href="/static/app.css">\n'
        f"</head>\n<body>\n<main>\n<h1>{heading}</h1>\n{body}\n</main>\n</body>\n</html>\n"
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


def render_home(model: dict, lang: str) -> str:
    """What a paired phone is shown for now. *model*: its `csrf` field."""
    parts = [
        _paragraph(lang, N_("Paired. Projects arrive in the next version.")),
        '<form method="post" action="/logout">',
        f'<input type="hidden" name="csrf" value="{_h(model["csrf"])}">',
        f'<button class="row quiet">{_t(lang, N_("Unpair this phone"))}</button>',
        "</form>",
    ]
    return _page(lang, N_("Web interface"), "\n".join(parts))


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
