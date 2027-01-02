"""Stoa Doctor: health checks that spot common problems early, with one-click fixes.

Each check returns None (all good) or an Issue. Fixes run as the person where possible and through
fpkg-helper (pkexec) when they need administrator rights. Anything Stoa can't fix by itself goes to Stoa AI
with the details attached.
"""
import glob
import json
import os
import re
import shutil
import subprocess
import time

HELPER = "/usr/lib/stoa/fpkg-helper"
HOME = os.path.expanduser("~")
STATE = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.join(HOME, ".cache"), "stoa", "doctor.json")


def _run(*cmd, timeout=15):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout, r.stderr
    except (OSError, subprocess.SubprocessError) as e:
        return 127, "", str(e)


def _human(n):
    for u in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or u == "TB":
            return f"{n:.0f} {u}" if u in ("B", "KB") else f"{n:.1f} {u}"
        n /= 1024


def _from_usb():
    """Is this Stoa running from the USB stick? Its "drive" is the PC's memory then, and it's as old as the stick."""
    try:
        with open("/proc/cmdline") as f:
            return "boot=casper" in f.read().split()
    except OSError:
        return False


class Issue(dict):
    """id, title (short), detail (plain words), severity (warning|problem|tip), fix_label (None = ask Stoa AI).

    A tip is a suggestion, not a problem: it shows in Health but doesn't pop up a notification, or only the first time
    if once is true."""

    def __init__(self, id, title, detail, severity="warning", fix_label=None, ai_context="", once=False):
        super().__init__(id=id, title=title, detail=detail, severity=severity, fix_label=fix_label,
                         ai_context=ai_context, once=once)


# ------------------------------------------------------------------ checks

def check_disk():
    if _from_usb():
        return None
    for path, name in (("/", "Stoa's drive"), (HOME, "your home folder")):
        try:
            u = shutil.disk_usage(path)
        except OSError:
            continue
        if u.free < 5 * 2**30 or u.free / u.total < 0.08:
            return Issue("disk", f"{name.capitalize()} is almost full",
                         f"Only {_human(u.free)} of {_human(u.total)} is free. Updates can fail and apps can stop "
                         "working when it runs out. Stoa can clear the bin, caches, old logs and leftover update "
                         "files.", "problem" if u.free < 2 * 2**30 else "warning", "Free up space")
    return None


def check_packages():
    if not shutil.which("dpkg") or _run("pgrep", "-x", "dpkg|apt-get|apt|unattended-upgr")[0] == 0:   # still installing
        return None
    rc, out, _ = _run("dpkg", "--audit")
    if out.strip() or os.path.exists("/var/lib/dpkg/updates") and os.listdir("/var/lib/dpkg/updates"):
        return Issue("packages", "An update was interrupted",
                     "Some software didn't finish installing or updating (perhaps the PC turned off mid-update). "
                     "Until it's finished, installing and updating apps can fail.", "problem", "Finish it now",
                     out[-1500:])
    return None


def _failed(user):
    rc, out, _ = _run("systemctl", *(["--user"] if user else []), "--failed", "--no-legend", "--plain")
    units = [line.split()[0] for line in out.splitlines() if line.strip()]
    ignore = re.compile(r"^(systemd-networkd-wait-online|NetworkManager-wait-online|plymouth|apport|"
                        r"casper|snapd\.|motd-news|secureboot-db|ua-|ubuntu-advantage)")
    return [u for u in units if not ignore.match(u)]


def check_services():
    sys_units, user_units = _failed(False), _failed(True)
    if not sys_units and not user_units:
        return None
    names = ", ".join((sys_units + user_units)[:4])
    log = ""
    for u in (sys_units + user_units)[:2]:
        _rc, out, _ = _run("journalctl", *(["--user"] if u in user_units else []), "-u", u, "-n", "15",
                           "--no-pager", "-o", "cat")
        log += f"--- {u}\n{out[-800:]}\n"
    return Issue("services", "Part of the system stopped working",
                 f"These background services failed: {names}. Stoa can try restarting them.", "warning",
                 "Restart them", log)


