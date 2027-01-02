"""Read and change system state: network, Wi-Fi, Bluetooth, volume, brightness, battery, power."""
import glob
import os
import re
import shutil
import subprocess
import sys


LATE = "late"    # no answer in time, as on a PC that's very busy: that says nothing about how things are


def _run(*cmd, timeout=4, late=""):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except subprocess.TimeoutExpired:
        return late
    except OSError:
        return ""


def _fields(line):
    """The columns of one line of `nmcli -t`: separated by ':', with ':' and '\\' inside a value written '\\:' and '\\\\'."""
    out, cur, escaped = [], "", False
    for ch in line:
        if escaped:
            cur, escaped = cur + ch, False
        elif ch == "\\":
            escaped = True
        elif ch == ":":
            out.append(cur)
            cur = ""
        else:
            cur += ch
    return out + [cur]


def devices():
    """[[type, state, connection]] of what's there to be online with, or LATE"""
    out = _run("nmcli", "-t", "-f", "TYPE,STATE,CONNECTION", "device", late=LATE)
    return LATE if out == LATE else [p for p in map(_fields, out.splitlines()) if len(p) >= 3]


def vpn_on(now):
    """Does one of these devices belong to a VPN that's on?"""
    return any(kind in ("wireguard", "tun") and state.startswith("connected") for kind, state, *_ in now)


def network(now=None):
    """-> (kind, name, signal) kind in wifi|ethernet|none"""
    now = devices() if now is None else now
    for parts in [] if now == LATE else now:
        if parts[1] == "connected":
            if parts[0] == "wifi":
                # Show the network's own name (SSID), not the connection profile's ("Wi-Fi connection 1").
                now = next((n for n in wifi_networks() if n["active"]), None)
                return "wifi", now["ssid"] if now else parts[2], now["signal"] if now else 0
            if parts[0] == "ethernet":
                return "ethernet", parts[2], 100
    return "none", "", 0


def network_icon(net=None):
    kind, _, sig = net or network()
    if kind == "ethernet":
        return "network-wired-symbolic"
    if kind == "wifi":
        lvl = "excellent" if sig > 75 else "good" if sig > 50 else "ok" if sig > 25 else "weak"
        return f"network-wireless-signal-{lvl}-symbolic"
    return "network-offline-symbolic"


def wifi_enabled():
    return _run("nmcli", "radio", "wifi").strip() == "enabled"


def has_wifi():
    return "wifi" in _run("nmcli", "-t", "-f", "TYPE", "device")


def set_wifi(on):
    _run("nmcli", "radio", "wifi", "on" if on else "off")


def wifi_networks(rescan=False):
    """Networks in range: the one in use first, then the strongest. With rescan, look again and wait for the result."""
    cmd = ("nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY", "device", "wifi", "list", "--rescan")
    out = _run(*cmd, "yes", timeout=20) if rescan else ""
    out = out or _run(*cmd, "no", timeout=10)
    nets = {}
    for line in out.splitlines():
        f = _fields(line)
        if len(f) != 4 or not f[1].strip():  # no name: a hidden network
            continue
        # The first column is "*" for the network in use and a space, not nothing, for every other one.
        active, ssid, sig, secure = f[0].strip() == "*", f[1], int(f[2]) if f[2].isdigit() else 0, bool(f[3].strip())
        seen = nets.get(ssid)  # one entry for a network with several access points
        nets[ssid] = {"ssid": ssid, "signal": max(sig, seen["signal"]) if seen else sig, "secure": secure,
                      "active": active or bool(seen and seen["active"])}
    return sorted(nets.values(), key=lambda n: (not n["active"], -n["signal"]))


def wifi_connect(ssid, password=None, hidden=False):
    cmd = ["nmcli", "device", "wifi", "connect", ssid]
    if password:
        cmd += ["password", password]
    if hidden:
        cmd += ["hidden", "yes"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=45)
    return r.returncode == 0, (r.stderr or r.stdout).strip()


def known_connection(ssid):
    return ssid in [_fields(line)[0] for line in _run("nmcli", "-t", "-f", "NAME", "connection").splitlines()]


def airplane():
    return _run("nmcli", "radio", "all").strip().split(":")[-1:] == ["disabled"] or \
        "enabled" not in _run("nmcli", "-t", "radio", "all")


