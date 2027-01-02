"""What the volume, brightness and media keys do (stoa-key tells the taskbar about them): a small display at the bottom of the
screen for a moment, and play, pause, next and previous for whatever is playing."""
import re
import threading
import time

import cairo
import gi

gi.require_version("GtkLayerShell", "0.1")
from gi.repository import Gio, GLib, Gtk, GtkLayerShell, Pango  # noqa: E402

import system  # noqa: E402
import theme  # noqa: E402

SHOWN_MS = 1600
PLAYERS, PLAYER, PATH = "org.mpris.MediaPlayer2.", "org.mpris.MediaPlayer2.Player", "/org/mpris/MediaPlayer2"
PROPERTIES = "org.freedesktop.DBus.Properties"
BUS = "org.freedesktop.DBus"


class Display:
    """The mouse goes right through it, and it never takes the keyboard."""

    def __init__(self):
        self.win = None
        self.timer = 0

    def _build(self):
        w = Gtk.Window()
        w.set_title("stoa-keys")
        theme.transparent(w)
        GtkLayerShell.init_for_window(w)
        GtkLayerShell.set_namespace(w, "stoa-keys")
        GtkLayerShell.set_layer(w, GtkLayerShell.Layer.OVERLAY)   # also over a game that fills the screen
        GtkLayerShell.set_keyboard_mode(w, GtkLayerShell.KeyboardMode.NONE)
        GtkLayerShell.set_anchor(w, GtkLayerShell.Edge.BOTTOM, True)
        GtkLayerShell.set_margin(w, GtkLayerShell.Edge.BOTTOM, 28)
        w.connect("realize", lambda win: win.input_shape_combine_region(cairo.Region()))
        box = theme.css(Gtk.Box(spacing=14), "fs-glass", "fs-glass-strong", "fs-keys")
        self.icon = Gtk.Image(pixel_size=22)
        self.bar = Gtk.ProgressBar(valign=Gtk.Align.CENTER)
        self.bar.set_size_request(190, -1)
        self.number = theme.css(Gtk.Label(xalign=1, width_chars=3), "fs-h2")
        self.title = theme.css(Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=42), "fs-h2")
        self.by = theme.css(Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END, max_width_chars=48), "fs-muted")
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.CENTER)
        words.add(self.title)
        words.add(self.by)
        for widget in (self.icon, self.bar, self.number, words):
            box.pack_start(widget, False, False, 0)
        w.add(box)
        box.show_all()
        self.win = w

    def _show(self, icon, level=None, number="", title="", by=""):
        if not self.win:
            self._build()
        self.icon.set_from_icon_name(icon, Gtk.IconSize.BUTTON)
        self.icon.set_pixel_size(22)
        self.bar.set_fraction(level or 0)
        self.bar.set_visible(level is not None)
        for label, words in ((self.number, number), (self.title, title), (self.by, by)):
            label.set_text(words)
            label.set_visible(bool(words))
            label.set_size_request(-1, -1)   # the window gives every widget the least that it asks for, here that's "…"
            label.set_size_request(label.get_preferred_width()[1], -1)
        self.win.resize(1, 1)   # as small as what's in it allows
        self.win.show()
        if self.timer:
            GLib.source_remove(self.timer)
        self.timer = GLib.timeout_add(SHOWN_MS, self._hide)

    def _hide(self):
        self.timer = 0
        self.win.hide()
        return False

    def level(self, what, now):
        """now: what wpctl or brightnessctl says about it"""
        m = re.search(r"\d+(\.\d+)?", now)
        muted = "MUTED" in now
        if what == "brightness" and m:
            self._show("display-brightness-symbolic", int(m[0]) / 100, m[0])
        elif what == "microphone" and m:
            self._show("microphone-sensitivity-muted-symbolic" if muted else "audio-input-microphone-symbolic",
                       title="Microphone off" if muted else "Microphone on")
        elif what == "volume" and m:
            pct = round(float(m[0]) * 100)
            self._show(system.volume_icon((pct, muted)), 0 if muted else pct / 100, "Off" if muted else str(pct))
        elif what in ("volume", "microphone"):
            self._show("audio-volume-muted-symbolic", title="No speakers or headphones" if what == "volume" else "No microphone")

    def song(self, state):
        meta, status = state.get("Metadata") or {}, state.get("PlaybackStatus")
        by = meta.get("xesam:artist") or []
        self._show({"Playing": "media-playback-start-symbolic", "Paused": "media-playback-pause-symbolic"}.get(
                       status, "media-playback-stop-symbolic"),
                   title=str(meta.get("xesam:title") or {"Playing": "Playing", "Paused": "Paused"}.get(status, "Stopped")),
                   by=", ".join(map(str, by)) if isinstance(by, list) else str(by))


class Players:
    """Everything that can play, from Spotify to a video in the browser, answers to MPRIS on the session bus."""
    METHODS = {"play": "PlayPause", "pause": "Pause", "stop": "Stop", "next": "Next", "previous": "Previous"}

    def __init__(self, display):
        self.display = display
        self.last = None       # the one that started to play last
        self.pressed = None    # the one that the last key was for
        self.until = 0
        self.state = {}
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.bus.signal_subscribe(None, PROPERTIES, "PropertiesChanged", PATH, PLAYER, Gio.DBusSignalFlags.NONE, self._changed)

    def _changed(self, _bus, sender, _path, _interface, _signal, args):
        new = args.unpack()[1]
        if new.get("PlaybackStatus") == "Playing":
            self.last = sender
        if sender == self.pressed and time.monotonic() < self.until and ("Metadata" in new or "PlaybackStatus" in new):
            self.state.update(new)   # the next song's name comes a moment after the key
            self.display.song(self.state)

    def _call(self, name, path, interface, method, args=None):
        r = self.bus.call_sync(name, path, interface, method, args, None, Gio.DBusCallFlags.NO_AUTO_START, 1500, None)
        return r.unpack()[0] if r.n_children() else None

    def press(self, key):
        if key in self.METHODS:
            threading.Thread(target=self._press, args=(key,), daemon=True).start()   # a player may take its time to answer

    def _press(self, key):
        found = []
        for name in self._call(BUS, "/org/freedesktop/DBus", BUS, "ListNames"):
            if not name.startswith(PLAYERS) or name == PLAYERS + "playerctld":
                continue
            try:
                state = self._call(name, PATH, PROPERTIES, "GetAll", GLib.Variant("(s)", (PLAYER,)))
                owner = self._call(BUS, "/org/freedesktop/DBus", BUS, "GetNameOwner", GLib.Variant("(s)", (name,)))
            except GLib.Error:
                continue   # just closed, or stuck
            status = state.get("PlaybackStatus")
            found.append((status == "Playing", owner == self.last, status == "Paused", owner, state))
        if not found:
            return
        *_, owner, state = max(found, key=lambda f: f[:3])
        self.pressed, self.state, self.until = owner, state, time.monotonic() + 2.5
        try:
            self._call(owner, PATH, PLAYER, self.METHODS[key])
        except GLib.Error:
            return
        # Most players say what changed (_changed). This is for the others.
        time.sleep(0.4)
        try:
            state = self._call(owner, PATH, PROPERTIES, "GetAll", GLib.Variant("(s)", (PLAYER,)))
        except GLib.Error:
            return
        GLib.idle_add(lambda: self._show(owner, state) and False)

    def _show(self, owner, state):
        if owner == self.pressed:
            self.state = state
            self.display.song(state)
