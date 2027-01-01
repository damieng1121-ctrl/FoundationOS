"""Shared look & helpers for Stoa's GTK apps."""
import json
import os
import re
import shutil
import subprocess

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

ACCENT = "#4f8cff"
CSS = b"""
window.background { background-color: #121829; color: #e8ecf5; }
.f-dark { background: #121829; color: #e8ecf5; }
.f-panel { background: #161d2e; color: #e8ecf5; border-radius: 14px; border: 1px solid #2a3550; }
.f-header { background: linear-gradient(135deg, #1e3a7a, #4f3f9c); color: white; border-radius: 14px 14px 0 0; padding: 18px; }
.f-title { font-size: 20px; font-weight: 800; }
.f-subtitle { color: #c9d3ea; }
.f-muted { color: #8a93aa; }
.f-warn { color: #ffb36b; }
.f-bar trough { background: #0d1322; border: none; border-radius: 6px; min-height: 10px; }
.f-bar progress { background: #4f8cff; border: none; border-radius: 6px; min-height: 10px; }
.f-bar text { color: #c9d3ea; font-size: 12px; }
.f-h2 { font-size: 15px; font-weight: 700; }
.f-search { background: #0d1322; color: #ffffff; border: 1px solid #2a3550; border-radius: 10px; padding: 8px 12px; font-size: 14px; }
.f-app { background: transparent; color: #e8ecf5; border: none; border-radius: 10px; padding: 8px; }
.f-app:hover, .f-app:focus { background: #2a3550; }
.f-primary { background: #4f8cff; color: white; border: none; border-radius: 8px; padding: 6px 16px; font-weight: 700; }
.f-primary:hover { background: #3b6fe0; }
.f-green { background: #3fb37f; color: white; border: none; border-radius: 8px; padding: 6px 16px; font-weight: 700; }
.f-danger { background: #8c2f39; color: white; border: none; border-radius: 8px; padding: 6px 16px; }
.f-ghost { background: #232c44; color: #e8ecf5; border: none; border-radius: 8px; padding: 6px 14px; }
.f-ghost:hover { background: #2f3e60; }
.f-primary:disabled, .f-green:disabled, .f-danger:disabled, .f-ghost:disabled { opacity: 0.45; }
.f-card { background: #1a2238; border-radius: 12px; border: 1px solid #263150; padding: 14px; }
.f-thumb { background: #1a2238; border: 2px solid transparent; border-radius: 10px; padding: 3px; }
.f-thumb:hover { border-color: #3b4c78; }
.f-thumb.f-selected { border-color: #4f8cff; }
.f-badge { background: #263150; color: #9ab4ff; border-radius: 6px; padding: 1px 8px; font-size: 11px; }
.f-side row { padding: 10px 14px; color: #c9d3ea; }
.f-side row:selected { background: #2a3550; color: white; border-radius: 8px; }
.f-log { font-family: monospace; font-size: 12px; background: #0d1117; color: #c9d1d9; }
.f-log text { background: #0d1117; color: #c9d1d9; }
"""


def apply_css():
    p = Gtk.CssProvider()
    p.load_from_data(CSS)
    Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), p, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
    s = Gtk.Settings.get_default()
    if s:
        s.set_property("gtk-application-prefer-dark-theme", True)


def css(widget, *classes):
    ctx = widget.get_style_context()
    for c in classes:
        ctx.add_class(c)
    return widget


def fit_size(width, height, margin=60):
    """Requested window size, shrunk to fit the current screen (small VM windows, netbooks)."""
    try:
        disp = Gdk.Display.get_default()
        mon = disp.get_primary_monitor() or disp.get_monitor(0)
        geo = mon.get_workarea()
        # The height also leaves room for the taskbar and the title bar, which GTK knows nothing about.
        return max(320, min(width, geo.width - margin)), max(240, min(height, geo.height - margin - 52))
    except Exception:  # noqa: BLE001
        return width, height


def is_live():
    try:
        with open("/proc/cmdline") as f:
            return "boot=casper" in f.read().split() or os.environ.get("STOA_LIVE") == "1"
    except OSError:
        return False