def check_internet():
    if not shutil.which("nmcli"):
        return None
    _rc, out, _ = _run("nmcli", "-t", "-f", "TYPE,STATE", "device")
    devices = [line.split(":") for line in out.splitlines() if line.count(":") >= 1]
    if not any(t in ("wifi", "ethernet") for t, *_ in devices):
        return None
    _rc, conn, _ = _run("nmcli", "networking", "connectivity", "check", timeout=20)
    conn = conn.strip()
    if conn == "portal":
        return Issue("portal", "This Wi-Fi needs you to sign in",
                     "You're connected, but the network (hotel, café, train...) wants you to accept its terms or "
                     "sign in on a web page first.", "warning", "Open the sign-in page")
    if conn in ("none", "limited") and any(s.startswith("connected") for _t, s, *_ in devices):
        return Issue("internet", "Connected, but no internet",
                     "The PC is connected to the network but can't reach the internet. Reconnecting often fixes "
                     "it; if not, restart the router.", "problem", "Reconnect")
    return None


def check_audio():
    if not shutil.which("wpctl"):
        return None
    rc, out, _ = _run("wpctl", "status")
    if rc != 0:
        return Issue("audio", "Sound isn't working",
                     "The sound system isn't running, so nothing can play audio.", "problem", "Restart sound")
    sinks = re.search(r"Sinks:\n(.*?)\n\s*[│├└ ]*\n", out, re.S)
    if sinks and "Dummy Output" in sinks.group(1) and "*" in sinks.group(1):
        return Issue("audio", "No speakers or headphones found",
                     "Sound is going to a 'dummy' device, so you won't hear anything. Restarting sound usually "
                     "finds your speakers again.", "warning", "Restart sound")
    return None


def check_memory():
    try:
        line = open("/proc/pressure/memory").readline()
    except OSError:
        return None
    m = re.search(r"avg60=([\d.]+)", line)
    if m and float(m.group(1)) > 25:
        return Issue("memory", "The PC is running out of memory",
                     "Programs are waiting for memory, which makes everything slow. Closing a big app or browser "
                     "tabs helps; Task Manager shows what's using the most.", "warning", "Show what's using it")
    return None


def check_temperature():
    for d in glob.glob("/sys/class/hwmon/hwmon*"):
        if open(os.path.join(d, "name")).read().strip() not in ("k10temp", "coretemp", "zenpower", "cpu_thermal"):
            continue
        temps = []
        for f in glob.glob(os.path.join(d, "temp*_input")):
            try:
                temps.append(int(open(f).read()) / 1000)
            except (OSError, ValueError):
                pass
        if temps and max(temps) >= 92:
            return Issue("heat", "The processor is very hot",
                         f"It's at {max(temps):.0f} °C. The PC slows itself down to cool off, and may switch off. "
                         "Check the fans and vents aren't blocked or dusty.", "warning", None,
                         f"CPU temperature {max(temps):.0f} C")
    return None


def check_virus_signatures():
    files = glob.glob("/var/lib/clamav/daily.c?d")
    if not shutil.which("clamscan") or _from_usb():
        return None
    newest = max((os.path.getmtime(f) for f in files), default=0)
    if time.time() - newest > 8 * 86400:
        return Issue("signatures", "Virus protection is out of date",
                     "Stoa Protect hasn't downloaded new virus signatures for over a week, so it can miss new "
                     "threats.", "warning", "Update now")
    return None


def _graphics_cards():
    _rc, lspci, _ = _run("lspci")
    return "\n".join(line for line in lspci.splitlines() if "VGA" in line or "3D controller" in line)


def _session_context(cards):
    """What Stoa AI needs to work out why the desktop stopped: the graphics card, when, and the end of the logs."""
    import sessionenv
    return "\n".join([cards, *sessionenv.sign_in_problems(7)[-4:], sessionenv.session_logs(12)])[:1450]


