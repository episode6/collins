# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""The new-chat screen: what a fresh session's tab shows before its first
prompt is sent.

The project's icon and name sit centered over the native composer (see
composer.py), with a checkbox for the worktree launch in its Send row;
nothing is running behind it yet. Send hands the text, the checkbox and
the model pick up to the tab, which spawns the agent and types the prompt
in once the CLI is at its input box (TerminalTab.begin_session). With
nothing in the box the button reads *Empty Session* instead, and sends all
the same: the agent starts with no prompt, sitting at its own input box,
the way a console launch always opened.

The model picker sits in the composer's own Send row too, where the
running session's switch menu sits, and chooses the ``--model`` that
launch passes. It opens pre-selected on the CLI's own default — the model
the CLI's settings resolve it to (claudemodels.cli_default_model), marked
on the catalog and named on the button, so the screen says what a plain
launch would run on; *Default*, bare and unmarked, when the settings name
none. Until something is picked nothing is passed, and the tab is on
whatever the CLI resolves at launch; a pick here is for this launch alone,
and the default is left as it was. A model the tab was opened with (a
start_session caller's) seeds the picker instead of the default. The
effort picker beside it chooses the ``--effort`` on the same terms
(claudemodels.cli_default_effort is what it opens on, read for the model
the launch will run on: the CLI keeps a level per model), and lists only
the levels that model takes; picking a different model lets the effort
pick go, so the dial reads the new model's own default. The screen owns no launch
plumbing and no persistence — it announces ``send-requested`` and
``changed`` and its host (the tab, then the window) decides what those
mean, the same division the composer itself draws.

The composer here is built without its chrome (no close, no dock button):
on this screen it is the page rather than a stand-in raised over one.
"""

from __future__ import annotations

from collections.abc import Callable

import gi

gi.require_version("Adw", "1")
gi.require_version("Gtk", "4.0")
from gi.repository import Adw, GObject, Gtk, Pango  # noqa: E402

from . import modelcatalog, modelmenu, newchat, remoteicons, weakly  # noqa: E402
from .chats import is_chat_cwd  # noqa: E402
from .composer import ComposerView  # noqa: E402
from .formatting import display_path  # noqa: E402
from .i18n import _  # noqa: E402
from .sessions import project_name_for_cwd  # noqa: E402
from .svgtexture import svg_texture  # noqa: E402

# The project icon over the title, in logical pixels — the sidebar's icon
# writ large. Rasterized at twice that so a HiDPI display gets real pixels
# rather than an upscaled blur.
_ICON_PX = 72

# The content column: the composer wants room for a prompt, but a box that
# stretched across a wide monitor would be a text field nobody could read
# back; this is the terminal_max_width neighbourhood, narrowed a little.
_CLAMP_PX = 760


class NewChatView(Gtk.Box):
    """The screen itself (see module docstring).

    *cwd* is the directory the session will start in; *pick_attach*,
    *file_reference* and *notify* are the composer's injected callbacks,
    passed straight through (ComposerView says what each is for).
    *worktree_default* is the project's effective "new sessions use a
    worktree" value, which the checkbox starts on; *is_git* False leaves the
    checkbox out — the flag has no meaning outside a checkout — and None
    is "not known yet" (`set_is_git` follows): no checkbox either, but a
    Send before the answer still carries the box's wish (`worktree`).
    *sandbox_default* and *sandbox_available* are the Sandboxed box's pair
    on the same terms: the project's effective "new sessions are sandboxed"
    value, and whether a box can be built here at all (sandboxplan.
    available), without which the checkbox is left out. *model* is
    the ``--model`` the tab was opened with (a start_session caller's pick,
    "" for none), which the picker starts on; *pick_model* False leaves the
    picker out — the provider has no model flag. *effort* and *pick_effort*
    are the effort picker's pair, on the same terms.
    """

    __gsignals__ = {
        # The Send: the prompt ("" = an empty session, nothing typed in),
        # whether the worktree box is ticked, whether the Sandboxed box is,
        # the model to launch with ("" = the CLI's default, nothing
        # passed), and the effort level likewise.
        "send-requested": (GObject.SignalFlags.RUN_FIRST, None, (str, bool, bool, str, str)),
        # The text, the checkbox, the model or the effort changed — what the
        # draft's keeper debounces.
        "changed": (GObject.SignalFlags.RUN_FIRST, None, ()),
    }

    def __init__(
        self,
        cwd: str,
        pick_attach: Callable[[], None],
        file_reference: Callable[[str], str | None],
        notify: Callable[[str], None],
        worktree_default: bool,
        is_git: bool | None,
        model: str = "",
        pick_model: bool = True,
        effort: str = "",
        pick_effort: bool = True,
        sandbox_default: bool = False,
        sandbox_available: bool = False,
    ) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        self.add_css_class("new-chat")
        self._cwd = cwd
        self._worktree_touched = False
        self._sandbox_touched = False
        self._model = (model or "").strip()
        self._pick_model = bool(pick_model)
        self._effort = (effort or "").strip()
        self._pick_effort = bool(pick_effort)

        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        column.set_valign(Gtk.Align.CENTER)
        column.set_margin_top(24)
        column.set_margin_bottom(24)
        column.set_margin_start(18)
        column.set_margin_end(18)

        chat = is_chat_cwd(cwd)
        icon = Gtk.Image(pixel_size=_ICON_PX, halign=Gtk.Align.CENTER)
        # The project's icon is the service's (`kind=icon`, PR-2.7): what is
        # held now, swapped in when a fetch brings it.
        def show_icon(icon: Gtk.Image, data: bytes | None) -> None:
            texture = None if chat else svg_texture(data, _ICON_PX * 2)
            if texture is not None:
                icon.set_from_paintable(texture)
                icon.remove_css_class("dim-label")
            else:
                icon.set_from_icon_name("chat-bubble-symbolic" if chat else "folder-symbolic")
                icon.add_css_class("dim-label")

        show_icon(icon, None if chat else remoteicons.icon_bytes(cwd, weakly.fn(icon, show_icon)))
        icon.add_css_class("new-chat-icon")
        icon.set_margin_bottom(12)
        column.append(icon)

        title = Gtk.Label(
            label=_("New chat") if chat else project_name_for_cwd(cwd),
            halign=Gtk.Align.CENTER,
            justify=Gtk.Justification.CENTER,
            wrap=True,
        )
        title.add_css_class("title-1")
        column.append(title)
        if not chat:
            subtitle = Gtk.Label(label=display_path(cwd), halign=Gtk.Align.CENTER)
            subtitle.add_css_class("dim-label")
            subtitle.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
            subtitle.set_max_width_chars(60)
            column.append(subtitle)

        # The picker rides in the composer's Send row, on the button the
        # running session's switch menu would use — a MenuButton, which
        # re-measures its popover as the catalog fills in from a worker
        # thread while the menu is open.
        popover = (
            modelmenu.new_launch_model_popover(
                default_model=lambda: modelcatalog.cli_default_model(cwd),
                choice=weakly.fn(self, lambda view: view._model, dead=""),
                on_pick=weakly.callback(self._on_model_picked),
            )
            if self._pick_model
            else None
        )
        # The effort picker's levels follow the model the launch will run
        # on: the pick, or the CLI's default when nothing is picked.
        effort_popover = (
            modelmenu.new_launch_effort_popover(
                default_effort=weakly.callback(self._default_effort),
                choice=weakly.fn(self, lambda view: view._effort, dead=""),
                launch_model=weakly.callback(self._launch_model),
                on_pick=weakly.callback(self._on_effort_picked),
            )
            if self._pick_effort
            else None
        )
        self.composer = ComposerView(
            pick_attach=pick_attach,
            file_reference=file_reference,
            notify=notify,
            model_popover=popover,
            chrome=False,
            model_tooltip=_("Model to start this session on"),
            effort_popover=effort_popover,
            effort_tooltip=_("Effort level to start this session at"),
        )
        self.composer.add_css_class("new-chat-composer")
        self.composer.set_margin_top(24)
        weakly.connect(self.composer, "send-requested", self._on_send)
        weakly.connect(self.composer, "text-changed", self._on_text_changed)
        self._name_model()
        self._name_effort()
        self._name_send()
        column.append(self.composer)

        # The checkbox rides at the left of the Send row, across from the
        # pickers and the buttons: one row holds everything the launch is
        # sent with. Its label is short on purpose — two pickers' worth of
        # names sit across from it, and the tooltip carries the rest.
        self._worktree = Gtk.CheckButton(label=_("New git worktree"))
        self._worktree.set_valign(Gtk.Align.CENTER)
        self._worktree.set_tooltip_text(
            _("Work in a fresh worktree of this project, apart from its uncommitted changes")
        )
        self._worktree.set_active(bool(worktree_default))
        # None: the service has not answered yet (see `worktree`).
        self._is_git: bool | None = None if is_git is None else bool(is_git)
        self._worktree.set_visible(bool(is_git))
        weakly.connect(self._worktree, "toggled", self._on_worktree_toggled)
        self.composer.add_row_option(self._worktree)

        # Beside it, the sandbox: the same short-label-and-tooltip shape,
        # shown only where a box can be built (Preferences says why not).
        self._sandbox = Gtk.CheckButton(label=_("Sandboxed"))
        self._sandbox.set_valign(Gtk.Align.CENTER)
        self._sandbox.set_tooltip_text(
            _(
                "Run the session in a bubblewrap sandbox: this project read-write, "
                "~/.claude and toolchain caches shared, the rest of the disk absent"
            )
        )
        self._sandbox.set_active(bool(sandbox_default) and bool(sandbox_available))
        self._sandbox.set_visible(bool(sandbox_available))
        weakly.connect(self._sandbox, "toggled", self._on_sandbox_toggled)
        self.composer.add_row_option(self._sandbox)

        clamp = Adw.Clamp(child=column, maximum_size=_CLAMP_PX, tightening_threshold=_CLAMP_PX)
        clamp.set_vexpand(True)
        clamp.set_valign(Gtk.Align.FILL)
        scroller = Gtk.ScrolledWindow(child=clamp, vexpand=True, hexpand=True)
        scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.append(scroller)

    # -- the draft's parts ----------------------------------------------------

    def text(self) -> str:
        return self.composer.peek_text()

    def set_text(self, text: str) -> None:
        """Seed the box with a kept draft, cursor at the end."""
        self.composer.set_text(text)

    def set_is_git(self, is_git: bool) -> None:
        """The service answered whether the directory is a git checkout
        (`checkouts.ask`, a moment after the screen was built): the
        checkbox shows only in one — the flag has no meaning elsewhere."""
        self._is_git = bool(is_git)
        self._worktree.set_visible(bool(is_git))

    def worktree_choice(self) -> bool | None:
        """The checkbox as the user left it, or None while it still follows
        the project's default (what the draft record keeps — see
        newchat.draft_record). A choice restored before the service's
        answer is kept through the wait (`newchat.worktree_draft_choice`)."""
        return newchat.worktree_draft_choice(
            self._worktree.get_active(), self._worktree_touched, self._is_git
        )

    def worktree(self) -> bool:
        """Whether a Send asks for a worktree: the box ticked, and False
        with no box at all — except before the service has said whether
        this is a checkout, when the hidden box's state (the project's
        default, a draft's choice) is the wish the window then holds to
        the answer (`newchat.worktree_wish`)."""
        return newchat.worktree_wish(self._worktree.get_active(), self._is_git)

    def set_worktree_choice(self, choice: bool | None) -> None:
        """Put a kept draft's checkbox back: an explicit choice ticks (or
        clears) the box and counts as touched; None leaves the default."""
        if choice is None:
            return
        self._worktree_touched = True
        # set_active fires "toggled" (and so "changed") only when the value
        # actually flips; a restored choice that happens to equal the box's
        # current state still has to announce itself, since the box just
        # became an explicit choice the draft record must keep.
        toggles = self._worktree.get_active() != bool(choice)
        self._worktree.set_active(bool(choice))
        if not toggles:
            self.emit("changed")

    def set_sandbox_available(self, available: bool, default: bool) -> None:
        """The probe's verdict landed after this screen was built: show (or
        hide) the Sandboxed box, and — unless the user already touched it —
        start it on the project's *default*."""
        self._sandbox.set_visible(bool(available))
        if not self._sandbox_touched:
            self._sandbox.set_active(bool(default) and bool(available))

    def sandbox_choice(self) -> bool | None:
        """The Sandboxed box as the user left it, or None while it still
        follows the project's default (what the draft record keeps). Kept
        while the box is hidden too — see set_sandbox_choice."""
        return self._sandbox.get_active() if self._sandbox_touched else None

    def sandbox(self) -> bool:
        """Whether the Sandboxed box is ticked right now (False with no box)."""
        return self._sandbox.get_visible() and self._sandbox.get_active()

    def set_sandbox_choice(self, choice: bool | None) -> None:
        """Put a kept draft's Sandboxed box back, on set_worktree_choice's
        terms — hidden box or not. A screen built before the probe's
        verdict has no box yet, and the verdict landing must not put the
        project's default over the choice (set_sandbox_available keeps a
        touched box); a machine that can't build a box keeps the choice for
        one that can. Nothing launches boxed off a hidden box: sandbox()
        and newchat.effective_sandbox both read it as off."""
        if choice is None:
            return
        self._sandbox_touched = True
        toggles = self._sandbox.get_active() != bool(choice)
        self._sandbox.set_active(bool(choice))
        if not toggles:
            self.emit("changed")

    def model(self) -> str:
        """The model the launch passes as --model: a picked id, or "" for
        the CLI's default (nothing passed) — also what the draft record
        keeps. Always "" without a picker."""
        return self._model if self._pick_model else ""

    def set_model(self, model: str | None) -> None:
        """Put a kept draft's pick back ("" or None = the default)."""
        model = (model or "").strip()
        if model == self._model:
            return
        self._model = model
        self._name_model()
        self._name_effort()  # the default effort is the model's
        self.emit("changed")

    def effort(self) -> str:
        """The effort level the launch passes as --effort: a picked level,
        or "" for the CLI's default (nothing passed) — also what the draft
        record keeps. Always "" without a picker."""
        return self._effort if self._pick_effort else ""

    def set_effort(self, effort: str | None) -> None:
        """Put a kept draft's pick back ("" or None = the default)."""
        effort = (effort or "").strip()
        if effort == self._effort:
            return
        self._effort = effort
        self._name_effort()
        self.emit("changed")

    # -- behaviour ------------------------------------------------------------

    def focus(self) -> None:
        self.composer.focus_view()

    def has_focus_within(self) -> bool:
        return self.composer.has_focus_within()

    def _on_worktree_toggled(self, *_a) -> None:
        self._worktree_touched = True
        self.emit("changed")

    def _on_sandbox_toggled(self, *_a) -> None:
        self._sandbox_touched = True
        self.emit("changed")

    def _on_text_changed(self, *_a) -> None:
        self._name_send()
        self.emit("changed")

    def _name_send(self) -> None:
        """The Send button says what pressing it launches: *Send* with a
        prompt in the box, *Empty Session* with nothing in it (whitespace
        counts as nothing — see _on_send)."""
        if self.text().strip():
            self.composer.set_send_label(_("Send"))
        else:
            self.composer.set_send_label(
                _("Empty Session"), _("Start the session with no prompt")
            )

    def _on_model_picked(self, model: str) -> None:
        # The effort dial is the model's: the CLI keeps a level per model
        # (/effort saves one under modelSettings), so a different model
        # brings its own default along, and a level picked for the last
        # one — possibly one the new model can't take at all — is let go.
        if model == self._model:
            return
        self._effort = ""  # set_model names the effort and emits once
        self.set_model(model)

    def _launch_model(self) -> str | None:
        """The model the launch will run on: the pick, else the CLI's own
        default as its settings name it (None when they don't)."""
        return self._model or modelcatalog.cli_default_model(self._cwd)

    def _default_effort(self) -> str | None:
        """The effort the launch runs at with nothing picked: the CLI's
        default for the model the launch will run on."""
        return modelcatalog.cli_default_effort(self._cwd, self._launch_model())

    def _on_effort_picked(self, effort: str) -> None:
        self.set_effort(effort)

    def _name_effort(self) -> None:
        """The effort button reads what the launch will run at: the picked
        level's name, else the CLI's own default's when the settings name
        one — re-read like the model's, for the same reason — else *Default*."""
        effort = self._effort or self._default_effort()
        self.composer.set_effort_name(modelmenu.effort_label(effort) if effort else _("Default"))

    def _name_model(self) -> None:
        """The picker button reads what the launch will run on: the picked
        model's name, else the CLI's own default's when the settings name
        one (re-read here, so a screen coming back from a draft shows
        today's default, not the one it was opened over), else *Default*."""
        model = self._launch_model()
        self.composer.set_model_name(modelmenu.model_label(model) if model else _("Default"))

    def _on_send(self, _view, text: str) -> None:
        # Enter (or Ctrl+Enter, as the setting has it) and the button come
        # through here alike. Nothing but whitespace is the empty session:
        # the agent is launched with no prompt at all rather than sent a
        # line of spaces.
        if not text.strip():
            text = ""
        self.emit(
            "send-requested", text, self.worktree(), self.sandbox(), self.model(), self.effort()
        )