def spawn(*cmd):
    subprocess.Popen(list(cmd), start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def logo_image(size=40):
    from gi.repository import GdkPixbuf
    pb = GdkPixbuf.Pixbuf.new_from_file_at_size("/usr/share/stoa/logo-white.png", size, size)
    return Gtk.Image.new_from_pixbuf(pb)


class CommandRunner(Gtk.Dialog):
    """Runs a command, streaming its output into a log view.

    Lines that start with "@" aren't shown: "@progress PERCENT TEXT" moves the bar, "@result JSON" ends up in
    self.result. cancel: offer to stop the command, for those that tidy up when they are stopped. compact: show only
    what it's doing now, with the log folded away unless it fails."""

    def __init__(self, parent, title, cmd, on_done=None, cancel=False, compact=False):
        super().__init__(title=title, transient_for=parent, modal=True)
        css(self, "f-dark")
        self.on_done, self.compact, self.result = on_done, compact, {}
        self._rest, self._fraction, self._ended, self._hidden = b"", None, False, False
        box = self.get_content_area()
        box.set_spacing(10)
        box.set_border_width(16 if compact else 12)
        self.status = Gtk.Label(label=title + "…", xalign=0, wrap=compact, max_width_chars=56 if compact else -1)
        css(self.status, "f-h2")
        box.pack_start(self.status, False, False, 0)
        self.spinner = Gtk.ProgressBar()
        self.spinner.pulse()
        box.pack_start(self.spinner, False, False, 0)
        self.extra = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)   # room for what comes after
        box.pack_start(self.extra, False, False, 0)
        sw = Gtk.ScrolledWindow()
        sw.set_vexpand(True)
        self.view = Gtk.TextView(editable=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR)
        css(self.view, "f-log")
        buf = self.view.get_buffer()
        self._end = buf.create_mark(None, buf.get_end_iter(), False)   # stays at the end
        sw.add(self.view)
        self.log = sw
        if compact:
            sw.set_size_request(-1, 200)
            self.log = Gtk.Expander(label="Details")
            self.log.set_resize_toplevel(True)
            self.log.add(sw)
            self.set_default_size(480, 120)
        else:
            self.set_default_size(720, 420)
        box.pack_start(self.log, True, True, 0)
        self.cancel_btn = self.add_button("Cancel", Gtk.ResponseType.CANCEL) if cancel else None
        self.close_btn = self.add_button("Close", Gtk.ResponseType.CLOSE)
        self.close_btn.set_sensitive(False)
        for b in filter(None, (self.cancel_btn, self.close_btn)):
            css(b, "f-ghost")
        self.connect("response", self._response)
        self.connect("delete-event", lambda *_: True)   # _response decides
        self.show_all()
        self.close_btn.set_visible(not cancel)
        env = dict(os.environ, PYTHONUNBUFFERED="1", STOA_PROGRESS="1")
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, bufsize=0)
        GLib.io_add_watch(self.proc.stdout, GLib.IO_IN | GLib.IO_HUP, self._read)
        self._pulse = GLib.timeout_add(120, self._tick)

    def _tick(self):
        if self._fraction is None:
            self.spinner.pulse()
        return True

    def _response(self, _dialog, response):
        if self._ended:
            if response in (Gtk.ResponseType.CLOSE, Gtk.ResponseType.CANCEL, Gtk.ResponseType.DELETE_EVENT):
                self.destroy()
        elif self.cancel_btn and response in (Gtk.ResponseType.CANCEL, Gtk.ResponseType.DELETE_EVENT):
            self.cancel_btn.set_sensitive(False)
            self.status.set_text("Stopping…")
            self.on_done, self._hidden = None, True   # the window goes as soon as the command has tidied up
            self.proc.terminate()
        elif response == Gtk.ResponseType.DELETE_EVENT:
            self._hidden = True   # it carries on out of sight
            self.hide()

    def _line(self, text):
        text = re.sub(r"\x1b\[[0-9;]*m", "", text.rstrip("\r").rsplit("\r", 1)[-1])
        if text.startswith("@progress "):
            _at, percent, *what = text.split(" ", 2)
            self._fraction = int(percent) / 100
            self.spinner.set_fraction(self._fraction)
            self.spinner.set_show_text(True)
            self.spinner.set_text(what[0] if what else None)
            return
        if text.startswith("@result "):
            self.result = json.loads(text[8:])
            return
        if text.startswith(":: ") and not self._hidden:
            self._fraction = None
            self.spinner.set_show_text(False)
            if self.compact:
                self.status.set_text(text[3:] + "…")
        buf = self.view.get_buffer()
        buf.insert(buf.get_end_iter(), text + "\n")
        self.view.scroll_to_mark(self._end, 0, False, 0, 0)

    def _read(self, src, cond):
        data = os.read(src.fileno(), 1 << 16)
        *lines, self._rest = (self._rest + data).split(b"\n")
        if not data and self._rest:
            lines.append(self._rest)
        for line in lines:
            self._line(line.decode(errors="replace"))
        if data:
            return True
        rc = self.proc.wait()
        self._ended = True
        GLib.source_remove(self._pulse)
        self.spinner.set_show_text(False)
        self.spinner.set_fraction(1.0)
        if self._hidden:
            self.destroy()
            if self.on_done:
                self.on_done(rc)
            return False
        self.status.set_text("Done" if rc == 0 else f"Failed (exit code {rc})")
        if self.cancel_btn:
            self.cancel_btn.hide()
        self.close_btn.show()
        self.close_btn.set_sensitive(True)
        if rc != 0:
            if self.compact:
                self.spinner.hide()
                self.log.set_expanded(True)
            if shutil.which("stoa-assistant"):
                buf = self.view.get_buffer()
                log = buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False)[-5000:]
                ask = self.add_button("Ask Stoa AI to fix this", Gtk.ResponseType.HELP)
                css(ask, "f-primary")
                ask.connect("clicked", lambda *_: spawn(
                    "stoa-assistant", "--help-with", f"'{self.get_title()}' failed (exit code {rc}). Output:\n{log}"))
                ask.show()
        if self.on_done:
            self.on_done(rc)
        return False