def _slow_reason():
    """Why the desktop is drawn without the graphics card this time: stoa-session leaves the reason ('' if it isn't)."""
    import sessionenv
    try:
        with open(os.path.join(sessionenv.CACHE, "stoa", "software-rendering")) as f:
            return f.read().strip()
    except OSError:
        return ""


def check_graphics():
    """The desktop is drawing without the graphics card, or on a basic driver."""
    import sessionenv
    reason = _slow_reason()
    if reason == "nvidia-restart":
        return None  # check_restart explains it
    menu = "sign out and choose Stoa in the login screen's session menu (the lines at the top right)."
    if os.environ.get("STOA_COMPAT"):
        if not glob.glob("/dev/dri/renderD*"):
            return None  # nothing better works on this PC
        # The login screen remembers the last choice, so people who tried it once would stay on it.
        return Issue("compat-graphics", "You're signed in with compatibility graphics",
                     "That's for PCs whose graphics card has no driver: it feels slower, and games may not start. For "
                     f"normal graphics, {menu}", "tip", None, _graphics_cards())
    if reason in ("gpu-renderer-failed", "not-confirmed", "asked"):
        cards = _graphics_cards()
        why = sessionenv.safe_graphics()
        if why:
            return Issue("safe-graphics", "Stoa is using safe graphics",
                         f"Last time, {why}. So Stoa now draws the desktop without the graphics card, which always "
                         "works but feels slower. You can try the graphics card again: if the same thing happens, Stoa "
                         "goes back to safe graphics by itself.", "warning", "Use the graphics card again",
                         _session_context(cards))
        if reason == "asked":
            return Issue("safe-graphics-asked", "You're signed in with safe graphics",
                         "The desktop is drawn without the graphics card, so it feels slower. For normal graphics, "
                         f"{menu}", "tip", None, cards)
        return Issue("safe-graphics-once", "The desktop had to start again while you signed in",
                     "It stopped when it used this PC's graphics card, so Stoa started it again without it, which feels "
                     "slower. The next time you sign in, Stoa tries the graphics card again. If this keeps happening, "
                     "Stoa AI can read the log and look into why.", "warning", None, _session_context(cards))
    cards = _graphics_cards()
    nvidia = "NVIDIA" in cards
    if reason:
        detail = ("The desktop is drawing in software instead of on the graphics card, so the pointer, taskbar and "
                  "menus feel slow. ")
        if reason == "nvidia-no-driver":
            detail += "This PC's NVIDIA graphics card has no driver yet. Install it, then restart."
        elif reason == "nvidia-modeset-off":
            detail += ("The NVIDIA driver is installed but isn't set up to drive the display. Stoa can fix that; "
                       "restart after.")
        else:
            detail += ("This PC has an NVIDIA card: installing its driver (and restarting) usually fixes it." if nvidia
                       else "Installing the recommended graphics driver and restarting usually fixes it.")
        return Issue("graphics", "Graphics are running in slow mode", detail, "problem", "Install graphics driver",
                     reason + "\n" + cards)
    if nvidia and not _nvidia_driver() and nvidia_driver_available():
        return Issue("graphics", "Your NVIDIA card needs its driver",
                     "It's running on a basic one: enough for the desktop, but games and 3D apps will be slow or won't "
                     "start. Stoa can install NVIDIA's own driver. It takes about 10 minutes, then a restart.",
                     "problem", "Install graphics driver", "No NVIDIA driver is loaded.\n" + cards)
    return None


def nvidia_without_driver():
    """This PC has an NVIDIA card and isn't using NVIDIA's own driver."""
    return "NVIDIA" in _graphics_cards() and not _nvidia_driver()


def nvidia_driver_available():
    """Ubuntu has a driver for this PC's NVIDIA card (very old cards have none). Slow, so remembered for a while."""
    if not shutil.which("ubuntu-drivers"):
        return False
    now = time.time()
    if now - _drivers["at"] > 3600:
        _drivers["found"] = "nvidia-driver" in _run("ubuntu-drivers", "list", timeout=60)[1]
        _drivers["at"] = now
    return _drivers["found"]


