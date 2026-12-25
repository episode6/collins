# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""Environment…: the variables one session and its terminals start with.

A text box of `NAME=value` lines. What a line may say is the service's to
judge (`sessionenv`, on its side of `env.set`): the box is sent as it was
typed, and the lines the service did not keep are shown under it, the dialog
still open on them. A saved line reaches a terminal opened from then on and
nothing that already runs, the agent included.

A value may be a secret: nothing here is logged or remembered.
"""

from __future__ import annotations

from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gtk, Pango  # noqa: E402

from . import apilink, remotefiles, remotestate  # noqa: E402
from .api import protocol  # noqa: E402
from .i18n import _  # noqa: E402

Landed = Callable[[str, object], None]


def ask(session_id: str, landed: Landed) -> None:
    """*session_id*'s lines and its port, off the main loop: `landed("ok",
    {"lines", "port"})`, or `("refused", the RequestRefused)`. Nothing at all
    on a service with no `env`."""
    if not apilink.has(protocol.CAP_ENV):
        return
    message = {"t": "env.get", "session": session_id}
    remotefiles.off_main(lambda: apilink.call(message), landed, name="env-get")


def save(session_id: str, text: str, landed: Landed) -> None:
    """Keep *text*'s lines as *session_id*'s own; `landed("ok", {"lines",
    "dropped"})` as above. An empty text forgets them."""
    if not apilink.has(protocol.CAP_ENV):
        return
    lines = [line for line in text.splitlines() if line.strip()]
    message = {"t": "env.set", "session": session_id, "lines": lines}
    remotefiles.off_main(lambda: apilink.call(message), landed, name="env-set")


class EnvironmentDialog(Adw.Dialog):
    """The box for *session_id*, *title* its name in the header."""

    def __init__(self, session_id: str, title: str) -> None:
        super().__init__(title=_("Environment"))
        self._session_id = session_id
        self._closed = False
        self.set_content_width(560)
        self.set_content_height(420)
        self.set_follows_content_size(False)

        header = Adw.HeaderBar(show_start_title_buttons=False, show_end_title_buttons=False)
        header.set_title_widget(Adw.WindowTitle(title=_("Environment"), subtitle=title))
        cancel = Gtk.Button(label=_("Cancel"))
        cancel.connect("clicked", lambda *_a: self.close())
        header.pack_start(cancel)
        self.save_btn = Gtk.Button(label=_("Save"), sensitive=False)
        self.save_btn.add_css_class("suggested-action")
        self.save_btn.connect("clicked", lambda *_a: self._save())
        header.pack_end(self.save_btn)

        self.view = Gtk.TextView(
            monospace=True,
            accepts_tab=False,
            wrap_mode=Gtk.WrapMode.WORD_CHAR,
            top_margin=10,
            bottom_margin=10,
            left_margin=10,
            right_margin=10,
            sensitive=False,
        )
        self.view.update_property([Gtk.AccessibleProperty.LABEL], [_("Environment")])
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._on_key)
        self.view.add_controller(keys)
        scrolled = Gtk.ScrolledWindow(child=self.view, vexpand=True)
        frame = Gtk.Frame(child=scrolled)

        self.problem = Gtk.Label(xalign=0.0, wrap=True, visible=False, selectable=True, lines=6)
        self.problem.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.problem.set_ellipsize(Pango.EllipsizeMode.END)
        self.problem.add_css_class("error")
        self.problem.add_css_class("caption")
        self.caption = Gtk.Label(xalign=0.0, wrap=True)
        self.caption.add_css_class("caption")
        self.caption.add_css_class("dim-label")
        self._say_port(0)

        body = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=10,
            margin_top=12,
            margin_bottom=16,
            margin_start=16,
            margin_end=16,
        )
        body.append(frame)
        body.append(self.problem)
        body.append(self.caption)
        toolbar = Adw.ToolbarView()
        toolbar.add_top_bar(header)
        toolbar.set_content(body)
        self.set_child(toolbar)
        self.set_focus(self.view)

        self.connect("closed", self._on_closed)
        ask(session_id, self._on_asked)

    def _on_closed(self, *_args) -> None:
        self._closed = True

    def _on_key(self, _keys, keyval: int, _code: int, mods: Gdk.ModifierType) -> bool:
        """Ctrl+Enter saves: a plain Enter is the next line."""
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter) and mods & Gdk.ModifierType.CONTROL_MASK:
            self._save()
            return True
        return False

    def _say_port(self, port: int) -> None:
        text = _("Applies to new terminals now, and to the session once it is stopped and opened again.")
        if port:
            # Not `format`: the token is written in braces too.
            own = _("{port} is this session's own port ({n}).").replace("{n}", str(port))
            text = f"{text} {own}"
        self.caption.set_label(text)

    def _say_problem(self, text: str) -> None:
        self.problem.set_label(text)
        self.problem.set_visible(bool(text))

    def text(self) -> str:
        buffer = self.view.get_buffer()
        return buffer.get_text(buffer.get_start_iter(), buffer.get_end_iter(), False)

    def _on_asked(self, kind: str, value) -> None:
        if self._closed:
            return
        if kind != "ok":
            # The box stays shut: a save from it would replace what is there
            # with what nobody has seen.
            self._say_problem(remotestate.refusal_reason(value))
            return
        self.view.get_buffer().set_text("\n".join(value["lines"]))
        self._say_port(value["port"])
        self.view.set_sensitive(True)
        self.save_btn.set_sensitive(True)
        self.view.grab_focus()

    def _save(self) -> None:
        if not self.save_btn.get_sensitive():
            return
        self.save_btn.set_sensitive(False)
        self._say_problem("")
        save(self._session_id, self.text(), self._on_saved)

    def _on_saved(self, kind: str, value) -> None:
        if self._closed:
            return
        self.save_btn.set_sensitive(True)
        if kind != "ok":
            self._say_problem(remotestate.refusal_text(value))
        elif value["dropped"]:
            self._say_problem(_("Not saved:") + "\n" + "\n".join(value["dropped"]))
        else:
            self.close()