def set_airplane(on):
    _run("nmcli", "radio", "all", "off" if on else "on")


def bluetooth():
    """None when there is no adapter, else True/False for powered."""
    try:   # without an adapter, bluetoothctl would wait for the Bluetooth service, which doesn't run then
        here = any(name.startswith("hci") for name in os.listdir("/sys/class/bluetooth"))
    except OSError:
        here = False
    if not here or not shutil.which("bluetoothctl"):
        return None
    out = _run("bluetoothctl", "show", timeout=3)
    if "Controller" not in out:
        return None
    return "Powered: yes" in out


def set_bluetooth(on):
    _run("bluetoothctl", "power", "on" if on else "off")


def volume(late=None):
    """-> (0..100, muted), None without sound, or late if there's no answer in time"""
    out = _run("wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@", late=LATE)
    if out == LATE:
        return late
    m = re.search(r"([\d.]+)", out)
    if not m:
        return None
    return int(round(float(m.group(1)) * 100)), "MUTED" in out


def set_volume(pct):
    _run("wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", f"{max(0, min(100, pct)) / 100:.2f}")


def toggle_mute():
    _run("wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle")


def volume_icon(v):
    """The sign for what volume() gave, or None if it came too late"""
    if v == LATE:
        return None
    if not v:
        return "audio-volume-muted-symbolic"
    pct, muted = v
    if muted or pct == 0:
        return "audio-volume-muted-symbolic"
    return "audio-volume-" + ("high" if pct > 66 else "medium" if pct > 33 else "low") + "-symbolic"


def brightness():
    if not shutil.which("brightnessctl"):
        return None
    out = _run("brightnessctl", "-m", "-c", "backlight")
    parts = out.strip().split(",")
    if len(parts) >= 4 and parts[3].endswith("%"):
        return int(parts[3][:-1])
    return None


def set_brightness(pct):
    _run("brightnessctl", "-q", "-c", "backlight", "set", f"{max(1, pct)}%")


def battery():
    """-> (percent, charging) or None"""
    for b in sorted(glob.glob("/sys/class/power_supply/BAT*")):
        try:
            cap = int(open(os.path.join(b, "capacity")).read().strip())
            status = open(os.path.join(b, "status")).read().strip()
            return cap, status in ("Charging", "Full")
        except (OSError, ValueError):
            continue
    return None


def battery_icon():
    b = battery()
    if not b:
        return None
    cap, charging = b
    level = min(100, (cap + 5) // 10 * 10)
    return f"battery-level-{level}{'-charging' if charging else ''}-symbolic"


def power(action):
    cmds = {
        "lock": ["stoa-lock"],
        # Back to the sign-in screen with this session kept running, so someone else can sign in.
        "switchuser": ["dm-tool", "switch-to-greeter"],
        "sleep": ["systemctl", "suspend"],
        "signout": ["labwc", "--exit"],
        "restart": ["systemctl", "reboot"],
        "shutdown": ["systemctl", "poweroff"],
        # Next start-up only: Windows, then back to Stoa as usual.
        "windows": ["pkexec", "/usr/lib/stoa/fpkg-helper", "reboot-windows"],
    }
    desktop_works()
    subprocess.Popen(cmds[action], start_new_session=True)


_seen_working = False


def desktop_works():
    """Someone found and clicked a button, so the screen isn't black: remember that for the next sign-in."""
    global _seen_working
    if _seen_working:
        return
    _seen_working = True
    sys.path.insert(0, "/usr/lib/stoa")
    try:
        import sessionenv
        sessionenv.desktop_works()
    except ImportError:
        pass
    finally:
        sys.path.remove("/usr/lib/stoa")


def windows_entry():
    """The start-up menu's Windows entry, if Windows is installed alongside Stoa."""
    try:
        cfg = open("/boot/grub/grub.cfg", errors="replace").read()
    except OSError:
        return None
    m = re.search(r"^menuentry '([^']*Windows[^']*)'", cfg, re.M)
    return m.group(1) if m else None


def is_live():
    if os.environ.get("STOA_LIVE") == "1":  # for testing the live-session UI
        return True
    try:
        return "boot=casper" in open("/proc/cmdline").read().split()
    except OSError:
        return False


def updates_count():
    out = _run("fpkg", "updates", "--count", timeout=20).strip()
    return int(out) if out.isdigit() else 0