_drivers = {"at": 0, "found": False}


def check_sign_in():
    """The whole desktop stopped (with every open window), rather than just the taskbar."""
    import sessionenv
    # (Having to wait for the login screen to let go of the display isn't a problem once it did.)
    problems = [p for p in sessionenv.sign_in_problems() if "still in use" not in p]
    if not problems or sessionenv.sign_in_state()[0].startswith(("safe:", "retry")):
        return None  # none, or check_graphics explains it
    n = len(problems)
    return Issue("sign-in", "The desktop stopped unexpectedly",
                 f"It happened {n} time{'s' if n != 1 else ''} in the last day. If it keeps happening, Stoa AI can read "
                 "the log and look into why. If the screen looks wrong or stays black after signing in, choose Stoa "
                 "(safe graphics) in the login screen's session menu.", "warning", None,
                 _session_context(_graphics_cards()))


def _nvidia_driver():
    """The loaded NVIDIA driver's version, e.g. '580.178.04' ('' if none)."""
    try:
        with open("/sys/module/nvidia/version") as f:
            return f.read().strip()
    except OSError:
        return ""


def check_graphics_engine():
    """Stoa's newer graphics engine: explain when it was switched off after a problem; suggest it on NVIDIA."""
    import sessionenv
    if not sessionenv.engine_installed():
        return None
    why = sessionenv.engine_failure()
    if sessionenv.engine_wanted() and why:
        log = ""
        try:
            with open(sessionenv.ENGINE_LOG) as f:
                log = "".join(f.readlines()[-25:])
        except OSError:
            pass
        return Issue("engine", "Back on the standard graphics engine",
                     f"Stoa switched off its new graphics engine because {why}, and went back to the standard one, "
                     "which works as before. You can try the new engine again.", "warning", "Try it again",
                     f"Engine state: {sessionenv.engine_state()}\nLog of that session:\n{log}"[-1500:])
    ver = _nvidia_driver()
    if not sessionenv.engine_wanted() and ver.split(".")[0].isdigit() and int(ver.split(".")[0]) >= 555:
        return Issue("engine-tip", "Smoother graphics for your NVIDIA card",
                     "Stoa's new graphics engine keeps every frame in step with NVIDIA's driver. That stops Chrome from "
                     "flickering, and games and menus from stuttering. If it doesn't work on this PC, Stoa switches "
                     "back by itself.", "tip", "Turn it on", once=True)
    return None


def _flatpaks(*options):
    return _run("flatpak", "list", "--columns=application", *options)[1].split()


def _missing_nvidia_addons():
    """Flatpak apps (Steam, Discord, OBS...) bring their own graphics drivers, except NVIDIA's: that's an add-on, which
    has to match the driver that's running exactly. The ones apps on this PC need and don't have."""
    ver = _nvidia_driver()
    if not ver or not shutil.which("flatpak") or not _flatpaks("--app"):
        return []
    have = _flatpaks("--runtime")
    want = ["org.freedesktop.Platform.GL.nvidia-" + ver.replace(".", "-")]
    if "org.freedesktop.Platform.GL32.default" in have:  # an app with 32-bit graphics, for older games: Steam, Lutris
        want.append("org.freedesktop.Platform.GL32.nvidia-" + ver.replace(".", "-"))
    return [a for a in want if a not in have]


def check_flatpak_gl():
    """NVIDIA driver loaded but Flatpak apps lack its matching add-on: Steam crashes or can't use the card."""
    ver = _nvidia_driver()
    if not _missing_nvidia_addons():
        return None
    return Issue("flatpak-gl", "Steam and other apps can't use the NVIDIA card yet",
                 f"Apps from Flathub (Steam, Discord, OBS) need the add-on that matches your NVIDIA driver "
                 f"({ver}). Without it they can crash or run slowly.", "problem", "Get the add-on")


