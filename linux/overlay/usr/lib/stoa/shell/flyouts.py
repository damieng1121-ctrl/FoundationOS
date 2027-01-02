"""Quick Settings, Calendar and Run flyouts."""
import datetime
import os
import re
import shlex
import subprocess
import threading
import time
import traceback

from gi.repository import Gio, GLib, Gtk

import apps
import system
import theme
import vpn
from popup import Popup


def icon(name, size=20):
    img = Gtk.Image.new_from_icon_name(name, Gtk.IconSize.BUTTON)
    img.set_pixel_size(size)
    return img


def bg(fn, done):
    """Run fn() in a thread and call done(result) on the main loop (with None if fn() failed)."""
    def work():
        try:
            r = fn()
        except Exception:  # done() must still run, or whatever waits for it waits for ever
            traceback.print_exc()
            r = None
        GLib.idle_add(lambda: (done(r), False)[1])
    threading.Thread(target=work, daemon=True).start()


class QuickSettings(Popup):
    def __init__(self, shell):
        super().__init__("quick-settings", 380, 520, h_anchor="right")
        self.shell = shell
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.SLIDE_LEFT_RIGHT, vhomogeneous=False)
        self.panel.pack_start(self.stack, True, True, 0)
        self._build_main()
        self._build_wifi()
        # What this PC has, soon after signing in: then the panel has its right shape from the first time on.
        GLib.timeout_add_seconds(15, lambda: self.refresh() and False)

    # ---------------------------------------------------------------- main page
    def _build_main(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        page.set_border_width(18)
        self.grid = Gtk.Grid(column_spacing=10, row_spacing=10, column_homogeneous=True)
        # The Wi-Fi button opens the list of nearby networks (with an on/off switch at the top).
        self.t_wifi = self._tile("network-wireless-symbolic", "Wi-Fi", lambda *_: self._show_wifi())
        self.t_bt = self._tile("bluetooth-active-symbolic", "Bluetooth", self._toggle_bt)
        self.t_air = self._tile("airplane-mode-symbolic", "Airplane mode", self._toggle_air)
        self.t_game = self._tile("applications-games-symbolic", "Game mode", self._toggle_game)
        self.t_vpn = self._tile("network-vpn-symbolic", "VPN", self._toggle_vpn)
        self.tiles = (self.t_wifi, self.t_bt, self.t_air, self.t_game, self.t_vpn)
        for tile in self.tiles:
            self.grid.add(tile)
        self._use(self.t_bt, False)   # until it's known that this PC has Bluetooth
        self._close_gaps()
        page.pack_start(self.grid, False, False, 0)

        self.vol_row, self.vol_scale, self.vol_icon = self._slider("audio-volume-high-symbolic", system.set_volume,
                                                                   on_icon=system.toggle_mute)
        page.pack_start(self.vol_row, False, False, 0)
        self.bri_row, self.bri_scale, _ = self._slider("display-brightness-symbolic", system.set_brightness)
        self._use(self.bri_row, False)
        page.pack_start(self.bri_row, False, False, 0)

        foot = theme.css(Gtk.Box(spacing=8), "fs-footer")
        self.batt = theme.css(Gtk.Label(xalign=0), "fs-muted")
        foot.pack_start(self.batt, True, True, 0)
        for name, tip, cb in [("emblem-system-symbolic", "All settings", lambda *_: self._run("stoa-settings")),
                              ("system-shutdown-symbolic", "Power", lambda b: self.shell.power_menu(b))]:
            b = theme.css(Gtk.Button(), "fs-power-btn")
            b.add(icon(name, 18))
            b.connect("clicked", cb)
            foot.pack_end(b, False, False, 0)
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        outer.pack_start(page, True, True, 0)
        outer.pack_end(foot, False, False, 0)
        self.stack.add_named(outer, "main")

    def _tile(self, icon_name, label, cb, more=None):
        box = Gtk.Box(spacing=0)
        b = theme.css(Gtk.Button(), "fs-qs-tile")
        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        b.icon = icon(icon_name, 18)
        inner.pack_start(b.icon, False, False, 0)
        b.label = Gtk.Label(label=label, xalign=0.5, max_width_chars=11, ellipsize=3)
        theme.css(b.label, "fs-tile-label")
        inner.pack_start(b.label, False, False, 0)
        b.add(inner)
        b.connect("clicked", cb)
        b.title = label
        box.pack_start(b, True, True, 0)
        box.button = b
        if more:
            m = theme.css(Gtk.Button(label="›"), "fs-qs-tile")
            m.connect("clicked", lambda *_: more())
            box.pack_start(m, False, False, 0)
            box.more = m
        return box

    def _slider(self, icon_name, setter, on_icon=None):
        row = Gtk.Box(spacing=10)
        ib = theme.css(Gtk.Button(), "fs-power-btn")
        ic = icon(icon_name, 18)
        ib.add(ic)
        if on_icon:
            ib.connect("clicked", lambda *_: (on_icon(), self.refresh()))
        row.pack_start(ib, False, False, 0)
        sc = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        sc.set_draw_value(False)
        sc.set_hexpand(True)
        sc.handler = sc.connect("value-changed", lambda s: setter(int(s.get_value())))
        row.pack_start(sc, True, True, 0)
        return row, sc, ic

    def _set_tile(self, box, on, sub=None):
        b = box.button
        ctx = b.get_style_context()
        (ctx.add_class if on else ctx.remove_class)("fs-on")
        if hasattr(box, "more"):
            (box.more.get_style_context().add_class if on else box.more.get_style_context().remove_class)("fs-on")
        b.label.set_text(sub or b.title)

    def _use(self, widget, yes):
        """Show it or not, and leave it so when the panel opens (which shows everything that isn't marked like this)."""
        if yes and not widget.get_visible():
            widget.set_no_show_all(False)
            widget.show_all()
        elif not yes:
            widget.hide()
        widget.set_no_show_all(True)

    def _close_gaps(self):
        """The tiles stand next to each other, also without those that this PC has no use for."""
        for i, tile in enumerate(t for t in self.tiles if t.get_visible() or not t.get_no_show_all()):
            self.grid.child_set_property(tile, "left-attach", i % 3)
            self.grid.child_set_property(tile, "top-attach", i // 3)

    def refresh(self):
        def vpn_on():
            try:
                return next((v["name"] for v in vpn.vpns() if v["on"]), None)
            except vpn.Problem:   # the network service isn't running; the sound and the rest still work
                return None

        def read():
            return {
                "wifi": system.wifi_enabled(), "has_wifi": system.has_wifi(), "net": system.network(),
                "bt": system.bluetooth(), "air": system.airplane(), "vol": system.volume(),
                "bri": system.brightness(), "bat": system.battery(),
                "game": os.path.exists(os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "stoa-gamemode")),
                "vpn": vpn_on(),
            }

        def show(s):
            kind, name, _ = s["net"]
            self._set_tile(self.t_wifi, s["wifi"] and s["has_wifi"], name if kind == "wifi" else ("Wi-Fi" if s["has_wifi"] else "No Wi-Fi"))
            self.t_wifi.set_sensitive(s["has_wifi"])
            self._use(self.t_bt, s["bt"] is not None)
            self._close_gaps()
            self._set_tile(self.t_bt, bool(s["bt"]))
            self._set_tile(self.t_air, s["air"])
            self._set_tile(self.t_game, s["game"])
            self._set_tile(self.t_vpn, bool(s["vpn"]), s["vpn"])
            if s["vol"]:
                with_block(self.vol_scale, s["vol"][0])
                self.vol_icon.set_from_icon_name(system.volume_icon(s["vol"]), Gtk.IconSize.BUTTON)
            self._use(self.vol_row, s["vol"] is not None)
            self._use(self.bri_row, s["bri"] is not None)
            if s["bri"] is not None:
                with_block(self.bri_scale, s["bri"])
            if s["bat"]:
                cap, ch = s["bat"]
                self.batt.set_text(f"Battery {cap}%" + (" · charging" if ch else ""))
            elif kind == "ethernet":
                self.batt.set_text(f"Connected · {name}")
            else:
                self.batt.set_text("Not connected" if kind == "none" else f"Connected to {name}")
        bg(read, show)

    def _toggle_wifi(self, *_):
        bg(lambda: system.set_wifi(not system.wifi_enabled()), lambda r: self.refresh())

    def _toggle_game(self, *_):
        bg(lambda: subprocess.run(["stoa-gamemode", "toggle"], capture_output=True), lambda r: self.refresh())

    def _toggle_vpn(self, *_):
        """Switch the VPN that was used last on or off. Without one, or if it doesn't work, its window helps."""
        def toggle():
            have = vpn.vpns()
            if have:
                vpn.switch(have[0]["uuid"], not have[0]["on"])
                return "" if have[0]["on"] else have[0]["name"]
            return None

        def done(name):
            self._set_tile(self.t_vpn, bool(name), name)
            if name is None:
                self._run("stoa-vpn")
        self.t_vpn.button.label.set_text("One moment…")
        bg(toggle, done)

    def _toggle_bt(self, *_):
        bg(lambda: system.set_bluetooth(not system.bluetooth()), lambda r: self.refresh())

    def _toggle_air(self, *_):
        bg(lambda: system.set_airplane(not system.airplane()), lambda r: self.refresh())

    def _run(self, cmd):
        self.close_popup()
        apps.run_command(cmd)

    # ---------------------------------------------------------------- wifi page
    def _build_wifi(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        page.set_border_width(14)
        head = Gtk.Box(spacing=8)
        back = theme.css(Gtk.Button(label="‹"), "fs-link")
        back.connect("clicked", lambda *_: self.stack.set_visible_child_name("main"))
        head.pack_start(back, False, False, 0)
        head.pack_start(theme.css(Gtk.Label(label="Wi-Fi", xalign=0), "fs-h2"), True, True, 0)
        rescan = theme.css(Gtk.Button(), "fs-power-btn")
        rescan.add(icon("view-refresh-symbolic", 16))
        rescan.connect("clicked", lambda *_: self._scan(force=True))
        head.pack_start(rescan, False, False, 0)
        self.wifi_switch = Gtk.Switch(valign=Gtk.Align.CENTER)
        self.wifi_switch.handler = self.wifi_switch.connect("notify::active", self._wifi_switched)
        head.pack_start(self.wifi_switch, False, False, 0)
        page.pack_start(head, False, False, 0)
        self.wifi_status = theme.css(Gtk.Label(xalign=0, wrap=True), "fs-muted")
        page.pack_start(self.wifi_status, False, False, 0)
        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sw.set_min_content_height(300)
        self.wifi_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        sw.add(self.wifi_list)
        page.pack_start(sw, True, True, 0)
        links = Gtk.Box(spacing=6)
        hidden = theme.css(Gtk.Button(label="Hidden network…"), "fs-link")
        hidden.connect("clicked", lambda *_: self._hidden_form())
        links.pack_start(hidden, False, False, 0)
        more = theme.css(Gtk.Button(label="More settings"), "fs-link")
        more.connect("clicked", lambda *_: self._run("nm-connection-editor"))
        links.pack_end(more, False, False, 0)
        page.pack_end(links, False, False, 0)
        self.stack.add_named(page, "wifi")
        self.scanning = False
        self.scan_timer = None

    def _show_wifi(self):
        self.stack.set_visible_child_name("wifi")
        self._scan(force=True)
        if not self.scan_timer:  # keep the list fresh while it's open, like other systems do
            self.scan_timer = GLib.timeout_add_seconds(10, self._auto_scan)

    def _auto_scan(self):
        if not self.get_visible() or self.stack.get_visible_child_name() != "wifi":
            self.scan_timer = None
            return False
        if not self.wifi_list.get_focus_child():  # don't redraw while someone types a password
            self._scan()
        return True

    def _scan(self, force=False):
        if self.scanning:
            return
        self.scanning = True
        if force and not self.wifi_list.get_children():
            self.wifi_status.set_text("Looking for networks…")

        def look(rescan):
            has, on = system.has_wifi(), system.wifi_enabled()
            return has, on, system.wifi_networks(rescan=rescan) if has and on else []

        def known(res):
            # Show what the PC already knows about straight away, then look again: that takes several seconds.
            self._show_networks(res, looking=True)
            bg(lambda: look(True), done)

        def done(res):
            self.scanning = False
            self._show_networks(res)
        bg(lambda: look(False), known)

    def _show_networks(self, res, looking=False):
        if self.wifi_list.get_focus_child() and self.wifi_list.get_children():
            return  # someone is typing a password: leave the list alone
        has, on, nets = res or (True, True, [])
        with_block(self.wifi_switch, on, prop="active")
        self.wifi_switch.set_sensitive(has)
        if not has:
            self.wifi_status.set_text("No Wi-Fi adapter was found. If this PC has Wi-Fi, it may need a driver: "
                                      "Settings > Software & Updates, or ask Stoa AI.")
        elif not on:
            self.wifi_status.set_text("Wi-Fi is off. Turn it on with the switch above.")
        elif nets:
            self.wifi_status.set_text("Choose a network to connect.")
        elif looking:
            self.wifi_status.set_text("Looking for networks…")
        else:
            self.wifi_status.set_text("No networks found yet. Still looking…")
        self._fill_wifi(nets)

    def _wifi_switched(self, sw, _p):
        on = sw.get_active()
        self.wifi_status.set_text("Turning Wi-Fi on…" if on else "Turning Wi-Fi off…")
        bg(lambda: (system.set_wifi(on), time.sleep(2 if on else 0)), lambda r: (self._scan(force=True), self.refresh()))

    def _hidden_form(self):
        for c in self.wifi_list.get_children():
            c.destroy()
        name = Gtk.Entry(placeholder_text="Network name (SSID)")
        pw = Gtk.Entry(visibility=False, placeholder_text="Password (leave empty if none)")
        go = theme.css(Gtk.Button(label="Connect"), "fs-qs-tile", "fs-on")
        for w in (theme.css(Gtk.Label(label="Join a hidden network", xalign=0), "fs-h2"), name, pw, go):
            self.wifi_list.pack_start(w, False, False, 4)

        def connect(*_):
            if not name.get_text().strip():
                name.grab_focus()
                return
            self.wifi_list.foreach(lambda c: c.set_sensitive(False))
            self.wifi_status.set_text(f"Connecting to {name.get_text().strip()}…")
            bg(lambda: system.wifi_connect(name.get_text().strip(), pw.get_text() or None, hidden=True), self._connected)
        go.connect("clicked", connect)
        pw.connect("activate", connect)
        self.wifi_list.show_all()
        name.grab_focus()

    def _fill_wifi(self, nets):
        for c in self.wifi_list.get_children():
            c.destroy()
        for n in nets:
            row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            b = theme.css(Gtk.Button(), "fs-row")
            line = Gtk.Box(spacing=10)
            lvl = "excellent" if n["signal"] > 75 else "good" if n["signal"] > 50 else "ok" if n["signal"] > 25 else "weak"
            line.pack_start(icon(f"network-wireless-signal-{lvl}-symbolic", 18), False, False, 0)
            txt = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            txt.pack_start(Gtk.Label(label=n["ssid"], xalign=0), False, False, 0)
            status = "Connected" if n["active"] else ("Secured" if n["secure"] else "Open")
            txt.pack_start(theme.css(Gtk.Label(label=status, xalign=0), "fs-muted"), False, False, 0)
            line.pack_start(txt, True, True, 0)
            b.add(line)
            row.pack_start(b, False, False, 0)
            pw_box = Gtk.Box(spacing=6)
            pw = Gtk.Entry(visibility=False, placeholder_text="Password")
            go = theme.css(Gtk.Button(label="Connect"), "fs-qs-tile", "fs-on")
            pw_box.pack_start(pw, True, True, 0)
            pw_box.pack_start(go, False, False, 0)
            pw_box.set_no_show_all(True)
            row.pack_start(pw_box, False, False, 4)

            def connect(_w, n=n, pw=pw, pw_box=pw_box):
                if n["active"]:
                    return
                if n["secure"] and not system.known_connection(n["ssid"]) and not pw.get_text():
                    pw_box.set_no_show_all(False)  # show_all() does nothing while this is set
                    pw_box.show_all()
                    pw.grab_focus()
                    return
                b_label = pw.get_text() or None
                self.wifi_list.foreach(lambda c: c.set_sensitive(False))
                self.wifi_status.set_text(f"Connecting to {n['ssid']}…")
                bg(lambda: system.wifi_connect(n["ssid"], b_label), self._connected)

            b.connect("clicked", connect)
            go.connect("clicked", connect)
            pw.connect("activate", connect)
            self.wifi_list.pack_start(row, False, False, 0)
        self.wifi_list.show_all()

    def _connected(self, res):
        ok, msg = res or (False, "Connecting took too long. Move closer to the router, or check the password.")
        if ok:
            self.stack.set_visible_child_name("main")
            self.refresh()
        else:
            self._fill_wifi(system.wifi_networks())
            if re.search(r"secrets|password|802-11-wireless-security|psk", msg, re.I):
                msg = "That password didn't work. Check it (it's case-sensitive) and try again."
            elif re.search(r"not authori[sz]ed|permission", msg, re.I):
                msg = "Stoa wasn't allowed to change the network settings. Try again and enter your password if asked."
            self.wifi_status.set_text(msg[:160])

    def on_open(self):
        self.stack.set_visible_child_name("main")
        self.refresh()

        def offline_with_wifi():
            return system.has_wifi() and system.network()[0] == "none"
        # Not connected but Wi-Fi is there: go straight to the networks, which is what people want.
        bg(offline_with_wifi, lambda yes: yes and self.get_visible() and self._show_wifi())


def with_block(widget, value, prop=None):
    """Set a slider's value or a switch's state without firing its change handler."""
    widget.handler_block(widget.handler)
    if prop:
        widget.set_property(prop, value)
    else:
        widget.set_value(value)
    widget.handler_unblock(widget.handler)


class CalendarFlyout(Popup):
    def __init__(self, shell):
        super().__init__("calendar", 340, 420, h_anchor="right")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_border_width(18)
        self.time = theme.css(Gtk.Label(xalign=0), "fs-big-time")
        self.date = theme.css(Gtk.Label(xalign=0), "fs-big-date")
        box.pack_start(self.time, False, False, 0)
        box.pack_start(self.date, False, False, 0)
        self.cal = Gtk.Calendar()
        self.cal.set_margin_top(12)
        box.pack_start(self.cal, False, False, 0)
        self.panel.pack_start(box, True, True, 0)

    def on_open(self):
        now = datetime.datetime.now()
        self.time.set_text(now.strftime("%H:%M"))
        self.date.set_text(now.strftime("%A %-d %B %Y"))
        self.cal.select_month(now.month - 1, now.year)
        self.cal.select_day(now.day)


class RunDialog(Popup):
    def __init__(self, shell):
        super().__init__("run", 440, 160, h_anchor="left")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_border_width(18)
        box.pack_start(theme.css(Gtk.Label(label="Go To", xalign=0), "fs-h1"), False, False, 0)
        box.pack_start(theme.css(Gtk.Label(
            label="Type an app, folder, file or website and Stoa will take you there.",
            xalign=0, wrap=True, max_width_chars=48), "fs-muted"), False, False, 0)
        self.entry = theme.css(Gtk.Entry(placeholder_text="e.g. files, ~/Documents, stoa.app"), "fs-search")
        self.entry.connect("activate", self._go)
        box.pack_start(self.entry, False, False, 0)
        self.err = theme.css(Gtk.Label(xalign=0), "fs-muted")
        box.pack_start(self.err, False, False, 0)
        self.panel.pack_start(box, True, True, 0)

    # Stoa names first; common names from other systems also work for people switching over.
    ALIASES = {"files": "thunar", "editor": "mousepad", "text": "mousepad", "terminal": "stoa-terminal",
               "settings": "stoa-settings", "store": "stoa-store", "monitor": "stoa-taskmgr",
               "ai": "stoa-assistant", "calculator": "gnome-calculator",
               "notepad": "mousepad", "explorer": "thunar", "cmd": "stoa-terminal", "powershell": "stoa-terminal",
               "control": "stoa-settings", "taskmgr": "stoa-taskmgr",
               "resmon": "stoa-taskmgr performance", "perfmon": "stoa-taskmgr performance",
               "msinfo32": "stoa-taskmgr system", "dxdiag": "stoa-taskmgr system", "msconfig": "stoa-taskmgr startup", "calc": "gnome-calculator",
               "mspaint": "stoa-store", "regedit": "stoa-settings", "winver": "stoa-settings about"}

    def on_open(self):
        self.err.set_text("")
        self.entry.set_text("")

    def after_show(self):
        self.entry.grab_focus()

    def _go(self, *_):
        text = os.path.expanduser(self.entry.get_text().strip())
        if not text:
            return
        if text.startswith(("http://", "https://", "www.")):
            target = text if "://" in text else "https://" + text
            Gio.AppInfo.launch_default_for_uri(target, None)
        elif os.path.exists(text):
            Gio.AppInfo.launch_default_for_uri(Gio.File.new_for_path(text).get_uri(), None)
        else:
            word = text.split()[0].lower().removesuffix(".exe")
            cmd = self.ALIASES.get(word)
            if cmd:
                text = cmd
            elif not GLib.find_program_in_path(shlex.split(text)[0]):
                self.err.set_text(f"Stoa can't find '{text}'. Check the name and try again.")
                return
            apps.run_command(text)
        self.close_popup()
