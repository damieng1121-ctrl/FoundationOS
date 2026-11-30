"""Base class for shell popups (Start, Quick Settings, Calendar, Run): glass panels above the
bar that close on Escape or when you click anywhere else."""
import cairo
import gi

gi.require_version("GtkLayerShell", "0.1")
from gi.repository import Gdk, Gtk, GtkLayerShell  # noqa: E402

import theme  # noqa: E402

# Gap between a popup and the taskbar. The compositor already keeps popups clear of the taskbar's
# reserved space (its exclusive zone), so this is only the visible gap, not the bar's height.
TASKBAR_GAP = 0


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
        self.connect("button-press-event", self._press)
        self.connect("draw", lambda _w, cr: (cr.set_source_rgba(0, 0, 0, 0), cr.set_operator(0), cr.paint(), False)[-1])
        self.connect("realize", lambda w: w.input_shape_combine_region(cairo.Region()))
        self.show_all()

    def _press(self, *_):
        cb, self.on_click = self.on_click, None
        if cb:
            cb()
        return True

    def engage(self, on_click):
        self.on_click = on_click
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.TOP)
        self.input_shape_combine_region(None)  # the whole screen

    def park(self):
        self.on_click = None
        self.input_shape_combine_region(cairo.Region())  # nothing: clicks go straight through
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.BACKGROUND)


class Popup(Gtk.Window):
    current = None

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
        self.catcher = Catcher.shared()
        self.catcher.engage(self.close_popup)
        self.on_open()
        self.show_all()
        self.after_show()
        self.present()

    def toggle(self):
        if self.get_visible():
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

    def on_open(self):
        pass

    def after_show(self):
        pass
