"""Tells the taskbar when something that it shows has changed. Asking every few seconds instead would show it late, and keep
waking the processor for nothing, which costs battery."""
import os
import shutil
import subprocess

from gi.repository import Gio, GLib

NM = "org.freedesktop.NetworkManager"
INTERESTING = (NM, NM + ".Device", NM + ".Device.Wireless", NM + ".Connection.Active", NM + ".VPN.Connection")
NOISE = {"Bitrate", "LastScan", "AccessPoints", "Autoconnect", "AllDevices", "Checkpoints"}   # these change all the time on Wi-Fi


class Listen:
    def __init__(self, changed):
        self.changed = changed   # called with "network" or "sound", a moment after one or more changes
        self.soon = {}
        self.again = 5           # seconds until the next try, if there's no sound system
        Gio.bus_get(Gio.BusType.SYSTEM, None, self._network)
        self._sound()

    def _tell(self, what, after):
        def now():
            del self.soon[what]
            self.changed(what)
            return False
        if what not in self.soon:
            self.soon[what] = GLib.timeout_add(after, now)

    # ---------------------------------------------------------------- NetworkManager says so on the system bus
    def _network(self, _source, result):
        try:
            self.bus = Gio.bus_get_finish(result)
        except GLib.Error:
            return
        for interface in INTERESTING:
            self.bus.signal_subscribe(NM, "org.freedesktop.DBus.Properties", "PropertiesChanged", None, interface,
                                      Gio.DBusSignalFlags.NONE, self._network_changed)

    def _network_changed(self, _bus, _sender, _path, _interface, _signal, args):
        if set(args.unpack()[1]) - NOISE:
            self._tell("network", 300)

    # ---------------------------------------------------------------- PipeWire's own monitor prints every change
    def _sound(self):
        if not shutil.which("pw-mon"):
            return False
        try:
            self.monitor = subprocess.Popen(["pw-mon", "--no-colors", "--hide-props", "--hide-params"], stdout=subprocess.PIPE,
                                            stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            return False
        self.rest, self.event, self.clients = b"", "", set()
        GLib.unix_fd_add_full(GLib.PRIORITY_DEFAULT, self.monitor.stdout.fileno(),
                              GLib.IOCondition.IN | GLib.IOCondition.HUP, self._sound_changed)
        return False

    def _sound_changed(self, fd, _condition):
        try:
            data = os.read(fd, 65536)
        except OSError:
            data = b""
        if data:
            self.again = 5
            *lines, self.rest = (self.rest + data).split(b"\n")
            if any([self._is_sound(line.decode(errors="replace")) for line in lines]):   # a list, so that every line is read
                self._tell("sound", 120)
            return True
        # PipeWire stopped, or isn't there yet.
        self.monitor.stdout.close()
        self.monitor.wait()
        GLib.timeout_add_seconds(self.again, self._sound)
        self.again = min(60, self.again * 2)
        return False

    def _is_sound(self, line):
        """Is this line about sound? Every program that only asks something, as the taskbar does for the volume, is reported as
        well: as a client that comes and goes."""
        if line in ("added:", "changed:", "removed:"):
            self.event = line
        elif line.startswith("\tid: "):
            self.id = line[5:]
            if self.event == "removed:":
                known = self.id in self.clients
                self.clients.discard(self.id)
                return not known
        elif line.startswith("\ttype: PipeWire:Interface:"):
            if not line.startswith("\ttype: PipeWire:Interface:Client "):
                return True
            self.clients.add(self.id)
        return False