def check_razer():
    """The lights on Razer devices need a driver, which every new installation starts without."""
    import razer
    offer = razer.offer()
    return offer and Issue("razer", *offer, "tip", "Set up the lights", once=True)


def check_backup():
    import backup
    conf = backup.load()
    if not conf.get("to"):
        return Issue("backup", "Your files aren't backed up", "If this PC's drive fails, everything on it is lost. Backup keeps a "
                     "copy on a NAS or another drive, up to date by itself.", "tip", "Set up a backup")
    st = backup.state()
    wrong = backup.trouble(conf, st) if conf.get("on", True) else None
    if wrong:
        last = time.strftime("%d %B %Y", time.localtime(st["last"])).lstrip("0") if st.get("last") else ""
        files_fine = wrong.startswith("Your files are backed up")
        return Issue("backup", "The whole PC isn't being backed up" if files_fine else "Your files aren't being backed up",
                     wrong + (f" The last backup is from {last}." if last and not files_fine else ""),
                     "warning", "Open Backup", "Backup: " + json.dumps(st.get("error") or {}))


def check_restart():
    import sessionenv
    update = sessionenv.nvidia_update()
    if update:
        slow = _slow_reason() == "nvidia-restart"  # signed out and in since: worth saying again
        return Issue("restart-nvidia" + ("-slow" if slow else ""), "Restart to finish updating your graphics driver",
                     ("The desktop is drawn without your graphics card until then, so it feels slower. " if slow else
                      "Until then, apps you open can flicker, feel slow or not start. ") +
                     "Signing out isn't enough. Save your work, then restart.", "problem", "Restart now",
                     f"NVIDIA driver {update[0]} is still running; {update[1]} was installed since the PC started.")
    if os.path.exists("/var/run/reboot-required"):
        return Issue("restart", "Restart to finish a security update",
                     "Security fixes have been installed and take effect when the PC restarts. Save your work, then "
                     "restart when it suits you.", "warning", "Restart now")
    return None


def check_crashes():
    recent = [f for f in glob.glob("/var/crash/*.crash") if time.time() - os.path.getmtime(f) < 86400]
    if not recent:
        return None
    apps = sorted({os.path.basename(f).split("_", 2)[1] if "_" in os.path.basename(f) else os.path.basename(f)
                   for f in recent})
    return Issue("crashes", "An app crashed",
                 f"{', '.join(apps[:3])} crashed today. If it keeps happening, Stoa AI can look into why.",
                 "warning", None, "Crash reports: " + ", ".join(os.path.basename(f) for f in recent[:5]))


def check_shell_crashes():
    """The desktop/taskbar (Stoa Shell) is restarted by stoa-shell-keeper when it stops; say so if it happens often."""
    path = os.path.expanduser("~/.cache/stoa/shell-crashes.log")
    try:
        with open(path) as f:
            lines = f.read().splitlines()
    except OSError:
        return None
    today = time.strftime("%Y-%m-%d")
    n = sum(1 for ln in lines if ln.startswith(today))
    if n == 0:
        return None
    last = ""
    for name in ("shell-crash-last.log", "shell.log.1"):
        try:
            with open(os.path.expanduser("~/.cache/stoa/" + name)) as f:
                last = "".join(f.readlines()[-15:])
            break
        except OSError:
            continue
    return Issue("shell-crashes", "The desktop stopped and restarted",
                 f"The desktop and taskbar stopped {n} time{'s' if n != 1 else ''} today and came back by themselves. "
                 "If it keeps happening, Stoa AI can read the log and look into why.", "warning", None,
                 last.strip()[-900:])


CHECKS = [check_flatpak_gl, check_shell_crashes, check_sign_in, check_graphics, check_graphics_engine, check_restart, check_disk, check_packages, check_services, check_internet, check_audio, check_memory,
          check_temperature, check_virus_signatures, check_crashes, check_backup, check_razer]
