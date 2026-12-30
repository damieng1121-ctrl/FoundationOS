"""Base class for shell popups (Start, Quick Settings, Calendar, Run): glass panels above the
bar that close on Escape or when you click anywhere else."""
import ctypes

import cairo
import gi

gi.require_version("GtkLayerShell", "0.1")
from gi.repository import Gdk, GLib, Gtk, GtkLayerShell  # noqa: E402

import theme  # noqa: E402

# Gap between a popup and the taskbar. The compositor already keeps popups clear of the taskbar's
# reserved space (its exclusive zone), so this is only the visible gap, not the bar's height.
TASKBAR_GAP = 0


def to_layer(win, layer):
    """Move a layer window to another layer right away.

    GTK passes the change on with the next frame it draws, but a window that's completely covered (by a game, say) never
    gets to draw one, so it would never come back to the front. That's why this sends the change itself."""
    GtkLayerShell.set_layer(win, layer)
    if not win.get_window():
        return  # not shown yet
    gdk, wayland = ctypes.CDLL("libgdk-3.so.0"), ctypes.CDLL("libwayland-client.so.0")
    gdk.gdk_wayland_window_get_wl_surface.restype = ctypes.c_void_p
    surface = gdk.gdk_wayland_window_get_wl_surface(ctypes.c_void_p(hash(win.get_window())))
    if surface:
        wayland.wl_proxy_marshal(ctypes.c_void_p(surface), ctypes.c_uint32(6))  # wl_surface.commit


class LayerWindow(Gtk.Window):
    """A layer window that takes the keyboard. Asked to hide before its first frame is on the screen, it hides right after.

    The standard graphics engine gives such a window the keyboard as soon as it's announced, but only takes it back from one
    that was on the screen. Hidden any sooner (two quick presses of the Windows key), it left every window without keyboard."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self.drawn = self.closing = False
        self.connect_after("draw", self._draw_done)

    def _draw_done(self, *_):
        if not self.drawn:
            GLib.idle_add(self._first_frame)  # by then the frame has been handed over
        return False

    def _first_frame(self):
        self.drawn = self.get_visible()
        if self.closing:
            self.hide()
        return False

    def is_open(self):
        return self.get_visible() and not self.closing

    def show(self):
        self.closing = False
        super().show()

    def show_all(self):
        self.closing = False
        super().show_all()

    def hide(self):
        self.closing = self.get_visible() and not self.drawn
        if not self.closing:
            self.drawn = False
            super().hide()


class Catcher(Gtk.Window):
    """One invisible full-screen surface, shared by all popups, that closes the open popup when you click outside it.

    It's created once and parked behind everything with no input area (clicks pass straight through). Opening a
    popup only moves it forward and gives it an input area - no new full-screen image is drawn or sent to the
    graphics card, which was slow on NVIDIA (each popup used to create a fresh 1920x1080 surface)."""
    _shared = None

    @classmethod
    def shared(cls):
        if cls._shared is None:
            cls._shared = Catcher()
        return cls._shared

    def __init__(self):
        super().__init__()
        theme.transparent(self)
        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.BACKGROUND)
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.NONE)
        for e in (GtkLayerShell.Edge.TOP, GtkLayerShell.Edge.BOTTOM, GtkLayerShell.Edge.LEFT, GtkLayerShell.Edge.RIGHT):
            GtkLayerShell.set_anchor(self, e, True)
        GtkLayerShell.set_exclusive_zone(self, -1)
        GtkLayerShell.set_namespace(self, "stoa-catcher")
        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        self.on_click = None
        self.bar = 0
        self.connect("button-press-event", self._press)
        self.connect("size-allocate", self._shape)
        self.connect("draw", lambda _w, cr: (cr.set_source_rgba(0, 0, 0, 0), cr.set_operator(0), cr.paint(), False)[-1])
        self.connect("realize", self._shape)
        self.show_all()

    def _shape(self, *_):
        """Take clicks everywhere but on the bar, or, when parked, nowhere: they go straight through."""
        a = self.get_allocation()
        area = cairo.RectangleInt(0, 0, a.width, max(0, a.height - self.bar) if self.on_click else 0)
        self.input_shape_combine_region(cairo.Region(area))

    def _press(self, *_):
        cb, self.on_click = self.on_click, None
        if cb:
            cb()
        return True

    def engage(self, on_click, bar):
        self.on_click, self.bar = on_click, bar
        self._shape()
        to_layer(self, GtkLayerShell.Layer.OVERLAY)  # the engine hides the top layer while a game fills the screen

    def park(self):
        self.on_click = None
        self._shape()
        to_layer(self, GtkLayerShell.Layer.BACKGROUND)


class Popup(LayerWindow):
    current = None
    bar = None  # the taskbar, which comes along when a popup opens over a game

    def __init__(self, name, width, height, h_anchor="left", margin=8):
        super().__init__()
        self.set_title(name)
        theme.transparent(self)
        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_namespace(self, f"stoa-{name}")
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.OVERLAY)
        GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.BOTTOM, True)
        if h_anchor in ("left", "right"):
            GtkLayerShell.set_anchor(self, GtkLayerShell.Edge.LEFT if h_anchor == "left" else GtkLayerShell.Edge.RIGHT, True)
            GtkLayerShell.set_margin(self, GtkLayerShell.Edge.LEFT if h_anchor == "left" else GtkLayerShell.Edge.RIGHT, margin)
        GtkLayerShell.set_margin(self, GtkLayerShell.Edge.BOTTOM, TASKBAR_GAP)
        GtkLayerShell.set_keyboard_mode(self, GtkLayerShell.KeyboardMode.EXCLUSIVE)
        self.set_size_request(width, -1)
        self.panel = theme.css(Gtk.Box(orientation=Gtk.Orientation.VERTICAL), "fs-glass", "fs-glass-strong")
        self.add(self.panel)
        self.connect("key-press-event", self._key)
        self.catcher = None
        self.max_height = height

    def _key(self, w, ev):
        if ev.keyval == Gdk.KEY_Escape:
            self.close_popup()
            return True
        return False

    def open_popup(self):
        if Popup.current and Popup.current is not self:
            Popup.current.close_popup()
        Popup.current = self
        self.bar.follow()
        self.catcher = Catcher.shared()
        self.catcher.engage(self.close_popup, self.bar.zone)
        self.on_open()
        self.show_all()
        self.after_show()
        self.present()

    def toggle(self):
        if self.is_open():
            self.close_popup()
        else:
            self.open_popup()

    def close_popup(self):
        if self.catcher:
            self.catcher.park()
            self.catcher = None
        self.hide()
        if Popup.current is self:
            Popup.current = None
            self.bar.follow()

    @classmethod
    def dismiss(cls):
        """Close the open popup, if there is one. Returns whether there was."""
        popup = cls.current
        if popup:
            popup.close_popup()
        return bool(popup)

    def on_open(self):
        pass

    def after_show(self):
        pass
