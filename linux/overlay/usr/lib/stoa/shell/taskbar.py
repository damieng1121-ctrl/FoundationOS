"""The Stoa bar: a floating glass bar with the Stoa menu, search, apps, status and clock."""
import datetime
import os

import gi

gi.require_version("GtkLayerShell", "0.1")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, GtkLayerShell  # noqa: E402

import appgroup  # noqa: E402
import apps  # noqa: E402
from hovertip import HoverTip  # noqa: E402
from listen import Listen  # noqa: E402
from popup import Popup, to_layer  # noqa: E402
import system  # noqa: E402
import theme  # noqa: E402
from flyouts import bg  # noqa: E402
from windows import Windows  # noqa: E402

BAR_HEIGHT = 52
MARGIN = 8


def sym(name, size=18):
    img = Gtk.Image.new_from_icon_name(name, Gtk.IconSize.BUTTON)
    img.set_pixel_size(size)
    return img


class Taskbar(Gtk.Window):
    def __init__(self, shell):
        super().__init__()
        self.shell = shell
        Popup.bar = self
        self.zone = BAR_HEIGHT + MARGIN
        self.behind = False
        self.monitor = None
        self.set_title("stoa-taskbar")
        theme.transparent(self)
        GtkLayerShell.init_for_window(self)
        GtkLayerShell.set_namespace(self, "stoa-taskbar")
        GtkLayerShell.set_layer(self, GtkLayerShell.Layer.OVERLAY)
        for e in (GtkLayerShell.Edge.BOTTOM, GtkLayerShell.Edge.LEFT, GtkLayerShell.Edge.RIGHT):
            GtkLayerShell.set_anchor(self, e, True)
            GtkLayerShell.set_margin(self, e, MARGIN)
        GtkLayerShell.set_exclusive_zone(self, self.zone)
        self.set_size_request(-1, BAR_HEIGHT)

        # Hover labels drawn by Stoa (GTK tooltips flood the compositor with a high-rate mouse).
        self.tips = HoverTip(bottom_margin=BAR_HEIGHT + MARGIN + 10, left_offset=MARGIN)
        bar = theme.css(Gtk.Box(), "fs-glass", "fs-taskbar")
        self.add(bar)

        # Left: Start + search
        left = Gtk.Box(spacing=6)
        start = theme.css(Gtk.Button(), "fs-tb-btn", "fs-start")
        pb = GdkPixbuf.Pixbuf.new_from_file_at_size("/usr/share/stoa/logo-round-96.png", 34, 34)
        start.add(Gtk.Image.new_from_pixbuf(pb))
        # Only the new graphics engine has the Windows key alone (stoa-session), and only that one says its version.
        self.tips.attach(start, "Stoa menu (Windows key)" if os.environ.get("LABWC_VER") else "Stoa menu (Super+Space)")
        start.set_valign(Gtk.Align.CENTER)
        start.connect("clicked", lambda *_: shell.start.toggle())
        left.pack_start(start, False, False, 0)
        search = theme.css(Gtk.Button(), "fs-tb-btn", "fs-search-pill")
        sb = Gtk.Box(spacing=8)
        sb.pack_start(sym("system-search-symbolic", 16), False, False, 0)
        sb.pack_start(Gtk.Label(label="Search", xalign=0), False, False, 0)
        search.add(sb)
        search.connect("clicked", lambda *_: shell.start.open_search())
        left.pack_start(search, False, False, 0)
        self.search_pill = search
        ai = theme.css(Gtk.Button(label="✦"), "fs-tb-btn", "fs-ai")
        self.tips.attach(ai, "Stoa AI (Super+C)")
        ai.set_valign(Gtk.Align.CENTER)
        ai.set_size_request(38, 38)
        ai.connect("clicked", self._ai_clicked)
        self._ai_last = 0.0
        left.pack_start(ai, False, False, 0)
        bar.pack_start(left, False, False, 0)

        # Centre: apps
        self.app_box = Gtk.Box(spacing=2)
        bar.set_center_widget(self.app_box)

        # Right: install (live), updates, status pill, clock
        right = Gtk.Box(spacing=4)
        if system.is_live():
            inst = theme.css(Gtk.Button(label="Install Stoa"), "fs-qs-tile", "fs-install")
            inst.connect("clicked", lambda *_: (Popup.dismiss(), apps.run_command("stoa-installer")))
            right.pack_start(inst, False, False, 4)
        self.upd = theme.css(Gtk.Button(), "fs-tb-btn")
        self.upd.add(sym("software-update-available-symbolic", 18))
        self.upd.connect("clicked", lambda *_: (Popup.dismiss(), apps.run_command("stoa-updates")))
        self.upd.set_no_show_all(True)
        right.pack_start(self.upd, False, False, 0)

        status = theme.css(Gtk.Button(), "fs-tb-btn", "fs-pill")
        sbox = Gtk.Box(spacing=10)
        self.i_net = sym("network-wired-symbolic")
        self.i_vol = sym("audio-volume-high-symbolic")
        self.i_bat = sym("battery-level-100-symbolic")
        self.i_vpn = sym("network-vpn-symbolic")
        for i in (self.i_bat, self.i_vpn):
            i.set_no_show_all(True)
        for i in (self.i_vpn, self.i_net, self.i_vol, self.i_bat):
            sbox.pack_start(i, False, False, 0)
        status.add(sbox)
        self.status_tip = "Quick settings"
        self.tips.attach(status, lambda: self.status_tip)
        status.connect("clicked", lambda *_: shell.quick.toggle())
        status.add_events(Gdk.EventMask.SCROLL_MASK)
        status.connect("scroll-event", self._scroll_volume)
        right.pack_start(status, False, False, 0)

        clock = theme.css(Gtk.Button(), "fs-tb-btn", "fs-pill")
        cbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.l_time = theme.css(Gtk.Label(xalign=1), "fs-clock-time")
        self.l_date = theme.css(Gtk.Label(xalign=1), "fs-clock-date")
        cbox.pack_start(self.l_time, False, False, 0)
        cbox.pack_start(self.l_date, False, False, 0)
        clock.add(cbox)
        clock.connect("clicked", lambda *_: shell.calendar.toggle())
        right.pack_start(clock, False, False, 0)
        bar.pack_end(right, False, False, 0)

        self.cycle = {}
        self.turned, self.turning = 0, False    # the volume, by the mouse wheel
        self.windows = Windows(self.refresh_apps, self.follow)
        self.refresh_apps()
        self._tick()
        self._battery()
        self._network()
        self._volume()
        self.listen = Listen(lambda what: self._network() if what == "network" else self._volume())
        GLib.timeout_add_seconds(20, self._battery)
        # How strong the Wi-Fi is, and in case a change was missed.
        GLib.timeout_add_seconds(60, lambda: (self._network(), self._volume(), True)[2])
        GLib.timeout_add_seconds(20, lambda: (self._updates(), False)[1])   # once
        GLib.timeout_add_seconds(1800, self._updates)
        self.connect("size-allocate", self._on_size)
        # Right-click on an empty part of the bar: Task Manager and friends, like other desktops.
        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.ENTER_NOTIFY_MASK)
        self.connect("button-press-event", self._bar_menu)
        self.connect("enter-notify-event", self._find_monitor)
        GLib.timeout_add_seconds(3, self._find_monitor)

    # ---------------------------------------------------------------- clock & status
    def _tick(self):
        now = datetime.datetime.now()
        self.l_time.set_text(now.strftime("%H:%M"))
        self.l_date.set_text(now.strftime("%d/%m/%Y"))
        # Again when the minute changes, but never later than in 20 seconds: the clock may have been set, or the PC was asleep.
        GLib.timeout_add(min(20000, int((60 - now.second - now.microsecond / 1e6) * 1000) + 30), self._tick)
        return False

    def _battery(self):
        bat = system.battery_icon()
        if bat:
            self.i_bat.set_from_icon_name(bat, Gtk.IconSize.BUTTON)
            self.i_bat.show()
        return True

    def _volume(self):
        def show(vol):
            if vol:    # nothing: the PC is very busy, so what's shown stays
                self.i_vol.set_from_icon_name(vol, Gtk.IconSize.BUTTON)
        bg(lambda: system.volume_icon(system.volume(late=system.LATE)), show)

    def _network(self):
        def read():
            now = system.devices()
            return now if now == system.LATE else (system.network(now), system.vpn_on(now))

        def show(online):
            if online == system.LATE:
                return
            (kind, name, _), vpn = net, _ = online
            self.i_net.set_from_icon_name(system.network_icon(net), Gtk.IconSize.BUTTON)
            self.i_vpn.set_visible(vpn)
            tip = {"wifi": f"Wi-Fi: {name}", "ethernet": f"Ethernet: {name}"}.get(kind, "Not connected") + (" · VPN on" if vpn else "")
            self.status_tip = tip + " · Quick settings"
        bg(read, show)

    def _updates(self):
        def show(n):
            self.upd.set_visible(n > 0)
            self.tips.attach(self.upd, f"{n} update{'s' if n != 1 else ''} ready to install")
        bg(system.updates_count, show)
        return True

    def _scroll_volume(self, w, ev):
        self.turned += 5 if ev.direction == Gdk.ScrollDirection.UP else -5 if ev.direction == Gdk.ScrollDirection.DOWN else 0
        self._turn_volume()
        return True

    def _turn_volume(self):
        """Pass on how far the wheel was turned, without keeping the taskbar waiting."""
        if self.turning or not self.turned:
            return
        self.turning = True

        def turn():
            v = system.volume()
            by, self.turned = self.turned, 0
            if not v:
                return None
            system.set_volume(v[0] + by)
            return max(0, min(100, v[0] + by)), v[1]

        def done(v):
            self.turning = False
            if v:
                self.i_vol.set_from_icon_name(system.volume_icon(v), Gtk.IconSize.BUTTON)
            self._turn_volume()    # it may have been turned further meanwhile
        bg(turn, done)

    def _on_size(self, w, alloc):
        self.search_pill.set_visible(alloc.width > 900)
        # Reserve exactly the bar's real height (it can grow with large text), so windows and the
        # Stoa menu sit just above it.
        if alloc.height and alloc.height + MARGIN != self.zone:
            self.zone = alloc.height + MARGIN
            GtkLayerShell.set_exclusive_zone(self, self.zone)

    # ---------------------------------------------------------------- apps
    def refresh_apps(self):
        groups = self.windows.by_app()
        entries = []  # (desktop_app or None, key, [windows])
        used = set()
        for a in apps.pins("taskbar"):
            ws = []
            for app_id, wl in groups.items():
                if app_id in used:
                    continue
                match = apps.for_app_id(app_id)
                if match and match.get_id() == a.get_id():
                    ws += wl
                    used.add(app_id)
            entries.append((a, a.get_id(), ws))
        for app_id, wl in groups.items():
            if app_id in used:
                continue
            entries.append((apps.for_app_id(app_id), app_id, wl))
        front = next(((a, w) for a, _key, ws in entries for w in ws if w.get("active") and not w.get("minimized")), None)
        if front:
            apps.groups.in_front(appgroup.names_of(front[1].get("app_id") or "", front[0] and front[0].get_id()))
        # Only rebuild the buttons when the set of apps, windows or the active one changes. A window that just
        # changed its title (music players, browsers, timers) only updates that button's tooltip; rebuilding
        # everything each time made the taskbar - and the pointer over it - sluggish.
        sig = tuple((key, tuple(w["id"] for w in ws), any(w.get("active") and not w.get("minimized") for w in ws))
                    for _a, key, ws in entries)
        if sig == getattr(self, "_sig", None):
            for (a, key, ws), b in zip(entries, self.app_box.get_children()):
                b.stoa_tip = self._title(a, key, ws)
            return
        self._sig = sig
        for c in self.app_box.get_children():
            c.destroy()
        for a, key, ws in entries:
            self.app_box.pack_start(self._app_button(a, key, ws), False, False, 0)
        self.app_box.show_all()

    # ---------------------------------------------------------------- games and videos that fill the screen
    def follow(self):
        """Like Windows: step behind a window that fills the bar's screen (a game, a video). Come back when another
        window is in front there, or together with the Stoa menu.

        In front means the overlay layer. The top layer won't do: the engine hides it while there's a full-screen
        window, also if that one is minimised or behind another."""
        display = self.get_display()
        monitors = [display.get_monitor(i) for i in range(display.get_n_monitors())]
        at = monitors.index(self.monitor) if self.monitor in monitors else 0
        behind = any(self.windows.filled[at:at + 1]) and not Popup.current
        if behind != self.behind:
            self.behind = behind
            to_layer(self, GtkLayerShell.Layer.BOTTOM if behind else GtkLayerShell.Layer.OVERLAY)
            if behind:
                self.tips.hide()
            self.shell.behind.set_state(GLib.Variant("b", behind))

    def _find_monitor(self, *_):
        # GTK only knows this while the bar can be seen, as when the pointer is on it.
        if not self.behind:
            self.monitor = self.get_display().get_monitor_at_window(self.get_window())
        return False

    @staticmethod
    def _title(a, key, ws):
        title = (a.get_name() if a else key)
        if ws:
            title += "\n" + "\n".join("• " + (w.get("title") or "") for w in ws[:5])
        return title

    def _app_button(self, a, key, ws):
        b = theme.css(Gtk.Button(), "fs-tb-btn", "fs-app")
        b.set_size_request(46, 44)
        b.set_valign(Gtk.Align.CENTER)
        # The icon is centred in the whole button; the running indicator floats along the bottom
        # edge on an overlay, so it never pushes the icon upwards.
        o = Gtk.Overlay()
        icon = apps.sized_icon(apps.icon_for(a), 32)
        icon.set_halign(Gtk.Align.CENTER)
        icon.set_valign(Gtk.Align.CENTER)
        o.add(icon)
        dot = theme.css(Gtk.Box(), "fs-dot")
        dot.set_halign(Gtk.Align.CENTER)
        dot.set_valign(Gtk.Align.END)
        active = any(w.get("active") and not w.get("minimized") for w in ws)
        if active:
            dot.get_style_context().add_class("fs-active")
            b.get_style_context().add_class("fs-active")
        dot.set_opacity(1 if ws else 0)
        o.add_overlay(dot)
        o.set_overlay_pass_through(dot, True)
        b.add(o)
        self.tips.attach(b, self._title(a, key, ws))
        b.connect("clicked", lambda *_: self._click(a, key, ws))
        b.connect("button-press-event", lambda w, e: self._press(e, a, key, ws))
        return b

    def _click(self, a, key, ws):
        menu = Popup.dismiss()
        if not ws:
            if a:
                apps.launch(a)
            return
        if len(ws) == 1:
            # With a menu open over it, a click brings the window back rather than minimising it.
            self.windows.send("activate" if menu else "toggle", ws[0]["id"])
            return
        i = (self.cycle.get(key, -1) + 1) % len(ws)
        self.cycle[key] = i
        self.windows.send("activate", ws[i]["id"])

    def _ai_clicked(self, button):
        # Stoa AI opens or closes on each click. A quick double-click (or clicking again while it's still
        # starting) used to open and immediately close it, so ignore clicks that come too close together.
        now = GLib.get_monotonic_time() / 1e6
        if now - self._ai_last < 1.0:
            return
        self._ai_last = now
        Popup.dismiss()
        button.get_style_context().add_class("fs-busy")
        GLib.timeout_add(900, lambda: (button.get_style_context().remove_class("fs-busy"), False)[1])
        apps.run_command("stoa-assistant")

    def _bar_menu(self, _w, ev):
        Popup.dismiss()
        if ev.button != 3:
            return False
        m = Gtk.Menu()
        for label, cmd in (("Task Manager", "stoa-taskmgr"), ("Settings", "stoa-settings"),
                           ("Wallpaper and personalise", "stoa-settings personalise")):
            it = Gtk.MenuItem(label=label)
            it.connect("activate", lambda _i, c=cmd: apps.run_command(c))
            m.append(it)
        m.show_all()
        m.popup_at_pointer(ev)
        return True

    def _press(self, ev, a, key, ws):
        if ev.button != 1:
            Popup.dismiss()
        if ev.button == 2 and a:
            apps.launch(a)
            return True
        if ev.button != 3:
            return False
        m = Gtk.Menu()
        if a:
            open_new = Gtk.MenuItem(label=a.get_name() if not ws else "New window")
            open_new.connect("activate", lambda *_: apps.launch(a))
            m.append(open_new)
            pinned = apps.is_pinned("taskbar", a.get_id())
            p = Gtk.MenuItem(label="Unpin from bar" if pinned else "Pin to bar")
            p.connect("activate", lambda *_: (apps.set_pinned("taskbar", a.get_id(), not pinned), self.refresh_apps()))
            m.append(p)
        if ws:
            c = Gtk.MenuItem(label="Close window" if len(ws) == 1 else "Close all windows")
            c.connect("activate", lambda *_: [self.windows.send("close", w["id"]) for w in ws])
            m.append(c)
        m.show_all()
        m.popup_at_pointer(ev)
        return True