NAMES = {"check_flatpak_gl": "Graphics for apps", "check_graphics": "Graphics", "check_graphics_engine": "Graphics engine", "check_restart": "Security updates", "check_disk": "Storage space", "check_packages": "Software updates", "check_services": "System services",
         "check_internet": "Internet", "check_audio": "Sound", "check_memory": "Memory",
         "check_temperature": "Temperature", "check_virus_signatures": "Virus protection",
         "check_crashes": "App crashes", "check_shell_crashes": "Desktop",
         "check_sign_in": "Signing in", "check_razer": "Razer lights", "check_backup": "Backup"}


def run_checks():
    """[(name, Issue or None)]"""
    out = []
    for c in CHECKS:
        try:
            out.append((NAMES[c.__name__], c()))
        except Exception as e:  # noqa: BLE001 - a broken check must not hide the others
            out.append((NAMES[c.__name__], None))
            print(f"stoa-doctor: {c.__name__}: {e}")
    return out


# ------------------------------------------------------------------ fixes

def _ensure_polkit_agent():
    """Start the password prompt if it isn't running (pkexec fails with 'textual authentication agent' otherwise)."""
    if subprocess.run(["pgrep", "-u", str(os.getuid()), "-x", "lxpolkit"], capture_output=True).returncode != 0:
        subprocess.Popen(["lxpolkit"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
        time.sleep(1.5)


def _root(*args):
    _ensure_polkit_agent()
    rc, out, err = _run("pkexec", HELPER, *args, timeout=900)
    if "authentication agent" in err:  # the prompt wasn't ready yet: start it and try once more
        _ensure_polkit_agent()
        rc, out, err = _run("pkexec", HELPER, *args, timeout=900)
    if rc == 126:
        return False, "Cancelled."
    return rc == 0, (out + err).strip()[-400:]


def get_nvidia_addons(background=False):
    """Get the missing add-ons. Stoa installs apps for each person, so this does too, without a password. Afterwards
    the ones for older drivers go: they take up 1.7 GB each. -> (ok, message)"""
    ver = _nvidia_driver()
    if not ver:
        return False, "NVIDIA's driver isn't running."
    missing = _missing_nvidia_addons()
    if missing and not _flatpaks("--user", "--app"):  # only apps that are there for everyone on the PC
        return _root("flatpak-gl")
    gently = ["nice", "-n", "19", "ionice", "-c", "3"] if background else []
    gently += ["env", "LC_ALL=C.UTF-8"]  # for its messages below
    for addon in missing:
        rc, out, err = _run(*gently, "flatpak", "install", "--user", "-y", "--noninteractive", "flathub", addon,
                            timeout=3 * 3600)
        if rc != 0:
            why = (out + err).strip()[-400:]
            return False, ("Flathub doesn't have the add-on for this driver yet. Stoa keeps trying."
                           if "Nothing matches" in why or "No remote refs found" in why else why)
    current = "nvidia-" + ver.replace(".", "-")
    for addon in _flatpaks("--user", "--runtime"):
        if re.match(r"org\.freedesktop\.Platform\.GL(32)?\.nvidia-", addon) and not addon.endswith(current):
            _run("flatpak", "uninstall", "--user", "-y", "--noninteractive", addon, timeout=600)
    return True, ""


def fix(issue_id):
    """-> (ok, message)"""
    import sessionenv
    sessionenv.desktop_works()  # someone read this and clicked it, so the screen isn't black
    if issue_id == "disk":
        before = shutil.disk_usage(HOME).free
        for p in (os.path.join(HOME, ".local/share/Trash/files"), os.path.join(HOME, ".local/share/Trash/info"),
                  os.path.join(HOME, ".cache/thumbnails")):
            shutil.rmtree(p, ignore_errors=True)
        _run("flatpak", "uninstall", "--user", "--unused", "-y", "--noninteractive", timeout=300)
        ok, msg = _root("cleanup")
        freed = shutil.disk_usage(HOME).free - before
        return True, f"Freed {_human(max(0, freed))}." + ("" if ok else " (System files weren't cleaned: " + msg + ")")
    if issue_id == "packages":
        ok, msg = _root("repair")
        return ok, "Finished the interrupted update." if ok else f"That didn't work: {msg}"
    if issue_id == "services":
        for u in _failed(True):
            _run("systemctl", "--user", "reset-failed", u)
            _run("systemctl", "--user", "restart", u)
        units = _failed(False)
        if units:
            ok, msg = _root("restart-service", *units)
        left = _failed(False) + _failed(True)
        return not left, "Everything's running again." if not left else \
            f"{', '.join(left)} still failed. Ask Stoa AI to look at it."
    if issue_id == "internet":
        dev = next((line.split(":")[0] for line in _run("nmcli", "-t", "-f", "DEVICE,STATE", "device")[1].splitlines()
                    if ":connected" in line), None)
        if dev:
            _run("nmcli", "device", "reapply", dev)
            _run("nmcli", "device", "disconnect", dev)
            _run("nmcli", "device", "connect", dev, timeout=40)
        time.sleep(3)
        ok = _run("nmcli", "networking", "connectivity", "check", timeout=20)[1].strip() == "full"
        return ok, "Back online." if ok else "Still no internet. Try restarting your router, or ask Stoa AI."
    if issue_id == "portal":
        subprocess.Popen(["xdg-open", "http://neverssl.com"], start_new_session=True)
        return True, "Opened the sign-in page in your browser."
    if issue_id == "audio":
        _run("systemctl", "--user", "restart", "wireplumber", "pipewire", "pipewire-pulse")
        time.sleep(2)
        return check_audio() is None, "Sound restarted."
    if issue_id == "memory":
        subprocess.Popen(["stoa-taskmgr"], start_new_session=True)
        return True, "Task Manager is open, sorted by what's using the most."
    if issue_id == "flatpak-gl":
        ok, msg = get_nvidia_addons()
        return ok, "Done - close Steam completely and open it again." if ok else f"That didn't work: {msg}"
    if issue_id == "backup":
        subprocess.Popen(["stoa-backup"], start_new_session=True)
        return True, "Backup is open."
    if issue_id == "razer":
        import razer
        _ensure_polkit_agent()
        rc, out, err = _run(*razer.SET_UP, timeout=3600)
        if rc != 0:
            return False, f"That didn't work: {(out + err).strip()[-400:]}"
        return True, razer.after() + " To use your lighting from Synapse, open Razer profiles in the Stoa menu."
    if issue_id == "graphics":
        ok, msg = _root("drivers")
        if ok:
            return True, "Graphics driver installed. Restart the PC to use it."
        return False, f"That didn't work: {msg}"
    if issue_id == "safe-graphics":
        sessionenv.use_normal_graphics()
        return True, (f"Done. {sessionenv.sign_in_again()} to use the graphics card. If it doesn't work, Stoa goes "
                      "back by itself.")
    if issue_id in ("engine", "engine-tip"):
        sessionenv.set_engine(True)
        return True, f"Done. {sessionenv.sign_in_again()} to start using the new graphics engine."
    if issue_id.startswith("restart"):
        subprocess.Popen(["systemctl", "reboot"], start_new_session=True)
        return True, "Restarting..."
    if issue_id == "signatures":
        ok, msg = _root("restart-service", "clamav-freshclam")
        return ok, "Downloading new virus signatures now." if ok else msg
    return False, "Stoa can't fix this by itself. Ask Stoa AI."


def ask_ai(issue):
    text = (f"Stoa's health check found a problem: {issue['title']}. {issue['detail']}\n"
            f"Details: {issue.get('ai_context', '')[:1500]}\nPlease find out why and fix it if you can.")
    subprocess.Popen(["stoa-assistant", "--ask", text], start_new_session=True)


# ------------------------------------------------------------------ background watcher

def _load_state():
    try:
        return json.load(open(STATE))
    except (OSError, ValueError):
        return {}


def _can_download():
    """Online, and not on a phone's hotspot or another connection where data may cost money."""
    if _run("nmcli", "networking", "connectivity")[1].strip() != "full":
        return False
    rc, out, _ = _run("busctl", "get-property", "org.freedesktop.NetworkManager", "/org/freedesktop/NetworkManager",
                      "org.freedesktop.NetworkManager", "Metered")
    return rc == 0 and out.split()[-1:] not in (["1"], ["3"])  # NetworkManager's "yes" and "probably"


def _notify(title, text, icon="dialog-information"):
    if shutil.which("notify-send"):
        subprocess.Popen(["notify-send", "-a", "Stoa", "-i", icon, title, text], start_new_session=True)


def _nvidia_addons_by_themselves(state):
    """After NVIDIA's driver was installed or updated, get the matching add-ons before anyone misses them (640 MB). If
    that fails, wait 3 hours. (Apps that are there for everyone need a password: Health offers those.)"""
    if time.time() - state.get("addons-tried", 0) < 3 * 3600 or not _missing_nvidia_addons():
        return
    if not _flatpaks("--user", "--app") or not _can_download():
        return
    state["addons-tried"] = time.time()
    _notify("Getting your apps ready for the NVIDIA driver", "Steam and other apps can use your graphics card in a few "
            "minutes. Stoa tells you when it's done.")
    ok, msg = get_nvidia_addons(background=True)
    if ok:
        _notify("Your apps can use the NVIDIA card now", "If Steam is open, close it completely and open it again.")
    else:
        print(f"stoa-doctor: NVIDIA add-ons: {msg}")


def _quiet():
    return os.path.exists(os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "stoa-gamemode"))


def _say_it(issue, state):
    """Each problem once a day. Tips never, or just once if they're worth it."""
    if issue["id"] == "backup":
        return False   # its timer has said so already
    said = state.get(issue["id"], 0)
    return issue["once"] and not said if issue["severity"] == "tip" else time.time() - said >= 86400


def _save_state(state):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, "w") as f:
        json.dump(state, f)


