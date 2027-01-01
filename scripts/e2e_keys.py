# New in the ghackett fork of agent-session-manager (GPL-3.0).

"""Real key presses for a check: `open_keys`, on X11 (CI's Xvfb) and on the
headless compositor of `with-headless-display.sh`.

GTK 4 has no way to make a key event, so what a key does on its road through
the window can only be seen with one the display server sent. XTEST sends
them, asked for here through libxcb, which GTK already links: libXtst is not
in the CI image. A key goes to the X server's input focus, which with no
window manager is nobody's until it is set, so `focus` sets it.

Wayland has nothing of the kind, but the headless GNOME Shell takes keys over
D-Bus (`ShellKeys`): on its own private bus alone, since the same call on the
session bus types into the user's desktop. On any other Wayland display
`open_keys` is None, as `XKeys.open` is on all of them, and a check says so.
"""

import ctypes
import time

import gi

gi.require_version("Gdk", "4.0")
from gi.repository import Gdk  # noqa: E402

_PRESS, _RELEASE = 2, 3  # KeyPress, KeyRelease
_FAKE_INPUT = 2  # XTEST's request
_POINTER_ROOT = 1


class _Extension(ctypes.Structure):
    _fields_ = [("name", ctypes.c_char_p), ("global_id", ctypes.c_int)]


class _Request(ctypes.Structure):
    _fields_ = [
        ("count", ctypes.c_size_t),
        ("ext", ctypes.POINTER(_Extension)),
        ("opcode", ctypes.c_uint8),
        ("isvoid", ctypes.c_uint8),
    ]


class _Iovec(ctypes.Structure):
    _fields_ = [("base", ctypes.c_void_p), ("len", ctypes.c_size_t)]


class XKeys:
    """A connection of its own to the X server *win* is on."""

    @classmethod
    def open(cls, win):
        return cls(win) if type(win.get_display()).__name__ == "X11Display" else None

    def __init__(self, win):
        gi.require_version("GdkX11", "4.0")
        from gi.repository import GdkX11  # noqa: F401  (get_xid)

        self._win = win
        xcb = self._xcb = ctypes.CDLL("libxcb.so.1")
        xcb.xcb_connect.restype = ctypes.c_void_p
        xcb.xcb_connect.argtypes = [ctypes.c_char_p, ctypes.c_void_p]
        for name in ("xcb_connection_has_error", "xcb_flush", "xcb_disconnect"):
            getattr(xcb, name).argtypes = [ctypes.c_void_p]
        xcb.xcb_set_input_focus.argtypes = [
            ctypes.c_void_p, ctypes.c_uint8, ctypes.c_uint32, ctypes.c_uint32,
        ]
        xcb.xcb_send_request.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(_Request),
        ]
        self._conn = xcb.xcb_connect(win.get_display().get_name().encode(), None)
        if xcb.xcb_connection_has_error(self._conn):
            raise RuntimeError("no second connection to the X server")
        self._xtest = _Extension(b"XTEST", 0)  # kept: libxcb writes the id in it

    def focus(self) -> None:
        """Give the window the X server's input focus."""
        xid = self._win.get_surface().get_xid()
        self._xcb.xcb_set_input_focus(self._conn, _POINTER_ROOT, xid, 0)
        self._xcb.xcb_flush(self._conn)

    def _keycode(self, keyval: int) -> int:
        found, keys = self._win.get_display().map_keyval(keyval)
        if not found:
            raise ValueError(f"no key types {Gdk.keyval_name(keyval)}")
        return keys[0].keycode

    def press(self, keyval: int, ctrl: bool = False) -> None:
        """Press and release the key that types *keyval*, with no modifier held
        but Ctrl when *ctrl* says so."""
        key = self._keycode(keyval)
        events = [(_PRESS, key), (_RELEASE, key)]
        if ctrl:
            held = self._keycode(Gdk.KEY_Control_L)
            events = [(_PRESS, held), *events, (_RELEASE, held)]
        for kind, keycode in events:
            # xTestFakeInputReq: libxcb fills in the opcodes and the length.
            body = ctypes.create_string_buffer(36)
            body[4], body[5] = kind, keycode
            # libxcb uses the two vectors before the one it is handed.
            vectors = (_Iovec * 3)()
            vectors[2] = _Iovec(ctypes.addressof(body), 36)
            request = _Request(1, ctypes.pointer(self._xtest), _FAKE_INPUT, 1)
            self._xcb.xcb_send_request(self._conn, 0, ctypes.addressof(vectors[2]), request)
        self._xcb.xcb_flush(self._conn)

    def close(self) -> None:
        self._xcb.xcb_disconnect(self._conn)


class ShellKeys:
    """The same through the headless compositor, which gives its keys to the
    window it holds active (`spike_split_1_end_to_end.Input`, which finds that
    compositor's own bus and refuses the session's)."""

    @classmethod
    def open(cls, win):
        from gi.repository import Gio, GLib
        from spike_split_1_end_to_end import Input

        try:
            return cls(win, Input(Gio, GLib))
        except GLib.Error:
            return None

    def __init__(self, win, pointer_and_keys):
        self._win, self._input = win, pointer_and_keys
        self._ready = False

    def _plug_in(self) -> None:
        """The shell's seat has no keyboard until it is sent a first key, and that
        key is lost on the window, which has yet to hear of the keyboard: a Shift
        goes first, and the next key waits until the window has one."""
        seat = self._win.get_display().get_default_seat()
        for down in (True, False):
            self._input.key(Gdk.KEY_Shift_L, down)
        self._ready = self._spin(lambda: bool(seat.get_capabilities() & Gdk.SeatCapabilities.KEYBOARD))
        self._spin(lambda: False, 0.3)  # its word that the keyboard is in the window comes after

    def focus(self) -> None:
        """Have the shell make the window active, by a click in the middle of
        its header bar when it is not."""
        if not self._ready:
            self._plug_in()
        if self._win.is_active():
            return
        self._win.maximize()
        self._spin(lambda: self._win.is_maximized())
        for down in (45, 60, 30):  # below the shell's own top bar
            self._input.motion(-5000, -5000)
            self._input.motion(self._win.get_width() / 2, down)
            self._input.button(True)
            self._input.button(False)
            if self._spin(self._win.is_active):
                return

    @staticmethod
    def _spin(done, for_s: float = 2.0) -> bool:
        from gi.repository import GLib

        context, until = GLib.MainContext.default(), time.monotonic() + for_s
        while not done() and time.monotonic() < until:
            while context.pending():
                context.iteration(False)
            time.sleep(0.01)
        return done()

    def press(self, keyval: int, ctrl: bool = False) -> None:
        held = [Gdk.KEY_Control_L] if ctrl else []
        for key in held:
            self._input.key(key, True)
        self._input.key(keyval, True)
        self._input.key(keyval, False)
        for key in held:
            self._input.key(key, False)

    def close(self) -> None:
        self._input.stop()


def open_keys(win):
    """What types into *win* on the display it is on, or None."""
    return XKeys.open(win) or ShellKeys.open(win)
