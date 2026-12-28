# Third-party license notices

Collins is free software licensed under the GNU General Public License v3.0 or later
([LICENSE](https://github.com/episode6/collins/blob/main/LICENSE)). It is a fork of, and
is built with, the third-party components below. The app ships this document and shows it
on the **Legal** page of its About dialog. One part of Collins is licensed more
permissively: the service's API — its specification, the message table in
`collins/api/protocol.py`, the script that renders the reference from it and
`collins/sshremote.py`, which connects to a service over ssh — is MIT, so
that other tools can be clients of `collins-service`
([docs/api](https://episode6.github.io/collins/api/)).

## Upstream project

Collins is a fork of **agent-session-manager** — © Máté Molnár —
[r4nd3l/agent-session-manager](https://github.com/r4nd3l/agent-session-manager) — used
under the **GNU General Public License v3.0**. Files inherited from it carry an in-file
modification notice, and comment-less files that changed are listed in `NOTICE` at the
repo root. The interface translations under `po/` also originate there.

## GNOME platform libraries

Collins bundles none of these — they are loaded at runtime from your system packages, and
you are free to replace them with your own builds:

- **GTK 4** — © The GTK Team — LGPL-2.1-or-later — [gtk.org](https://www.gtk.org)
- **libadwaita** — © GNOME contributors — LGPL-2.1-or-later —
  [GNOME/libadwaita](https://gitlab.gnome.org/GNOME/libadwaita)
- **VTE** (`vte-2.91-gtk4`, the embedded terminal widget) — © the VTE authors —
  LGPL-3.0-or-later — [GNOME/vte](https://gitlab.gnome.org/GNOME/vte)
- **GtkSourceView 5** (the editor's source view) — © the GtkSourceView authors —
  LGPL-2.1-or-later — [GNOME/gtksourceview](https://gitlab.gnome.org/GNOME/gtksourceview)
- **libspelling** (optional; the composer's spell check) — © the libspelling authors —
  LGPL-2.1-or-later — [GNOME/libspelling](https://gitlab.gnome.org/GNOME/libspelling)
- **GStreamer** and **gst-plugins-base** (optional; play the notification sound) —
  © the GStreamer team — LGPL-2.1-or-later —
  [gstreamer.freedesktop.org](https://gstreamer.freedesktop.org)
- **GLib / GObject / GIO**, **Pango** (with PangoCairo) and **gdk-pixbuf** — © the GNOME
  Project — LGPL-2.1-or-later — [gtk.org](https://www.gtk.org)
- **cairo** — © the cairo authors — LGPL-2.1 or MPL-1.1 —
  [cairographics.org](https://www.cairographics.org)
- **PyGObject**, the Python bindings for all of the above — © PyGObject contributors —
  LGPL-2.1-or-later — [pygobject.gnome.org](https://pygobject.gnome.org)
- **Python** and its standard library — © the Python Software Foundation — PSF License
  Agreement — [python.org](https://www.python.org)

## Python libraries

Loaded at runtime from your system packages, like the platform libraries above — nothing
is bundled. They parse pull request bodies as GitHub-flavored markdown; without them the
PR page falls back to a plainer built-in renderer.

- **markdown-it-py** — © ExecutableBooks and the markdown-it-py contributors — MIT License —
  [executablebooks/markdown-it-py](https://github.com/executablebooks/markdown-it-py)
- **mdurl** (markdown-it-py's URL helper) — © the mdurl authors — MIT License —
  [executablebooks/mdurl](https://github.com/executablebooks/mdurl)
- **linkify-it-py** (bare-URL detection) — © the linkify-it-py contributors — MIT License —
  [tsutsu3/linkify-it-py](https://github.com/tsutsu3/linkify-it-py)
- **uc-micro-py** (linkify-it-py's Unicode tables) — © the uc-micro-py contributors — MIT
  License — [tsutsu3/uc.micro-py](https://github.com/tsutsu3/uc.micro-py)

## Icons

Most icons are named icons resolved at runtime from the system icon theme, typically the
**Adwaita icon theme** — © the GNOME Project — CC-BY-SA-3.0 or LGPL-3.0 —
[GNOME/adwaita-icon-theme](https://gitlab.gnome.org/GNOME/adwaita-icon-theme). The
symbolic icons bundled under `data/icons` are either original artwork for this fork or
derived from agent-session-manager (GPL-3.0), except the ones used unmodified from
**Octicons** — © GitHub, Inc. — MIT License —
[primer/octicons](https://github.com/primer/octicons): `alert-symbolic`,
`alert-fill-symbolic`, `check-circle-fill-symbolic`, `x-circle-fill-symbolic`,
`git-merge-symbolic`, `git-pull-request-symbolic`,
`git-pull-request-draft-symbolic`, `git-pull-request-closed-symbolic` and
`github-symbolic`, so that a pull request's state and status marks — merged, open,
draft or closed, with the check, warning or error riding its corner — read the same
here as on the site they came from (`collins/webprmarks.py` has their paths again, for
the web interface's pages); `alert-note-symbolic`, `alert-tip-symbolic`,
`alert-important-symbolic` and `alert-caution-symbolic` (Octicons' info, light-bulb,
report and stop), so a PR body's alerts carry GitHub's own marks; and the file tree's
file-type set, `ft-*-symbolic` (each SVG names its source Octicon in its header
comment). The Collins app icon is original artwork.

## Sounds

The notification sound is the desktop's own by default, played from its sound theme under
`/usr/share/sounds` and never copied. The alternatives bundled under `data/sounds` (the
*Zen*, *Soft*, *Glass*, *Confirmation* and *Pluck* choices in Preferences → Notifications)
are all in the public domain under the **CC0 1.0 Universal** dedication, so nothing here
is required — but here is where they came from:

- `zen.oga`, `soft.oga` and `glass.oga` are the `zen/notification`, `soft/mention` and
  `glass/complete` cues of **UI SFX** — Romain Simon — CC0-1.0 —
  [romainsimon/uisfx](https://github.com/romainsimon/uisfx), copied unchanged (Ogg/Opus).
- `confirmation.oga` and `pluck.oga` are `confirmation_001` and `pluck_002` from
  **Interface Sounds** — Kenney — CC0-1.0 —
  [kenney.nl](https://kenney.nl/assets/interface-sounds), re-encoded from WAV to
  Ogg/Vorbis.

## Terminal color schemes

The built-in terminal palettes reproduce color values from the schemes below. No code is
taken from any of them — only the published colors.

- **Solarized** — © Ethan Schoonover — MIT License —
  [altercation/solarized](https://github.com/altercation/solarized)
- **Dracula** — © Dracula Theme — MIT License — [draculatheme.com](https://draculatheme.com)
- **Gruvbox** — © Pavel Pertsev — MIT License —
  [morhetz/gruvbox](https://github.com/morhetz/gruvbox)
- **Nord** — © Sven Greb and the Nord contributors — MIT License —
  [nordtheme.com](https://www.nordtheme.com)
- **Catppuccin** — © Catppuccin — MIT License — [catppuccin.com](https://catppuccin.com)
- **Tokyo Night** — © enkia — MIT License —
  [enkia/tokyo-night-vscode-theme](https://github.com/enkia/tokyo-night-vscode-theme)
- **One Dark** — © GitHub, Inc., from Atom's One Dark syntax theme — MIT License —
  [atom/atom](https://github.com/atom/atom)
- **Tango** — the Tango Desktop Project palette, published for unrestricted use —
  [Tango Desktop Project](https://en.wikipedia.org/wiki/Tango_Desktop_Project)
- **Monokai** — the palette popularized by Wimer Hazenberg's Monokai theme; its color
  values are widely reproduced and no separate license is claimed over them.

## Claude Code

Collins drives the **Claude Code** CLI, which it neither bundles nor redistributes: it
runs whatever `claude` it finds on your `PATH`, under Anthropic's own terms
([claude.com/claude-code](https://claude.com/claude-code)). Claude, Claude Code and
Anthropic are trademarks of Anthropic PBC. Collins is an unofficial community tool, not
affiliated with or endorsed by Anthropic.

## collins-git

The git page's diff, its staging arithmetic and its commits and files panels are
Collins' own GTK widgets and Python modules, licensed **GPL-3.0-or-later** like the
rest, with code adapted from three community projects, each under the **MIT License**:

- **hunk-commit** — © 2026 hunk-jj-stage contributors —
  [muzomer/hunk-commit](https://github.com/muzomer/hunk-commit): the staging arithmetic
  in `collins/gitpatch.py` — the single-file patch parser, the partial-patch writers and
  their guards — and the stream parser it grew into (`collins/diffmodel.py`), with the
  patch tests ported alongside (`tests/test_gitpatch.py`).
- **hunk-git-lite** — © 2026 Josh Edler —
  [joshedler/hunk-git-lite](https://github.com/joshedler/hunk-git-lite): the git runner
  shape and the status parser, ported to Python for the native panels
  (`collins/gitmodel.py`, `collins/gitops.py`).
- **hunk-commit-log** — © 2026 Sadick —
  [sadick254/hunk-commit-log](https://github.com/sadick254/hunk-commit-log): the log
  format, its parser and the log reader, ported to Python for the native commits list
  (`collins/gitmodel.py`, `collins/gitops.py`).

Each borrowing file names its source in its header. The MIT License text, which applies
to those portions:

> Permission is hereby granted, free of charge, to any person obtaining a copy of this
> software and associated documentation files (the "Software"), to deal in the Software
> without restriction, including without limitation the rights to use, copy, modify,
> merge, publish, distribute, sublicense, and/or sell copies of the Software, and to
> permit persons to whom the Software is furnished to do so, subject to the following
> conditions:
>
> The above copyright notice and this permission notice shall be included in all copies
> or substantial portions of the Software.
>
> THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED,
> INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A
> PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT
> HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
> CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE
> OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.

## QR Code generator

`collins/qrcodegen.py` is the Python version of the **QR Code generator library** —
© Project Nayuki — **MIT License** —
[nayuki/QR-Code-generator](https://github.com/nayuki/QR-Code-generator), v1.8.0, vendored
unchanged but for one line naming that version. Its notice:

> Copyright (c) Project Nayuki. (MIT License)
> <https://www.nayuki.io/page/qr-code-generator-library>
>
> Permission is hereby granted, free of charge, to any person obtaining a copy of this
> software and associated documentation files (the "Software"), to deal in the Software
> without restriction, including without limitation the rights to use, copy, modify,
> merge, publish, distribute, sublicense, and/or sell copies of the Software, and to
> permit persons to whom the Software is furnished to do so, subject to the following
> conditions:
>
> - The above copyright notice and this permission notice shall be included in all copies
>   or substantial portions of the Software.
> - The Software is provided "as is", without warranty of any kind, express or implied,
>   including but not limited to the warranties of merchantability, fitness for a
>   particular purpose and noninfringement. In no event shall the authors or copyright
>   holders be liable for any claim, damages or other liability, whether in an action of
>   contract, tort or otherwise, arising from, out of or in connection with the Software
>   or the use or other dealings in the Software.

## Documentation site

The docs under `docs/` are built with **VitePress** — © Yuxi (Evan) You and VitePress
contributors — MIT License — [vitepress.dev](https://vitepress.dev). It is a
development-time dependency only, and is not part of the installed application.