def watch(interval=600):
    """Check every 10 minutes; tell the person once a day about each new problem (not during Game Mode)."""
    if _from_usb():
        return   # someone is trying Stoa: there's nothing to look after yet
    time.sleep(30)
    if not _quiet():  # soon: someone who has just installed the driver may well open Steam first
        state = _load_state()
        _nvidia_addons_by_themselves(state)
        _save_state(state)
    if _slow_reason() != "nvidia-restart":  # that's worth saying straight away
        time.sleep(90)
    while True:
        if not _quiet():
            state = _load_state()
            _nvidia_addons_by_themselves(state)
            for _name, issue in run_checks():
                if not issue or not _say_it(issue, state):
                    continue
                state[issue["id"]] = time.time()
                if shutil.which("notify-send"):
                    icon, do = ("information", "set it up") if issue["severity"] == "tip" else ("warning", "fix it")
                    subprocess.Popen(["sh", "-c", 'a=$(notify-send -a "Stoa" -i "dialog-$3" -A default=Open '
                                      '--wait "$1" "$2"); [ "$a" = default ] && stoa-taskmgr health', "sh",
                                      issue["title"], f"{issue['detail']}\nClick to {do}.", icon],
                                     start_new_session=True)
            try:  # new Stoa features: say so once per version
                import osupdate
                m = osupdate.check()
                if m and state.get("announced") != m["version"] and shutil.which("notify-send"):
                    state["announced"] = m["version"]
                    first = (m.get("notes") or ["Improvements and fixes"])[0]
                    subprocess.Popen(["sh", "-c", 'a=$(notify-send -a "Stoa" -i system-software-update -A default=Open '
                                      '--wait "$1" "$2"); [ "$a" = default ] && stoa-updates', "sh",
                                      "New Stoa features are ready", f"{first}\nClick to update."],
                                     start_new_session=True)
            except Exception:  # noqa: BLE001
                pass
            _save_state(state)
        time.sleep(interval)
