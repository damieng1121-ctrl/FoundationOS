"""Backup: copies of someone's files on a NAS or another drive, with older versions to go back to.

restic makes the copies: always encrypted, only what changed is sent, and a file that's there twice is stored once.
A NAS is reached with rclone's own SMB client, so nothing is mounted (a NAS that's off can't freeze anything) and no
administrator password is needed. Any other drive is just a folder.

On the NAS or drive:   Stoa Backup/NAME/backup              restic's files
                       Stoa Backup/NAME/stoa-backup.json    whose it is, and its key unless it's locked with a password
                       Stoa Backup/NAME/whole-pc.json       about the last backup of the whole PC, if it has those
                       Stoa Backup/NAME/READ ME.txt         how to get the files back without Stoa

There are two kinds of backup in there, which share what's the same: a person's files, and the whole PC (tagged
whole-pc). The second one reads everybody's files, so the root helper whole-pc makes it and puts it back.

stoa-backup is the window in front of this; its timer calls run() when a backup is due.
"""
import asyncio
import contextlib
import datetime
import fcntl
import glob
import ipaddress
import json
import os
import re
import secrets
import shutil
import signal
import socket
import struct
import subprocess
import threading
import time
import traceback
import urllib.request

import drives

HOME = os.path.expanduser("~")
USER = os.path.basename(HOME)
_CONFIG = os.environ.get("XDG_CONFIG_HOME") or os.path.join(HOME, ".config")
_DATA = os.environ.get("XDG_DATA_HOME") or os.path.join(HOME, ".local/share")
CONFIG = os.path.join(_CONFIG, "stoa", "backup.json")
STATE = os.path.join(_DATA, "stoa", "backup", "state.json")
APPS = os.path.join(_DATA, "stoa", "backup", "apps.json")
STORE = os.path.join(_DATA, "stoa", "fpkg", "installed.json")
RUN = os.path.join(os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/stoa-{os.getuid()}", "stoa-backup")
PROGRESS = os.path.join(RUN, "progress.json")
VERSIONS = os.path.join(RUN, "versions")
FOLDER = "Stoa Backup"
DAY = 86400
EVERY = {"hour": 3600, "day": DAY, "week": 7 * DAY}
KEEP = ["--keep-hourly", "24", "--keep-daily", "30", "--keep-weekly", "12", "--keep-monthly", "24", "--keep-yearly", "10"]
WHOLE = "whole-pc"                                 # the tag of backups of the whole PC
WHOLE_HELPER = "/usr/lib/stoa/whole-pc"
WHOLE_ALLOWED = "/etc/stoa/whole-pc.json"          # who may have it made (the administrator password was given once)
KEEP_WHOLE = ["--keep-daily", "7", "--keep-weekly", "4", "--keep-monthly", "6"]
STEAM = (".var/app/com.valvesoftware.Steam/.local/share/Steam", ".var/app/com.valvesoftware.Steam/data/Steam",
         ".local/share/Steam", ".steam/debian-installation", "snap/steam/common/.local/share/Steam")
READ_ME = """This folder is a backup made by Stoa. Please don't rename, move or delete anything in it.

To get files back, open Backup on a PC with Stoa and choose "Get files back".

Without Stoa: install the free program restic (restic.net), then run this next to the folder "backup":

    restic -r backup mount FOLDER        look through the old versions (Linux and macOS)
    restic -r backup restore latest --target FOLDER

It asks for a password: {password}
"""


class Problem(Exception):
    """Something the person can understand. code says what kind it is, so that the window can offer what helps."""

    def __init__(self, code, text, detail=""):
        super().__init__(text)
        self.code, self.text, self.detail = code, text, detail


class Stopped(Exception):
    """Someone pressed Stop, or the PC is shutting down."""


# ---------------------------------------------------------------- settings

def _read(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _write(path, data, mode=0o600):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd = os.open(path + ".new", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=1)
        f.flush()
        os.fsync(f.fileno())
    os.replace(path + ".new", path)


def load():
    return _read(CONFIG)


def save(conf):
    _write(CONFIG, conf)


def state():
    return _read(STATE)


def note(**changes):
    """Remember something about the last backups. None forgets it."""
    st = state()
    st.update(changes)
    _write(STATE, {k: v for k, v in st.items() if v is not None})


def progress():
    """What a backup that's running now is doing, or None."""
    p = _read(PROGRESS)
    try:
        with open(f"/proc/{int(p['pid'])}/cmdline") as f:
            return p if "stoa-backup" in f.read() else None
    except (KeyError, OSError, ValueError):
        return None


def stop():
    """Someone pressed Stop, so the timer waits a few hours before it tries again."""
    p = progress()
    if p:
        note(stopped=time.time())
        with contextlib.suppress(ProcessLookupError):
            os.kill(p["pid"], signal.SIGTERM)


@contextlib.contextmanager
def _alone():
    """Only one backup is made or put back at a time."""
    os.makedirs(RUN, mode=0o700, exist_ok=True)
    with open(os.path.join(RUN, "lock"), "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Problem("busy", "A backup is running already.") from None
        try:
            yield
        finally:
            with contextlib.suppress(OSError):
                os.remove(PROGRESS)


# ---------------------------------------------------------------- programs

_child = None
_as_root = False   # is it a helper that runs as root?
_stopped = False


def _on_stop(*_):
    global _stopped
    _stopped = True
    if _child and _child.poll() is None:
        if _as_root:
            with contextlib.suppress(OSError):
                _child.stdin.close()   # a helper can't get a signal from here. It stops when nobody listens any more
        else:
            _child.send_signal(signal.SIGINT)   # restic then leaves the backup tidy


def _call(cmd, env, line=None, data=None, timeout=None, as_root=False):
    """Run a program: (exit code, output, errors). line gets every line of output instead, as it comes."""
    global _child, _as_root
    if _stopped:
        raise Stopped
    try:
        _as_root = as_root
        p = _child = subprocess.Popen(cmd, env=env, stdin=subprocess.PIPE if data is not None or as_root else subprocess.DEVNULL,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except FileNotFoundError:
        raise Problem("missing", f"A part of Backup is missing ({cmd[0]}). Install the latest Stoa update, then try "
                                 "again.") from None
    if line is None:
        try:
            out, err = p.communicate(data, timeout)
        except subprocess.TimeoutExpired:
            p.kill()
            p.communicate()
            raise Problem("away", "It took too long to answer.") from None
    else:
        if data is not None:
            p.stdin.write(data)
            p.stdin.flush()   # and it stays open: see _on_stop
        errors = []
        reader = threading.Thread(target=lambda: errors.append(p.stderr.read()), daemon=True)
        reader.start()
        for raw in p.stdout:
            line(raw.decode(errors="replace"))
        out = b""
        reader.join()
        err = errors[0]
    rc = p.wait()
    _child = None
    if p.stdin:
        with contextlib.suppress(OSError):
            p.stdin.close()
    if _stopped:
        raise Stopped
    return rc, out.decode(errors="replace"), err.decode(errors="replace")


def _human_error(text, place):
    """What went wrong, from what rclone or restic wrote."""
    low, name = text.lower(), place.title()
    last = [ln for ln in text.strip().splitlines() if ln.strip() and "is there a repository" not in ln.lower()]
    detail = "\n".join(last[-4:])[-600:]

    def has(*words):
        return any(w in low for w in words)
    if has("wrong password or no key"):
        return Problem("locked", "That isn't the password of this backup.", detail)
    if has("logon is invalid", "bad username", "logon_failure"):
        return Problem("login", f"{name} doesn't accept this user name and password.", detail)
    if has("account has been automatically locked", "account is currently disabled", "password has expired",
           "password must be changed", "logon type", "account restriction", "logon hours"):
        return Problem("login", f"{name} doesn't let this user in. Look at the user in the NAS's own settings.", detail)
    if has("no space left", "disk full", "disk was full", "disk is full", "not enough space", "quota"):
        return Problem("full", f"{name} is full.", detail)
    if has("share name cannot be found", "bad_network_name"):
        return Problem("share", f"That shared folder isn't on {name} any more.", detail)
    if has("connection refused"):
        return Problem("smb", f"{name} is there, but its file sharing (SMB) is switched off. On a Synology: Control "
                              "Panel → File Services → SMB → Enable SMB service.", detail)
    if has("permission denied", "access denied", "access is denied", "read-only file system"):
        return Problem("readonly", f"Stoa isn't allowed to write to {place.where()}.", detail)
    if has("no route to host", "i/o timeout", "network is unreachable", "name resolution", "no such host",
           "connection reset", "host is down", "broken pipe", "deadline exceeded", "timed out"):
        return Problem("away", f"{name} stopped answering.", detail)
    if has("does not exist"):
        return Problem("gone", f"The backup isn't on {name} any more.", detail)
    return Problem("other", (last[-1] if last else "It didn't work, and gave no reason.")[:300], detail)


# ---------------------------------------------------------------- where backups go

class Nas:
    """A shared folder on a NAS (or on another PC), over SMB.

    conf: kind, name, address, port, user, password (obscured by rclone), domain, share"""

    kind = "smb"

    def __init__(self, conf):
        self.conf = conf
        self.address = conf["address"]

    def title(self):
        return self.conf["name"]

    def where(self):
        return f"the folder “{self.conf['share']}” on {self.title()}"

    def env(self):
        env = dict(os.environ, RCLONE_CONFIG="/notfound", RCLONE_CONFIG_NAS_TYPE="smb",
                   RCLONE_CONFIG_NAS_HOST=self.address, RCLONE_CONFIG_NAS_USER=self.conf["user"],
                   RCLONE_CONFIG_NAS_PASS=self.conf["password"], RCLONE_CONTIMEOUT="20s", RCLONE_TIMEOUT="3m")
        for key in ("port", "domain"):
            if self.conf.get(key):
                env[f"RCLONE_CONFIG_NAS_{key.upper()}"] = str(self.conf[key])
        return env

    def rclone(self, *args, data=None, timeout=240):
        """One try only: a Synology blocks a PC after a few wrong passwords, and rclone alone would try ten times."""
        rc, out, err = _call(["rclone", *args, "--retries", "1", "--low-level-retries", "1"], self.env(), data=data,
                             timeout=timeout)
        if rc:
            raise _human_error(err, self)
        return out

    def _path(self, rel=""):
        return "nas:" + "/".join(filter(None, (self.conf["share"], FOLDER, rel)))

    def reach(self):
        """Find it, also when it got another address since the last time."""
        port = int(self.conf.get("port") or 445)
        if _answers(self.address, port):
            return
        for nas in find_nas(wanted=self.conf["name"]):
            self.address = self.conf["address"] = nas["address"]
            return
        raise Problem("away", f"{self.title()} isn't answering. Is it switched on, and is this PC on the same network?")

    def open(self):
        self.reach()
        self.rclone("lsf", f"nas:{self.conf['share']}", "--dirs-only")   # signs in, once

    def shares(self):
        self.reach()
        found = [d["Name"] for d in json.loads(self.rclone("lsjson", "nas:"))]
        return sorted((s for s in found if not s.endswith("$")), key=lambda s: (_how_likely(s), s.lower()))

    def names(self):
        try:
            return [n.rstrip("/") for n in self.rclone("lsf", self._path(), "--dirs-only").splitlines()]
        except Problem as e:
            if e.code != "other" or "not found" not in e.detail.lower():
                raise
            return []

    def read(self, rel):
        return self.rclone("cat", self._path(rel))

    def write(self, rel, text):
        self.rclone("rcat", self._path(rel), data=text.encode())
        if self.read(rel) != text:
            raise Problem("other", f"{self.title()} didn't keep what was written to it.")

    def make(self, rel=""):
        self.rclone("mkdir", self._path(rel))

    def remove(self, rel):
        self.rclone("deletefile", self._path(rel))

    def free(self):
        return None   # rclone 1.60 gets it wrong for most NAS boxes

    def repository(self, name):
        return "rclone:" + self._path(f"{name}/backup")


class Drive:
    """A folder on another drive: conf: kind, name, uuid"""

    kind = "drive"

    def __init__(self, conf):
        self.conf = conf
        self.path = None

    def title(self):
        return f"the drive “{self.conf['name']}”"

    where = title

    def env(self):
        return dict(os.environ)

    def reach(self):
        v = next((v for d in drives.drives() for v in d["volumes"] if v["uuid"] == self.conf["uuid"]), None)
        if not v:
            raise Problem("away", f"{self.title()[0].upper()}{self.title()[1:]} isn't connected.")
        if not v["mount"]:
            r = subprocess.run(["udisksctl", "mount", "-b", v["path"], "--no-user-interaction"], capture_output=True,
                               text=True)
            if r.returncode:
                raise Problem("closed", f"Open {self.title()} first: it's in the window Drives.", r.stderr.strip())
            v = next((v for d in drives.drives() for v in d["volumes"] if v["uuid"] == self.conf["uuid"]), v)
        self.path = v["mount"]

    def open(self):
        self.reach()
        folder = os.path.join(self.path, FOLDER)
        if not os.access(folder if os.path.isdir(folder) else self.path, os.W_OK):
            raise Problem("readonly", f"Stoa isn't allowed to write to {self.title()}.")

    def _path(self, rel=""):
        return os.path.join(self.path, FOLDER, rel)

    def names(self):
        try:
            return sorted(e.name for e in os.scandir(self._path()) if e.is_dir())
        except FileNotFoundError:
            return []

    def _try(self, do):
        try:
            return do()
        except FileNotFoundError:
            raise Problem("gone", f"The backup isn't on {self.title()} any more.") from None
        except OSError as e:
            raise _human_error(str(e), self) from None

    def read(self, rel):
        def do():
            with open(self._path(rel)) as f:
                return f.read()
        return self._try(do)

    def write(self, rel, text):
        def do():
            with open(self._path(rel), "w") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
        self._try(do)

    def make(self, rel=""):
        self._try(lambda: os.makedirs(self._path(rel), exist_ok=True))

    def remove(self, rel):
        self._try(lambda: os.remove(self._path(rel)))

    def free(self):
        return shutil.disk_usage(self.path).free

    def repository(self, name):
        return self._path(f"{name}/backup")


def place(conf):
    return (Nas if conf["kind"] == "smb" else Drive)(conf)


def _how_likely(share):
    """Which shared folder someone would pick for backups: one that's called so, or their own."""
    low = share.lower()
    return 0 if "backup" in low else 1 if low == "home" else 3 if low in ("homes", "web", "web_packages") else 2


def obscure(password):
    """rclone wants passwords scrambled. That's not a lock: the settings can only be read by their owner."""
    return subprocess.run(["rclone", "obscure", "-"], input=password, capture_output=True, text=True, check=True,
                          env=dict(os.environ, RCLONE_CONFIG="/notfound")).stdout.strip()


# ---------------------------------------------------------------- finding a NAS

def _answers(address, port=445, timeout=5):
    try:
        with socket.create_connection((address, port), timeout):
            return True
    except OSError as e:
        return isinstance(e, ConnectionRefusedError)   # it's there; signing in then says what's wrong


def _netbios_name(address):
    """What a PC or NAS calls itself, asked directly."""
    ask = struct.pack(">6H", secrets.randbelow(65536), 0, 1, 0, 0, 0) + b"\x20CK" + b"A" * 30 + b"\0" + struct.pack(">2H", 0x21, 1)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.settimeout(1.5)
        try:
            s.sendto(ask, (address, 137))
            data = s.recv(2048)
            count, names = data[56], data[57:]
            for i in range(count):
                name, kind, flags = struct.unpack(">15sBH", names[i * 18:i * 18 + 18])
                if kind == 0 and not flags & 0x8000:
                    return name.decode("latin-1").strip(" \0")
        except (OSError, IndexError, struct.error):
            pass
    return None


def _is_synology(address):
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(f"http://{address}:5000/", timeout=2) as r:
            return b"synology" in r.read(20000).lower()
    except (OSError, ValueError):
        return False


async def _sweep(addresses):
    async def ask(a):
        try:
            _r, w = await asyncio.wait_for(asyncio.open_connection(a, 445), 2.5)
            w.close()
            return a
        except (OSError, asyncio.TimeoutError):
            return None
    return [a for a in await asyncio.gather(*map(ask, addresses)) if a]


def _neighbours():
    """The other addresses of this PC's own home network."""
    out = set()
    r = subprocess.run(["ip", "-j", "-4", "addr", "show", "scope", "global", "up"], capture_output=True, text=True)
    for link in json.loads(r.stdout or "[]"):   # one without an address is empty
        if re.match(r"(docker|virbr|veth|br-|tun|wg|tailscale)", link.get("ifname", "")):
            continue
        for a in link.get("addr_info", []):
            ip = ipaddress.ip_interface(f"{a['local']}/{max(24, a['prefixlen'])}")
            if ip.is_private:
                out |= {str(h) for h in ip.network.hosts() if h != ip.ip}
    return out


def _announced():
    """What announces itself on the network (Bonjour): {address: {name, model}}"""
    found = {}
    asked = [subprocess.Popen(["avahi-browse", "-rptk", t], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
             for t in ("_smb._tcp", "_http._tcp")]
    for p in asked:
        try:
            out = p.communicate(timeout=8)[0]
        except subprocess.TimeoutExpired:
            p.kill()
            out = p.communicate()[0]
        for ln in out.decode(errors="replace").splitlines():
            f = ln.split(";", 9)
            if f[0] != "=" or f[2] != "IPv4" or len(f) < 10:
                continue
            name = re.sub(r"\\(\d{3})", lambda m: bytes([int(m[1])]).decode("latin-1"), f[3])
            entry = found.setdefault(f[7], {})
            if f[4] == "_smb._tcp" or "Windows" in f[4]:
                entry["name"] = f[6].removesuffix(".local") or name
                entry["smb"] = True
            model = re.search(r'"model=([^"]+)"', f[9])
            vendor = re.search(r'"vendor=([^"]+)"', f[9])
            if vendor:
                entry["model"] = f"{vendor[1]} {model[1]}" if model else vendor[1]
                entry.setdefault("name", f[6].removesuffix(".local"))
    return found


def find_nas(wanted=None):
    """NAS boxes and PCs that share files on this network, as they turn up: {name, address, model}"""
    seen = set()

    def show(address, name=None, model=None):
        seen.add(address)
        name = name or _netbios_name(address)
        return {"name": name or address, "address": address,
                "model": model or ("Synology" if _is_synology(address) else None)}

    def right(nas):
        return not wanted or nas["name"].lower() == wanted.lower()
    try:
        announced = _announced()
    except OSError:
        announced = {}
    for address, a in announced.items():
        if a.get("smb") or a.get("model"):
            nas = show(address, a.get("name"), a.get("model"))
            if right(nas):
                yield nas
    for address in asyncio.run(_sweep(_neighbours() - seen)):
        nas = show(address)
        if right(nas):
            yield nas


def at(address):
    """Whatever someone typed: a name, a web address or a network path."""
    host = re.sub(r"^(\w+:)?[/\\]+", "", address.strip()).split("/")[0].split("\\")[0]
    port = host.rpartition(":")[2] if host.count(":") == 1 else None
    host = host.partition(":")[0] if port else host
    for name in (host, f"{host}.local"):
        try:
            ip = socket.getaddrinfo(name, 445, socket.AF_INET, socket.SOCK_STREAM)[0][4][0]
        except (OSError, UnicodeError):
            continue
        return {"name": (_netbios_name(ip) or ip) if name == ip else host.removesuffix(".local"), "address": ip,
                "model": "Synology" if _is_synology(ip) else None}
    for nas in find_nas(wanted=host.removesuffix(".local")):
        return nas
    raise Problem("away", f"Nothing called “{host}” answers on this network.")


# ---------------------------------------------------------------- what gets backed up

# Left out: what programs fetch or make again by themselves. Relative to the home folder; * stands for one name.
NOT_NEEDED = [".cache", ".thumbnails", ".local/share/Trash", ".local/share/flatpak", ".local/share/umu",
              ".local/share/stoa/proton", ".local/share/stoa/models", ".local/share/gvfs-metadata", ".var/app/*/cache",
              ".var/app/*/.ld.so", "snap/*/common/.cache", ".config/stoa/backup.json", ".nv", ".local/share/baloo"]
BROWSER_CACHES = ["Cache", "Code Cache", "GPUCache", "ShaderCache", "GrShaderCache", "GraphiteDawnCache",
                  "DawnGraphiteCache", "DawnWebGPUCache", "Service Worker/CacheStorage", "Service Worker/ScriptCache",
                  "component_crx_cache", "extensions_crx_cache"]
BROWSERS = [".config/*", ".var/app/*/config/*", ".config/BraveSoftware/*", ".var/app/*/config/BraveSoftware/*"]
STEAM_JUNK = ["appcache", "logs", "depotcache", "package", "ubuntu12_32", "ubuntu12_64", "steamui", "compatibilitytools.d",
              "config/htmlcache", "legacycompat", "bin", "linux32", "linux64", "clientui", "steam/cached"]
LIBRARY_JUNK = ["shadercache", "downloading", "temp", "workshop"]
SAVES = re.compile(r"saves?|saved ?games?|save ?games?|save[ _]?data|profiles?|userdata|players2?", re.I)


def _exact(path):
    """A folder's own name as a pattern for restic."""
    return re.sub(r"([\\*?\[])", r"\\\1", path).replace("$", "$$")


def steam_libraries(home=HOME):
    """Steam's own folder and the libraries on other drives."""
    found = []
    for root in (os.path.join(home, d) for d in STEAM):
        if not os.path.isdir(os.path.join(root, "steamapps")):
            continue
        found.append(root)
        with contextlib.suppress(OSError):
            with open(os.path.join(root, "steamapps", "libraryfolders.vdf"), errors="replace") as f:
                found += re.findall(r'"path"\s+"([^"]+)"', f.read())
    seen, out = set(), []
    for lib in found:
        real = os.path.realpath(lib)
        if real not in seen and os.path.isdir(os.path.join(real, "steamapps")):
            seen.add(real)
            out.append(real)
    return out


def _saves_in(game, depth=5):
    """Old games keep their saves in the game's own folder: the folders in there that look like it."""
    out = []

    def look(rel, left):
        try:
            entries = [e for e in os.scandir(os.path.join(game, rel)) if e.is_dir(follow_symlinks=False)]
        except OSError:
            return
        for e in entries[:400]:
            sub = os.path.join(rel, e.name)
            if SAVES.fullmatch(e.name):
                out.append(sub)
            elif left:
                look(sub, left - 1)
    look("", depth)
    return out[:20]


def _all_but(folder, keep):
    """Patterns that leave out what's in a folder, except the folders in keep (relative to it)."""
    out, done = [], set()
    for rel in keep:
        parts, here = rel.split("/"), folder
        for part in parts:
            if here not in done:
                done.add(here)
                out.append(_exact(here) + "/*")
            here = os.path.join(here, part)
            if "!" + _exact(here) not in out:   # the last rule that fits wins, so never let a folder in twice
                out.append("!" + _exact(here))
    return out or [_exact(folder) + "/*"]


def _browser_caches(home):
    return [f"{home}/{b}{level}/{c}" for b in BROWSERS for level in ("", "/*") for c in BROWSER_CACHES]


def _library_junk(lib, games):
    """What's left out of a Steam library: what Steam makes again, and the games themselves, but never their saves."""
    at_lib = _exact(lib) + "/steamapps"
    out = [f"{at_lib}/{j}" for j in LIBRARY_JUNK]
    if not games:
        common = os.path.join(lib, "steamapps", "common")
        # Without its note of what's installed, Steam offers to install a game instead of not finding it.
        out += [f"{at_lib}/appmanifest_*.acf", _exact(common) + "/*/*"]
        for game in sorted(glob.glob(glob.escape(common) + "/*/")):
            saves = _saves_in(game.rstrip("/"))
            if saves:
                out += _all_but(game.rstrip("/"), saves)
    return out


def left_out(conf):
    """Patterns for restic of everything that isn't backed up."""
    home = _exact(HOME)
    out = [f"{home}/{p}" for p in NOT_NEEDED] + _browser_caches(home)
    for lib in steam_libraries():
        if lib in [os.path.realpath(os.path.join(HOME, r)) for r in STEAM]:
            out += [f"{_exact(lib)}/{j}" for j in STEAM_JUNK]
        out += _library_junk(lib, conf.get("games"))
    if not conf.get("programs", True):
        for c in glob.glob(os.path.join(glob.escape(_DATA), "stoa/bottles/*/drive_c")):
            out += _all_but(c, ["users"])
    out += [_exact(p) for p in conf.get("without", [])]
    if conf.get("to", {}).get("kind") == "drive":
        out.append("/**/" + FOLDER)   # never a backup of the backup
    return out


# The same for the whole PC. There, a folder stays as an empty one.
SYSTEM_NOT_NEEDED = ["/tmp/*", "/var/tmp/*", "/lost+found", "/boot/lost+found", "/home/lost+found", "/var/crash/*",
                     "/var/cache/apt/*.bin", "/var/cache/apt/archives/*.deb", "/var/cache/apt/archives/partial/*",
                     "/var/lib/apt/lists/*_*", "/var/lib/apt/lists/partial/*", "/var/lib/systemd/coredump/*", "/var/log/journal/*/*",
                     "/var/cache/stoa-backup/*", "/var/lib/clamav/*.c[lv]d"]
HOMES_NOT_NEEDED = [".cache/*", ".thumbnails/*", ".local/share/Trash/*", ".local/share/gvfs-metadata/*", ".var/app/*/cache/*",
                    "snap/*/common/.cache/*", ".nv/*", ".local/share/baloo/*", ".local/share/stoa/backup/state.json"]


def left_out_whole(conf, homes, swap=()):
    """Patterns for restic of what isn't in a backup of the whole PC."""
    out = [*SYSTEM_NOT_NEEDED, *map(_exact, swap)]
    for home in homes:
        out += [f"{_exact(home)}/{p}" for p in HOMES_NOT_NEEDED] + _browser_caches(_exact(home))
        for lib in steam_libraries(home):
            out += _library_junk(lib, conf.get("games"))
    return out


def swap_files():
    """[(path, size)] of the files that Linux uses as extra memory, also if it doesn't right now"""
    found = {}
    with open("/proc/swaps") as f:
        for r in (ln.split() for ln in f.read().splitlines()[1:]):
            if r[1] == "file":
                found[r[0].replace("\\040", " ")] = int(r[2]) * 1024 + 4096
    with contextlib.suppress(OSError):
        with open("/etc/fstab") as f:
            for r in map(str.split, f):
                if len(r) > 2 and r[2] == "swap" and r[0].startswith("/") and os.path.isfile(r[0]):
                    found.setdefault(r[0], os.path.getsize(r[0]))
    return sorted(found.items())


def whole_allowed():
    """May this person's backups hold the whole PC? See whole-pc on."""
    return os.getuid() in _read(WHOLE_ALLOWED).get("uids", [])


def whole_size(conf):
    """About how much the whole PC is: what's in use on Stoa's own drives, without what's left out."""
    used, seen = 0, set()
    for p in ("/", "/boot", "/home", "/var", "/usr", "/opt", "/srv"):
        with contextlib.suppress(OSError):
            dev = os.stat(p).st_dev
            if dev not in seen:
                seen.add(dev)
                st = os.statvfs(p)
                used += (st.f_blocks - st.f_bfree) * st.f_frsize
    junk = [os.path.join(HOME, ".cache"), os.path.join(HOME, ".local/share/Trash"), "/var/lib/apt/lists", "/var/cache/apt",
            "/var/log/journal", "/var/lib/clamav"]
    if not conf.get("games"):
        junk += [os.path.join(lib, "steamapps", "common") for lib in steam_libraries()]
    for p in junk:
        with contextlib.suppress(OSError):
            if os.stat(p).st_dev in seen:
                used -= size_of(p)
    return max(0, used - sum(size for _p, size in swap_files()))


def folders(conf):
    """(what to back up, extra folders that aren't there now)"""
    def there(p):   # an empty folder is most likely one where a drive isn't connected
        try:
            return any(os.scandir(p))
        except OSError:
            return False
    out, away = [HOME], []
    for p in conf.get("also", []):
        (out if there(p) else away).append(p)
    for lib in steam_libraries():   # saves of games that are on another drive
        saves = os.path.join(lib, "steamapps", "compatdata")
        inside = any(os.path.commonpath([lib, p]) == p for p in out)
        if not inside and os.path.isdir(saves):
            out.append(saves)
    return out, away


def _matcher(patterns):
    """The same rules for looking at sizes: function(path) -> left out?"""
    rules = []
    for p in patterns:
        yes = not p.startswith("!")
        parts = []
        for ch in re.findall(r"\\.|\*\*|\*|\?|\$\$|.", p.lstrip("!") if not yes else p):
            parts.append({"**": ".*", "*": "[^/]*", "?": "[^/]", "$$": r"\$"}.get(ch) or re.escape(ch[-1]))
        rules.append((yes, re.compile("".join(parts))))
    plain = re.compile("|".join(f"(?:{r.pattern})" for yes, r in rules if yes) or r"(?!)")
    kept = [r for yes, r in rules if not yes]

    def out(path):
        if not plain.fullmatch(path):
            return False
        if not any(r.fullmatch(path) for r in kept):
            return True
        last = False
        for yes, r in rules:
            if r.fullmatch(path):
                last = yes
        return last
    return out


def size_of(folder, out=lambda _p: False, stop=lambda: False):
    """Bytes in a folder on its own drive, without what's left out."""
    total, todo = 0, [folder]
    try:
        dev = os.stat(folder).st_dev
    except OSError:
        return 0
    while todo and not stop():
        try:
            with os.scandir(todo.pop()) as entries:
                for e in entries:
                    with contextlib.suppress(OSError):
                        if e.is_dir(follow_symlinks=False):
                            if e.stat(follow_symlinks=False).st_dev == dev and not out(e.path):
                                todo.append(e.path)
                        elif e.is_file(follow_symlinks=False) and not out(e.path):
                            total += e.stat(follow_symlinks=False).st_size
        except OSError:
            continue
    return total


def sizes(conf, stop=lambda: False):
    """How much there is to back up: {files, programs, games} and the extra folders by path."""
    libraries = steam_libraries()
    everything = _matcher(left_out(dict(conf, games=False, programs=True, without=[])))
    bottles = os.path.join(_DATA, "stoa", "bottles")
    programs = size_of(bottles, everything, stop) if os.path.isdir(bottles) else 0
    out = {"files": size_of(HOME, everything, stop) - programs, "programs": programs,
           "games": sum(size_of(os.path.join(lib, "steamapps", "common"), stop=stop) for lib in libraries
                        if os.path.commonpath([lib, HOME]) == HOME), "whole": whole_size(conf)}
    for p in conf.get("also", []):
        out[p] = size_of(p, everything, stop)
    return out


def apps_now():
    """The apps on this PC that can be installed again: {what to tell fpkg: its name}"""
    import yaml

    def lines(*cmd):
        try:
            return subprocess.run(cmd, capture_output=True, text=True).stdout.splitlines()
        except OSError:
            return []
    flatpaks = dict(ln.split("\t", 1) for ln in lines("flatpak", "list", "--app", "--columns=application,name") if "\t" in ln)
    packages = {ln.partition("\t")[2] for ln in lines("dpkg-query", "-W", "-f=${db:Status-Status}\t${Package}\n")
                if ln.startswith("installed\t")}
    out = {}
    with open("/usr/share/stoa/catalog.yaml") as f:
        for app in yaml.safe_load(f)["apps"]:
            if app["source"] == "flatpak" and flatpaks.pop(app["flatpak"], None) or \
                    app["source"] in ("apt", "apt-repo") and app["packages"][0] in packages:
                out[app["id"]] = app["name"]
    out.update({f"flatpak:{ref}": name for ref, name in flatpaks.items()})
    return out


# ---------------------------------------------------------------- the backups on a NAS or drive

def name_here():
    host = re.sub(r"[^\w.-]", "-", socket.gethostname()) or "PC"
    return f"{re.sub(r'[^A-Za-z0-9_.-]', '-', USER)}@{host}"


def existing(to):
    """Backups that Stoa made there: {name, info, whole: about the last one of the whole PC}, newest first."""
    out = []
    for name in to.names():
        with contextlib.suppress(Problem, ValueError):
            out.append(dict(json.loads(to.read(f"{name}/stoa-backup.json")), name=name, whole=None))
            out[-1]["whole"] = json.loads(to.read(f"{name}/whole-pc.json"))
    return sorted(out, key=lambda b: b.get("created", ""), reverse=True)


def create(to, password=None):
    """Start a new backup there: (its name, its key)."""
    taken = {n.lower() for n in to.names()}
    name = first = name_here()
    n = 2
    while name.lower() in taken:
        name = f"{first} {n}"
        n += 1
    key = password or secrets.token_urlsafe(24)
    info = {"user": USER, "host": socket.gethostname(), "home": HOME, "locked": bool(password), "repository": "backup",
            "created": datetime.datetime.now().astimezone().isoformat(timespec="seconds")}
    if not password:
        info["key"] = key
    to.make(name)
    to.write(f"{name}/stoa-backup.json", json.dumps(info, indent=1) + "\n")   # first: without its key it's worthless
    to.write(f"{name}/READ ME.txt", READ_ME.replace("{password}", "the one that was chosen for this backup" if password
                                                    else key))
    to.make(f"{name}/backup")
    restic(to, name, key, "init")
    return name, key


def unlock(to, info, password=None):
    """The key of a backup that's there already. Raises Problem("locked") if the password is wrong."""
    key = password if info.get("locked") else info.get("key")
    if not key:
        raise Problem("locked", "This backup is locked with a password.")
    restic(to, info["name"], key, "cat", "config", "--no-lock")
    return key


def restic(to, name, key, *args, line=None, fine=(0,)):
    env = dict(to.env(), RESTIC_PASSWORD=key, RESTIC_PROGRESS_FPS="2")
    cmd = ["restic", "-r", to.repository(name), *args]
    rc, out, err = _call(cmd, env, line=line)
    if rc not in fine:
        raise _human_error(err or out, to)
    return out


class Backup:
    """The backup that's set up on this PC, or one that's being looked at (conf: to, name, key)."""

    def __init__(self, conf):
        self.conf = conf
        self.to = place(conf["to"])
        self.home = conf.get("home") or HOME   # of whoever it's a backup of
        self._told = 0

    def restic(self, *args, **options):
        return restic(self.to, self.conf["name"], self.conf["key"], *args, **options)

    # -------------------------------------------------------- making one

    def _tell(self, what, **more):
        """For the window, which may well be another program: see progress()."""
        self._now = {"pid": os.getpid(), "what": what, "since": time.time(), **more}
        _write(PROGRESS, self._now)

    def _status(self, text):
        """One line from restic while it works."""
        with contextlib.suppress(ValueError):
            m = json.loads(text)
            if m.get("message_type") == "status" and time.time() - self._told > 0.7:
                self._told = time.time()
                self._now.update(percent=m.get("percent_done", 0), done=m.get("bytes_done", 0) or m.get("bytes_restored", 0),
                                 total=m.get("total_bytes", 0), left=m.get("seconds_remaining"))
                _write(PROGRESS, self._now)
            elif m.get("message_type") == "summary":
                self._summary = m
            elif m.get("message_type") == "error":
                self._unread.append(m.get("item") or "")
            elif m.get("message_type") in ("problem", "facts"):   # from the helper
                self._said[m["message_type"]] = m

    def run(self, whole=False):
        """Make a backup of the files now, and then of the whole PC too. Returns a summary; raises Problem or Stopped."""
        global _stopped
        _stopped = False
        with _alone():
            before = {s: signal.signal(s, _on_stop) for s in (signal.SIGTERM, signal.SIGINT)} \
                if threading.current_thread() is threading.main_thread() else {}
            note(tried=time.time())
            try:
                try:
                    result = self._run(whole)
                except (Problem, Stopped):
                    raise
                except Exception as e:   # never fail without the person knowing
                    traceback.print_exc()
                    raise Problem("other", f"Something in Stoa went wrong: {e!r}", traceback.format_exc()[-1500:]) from e
                note(unfinished=None, stopped=None, **result)
                return result
            except Problem as e:
                if e.code == "login":
                    hide()   # it would try the old password again and again
                st = state()
                note(error={"code": e.code, "text": e.text, "detail": e.detail}, failing=st.get("failing") or time.time())
                raise
            finally:
                for s, old in before.items():
                    signal.signal(s, old)

    def _run(self, whole):
        self._tell("connecting")
        self.to.open()
        self._keep_address()
        with contextlib.suppress(Problem):
            self.restic("unlock")   # left behind by a backup that was cut off
        try:
            self.restic("cat", "config", "--no-lock")
        except Problem as e:
            if e.code == "other" and "lock" in e.detail:
                raise Problem("gone", f"The backup isn't on {self.to.title()} any more.", e.detail) from None
            raise
        if state().get("unfinished"):
            self._tell("resuming")   # without this it would send again what's there already
            self._repair_index()
        with contextlib.suppress(OSError, ValueError, KeyError):
            apps = apps_now()
            if apps != _read(APPS):
                _write(APPS, apps)
        note(unfinished=True)
        try:
            result = self._copy()
        except Problem as e:
            if e.code == "full":
                self._make_room()
            if e.code != "other":
                raise
            self._tell("repairing")   # a file on the NAS was cut off, for example by a power cut
            self._repair()
            result = self._copy()
        self._tell("tidying")
        self.restic("forget", "--tag", "", "--group-by", "", *KEEP, "-q")   # only those without a tag
        note(last=time.time(), error=None, failing=None, **result)
        if whole:
            try:
                self._whole()
            except Problem as e:   # the files are safe
                if e.code == "full":
                    self._make_room()
                st = state()
                note(whole_error={"code": e.code, "text": e.text, "detail": e.detail},
                     whole_failing=st.get("whole_failing") or time.time())
        self._look_after(result)
        return result

    def _make_room(self):
        """Don't leave the NAS full to the brim with half a backup."""
        with contextlib.suppress(Problem):
            self._repair_index()
            self.restic("prune", "-q", "--max-repack-size", "0")
            note(unfinished=None)

    def _keep_address(self):
        """A NAS can get another address at any time."""
        conf, to = load(), self.conf["to"]
        if conf.get("name") == self.conf["name"] and to.get("address") and conf["to"].get("address") not in (None, to["address"]):
            conf["to"]["address"] = to["address"]
            save(conf)

    def _whole(self):
        """The whole PC. The helper runs as root, so that it can read everything."""
        self._summary, self._unread, self._said = {}, [], {}
        self._tell("whole")
        note(whole_tried=time.time())
        rc, out, err = _call(["pkexec", WHOLE_HELPER, "run"], dict(os.environ), line=self._status, as_root=True)
        said, s = self._said, self._summary
        if said.get("problem"):
            raise Problem(said["problem"]["code"], said["problem"]["text"], said["problem"].get("detail", ""))
        if rc or not s.get("snapshot_id"):
            raise Problem("allow" if rc in (126, 127) else "other", "Stoa couldn't back up the whole PC.", err.strip()[-600:])
        about = dict(said.get("facts") or {}, size=s.get("total_bytes_processed", 0), files=s.get("total_files_processed", 0),
                     time=time.time())
        about.pop("message_type", None)
        self.to.write(f"{self.conf['name']}/whole-pc.json", json.dumps(about, indent=1) + "\n")
        self._tell("tidying")
        self.restic("forget", "--tag", WHOLE, "--group-by", "", *KEEP_WHOLE, "-q")
        note(whole_last=time.time(), whole_size=about["size"], whole_sent=s.get("data_added", 0), whole_took=s.get("total_duration", 0),
             whole_error=None, whole_failing=None)

    def _copy(self):
        self._summary, self._unread = {}, []
        what, away = folders(self.conf)
        self._tell("copying", away=away)
        rules = os.path.join(RUN, "left-out")
        with open(rules, "w") as f:
            f.write("\n".join(left_out(self.conf)) + "\n")
        self.restic("backup", "--json", "--one-file-system", "--exclude-caches", "--exclude-file", rules, "--group-by", "",
                    "--host", socket.gethostname(), *what, line=self._status, fine=(0, 3))
        s = self._summary
        if not s.get("snapshot_id"):
            raise Problem("other", "The backup stopped before it was finished.")
        return {"size": s.get("total_bytes_processed", 0), "files": s.get("total_files_processed", 0),
                "sent": s.get("data_added", 0), "took": s.get("total_duration", 0), "away": away or None,
                "unread": self._unread[:50] or None}

    def _repair_index(self):
        try:
            self.restic("repair", "index", "-q")
        except Problem as e:
            if "lock" not in e.detail:
                raise
            self.restic("unlock", "--remove-all")   # nobody else uses this backup, and this PC has only one running
            self.restic("repair", "index", "-q")

    def _repair(self):
        """Take out what was damaged, so that the next backup puts it back."""
        self._repair_index()
        for one in self.restic("list", "snapshots", "--no-lock").split():
            try:
                self.restic("cat", "snapshot", one, "--no-lock")
            except Problem as e:
                if e.code == "away":
                    raise
                self.to.remove(f"{self.conf['name']}/backup/snapshots/{one}")

    def _look_after(self, result):
        """Once a week: make room, and check that what's there can still be read (all of it within a year)."""
        st = state()
        if st.get("looked_after") and time.time() - st["looked_after"] < 7 * DAY or _shown():
            return
        if not st.get("looked_after"):
            note(looked_after=time.time() - 6 * DAY)   # not straight after the long first one
            return
        self._tell("checking")
        part = f"--read-data-subset={int(time.time() // (7 * DAY)) % 52 + 1}/52"
        try:
            self.restic("check", part)
        except Problem as e:
            if e.code != "other":
                raise
            self._tell("repairing")
            self._repair()
            self._copy()   # sends again what's missing, as far as it's still on this PC
            try:
                self.restic("check")
            except Problem as again:
                if again.code != "other":
                    raise
                self.restic("repair", "snapshots", "--forget")   # older versions that can't be made whole
                self.restic("check")
            result["repaired"] = time.time()
        self.restic("prune", "-q", "--max-unused", "10%", "--max-repack-size", "3G")
        note(looked_after=time.time())

    # -------------------------------------------------------- getting files back

    def versions(self, whole=False):
        """All versions of the files, or of the whole PC, newest first: {id, time (seconds), folders}"""
        out = []
        for s in json.loads(self.restic("snapshots", "--json", "--no-lock") or "[]") or []:
            if (WHOLE in (s.get("tags") or [])) != whole:
                continue
            when = datetime.datetime.fromisoformat(re.sub(r"(\.\d{6})\d*", r"\1", s["time"]).replace("Z", "+00:00"))
            out.append({"id": s["id"], "time": when.timestamp(), "folders": s["paths"],
                        "name": when.strftime("%Y-%m-%d %H.%M.%S")})
        return sorted(out, key=lambda v: -v["time"])

    def home_in(self, version):
        """The home folder in a version. On another PC it may have had another name."""
        there = version["folders"]
        return next((f for f in (HOME, self.home) if f in there), None) or \
            next((f for f in there if os.path.dirname(f) == "/home"), there[0])

    def show(self, version, folder):
        """Open the old versions as folders (read only), and return where this version of a folder is."""
        wanted = os.path.join(VERSIONS, "Backup", version["name"])
        if not (_shown() and _is_folder(wanted)):
            hide()
            self.to.open()
            os.makedirs(VERSIONS, mode=0o700, exist_ok=True)
            env = dict(self.to.env(), RESTIC_PASSWORD=self.conf["key"], RCLONE_CONTIMEOUT="10s", RCLONE_TIMEOUT="20s")
            log = open(os.path.join(RUN, "versions.log"), "w")
            p = subprocess.Popen(["timeout", "--signal=INT", "12h",   # nobody closes it, so it does that itself
                                  "restic", "-r", self.to.repository(self.conf["name"]), "mount", VERSIONS, "--no-lock",
                                  "--path-template", "Backup/%T", "--time-template", "2006-01-02 15.04.05"],
                                 env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
            _write(VERSIONS + ".json", {"pid": p.pid})
            end = time.time() + 180
            while p.poll() is None and not (_shown() and _is_folder(wanted)):
                if time.time() > end:
                    hide()
                    raise Problem("away", f"{self.to.title()} takes too long to answer.")
                time.sleep(0.4)
            if p.poll() is not None:
                with open(log.name) as f:
                    text = f.read()
                raise Problem("other", "The old versions couldn't be opened as a folder. “Put everything back” still works.",
                              text[-600:]) if "fusermount" in text else _human_error(text, self.to)
        inside = os.path.join(wanted, folder.lstrip("/"))
        there = _is_folder(inside, 40)
        if there is None:
            hide()
            raise Problem("away", f"{self.to.title()} stopped answering.")
        return inside if there else wanted

    def restore(self, version, folder, target, line=None):
        """Put a folder of a version back, over what's there. Files that aren't in the backup stay."""
        global _stopped
        try:
            return self._restore(version, folder, target, line)
        finally:
            _stopped = False   # the window it was stopped from carries on

    def _restore(self, version, folder, target, line):
        self._summary, self._unread = {}, []

        def each(text):
            self._status(text)
            if self._now.get("total", 0) > room and not _stopped:   # known before the first file is written
                _on_stop()
            if line:
                line(dict(self._now))
        store = _read(STORE)
        with _alone():
            self._tell("restoring")
            new = not os.path.exists(target)
            os.makedirs(target, exist_ok=True)
            free = shutil.disk_usage(target).free
            room = free - 2**30 + size_of(target)   # what's replaced makes room; and a full drive would stop everything else
            try:
                # Which graphics settings work belongs to this PC, not to the files.
                self.restic("restore", f"{version['id']}:{folder}", "--target", target, "--json", "--no-lock",
                            "--exclude", "/.config/stoa/session.env", line=each)
            except Stopped:
                if self._now.get("total", 0) <= room:
                    raise
                if new:
                    shutil.rmtree(target, ignore_errors=True)   # only empty folders so far
                raise Problem("room", f"This PC hasn't enough room for that: it takes {drives.human(self._now['total'])}, and "
                                      f"{drives.human(free)} are free. “Look inside” lets you copy only what you need.") from None
            except Problem as e:
                if e.code == "full":
                    raise Problem("room", "This PC's drive is full.", e.detail) from None
                raise
        if target == HOME and os.path.exists(STORE):   # what isn't in the files, such as a driver, isn't back either
            theirs = {k: v for k, v in _read(STORE).items()
                      if isinstance(v, dict) and v.get("source") in ("windows", "appimage", "webapp")}
            _write(STORE, dict(theirs, **store), 0o644)
        return self._summary

    def lost_apps(self):
        """After putting everything back: the apps that were there then and aren't now, as apps_now()."""
        now = apps_now()
        return {k: v for k, v in _read(APPS).items() if k not in now}


def stop_here():
    """Stop what this program itself is putting back."""
    _on_stop()


def _shown():
    """Are the old versions open? This doesn't touch them: with a NAS that went away, that would hang."""
    with open("/proc/self/mountinfo") as f:
        return any(ln.split(" ")[4] == VERSIONS for ln in f)


def _is_folder(path, seconds=8):
    """The same as os.path.isdir, but it gives up: None."""
    p = subprocess.Popen(["test", "-d", path])
    try:
        return p.wait(seconds) == 0
    except subprocess.TimeoutExpired:
        p.kill()   # and don't wait for it: it only ends when the NAS answers, or when the versions are closed
        return None


def hide():
    """Close the old versions again, even if their NAS has stopped answering."""
    pid = _read(VERSIONS + ".json").get("pid")
    if _shown():
        subprocess.run(["fusermount3", "-uz", VERSIONS], capture_output=True)
    with contextlib.suppress(OSError, TypeError):
        with open(f"/proc/{pid}/cmdline") as f:
            if VERSIONS in f.read():
                os.killpg(pid, signal.SIGKILL)
    with contextlib.suppress(OSError):
        os.remove(VERSIONS + ".json")


# ---------------------------------------------------------------- when

def quiet():
    """Not now: a game is running, or the PC is on battery."""
    if os.path.exists(os.path.join(os.environ.get("XDG_RUNTIME_DIR", "/tmp"), "stoa-gamemode")):
        return "a game"
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        if "is active" in subprocess.run(["gamemoded", "-s"], capture_output=True, text=True, timeout=5).stdout:
            return "a game"
    supplies = glob.glob("/sys/class/power_supply/*/")
    kinds = {}
    for s in supplies:
        with contextlib.suppress(OSError):
            with open(s + "type") as f, open(s + ("status" if os.path.exists(s + "status") else "online")) as g:
                kinds.setdefault(f.read().strip(), []).append(g.read().strip())
    if "Discharging" in kinds.get("Battery", []) and "1" not in kinds.get("Mains", []):
        return "battery"
    return None


def _time_for(every, last, now):
    if every == "day":   # once a day, however short the PC is on
        morning = datetime.datetime.fromtimestamp(now - 4 * 3600).replace(hour=0, minute=0, second=0, microsecond=0)
        return last < morning.timestamp() + 4 * 3600
    return now - last >= EVERY[every] - 900


def whole_due(conf, st, now=None):
    """Is it time for a backup of the whole PC? At most once a day: there's a lot to look at."""
    now = now or time.time()
    if not conf.get("whole") or st.get("whole_error") and now - st.get("whole_tried", 0) < DAY / 4:
        return False
    return _time_for("week" if conf.get("every") == "week" else "day", st.get("whole_last", 0), now)


def due(conf, st, now=None):
    """Is it time for the next one?"""
    now = now or time.time()
    if not conf.get("to") or not conf.get("on", True) or now - st.get("stopped", 0) < 6 * 3600:
        return False
    if (st.get("error") or {}).get("code") in ("login", "locked", "gone"):
        return False   # only the person can put that right, and a NAS blocks a PC that keeps trying
    if (st.get("error") or {}).get("code") in ("full", "readonly", "share") and \
            (not st.get("last") or now - st.get("tried", 0) < DAY / 2):
        return False
    return _time_for(conf.get("every", "day"), st.get("last", 0), now) or whole_due(conf, st, now)


def trouble(conf, st, now=None):
    """What the person should know: why there are no new backups, or None. A NAS or USB drive may well be off for a few
    days, but nothing gets better by itself when it's full or doesn't let this PC in."""
    now, e = now or time.time(), st.get("error") or {}
    since = st.get("last") or st.get("failing")
    if e.get("code") in ("login", "locked", "gone", "full", "readonly", "share", "missing"):
        return e["text"]
    if since and now - since > max(3 * DAY, 2 * EVERY[conf.get("every", "day")]):
        return e.get("text") or "There was no backup for a while."
    w = st.get("whole_error")
    if conf.get("whole") and w and now - (st.get("whole_last") or st.get("whole_failing") or now) > \
            max(3 * DAY, 2 * EVERY[conf.get("every", "day")]):
        return f"Your files are backed up, but the whole PC isn't: {w['text']}"
    return None
