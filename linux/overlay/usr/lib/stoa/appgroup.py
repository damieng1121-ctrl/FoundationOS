"""Each app in a group of its own, a systemd "scope", as GNOME and KDE do it.

The processor is then divided between the desktop and the apps, not between all their threads: an app that keeps every core
busy can't make the pointer, the taskbar or another app stutter. When there isn't enough for everyone, the app in front gets
more than the ones behind it, as in Windows. Where there's no systemd to ask, everything just runs as it did before."""
import os
import re
import subprocess

FRONT, BEHIND = 300, 100   # shares of the processor


def unit_name(name, pid):
    """The name systemd wants for an app's scope: https://systemd.io/DESKTOP_ENVIRONMENTS"""
    return f"app-stoa-{escape(name)}-{pid}.scope"


def escape(name):
    """As systemd-escape does."""
    return re.sub(r"[^A-Za-z0-9:_.]", lambda m: "".join(f"\\x{b:02x}" for b in m[0].encode()), name[:80]) or "app"


def family(pid):
    """This process and what it has started so far."""
    children = {}
    for p in os.listdir("/proc"):
        if p.isdigit():
            try:
                with open(f"/proc/{p}/stat") as f:
                    children.setdefault(int(f.read().rpartition(")")[2].split()[1]), []).append(int(p))
            except (OSError, ValueError, IndexError):
                pass   # it's gone already
    found = [pid]
    for p in found:
        found += children.get(p, [])
    return found


def grouped(pid="self"):
    """Is this process in an app's group already? Flatpak makes one for each of its apps."""
    try:
        with open(f"/proc/{pid}/cgroup") as f:
            return bool(re.search(r"/app-[^/]*\.scope", f.read()))
    except OSError:
        return True   # gone


def join(name):
    """Put the running program itself, and all it starts from now on, into its own group. For a Windows game, say, which may
    have been opened from Files."""
    if grouped():
        return
    try:
        subprocess.run(["busctl", "--user", "--quiet", "--timeout=3", "call", "org.freedesktop.systemd1", "/org/freedesktop/systemd1",
                        "org.freedesktop.systemd1.Manager", "StartTransientUnit", "ssa(sv)a(sa(sv))", unit_name(name, os.getpid()),
                        "fail", "5", "PIDs", "au", "1", str(os.getpid()), "Slice", "s", "app.slice", "CollectMode", "s",
                        "inactive-or-failed", "OOMPolicy", "s", "continue", "CPUWeight", "t", str(BEHIND), "0"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        pass


class Groups:
    """For the taskbar, which starts most apps and knows which one is in front."""

    def __init__(self):
        from gi.repository import Gio, GLib
        self.Gio, self.GLib = Gio, GLib
        self.front = []      # the groups that have the bigger share
        self.names = ()      # of the app in front
        self.timer = 0
        try:
            self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        except GLib.Error:
            self.bus = None

    def _call(self, method, args, then=None):
        def answered(bus, result):
            try:
                r = bus.call_finish(result)
            except self.GLib.Error:
                return   # no systemd here, or the app has just closed
            if then:
                then(r)
        if self.bus:
            self.bus.call("org.freedesktop.systemd1", "/org/freedesktop/systemd1", "org.freedesktop.systemd1.Manager", method, args,
                          None, self.Gio.DBusCallFlags.NO_AUTO_START, 5000, None, answered)

    def started(self, pid, name):
        """This app was just started (pid None: by the system, which gives it a group itself)."""
        V = self.GLib.Variant
        if not pid or not self.bus or grouped(pid):
            return
        props = [("PIDs", V("au", family(pid))), ("Slice", V("s", "app.slice")), ("CollectMode", V("s", "inactive-or-failed")),
                 ("OOMPolicy", V("s", "continue")),   # if memory runs out: lose one browser tab, say, not the whole browser
                 ("CPUWeight", V("t", BEHIND))]
        self._call("StartTransientUnit", V("(ssa(sv)a(sa(sv)))", (unit_name(name, pid), "fail", props, [])),
                   lambda _r: self._again())

    def in_front(self, names):
        """The window in front belongs to the app with one of these names. It keeps its share until another app is in front."""
        if names == self.names or not names:
            return
        self.names = names
        self._again()

    def _again(self):
        # Not for every window on the way, when someone goes through them with Alt+Tab.
        if self.timer:
            self.GLib.source_remove(self.timer)
        self.timer = self.GLib.timeout_add(700, self._share_out) if self.names else 0

    def _share_out(self):
        self.timer = 0
        V, names = self.GLib.Variant, self.names
        patterns = [f"app-{by}-{escape(n)}-*.scope" for n in names for by in ("stoa", "flatpak")]
        if "stoa-terminal" in names:
            patterns.append("vte-spawn-*.scope")   # what runs in it: each tab has a group of its own

        def found(r):
            now = [u[0] for u in r.unpack()[0]]
            for share, units in ((BEHIND, [u for u in self.front if u not in now]), (FRONT, [u for u in now if u not in self.front])):
                for u in units:
                    self._call("SetUnitProperties", V("(sba(sv))", (u, True, [("CPUWeight", V("t", share))])))
            self.front = now
        self._call("ListUnitsByPatterns", V("(asas)", (["active"], patterns)), found)
        return False


def names_of(app_id, desktop_id):
    """What the group of a window's app may be called."""
    names = [(desktop_id or "").removesuffix(".desktop"), app_id]
    if app_id.startswith("steam_app_") and not app_id.startswith("steam_app_stoa-"):   # a game: it's in Steam's own group
        names += ["com.valvesoftware.Steam", "steam"]
    return tuple(dict.fromkeys(n for n in names if n))
