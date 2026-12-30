"""Windows programs on Stoa: what a .exe is, the folder and engine it runs with, and its entries in the Stoa menu.

Every installed program has a Windows folder of its own (a "bottle", ~/.local/share/stoa/bottles/ID) and an
engine that runs it:

  wine     Ubuntu's Wine. Always there; fine for ordinary programs.
  proton   GE-Proton: Wine with the fixes and the Direct3D-to-Vulkan layer that games need, and with .NET.
           Downloaded the first time a program uses it, or taken from Steam if it's there already.

fpkg installs and starts programs with this module, stoa-app-installer is the window in front of it, and the
Stoa menu offers to change the engine or uninstall. A program can change engine at any time: its folder is
converted in place, so its settings and saved games stay.
"""
import contextlib
import errno
import fcntl
import glob
import hashlib
import http.client
import json
import mmap
import os
import pwd
import re
import select
import shutil
import struct
import subprocess
import time
import urllib.error
import urllib.request

import drives

HOME = os.path.expanduser("~")
_DATA = os.environ.get("XDG_DATA_HOME") or os.path.join(HOME, ".local/share")
DATA = os.path.join(_DATA, "stoa")
STATE = os.path.join(DATA, "fpkg", "installed.json")
BOTTLES = os.path.join(DATA, "bottles")
KEPT = os.path.join(DATA, "kept")          # saved games and settings of uninstalled programs
PROTONS = os.path.join(DATA, "proton")
ICONS = os.path.join(DATA, "icons")
APPS_DIR = os.path.join(_DATA, "applications")
LOGS = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.join(HOME, ".cache"), "stoa", "windows")
PIN = os.environ.get("STOA_PROTON_JSON", "/usr/share/stoa/proton.json")
ENGINES = ("wine", "proton")
LOOSE = {"wine": "default", "proton": "default-proton"}   # bottles for programs that are run without installing
SHARED = set(LOOSE.values())
UNFINISHED = ".stoa-unfinished"   # in a bottle while it's being set up
MADE_WITH = ".stoa-proton"         # the Proton that a bottle was set up with
OUR_DRIVES = ".stoa-drives"        # the drive letters that Stoa gave a bottle


class WinError(Exception):
    """Something went wrong; the text is for the person using the PC."""


def _say(msg):
    print(msg, flush=True)


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-") or "app"


# ------------------------------------------------------------------- what's installed

def load_state():
    try:
        with open(STATE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


@contextlib.contextmanager
def edit_state():
    """The list of installed apps, saved again at the end. One writer at a time."""
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        st = load_state()
        yield st
        tmp = STATE + ".tmp"
        with open(tmp, "w") as f:
            json.dump(st, f, indent=2, sort_keys=True)
        os.replace(tmp, STATE)


def program(app_id):
    rec = load_state().get(app_id)
    return rec if rec and rec.get("source") == "windows" else None


# --------------------------------------------------------------- reading .exe files

class PE:
    """The parts of a Windows program file that tell what it is: libraries, version details and icons."""

    def __init__(self, path):
        with open(path, "rb") as f:
            self.m = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        m = self.m
        if m[:2] != b"MZ" or len(m) < 0x40:
            raise ValueError("not a Windows program")
        pe = self._u32(0x3C)
        if m[pe:pe + 4] != b"PE\0\0":
            raise ValueError("not a 32- or 64-bit Windows program")
        sections, opt_size = struct.unpack_from("<H", m, pe + 6)[0], struct.unpack_from("<H", m, pe + 20)[0]
        opt = pe + 24
        self.bits = 64 if struct.unpack_from("<H", m, opt)[0] == 0x20B else 32
        table = opt + (112 if self.bits == 64 else 96)
        self.dirs = [struct.unpack_from("<II", m, table + 8 * i) for i in range(min(self._u32(table - 4), 16))]
        self.dirs += [(0, 0)] * (16 - len(self.dirs))
        self.sections = []
        for i in range(min(sections, 96)):
            s = opt + opt_size + 40 * i
            name = m[s:s + 8].rstrip(b"\0").decode("latin1")
            vsize, va, rawsize, raw = struct.unpack_from("<IIII", m, s + 8)
            self.sections.append((name, va, max(vsize, rawsize), raw))
        self.dotnet = self.dirs[14][0] != 0

    def _u32(self, off):
        return struct.unpack_from("<I", self.m, off)[0]

    def _off(self, rva):
        for _name, va, size, raw in self.sections:
            if va <= rva < va + size:
                return raw + rva - va
        raise ValueError("bad address")

    def _text(self, rva):
        off = self._off(rva)
        return self.m[off:self.m.find(b"\0", off, off + 260)].decode("latin1").lower()

    def imports(self):
        """The libraries it loads, in small letters."""
        names = set()
        for directory, step, field in ((1, 20, 12), (13, 32, 4)):   # normal and delayed imports
            with contextlib.suppress(ValueError, struct.error):
                off = self._off(self.dirs[directory][0]) if self.dirs[directory][0] else None
                for i in range(512 if off else 0):
                    rva = self._u32(off + i * step + field)
                    if not rva:
                        break
                    names.add(self._text(rva))
        return names

    def _resource_dir(self, base, off):
        named, ids = struct.unpack_from("<HH", self.m, base + off + 12)
        return [struct.unpack_from("<II", self.m, base + off + 16 + 8 * i) for i in range(min(named + ids, 4096))]

    def resources(self, kind):
        """[(id, data)] of one kind of resource, in the file's order."""
        out = []
        with contextlib.suppress(ValueError, struct.error):
            if not self.dirs[2][0]:
                return out
            base = self._off(self.dirs[2][0])
            for rtype, sub in self._resource_dir(base, 0):
                if rtype != kind or not sub >> 31:
                    continue
                for rid, langs in self._resource_dir(base, sub & 0x7FFFFFFF):
                    entry = self._resource_dir(base, langs & 0x7FFFFFFF)[0][1] if langs >> 31 else langs
                    rva, size = struct.unpack_from("<II", self.m, base + entry)
                    off = self._off(rva)
                    out.append((rid, self.m[off:off + size]))
        return out

    def version(self):
        """Its version details: {"ProductName": ..., "CompanyName": ...}"""
        info = {}
        for _id, data in self.resources(16)[:1]:
            for key in ("ProductName", "FileDescription", "CompanyName", "ProductVersion", "OriginalFilename",
                        "Comments", "InternalName"):
                at = data.find(key.encode("utf-16le") + b"\0\0")
                if at < 0:
                    continue
                at += 2 * len(key) + 2
                at += -at % 4   # the value starts on the next multiple of four
                end = at
                while end + 1 < len(data) and data[end:end + 2] != b"\0\0":
                    end += 2
                info[key] = data[at:end].decode("utf-16le", "replace").strip()
        return info

    def manifest(self):
        return b"".join(d for _i, d in self.resources(24)[:1]).decode("utf-8", "replace")

    def icon(self, index=0):
        """(file extension, data) of an icon's biggest picture. index: position, or -(resource number)."""
        groups = self.resources(14)
        if index < 0:
            groups = [g for g in groups if g[0] == -index] or groups
        elif index < len(groups):
            groups = groups[index:]
        if not groups:
            return None
        data, pictures = groups[0][1], dict(self.resources(3))
        entries = []
        for i in range(struct.unpack_from("<H", data, 4)[0]):
            raw = data[6 + 14 * i:20 + 14 * i]
            if len(raw) == 14:
                bits, _size, rid = struct.unpack_from("<HIH", raw, 6)
                if rid in pictures:
                    entries.append((raw[0] or 256, bits, raw[:8], pictures[rid]))
        if not entries:
            return None
        _w, _bits, head, pic = max(entries, key=lambda e: e[:2])
        if pic[:8] == b"\x89PNG\r\n\x1a\n":
            return "png", pic
        return "ico", struct.pack("<HHH", 0, 1, 1) + head + struct.pack("<II", len(pic), 22) + pic


GENERIC = re.compile(r"(setup|installer|install|installation|application|program|game|launcher|package|bootstrapper|"
                     r"windows installer|nsis|inno setup|.*\bsfx\b.*|setup/uninstall|setup application)?", re.I)
NOISE = re.compile(r"(\b(setup|installer|install|win(dows|32|64)?|x64|x86|64 ?bit|32 ?bit|amd64|final|release|full|"
                   r"v\d+([._]\d+)*[a-z]?|\d+([._]\d+)+[a-z]?)|\([^()]*\))$", re.I)


def tidy_name(s, file=False):
    """'Setup - My Game 1.2' -> 'My Game'; empty if nothing is left. file: s is a file name, like my_game-1.2-setup."""
    s = re.sub(r"[™®©]", "", s or "")
    if file and " " not in s.strip():
        s = re.sub(r"[_+]|-(?=\D)|-(?=\d)|\.(?=\D)", " ", s)
    s = re.sub(r"\s+", " ", s).strip(" -_.,")
    s = re.sub(r"^(setup|install(er)?)\b[ -]*(?=\w)", "", s, flags=re.I)
    while cut := NOISE.search(s):
        s = s[:cut.start()].strip(" -_.,")
    return "" if GENERIC.fullmatch(s) else s


# What games come with. Two points make a game; one alone (say, Direct3D) is common in ordinary programs too.
GAME_LIBS = [(2, re.compile(r"(dinput8?|xinput.*|xaudio2.*|x3daudio.*|steam_api(64)?|galaxy(64)?|eossdk.*|ddraw|d3d8|"
                            r"d3dx\d+_\d+|vulkan-1|openal32|fmod.*|bink\d?w(32|64)|physx.*|sdl\d?(_\w+)?|unityplayer|"
                            r"gameassembly|nw_elf)\.dll")),
             (1, re.compile(r"(d3d9|d3d10(_1)?|d3d11|d3d12|dxgi|opengl32|dsound)\.dll"))]
GAME_FILES = re.compile(
    r"(^|/)(unityplayer\.dll|gameassembly\.dll|globalgamemanagers|steam_api(64)?\.dll|galaxy(64)?\.dll|goggame-[^/]*|"
    r"eossdk[^/]*\.dll|data\.win|rgss\w*\.dll|rpg_rt\.\w+|xinput\d[^/]*\.dll|d3dx\d+_\d+\.dll|openal32\.dll|"
    r"fmod[^/]*\.dll|bink\d?w(32|64)\.dll|physx[^/]*\.dll|sdl\d?(_\w+)?\.dll|nw\.dll|renpy/[^/]*|"
    r"[^/]*-win(32|64)-shipping\.exe|[^/]*\.(rgssad|rgss[23]a|pck|pk3|wad|bsp|bik|bk2|unity3d|uasset))$", re.I)
NOT_GAME_FILES = re.compile(r"(^|/)(app\.asar|chrome_elf\.dll|qt\d?webengine\w*\.dll)$", re.I)
GAME_WORDS = re.compile(r"\bgames?\b|\bgaming\b|gog\.com", re.I)
INSTALLER_WORDS = re.compile(r"\b(setup|install|installer|installation)\b|(setup|installer)(\.exe)?$|^(setup|install)",
                             re.I)


def _neighbours(path):
    """Names of the files that belong to a program that needs no installing: its folder's, two levels deep."""
    d = os.path.dirname(os.path.abspath(path))
    if os.path.realpath(d) in {os.path.realpath(p) for p in (HOME, *user_folders().values())}:
        return []   # Downloads or the Desktop: the other files there have nothing to do with it
    names = []
    for sub, dirs, files in os.walk(d):
        rel = os.path.relpath(sub, d)
        names += [os.path.join(rel, f) if rel != "." else f for f in files]
        if rel.count("/") >= 1 or len(names) > 3000:
            dirs[:] = []
    return names


def _contents(path):
    """Names of the files inside an installer, as far as it can be opened without running it."""
    if path.lower().endswith(".msi"):
        tries = [["msiinfo", "export", path, "File"]]
    else:
        tries = [["innoextract", "--list", "--silent", path], ["7z", "l", "-ba", "-slt", path]]
    for cmd in tries:
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=8,
                               stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if cmd[0] == "msiinfo":
            rows = [line.split("\t") for line in r.stdout.splitlines()[3:]]
            names = [row[2].rsplit("|", 1)[-1] for row in rows if len(row) > 2]
        elif cmd[0] == "7z":
            names = [line[7:].strip() for line in r.stdout.splitlines() if line.startswith("Path = ")]
        else:
            names = [line.strip() for line in r.stdout.splitlines()] if r.returncode == 0 else []
        if names:
            return [n.replace("\\", "/") for n in names]
    return []


def real_path(path):
    """Where a program really is. "Send To > Desktop" and "Create Link" in Files make links, and a program looks for its
    other files in the folder it's started from: that has to be its own, not the link's."""
    path = os.path.abspath(path)
    return os.path.realpath(path) if os.path.islink(path) else path


def describe(path, inside=True):
    """What a .exe or .msi is, and which engine suits it. inside: also look at the files that come with it."""
    path = real_path(path)
    stem = os.path.splitext(os.path.basename(path))[0]
    info = {"path": path, "name": "", "publisher": "", "version": "", "bits": 0, "installer": False,
            "dotnet": False, "game": False}
    points, pe, ver = 0, None, {}
    if path.lower().endswith(".msi"):
        info["installer"] = True
    else:
        try:
            pe = PE(path)
            ver = pe.version()
        except (OSError, ValueError, struct.error):
            pass
    if pe:
        libs, head = pe.imports(), pe.m[:3 << 20]
        info.update(bits=pe.bits, dotnet=pe.dotnet, publisher=ver.get("CompanyName", ""),
                    version=ver.get("ProductVersion", ""))
        texts = [stem] + [ver.get(k, "") for k in
                          ("ProductName", "FileDescription", "OriginalFilename", "InternalName")]
        info["installer"] = bool(
            any(INSTALLER_WORDS.search(t) for t in texts) or any(s[0] == ".wixburn" for s in pe.sections)
            or b"Nullsoft.NSIS" in head or b"Inno Setup" in head or "inno setup" in ver.get("Comments", "").lower()
            or b"InstallShield" in head)
        points += sum(n for n, rx in GAME_LIBS for lib in libs if rx.fullmatch(lib))
        points += 2 if any(s[0] == "pck" for s in pe.sections) else 0    # Godot games carry their data in the file
        points += 2 if any(GAME_WORDS.search(t) for t in (*texts, info["publisher"])) else 0
    info["name"] = tidy_name(ver.get("ProductName")) or tidy_name(ver.get("FileDescription")) or tidy_name(stem, True)
    if not info["name"]:   # "setup.exe" says nothing; the folder it's in may
        d = os.path.dirname(os.path.abspath(path))
        plain = d == HOME or d in user_folders().values()
        info["name"] = ("" if plain else tidy_name(os.path.basename(d), True)) or "Windows program"
    if inside:
        names = _contents(path) if info["installer"] else _neighbours(path)
        points += 2 * min(sum(bool(GAME_FILES.search(n)) for n in names), 3)
        points -= 4 if any(NOT_GAME_FILES.search(n) for n in names) else 0
        if info["installer"] and any(n.lower().endswith(".exe.config") for n in names):
            info["dotnet"] = True
    info["game"] = points >= 2
    info["engine"] = "proton" if info["game"] or info["dotnet"] else "wine"
    info["why"] = "it looks like a game" if info["game"] else "it needs .NET" if info["dotnet"] else ""
    return info


def save_icon(source, dest, index=0):
    """Save the icon of a .exe, .dll or .ico as dest + its extension. Returns the file, or None."""
    try:
        if source.lower().endswith(".ico"):
            with open(source, "rb") as f:
                got = ("ico", f.read(1 << 20))
        else:
            got = PE(source).icon(index)
        if not got:
            return None
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(f"{dest}.{got[0]}", "wb") as f:
            f.write(got[1])
        return f"{dest}.{got[0]}"
    except (OSError, ValueError, struct.error):
        return None


# ------------------------------------------------------------------------- Proton

def pinned():
    """The version of GE-Proton this Stoa was tested with."""
    with open(PIN) as f:
        return json.load(f)


def _version(path):
    return [int(n) for n in re.findall(r"\d+", os.path.basename(path))[:2]]


def find_proton():
    """The folder of the GE-Proton to use: Stoa's own, else one that Steam has. None if there isn't one."""
    steam = [os.path.join(HOME, d, "compatibilitytools.d") for d in
             (".var/app/com.valvesoftware.Steam/data/Steam", ".var/app/com.valvesoftware.Steam/.local/share/Steam",
              ".local/share/Steam", ".steam/root", ".steam/steam")]
    for folder in (PROTONS, *steam):
        found = [os.path.dirname(p) for p in glob.glob(os.path.join(folder, "GE-Proton*", "proton"))]
        found = [d for d in found if _version(d) >= [10] and os.path.exists(os.path.join(d, "files/bin/wineserver"))]
        if found:
            return max(found, key=_version)
    return None


def _fetch(url, part, size, progress):
    """Download url to the file part, going on where an earlier try stopped."""
    for attempt in range(8):
        have = os.path.getsize(part) if os.path.exists(part) else 0
        go_on = {"Range": f"bytes={have}-"} if have else {}
        req = urllib.request.Request(url, headers={"User-Agent": "Stoa", **go_on})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                if have and r.status != 206:
                    have = 0   # the server sends the whole file again
                total = have + int(r.headers.get("Content-Length") or 0) or size
                with open(part, "ab" if have else "wb") as f:
                    while chunk := r.read(1 << 20):
                        f.write(chunk)
                        have += len(chunk)
                        progress(have, total)
            if have >= total:
                return
        except urllib.error.HTTPError as e:
            if e.code == 416 and have:   # nothing left to send
                return
            if e.code in (403, 404, 410):
                raise WinError(f"Proton can't be downloaded right now (error {e.code}). Try again later.") from e
        except (OSError, http.client.HTTPException) as e:
            if getattr(e, "errno", None) in (errno.ENOSPC, errno.EDQUOT):
                raise WinError("There's no space left on this drive for Proton. Free some up and try again.") from e
        if attempt < 7:
            time.sleep(min(2 ** attempt, 20))
    raise WinError("The download of Proton kept stopping. Check the internet connection and try again; it goes on "
                   "where it stopped.")


def get_proton(say=_say, progress=None, version=None):
    """The folder of GE-Proton; downloads the version Stoa was tested with if there's none (or not that version)."""
    os.makedirs(PROTONS, exist_ok=True)
    with open(os.path.join(PROTONS, ".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)   # a second program waits for the first one's download
        have = find_proton()
        pin = pinned()
        dest = os.path.join(PROTONS, pin["name"])
        if have and (version is None or os.path.exists(os.path.join(dest, "proton"))):
            return have
        need = pin["size"] + pin["unpacked"] + 1e9   # and a little to spare
        if shutil.disk_usage(PROTONS).free < need:
            raise WinError(f"Proton needs {need / 1e9:.1f} GB of free space on this drive. Free some up and try again.")
        say(f"Downloading Proton, which runs Windows games ({pin['size'] / 1e6:.0f} MB, only needed once)")
        part = os.path.join(PROTONS, os.path.basename(pin["url"]) + ".part")
        _fetch(pin["url"], part, pin["size"], progress or (lambda have, total: None))
        say("Checking the download")
        with open(part, "rb") as f:
            digest = hashlib.file_digest(f, "sha512").hexdigest()
        if digest != pin["sha512"]:
            os.remove(part)
            raise WinError("The download of Proton was damaged, so Stoa deleted it. Try again.")
        say("Unpacking Proton")
        tmp = os.path.join(PROTONS, ".unpack")
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp)
        r = subprocess.run(["tar", "-xzf", part, "-C", tmp, "--no-same-owner"], capture_output=True, text=True)
        inside = glob.glob(os.path.join(tmp, "*", "proton"))
        if r.returncode or not inside:
            raise WinError(f"Proton couldn't be unpacked. {r.stderr.strip()[-200:]}")
        shutil.rmtree(dest, ignore_errors=True)
        os.replace(os.path.dirname(inside[0]), dest)
        shutil.rmtree(tmp, ignore_errors=True)
        os.remove(part)
        return dest


def update_proton(say=_say, progress=None):
    """Bring Stoa's own Proton to the version this Stoa was tested with. Does nothing if Stoa hasn't got one."""
    own = [os.path.dirname(p) for p in glob.glob(os.path.join(PROTONS, "GE-Proton*", "proton"))]
    new = pinned()["name"]
    if not own or _version(max(own, key=_version)) >= _version(new):
        return
    dest = get_proton(say, progress, version=new)
    for old in own:
        if old != dest and not _in_use(old):
            shutil.rmtree(old, ignore_errors=True)


def _in_use(folder):
    for maps in glob.glob("/proc/[0-9]*/maps"):
        with contextlib.suppress(OSError), open(maps) as f:
            if folder + "/" in f.read():
                return True
    return False


def vulkan_ok():
    """Whether a graphics card here can do what Proton's Direct3D needs (Vulkan 1.3). Remembered until a restart."""
    cache = os.path.join(LOGS, "vulkan.json")
    try:
        with open("/proc/sys/kernel/random/boot_id") as f:
            boot = f.read().strip()
        with open(cache) as f:
            known = json.load(f)
        if known["boot"] == boot:
            return known["ok"]
    except (OSError, ValueError, KeyError):
        pass
    try:
        out = subprocess.run(["vulkaninfo", "--summary"], capture_output=True, text=True, timeout=15).stdout
    except FileNotFoundError:
        return True   # can't tell; Proton's normal way is the better guess
    except (OSError, subprocess.TimeoutExpired):
        out = ""
    ok = False
    for gpu in re.split(r"^GPU\d+:", out, flags=re.M)[1:]:
        api = re.search(r"apiVersion\s*=\s*(\d+)\.(\d+)", gpu)
        ok |= bool(api and "TYPE_CPU" not in gpu and (int(api[1]), int(api[2])) >= (1, 3))
    with contextlib.suppress(OSError, NameError):
        os.makedirs(LOGS, exist_ok=True)
        with open(cache, "w") as f:
            json.dump({"boot": boot, "ok": ok}, f)
    return ok


# ---------------------------------------------------------- bottles and their engine

def me():
    return pwd.getpwuid(os.getuid()).pw_name


def user_folders():
    """The person's own folders that Windows programs know too: {"Documents": "/home/me/Documents", ...}"""
    dirs = {}
    try:
        config = os.environ.get("XDG_CONFIG_HOME") or os.path.join(HOME, ".config")
        with open(os.path.join(config, "user-dirs.dirs")) as f:
            for key, val in re.findall(r'^XDG_(\w+)_DIR="(.*)"', f.read(), re.M):
                dirs[key] = val.replace("$HOME", HOME).rstrip("/")
    except OSError:
        pass
    names = {"Desktop": "DESKTOP", "Documents": "DOCUMENTS", "Downloads": "DOWNLOAD", "Music": "MUSIC",
             "Pictures": "PICTURES", "Videos": "VIDEOS"}
    out = {win: dirs.get(key) or os.path.join(HOME, win) for win, key in names.items()}
    return {win: d for win, d in out.items() if d != HOME}


def _wine():
    w = shutil.which("wine") or shutil.which("wine64") or "/usr/lib/wine/wine64"
    if not os.path.exists(w):
        raise WinError("Wine is not installed (run: stoa install apt:wine).")
    return w


def bottle_engine(bottle):
    """The engine a bottle is set up for; None if it's new."""
    if not os.path.exists(os.path.join(bottle, "system.reg")):
        return None
    return "proton" if os.path.exists(os.path.join(bottle, "version")) else "wine"


def _wineserver(engine):
    if engine == "proton":
        proton = find_proton()
        return os.path.join(proton, "files/bin/wineserver") if proton else None
    for w in ("wineserver", "/usr/lib/wine/wineserver64", "/usr/lib/wine/wineserver"):
        if shutil.which(w):
            return shutil.which(w)
    return None


def wait_ended(bottle, timeout=None):
    """Wait until everything in a bottle has ended. False if something is still running after timeout seconds."""
    server = _wineserver(bottle_engine(bottle))
    if not server:
        return True
    try:
        subprocess.run([server, "-w"], env={**os.environ, "WINEPREFIX": bottle}, timeout=timeout,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True
    except subprocess.TimeoutExpired:
        return False


def stop(bottle):
    """End everything in a bottle."""
    server = _wineserver(bottle_engine(bottle))
    if server and os.path.isdir(bottle):
        subprocess.run([server, "-k"], env={**os.environ, "WINEPREFIX": bottle},
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        wait_ended(bottle, 15)


def command(engine, bottle, argv, arch="win64", quiet=False, boost=False):
    """(command line, environment) that starts a Windows program: argv is its path on this PC, then arguments.
    boost: ask for full performance while it runs (GameMode)."""
    env = dict(os.environ)
    if engine == "wine":
        # Ubuntu's Wine has no web engine and no .NET, except where winetricks has put it. Saying so skips its offers
        # to download them. And Stoa makes the menu entries itself, so Wine doesn't.
        framework = os.path.join(glob.escape(bottle), "drive_c/windows/Microsoft.NET/Framework*/v*")
        dotnet = glob.glob(framework + "/mscorwks.dll") or glob.glob(framework + "/clr.dll")
        env.update(WINEPREFIX=bottle, WINEARCH=arch, WINEDEBUG="-all" if quiet else "-all,err+module",
                   WINEDLLOVERRIDES=f"{'' if dotnet else 'mscoree,'}mshtml=;winemenubuilder.exe=d")
        return [_wine(), *argv], env
    proton = find_proton()
    if not proton:
        raise WinError("Proton isn't installed.")
    steam = os.path.join(PROTONS, "steam")   # Proton wants to know where Steam is; this is no Steam game
    os.makedirs(steam, exist_ok=True)
    tag = "stoa-" + slug(os.path.splitext(os.path.basename(argv[0]))[0])
    env.update(STEAM_COMPAT_DATA_PATH=bottle, STEAM_COMPAT_CLIENT_INSTALL_PATH=steam, UMU_ID="umu-default",
               SteamAppId=tag, SteamGameId=tag,   # names its windows steam_app_TAG, see window_class()
               WINEDLLOVERRIDES="winemenubuilder.exe=d", WINEDEBUG="-all" if quiet else "-all,err+seh,err+module")
    env.setdefault("PROTON_USE_XALIA", "0")   # steering ordinary windows with a gamepad, for the Steam Deck
    if not vulkan_ok():
        env.setdefault("PROTON_USE_WINED3D", "1")   # older graphics card: Direct3D through OpenGL
    gamemode = shutil.which("gamemoderun") or "/usr/games/gamemoderun"
    first = [gamemode] if boost and os.path.exists(gamemode) else []
    return [*first, os.path.join(proton, "proton"), "run", *argv], env


def window_class(engine, exe):
    """What the program's windows are called, so that the taskbar finds its entry."""
    base = os.path.basename(exe)
    return "steam_app_stoa-" + slug(os.path.splitext(base)[0]) if engine == "proton" else base.lower()


def _quietly(engine, bottle, *argv, arch="win64", verb="run"):
    cmd, env = command(engine, bottle, list(argv), arch, quiet=True)
    if engine == "wine":
        for screen in ("DISPLAY", "WAYLAND_DISPLAY"):   # so that Wine doesn't put up its own "please wait" window
            env.pop(screen, None)
    if verb != "run":
        cmd[cmd.index("run")] = verb
    try:
        return subprocess.run(cmd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=300).returncode
    except subprocess.TimeoutExpired:
        return 1


def _profile(bottle):
    there = [d for n in (me(), "steamuser") if os.path.isdir(d := os.path.join(bottle, "drive_c/users", n))]
    there.sort(key=os.path.islink)   # one may be a link to the other, or to one in another bottle
    return there[0] if there else os.path.join(
        bottle, "drive_c/users", "steamuser" if bottle_engine(bottle) == "proton" else me())


def _link_folders(bottle):
    """Give a bottle the person's own Documents, Desktop and so on, so that saved files are where they look."""
    for win, real in user_folders().items():
        d = os.path.join(_profile(bottle), win)
        if os.path.islink(d) or not os.path.isdir(real):
            continue
        if os.path.isdir(d):
            if any(files for _d, _s, files in os.walk(d)):
                continue   # something is in there already
            shutil.rmtree(d)
        with contextlib.suppress(OSError):
            os.symlink(real, d)


def _unlink_folders(bottle):
    for win in user_folders():
        d = os.path.join(_profile(bottle), win)
        if os.path.islink(d):
            os.remove(d)


def link_drives(bottle):
    """Give a bottle the PC's other drives as D:, E: and so on, like Windows does. C: is its own folder, and Z: is the
    whole PC. A letter that someone set up otherwise is left alone."""
    dos, note = os.path.join(bottle, "dosdevices"), os.path.join(bottle, OUR_DRIVES)
    if not os.path.isdir(dos):
        return
    try:
        with open(note) as f:
            ours = {str(n): str(p) for n, p in json.load(f).items()}
    except (OSError, ValueError, AttributeError):
        ours = {}
    now = {}
    want = drives.drive_letters()
    for letter in sorted(set(want) | set(ours)):
        link, path = os.path.join(dos, letter + ":"), want.get(letter)
        with contextlib.suppress(OSError):
            if os.path.lexists(link):
                if not os.path.islink(link) or os.readlink(link) != ours.get(letter):
                    continue   # not from here
                if path == ours[letter]:
                    now[letter] = path
                    continue
                os.remove(link)
            if path:
                os.symlink(path, link)
                now[letter] = path
    if now != ours:
        with contextlib.suppress(OSError), open(note, "w") as f:
            json.dump(now, f)


def _remove(bottle, *names):
    for f in names:
        with contextlib.suppress(OSError):
            os.remove(os.path.join(bottle, f))


def _to_proton(bottle, convert):
    if not os.path.lexists(os.path.join(bottle, "pfx")):
        os.symlink(".", os.path.join(bottle, "pfx"))   # Proton keeps the Windows folder in "pfx"
    if convert:
        steamuser = os.path.join(bottle, "drive_c/users/steamuser")
        if not os.path.lexists(steamuser) and os.path.isdir(os.path.join(bottle, "drive_c/users", me())):
            os.symlink(me(), steamuser)   # both engines use the same profile
    _unlink_folders(bottle)   # Proton is about to make its standard folders; not in the person's own ones
    rc = _quietly("proton", bottle, "wineboot.exe")
    if rc:   # something is missing: without this file, Proton puts all of its own there again
        _remove(bottle, "creation_sync_guard")
        rc = _quietly("proton", bottle, "wineboot.exe")
    wait_ended(bottle, 60)
    if convert and not rc:
        _remove(bottle, ".update-timestamp")   # so that Proton updates the old registry
        _quietly("proton", bottle, "wineboot", "-u", verb="runinprefix")
        _quietly("proton", bottle, *_NO_DIALOG)
        wait_ended(bottle, 120)
    _link_folders(bottle)
    return rc


def _leave_proton(bottle):
    """Take out what Proton put into a bottle, except the registry; Wine fills the gaps with its own files."""
    stop(bottle)
    # These first: if this is interrupted, Proton must not take the bottle for a complete one.
    _remove(bottle, "creation_sync_guard", "version", "config_info", "pfx.lock", ".update-timestamp", MADE_WITH)
    win = os.path.join(bottle, "drive_c", "windows")
    dirs = []
    with contextlib.suppress(OSError), open(os.path.join(bottle, "tracked_files")) as f:
        for line in f:
            p = os.path.join(bottle, line.strip())
            if p.endswith(".reg") or ".." in line.split("/"):
                continue
            if os.path.islink(p) or os.path.isfile(p):
                os.remove(p)
            elif os.path.isdir(p):
                dirs.append(p)
    for d in sorted(dirs, key=len, reverse=True):
        with contextlib.suppress(OSError):
            os.rmdir(d)   # only if empty
    for sub, _dirs, files in os.walk(win):
        for f in files:
            p = os.path.join(sub, f)
            if os.path.islink(p) and os.path.isabs(os.readlink(p)):   # fonts and libraries in Proton's own folder
                os.remove(p)
    _remove(bottle, "tracked_files", "pfx")
    mine = os.path.join(bottle, "drive_c/users", me())
    if not os.path.lexists(mine) and os.path.isdir(os.path.join(bottle, "drive_c/users/steamuser")):
        os.symlink("steamuser", mine)


# Stoa has its own, plainer window for a crash.
_NO_DIALOG = ("reg", "add", r"HKCU\Software\Wine\WineDbg", "/v", "ShowCrashDialog", "/t", "REG_DWORD", "/d", "0", "/f")


def ready(bottle, engine):
    """Whether programs in a bottle can start with an engine right away."""
    if bottle_engine(bottle) != engine or os.path.exists(os.path.join(bottle, UNFINISHED)):
        return False
    if engine == "wine":
        return True
    try:
        with open(os.path.join(bottle, MADE_WITH)) as f:
            return f.read() == os.path.basename(find_proton() or "none")
    except OSError:
        return False


def prepare(bottle, engine, name, arch="win64", say=_say, progress=None):
    """Make sure a bottle exists and is set up for an engine; converts it if it was set up for the other one."""
    if engine == "proton":
        get_proton(say, progress)
    if ready(bottle, engine):
        return
    os.makedirs(os.path.dirname(bottle), exist_ok=True)
    with open(os.path.join(os.path.dirname(bottle), ".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if ready(bottle, engine):   # done by someone else meanwhile
            return
        new, have = not os.path.isdir(bottle), bottle_engine(bottle)
        shared = os.path.basename(bottle) == LOOSE[engine]
        if have and not wait_ended(bottle, 8):
            raise WinError(("Another Windows program is still running. Close that first" if shared else
                            f"{name} is still running. Close it first") + ", then try again.")
        mark = os.path.join(bottle, UNFINISHED)
        unfinished = os.path.exists(mark)
        update = have == engine and not unfinished   # it was set up with another version of Proton
        convert = not update and (bool(have) or unfinished)
        say(f"Getting {name} ready for the new version of Proton" if update else
            f"Setting up {name} for {engine.capitalize()}" if convert else f"Creating a Windows folder for {name}")
        os.makedirs(bottle, exist_ok=True)
        open(mark, "w").close()
        try:
            rc = _set_up(bottle, engine, arch, convert)
        except BaseException:   # cancelled: a new bottle goes, any other is set up again before it's next used
            stop(bottle)
            if new:
                shutil.rmtree(bottle, ignore_errors=True)
            raise
        if bottle_engine(bottle) != engine:
            raise WinError(f"The Windows folder for {name} couldn't be set up (error {rc}).")
        if new and shared:
            _share_profile(bottle, engine)
        if engine == "proton":
            with open(os.path.join(bottle, MADE_WITH), "w") as f:
                f.write(os.path.basename(find_proton()))
        os.remove(mark)


def _share_profile(bottle, engine):
    """Both bottles for programs that aren't installed have one profile, so that settings and saved games are there with
    either engine: the new one gets the other's instead of its own, which is still empty."""
    theirs = _profile(os.path.join(BOTTLES, LOOSE["wine" if engine == "proton" else "proton"]))
    mine = os.path.join(bottle, "drive_c/users", "steamuser" if engine == "proton" else me())
    if os.path.isdir(theirs) and not os.path.islink(mine):
        shutil.rmtree(mine, ignore_errors=True)
        os.symlink(theirs, mine)


def _set_up(bottle, engine, arch, convert):
    if engine == "proton":
        return _to_proton(bottle, convert)
    if convert:
        _leave_proton(bottle)
    rc = _quietly("wine", bottle, "wineboot", "-u" if convert else "-i", arch=arch)
    _quietly("wine", bottle, *_NO_DIALOG, arch=arch)
    wait_ended(bottle, 60)
    if convert:
        _link_folders(bottle)
    return rc


def set_engine(app_id, engine, say=_say, progress=None):
    """Run an installed program with the other engine from now on."""
    rec = program(app_id)
    if not rec:
        raise WinError(f"{app_id} isn't a Windows program that Stoa installed.")
    if rec.get("in_place"):   # these share a bottle, one for each engine
        bottle = os.path.join(BOTTLES, LOOSE[engine])
    else:
        bottle = rec["bottle"]
    prepare(bottle, engine, rec["name"], rec.get("arch", "win64"), say, progress)
    rec.update(engine=engine, bottle=bottle)
    if not rec.get("programs"):   # installed before Stoa made the entries itself
        remove_entries(rec)
        rec.update(shortcuts=[], launcher=None)
        if not find_programs(rec):
            rec["programs"] = [{"name": rec["name"], "exe": e, "args": [], "cwd": None, "menu": True}
                               for e in installed_exes(bottle)[:1]]
    if engine == "proton" and rec["programs"]:   # someone chose this: a game, unless it's for the sake of .NET
        rec["game"] = rec.get("game") or not describe(rec["programs"][0]["exe"], inside=False)["dotnet"]
    write_entries(app_id, rec)
    with edit_state() as st:
        st[app_id] = rec


# ------------------------------------------------------------------ shortcuts (.lnk)

def split_args(s):
    """Split a Windows command line the way Windows programs do."""
    out, cur, quoted, started, i = [], "", False, False, 0
    while i < len(s):
        c = s[i]
        if c == "\\":
            n = len(s[i:]) - len(s[i:].lstrip("\\"))
            i += n
            if i < len(s) and s[i] == '"':
                cur += "\\" * (n // 2)
                if n % 2:
                    cur += '"'
                    i += 1
            else:
                cur += "\\" * n
            started = True
            continue
        if c == '"':
            quoted, started = not quoted, True
        elif c in " \t" and not quoted:
            if started:
                out.append(cur)
            cur, started = "", False
        else:
            cur += c
            started = True
        i += 1
    return out + [cur] if started else out


def unix_path(bottle, path):
    r"""'C:\Games\X.exe' as a path on this PC, whatever its capitals; None if there's no such file."""
    m = re.match(r"([A-Za-z]):[\\/]*(.*)$", path or "")
    if not m:
        return None
    drive = m[1].lower()
    cur = os.path.join(bottle, "drive_c") if drive == "c" else "/" if drive == "z" else \
        os.path.realpath(os.path.join(bottle, "dosdevices", drive + ":"))
    for part in filter(None, re.split(r"[\\/]+", m[2])):
        nxt = os.path.join(cur, part)
        if not os.path.lexists(nxt):
            try:
                # A shortcut may only hold the name in an old code page, so letters like é don't count.
                same = [n for n in os.listdir(cur) if len(n) == len(part) and all(
                    a.lower() == b.lower() or not (a.isascii() and b.isascii()) for a, b in zip(n, part))]
            except OSError:
                return None
            if not same:
                return None
            nxt = os.path.join(cur, same[0])
        cur = nxt
    return cur


def read_lnk(path):
    """A Windows shortcut: {"target": [possible paths], "args", "cwd", "icon", "index"}. None if it isn't one."""
    try:
        with open(path, "rb") as f:
            d = f.read(1 << 20)
        if d[:4] != b"L\0\0\0":
            return None
        flags = struct.unpack_from("<I", d, 0x14)[0]
        out = {"target": [], "args": "", "cwd": "", "icon": "", "index": struct.unpack_from("<i", d, 0x38)[0]}
        pos = 0x4C
        if flags & 1:     # list of folder items
            pos += 2 + struct.unpack_from("<H", d, pos)[0]
        if flags & 2:     # link info
            size, header, what = struct.unpack_from("<III", d, pos)
            base, suffix = struct.unpack_from("<I", d, pos + 16)[0], struct.unpack_from("<I", d, pos + 24)[0]
            if what & 1:
                if header >= 0x24:
                    at = pos + struct.unpack_from("<I", d, pos + 28)[0]
                    end = at
                    while d[end:end + 2] not in (b"\0\0", b""):
                        end += 2
                    out["target"].append(d[at:end].decode("utf-16le", "replace"))
                old = d[pos + base:d.index(b"\0", pos + base)] + d[pos + suffix:d.index(b"\0", pos + suffix)]
                out["target"].append(old.decode("cp1252", "replace"))
            pos += size
        for bit, key in ((4, "name"), (8, "relative"), (16, "cwd"), (32, "args"), (64, "icon")):
            if flags & bit:
                n = struct.unpack_from("<H", d, pos)[0]
                raw = d[pos + 2:pos + 2 + (2 * n if flags & 0x80 else n)]
                pos += 2 + len(raw)
                out[key] = raw.decode("utf-16le" if flags & 0x80 else "cp1252", "replace").rstrip("\0")
        while pos + 8 <= len(d):   # extra blocks; the target may be in one of them only
            size, sig = struct.unpack_from("<II", d, pos)
            if size < 8:
                break
            if sig == 0xA0000001:
                wide = d[pos + 8 + 260:pos + 8 + 780].decode("utf-16le", "replace").split("\0")[0]
                out["target"].append(wide)
            pos += size
        return out
    except (OSError, ValueError, struct.error, IndexError):
        return None


def expand(bottle, s):
    """Fill in %USERPROFILE% and the like."""
    user = "C:\\users\\" + os.path.basename(_profile(bottle))
    known = {"userprofile": user, "appdata": user + r"\AppData\Roaming", "localappdata": user + r"\AppData\Local",
             "public": r"C:\users\Public", "programdata": r"C:\ProgramData", "programfiles": r"C:\Program Files",
             "programfiles(x86)": r"C:\Program Files (x86)", "systemroot": r"C:\windows", "windir": r"C:\windows",
             "systemdrive": "C:"}
    return re.sub(r"%([\w()]+)%", lambda m: known.get(m[1].lower(), m[0]), s)


NOT_PROGRAMS = re.compile(r"\b(un-?install(er)?|remove|read ?me|manual|help|documentation|licen[cs]e|web ?site|"
                          r"home ?page|support|release notes|what'?s new|change ?log|faq|visit|register|repair)\b", re.I)
NOT_PROGRAM_FILES = re.compile(r"^(unins\w*|uninst\w*|uninstall\w*|msiexec|notepad|explorer|iexplore|hh|winhlp32|"
                               r"rundll32|control|regedit)\.exe$", re.I)
VAGUE = re.compile(r"(play|play game|launch|launcher|start|start game|run|game|shortcut)$", re.I)


def _links(bottle):
    """[(shortcut file, "menu" or "desktop")] in a bottle's Start menu and on its Desktop."""
    c, seen, out = os.path.join(bottle, "drive_c"), set(), []
    places = [("ProgramData/Microsoft/Windows/Start Menu/**/*.lnk", "menu"),
              ("users/*/AppData/Roaming/Microsoft/Windows/Start Menu/**/*.lnk", "menu"),
              ("users/*/Desktop/*.lnk", "desktop")]
    for pattern, place in places:
        for p in sorted(glob.glob(os.path.join(glob.escape(c), pattern), recursive=True)):
            real = os.path.realpath(p)
            if real not in seen and os.path.isfile(real):
                seen.add(real)
                out.append((real, place))
    return out


def installed_exes(bottle):
    """The programs in a bottle, for installers that make no shortcuts. The likeliest one comes first."""
    c = os.path.join(bottle, "drive_c")
    skip = re.compile(r"(unins|setup|update|crash|helper|install|redist|report)", re.I)
    not_there = {"windows", "temp", "package cache", "common files", "internet explorer", "windows nt",
                 "windows media player", "steam", "microsoft"}
    found = []
    for sub, dirs, files in os.walk(c):
        dirs[:] = [d for d in dirs if d.lower() not in not_there]
        found += [os.path.join(sub, f) for f in files if f.lower().endswith(".exe") and not skip.search(f)]
    return sorted(filter(os.path.isfile, found), key=lambda p: (p.count("/"), -os.path.getsize(p)))


def find_programs(rec, since=0.0, known=()):
    """Add the programs that new shortcuts in a bottle point to. Returns how many there were.

    known: shortcuts to leave alone. Those on the person's real Desktop only count if they're newer than since;
    Stoa's own icons take their place."""
    bottle, found = rec["bottle"], 0
    root = os.path.realpath(bottle) + "/"
    programs, seen = rec.setdefault("programs", []), rec.setdefault("links", [])
    for link, place in _links(bottle):
        ours, new = link.startswith(root), os.path.getmtime(link) >= since
        key = link.removeprefix(root)
        if key in known or (not new and (key in seen or not ours)):
            continue
        lnk = read_lnk(link)
        exe = next(filter(None, (unix_path(bottle, expand(bottle, t)) for t in lnk["target"])), None) if lnk else None
        if not exe or not (ours or os.path.realpath(exe).startswith(root) or (since and new)):
            continue   # a document, a web page, or not from this bottle
        if key not in seen:
            seen.append(key)
        name = os.path.splitext(os.path.basename(link))[0].strip()
        folder = os.path.basename(os.path.dirname(link))
        if not ours:
            os.remove(link)
        if NOT_PROGRAMS.search(name) or NOT_PROGRAM_FILES.match(os.path.basename(exe)) \
                or not exe.lower().endswith((".exe", ".bat", ".cmd")):
            continue
        if VAGUE.fullmatch(name) and folder not in ("Programs", "Desktop", "Start Menu"):
            name = f"{folder} ({name})"
        args = split_args(expand(bottle, lnk["args"]))
        old = next((p for p in programs
                    if os.path.realpath(p["exe"]) == os.path.realpath(exe) and p["args"] == args), None)
        if old:
            old[place] = True
            continue
        icon = unix_path(bottle, expand(bottle, lnk["icon"]))
        programs.append({"name": name, "exe": exe, "args": args, "cwd": unix_path(bottle, expand(bottle, lnk["cwd"])),
                         place: True, "icon": [icon or exe, lnk["index"] if icon else 0]})
        found += 1
    if not any(p.get("entry") for p in programs):   # the main program first: on the Desktop, and started plainly
        programs.sort(key=lambda p: (not p.get("desktop"), bool(p["args"]), len(p["name"])))
    return found


def _started(bottle, exes):
    """Whether one of these programs is running."""
    exes = {os.path.realpath(e) for e in exes}
    for f in glob.glob("/proc/[0-9]*/cmdline"):
        with contextlib.suppress(OSError), open(f, "rb") as h:
            first = h.read(1000).split(b"\0")[0].decode("utf-8", "replace")
            if first[1:3] == ":\\" and os.path.realpath(unix_path(bottle, first) or "/") in exes:
                return True
    return False


def run_installer(engine, bottle, argv, arch="win64", log_name="installer"):
    """Run an installer to its end. Returns a Result."""
    link_drives(bottle)
    cmd, env = command(engine, bottle, argv, arch)
    os.makedirs(LOGS, exist_ok=True)
    res, start = Result(), time.monotonic()
    folder = next((os.path.dirname(a) for a in argv if a.startswith("/") and os.path.isfile(a)), None)
    with open(log_path(log_name), "wb") as f:
        res.code = subprocess.run(cmd, env=env, cwd=folder, stdin=subprocess.DEVNULL, stdout=f,
                                  stderr=subprocess.STDOUT).returncode
    # Installers often hand over to another program and end, so wait for that one too. But some start the new
    # program when they're done, and that may stay open for hours.
    while not wait_ended(bottle, 3):
        links = filter(None, (read_lnk(link) for link, _place in _links(bottle)))
        targets = [unix_path(bottle, expand(bottle, t)) for lnk in links for t in lnk["target"]]
        if _started(bottle, filter(None, targets)):
            break
    res.seconds = time.monotonic() - start
    with open(log_path(log_name), "rb") as f:
        _look_for_problems(res, f.read(LOG_LIMIT))
    return res


# ------------------------------------------------------------------ menu entries

def exec_line(args):
    """A command as a .desktop file wants it."""
    out = []
    for a in args:
        a = a.replace("%", "%%")
        out.append(a if re.fullmatch(r"[\w@+=:,./%-]+", a, re.A) else '"' + re.sub(r'(["`$\\])', r"\\\1", a) + '"')
    return " ".join(out).replace("\\", "\\\\")


def _entry_text(s):
    """A name as a .desktop file wants it."""
    return re.sub(r"[\x00-\x1f]+", " ", s).strip().replace("\\", "\\\\")


def write_entries(app_id, rec):
    """(Re)write the menu entries and Desktop icons of an installed program."""
    os.makedirs(APPS_DIR, exist_ok=True)
    for n, p in enumerate(rec.get("programs", []), 1):
        file_id = f"stoa-win-{app_id}" + (f"-{n}" if n > 1 else "")
        if "saved_icon" not in p:
            source, index = p.get("icon") or [p["exe"], 0]
            p["saved_icon"] = save_icon(source, os.path.join(ICONS, file_id), index) or \
                save_icon(p["exe"], os.path.join(ICONS, file_id)) or "wine"
        text = ("[Desktop Entry]\nType=Application\n"
                f"Name={_entry_text(p['name'])}\nComment=Windows program\n"
                f"Exec={exec_line(['fpkg', 'run', '--bottle', app_id, p['exe'], *p['args']])}\n"
                f"Icon={p['saved_icon']}\nTerminal=false\n"
                f"Categories={'Game;' if rec.get('game') else 'Wine;'}\n"
                f"StartupWMClass={window_class(rec.get('engine', 'wine'), p['exe'])}\n"
                f"X-Stoa-Package={app_id}\nX-Stoa-Windows={app_id}\n")
        targets = [p.setdefault("entry", os.path.join(APPS_DIR, file_id + ".desktop"))]
        if p.get("desktop"):
            if "desktop_icon" not in p:
                safe = re.sub(r"[/\x00-\x1f]", "-", p["name"])
                p["desktop_icon"] = os.path.join(user_folders().get("Desktop", HOME), safe + ".desktop")
                targets.append(p["desktop_icon"])
            elif os.path.exists(p["desktop_icon"]):   # not if the person has deleted it
                targets.append(p["desktop_icon"])
        for path in targets:
            with contextlib.suppress(OSError):
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path + ".new", "w") as f:
                    f.write(text)
                os.chmod(path + ".new", 0o755)
                os.replace(path + ".new", path)
    if shutil.which("update-desktop-database"):
        subprocess.run(["update-desktop-database", APPS_DIR], capture_output=True)


def old_entries(bottle):
    """Entries that Wine itself made for a bottle, before Stoa did."""
    desk = user_folders().get("Desktop", HOME)
    found = []
    for path in glob.glob(os.path.join(APPS_DIR, "wine", "**", "*.desktop"), recursive=True) + \
            glob.glob(os.path.join(glob.escape(desk), "*.desktop")):
        with contextlib.suppress(OSError), open(path, errors="ignore") as f:
            text = f.read()
            if f'WINEPREFIX="{bottle}"' in text or f"WINEPREFIX={bottle} " in text:
                found.append(path)
    return found


def remove_entries(rec):
    paths = [*rec.get("shortcuts", []), rec.get("launcher")]
    if not rec.get("in_place"):
        paths += old_entries(rec["bottle"])
    for p in rec.get("programs", []):
        paths += [p.get("entry"), p.get("desktop_icon")]
        icon = p.get("saved_icon", "")
        paths.append(icon if icon.startswith(ICONS) else None)
    for p in filter(None, paths):
        with contextlib.suppress(OSError):
            os.remove(p)


# ------------------------------------------------------------------- saved games

def _data_places(bottle):
    profile, c = _profile(bottle), os.path.join(bottle, "drive_c")
    return {"AppData": os.path.join(profile, "AppData"), "Saved Games": os.path.join(profile, "Saved Games"),
            "Public Documents": os.path.join(c, "users/Public/Documents"),
            "ProgramData": os.path.join(c, "ProgramData")}


def _keep_data(app_id, bottle):
    """Put a program's settings and saved games aside before its bottle goes. Returns how many bytes that was.
    (Documents, Pictures and so on aren't in the bottle; they're the person's own folders.)"""
    skip = {"temp", "microsoft", "cache", "package cache", "openvr"}
    kept = 0
    for name, src in _data_places(bottle).items():
        for sub, dirs, files in os.walk(src):
            rel = os.path.relpath(sub, src)
            dirs[:] = [d for d in dirs if d.lower() not in skip and os.path.join(rel, d).lower() != "local/programs"]
            for f in files:
                p = os.path.join(sub, f)
                with contextlib.suppress(OSError):
                    if os.path.islink(p) or os.path.getsize(p) > 64 << 20:   # that large, it's game data
                        continue
                    size, to = os.path.getsize(p), os.path.normpath(os.path.join(KEPT, app_id, name, rel, f))
                    os.makedirs(os.path.dirname(to), exist_ok=True)
                    os.replace(p, to)
                    kept += size
    return kept


def restore_data(app_id, bottle, say=_say):
    """Give a program that has been installed again its settings and saved games back."""
    root = os.path.join(KEPT, app_id)
    if not os.path.isdir(root):
        return
    for name, dest in _data_places(bottle).items():
        src = os.path.join(root, name)
        for sub, _dirs, files in os.walk(src):
            for f in files:
                to = os.path.normpath(os.path.join(dest, os.path.relpath(sub, src), f))
                with contextlib.suppress(OSError):
                    os.makedirs(os.path.dirname(to), exist_ok=True)
                    os.replace(os.path.join(sub, f), to)
    shutil.rmtree(root, ignore_errors=True)
    say("Its saved games and settings from last time are back")


def _made(path):
    """When a folder was made, or 0 if its drive doesn't keep that."""
    r = subprocess.run(["stat", "-c", "%W", path], capture_output=True, text=True)
    return int(r.stdout) if r.stdout.strip().isdigit() else 0


def note_folders(rec, since):
    """Remember the folders outside its bottle that an installation has made since then, such as /mnt/DATA/My Game. A
    folder that was there before, like the one of a game that a mod went into, isn't the program's to delete."""
    root, noted = os.path.realpath(rec["bottle"]) + "/", rec.setdefault("folders", [])
    tops = sorted([*drives.drive_letters().values(), HOME], key=len, reverse=True)
    for p in rec.get("programs", []):
        exe = os.path.realpath(p["exe"])
        path = next((t for t in tops if exe.startswith(t.rstrip("/") + "/")), None)
        if exe.startswith(root) or not path:
            continue
        for part in os.path.relpath(os.path.dirname(exe), path).split("/"):
            path = os.path.join(path, part)
            if part != "." and _made(path) >= int(since):
                noted += [path] if path not in noted else []
                break


def folders_elsewhere(rec):
    """Those of them that are still there, and that no other program is in."""
    others = [os.path.realpath(p["exe"]) for r in load_state().values() if r.get("bottle") != rec["bottle"]
              for p in r.get("programs") or []]
    return [d for d in rec.get("folders", []) if os.path.isdir(d) and not any(o.startswith(d + "/") for o in others)]


def uninstall(app_id, delete_data=False, say=_say, delete_files=False):
    """Remove an installed program. Its saved games and settings are kept for next time unless delete_data. What it put
    on another drive stays there unless delete_files."""
    rec = program(app_id)
    if not rec:
        raise WinError(f"{app_id} isn't a Windows program that Stoa installed.")
    bottle, away = rec["bottle"], folders_elsewhere(rec)
    if not rec.get("in_place") and os.path.isdir(bottle):
        if not wait_ended(bottle, 8):
            raise WinError(f"{rec['name']} is still running. Close it first, then try again.")
        if not delete_data and (size := _keep_data(app_id, bottle)):
            say(f"Its saved games and settings ({max(size / 1e6, 0.1):.1f} MB) are kept, in case you install it again")
        shutil.rmtree(bottle, ignore_errors=True)
    if delete_data:
        shutil.rmtree(os.path.join(KEPT, app_id), ignore_errors=True)
    for folder in away:
        if delete_files:
            say(f"Deleting {folder}")
            shutil.rmtree(folder, ignore_errors=True)
        else:
            say(f"Its files in {folder} stay there")
    remove_entries(rec)
    for old in (app_id + ".log", app_id + ".log.old"):
        with contextlib.suppress(OSError):
            os.remove(os.path.join(LOGS, old))
    with edit_state() as st:
        st.pop(app_id, None)
    return rec["name"]


# ------------------------------------------------------------------- running them

CRASH = re.compile(rb"^.*wine: Unhandled [^\n]*starting debugger[^\n]*|^Unhandled exception: [^\n]*|"
                   rb"^\[ERROR\] FATAL UNHANDLED EXCEPTION[^\n]*", re.M)
MISSING = re.compile(rb"Library (\S+) \(which is needed by [^\n]*\) not found")
NO_DOTNET = re.compile(rb"mscoree\.dll not found|mscoree\.dll \(which is needed")
LOG_LIMIT = 4 << 20


class Result:
    """How a program ended: its exit code, how long it ran, and what went wrong ("", "crash", "dotnet", "missing").
    running: something in it crashed, but the program itself is still there."""

    def __init__(self):
        self.code, self.seconds, self.problem, self.detail, self.running = 0, 0.0, "", "", False


def _look_for_problems(res, text, failed=False):
    """What the output says about a program that ended. failed: it did so with an error, or couldn't even be loaded."""
    failed = failed or res.code
    if m := CRASH.search(text):
        res.problem, res.detail = "crash", m[0].decode("utf-8", "replace").strip()
    elif failed and NO_DOTNET.search(text):
        res.problem = "dotnet"
    elif failed and (m := MISSING.search(text)):
        res.problem, res.detail = "missing", m[1].decode("latin1")


def _not_loaded(exe):
    """What Wine writes when it can't load a program, because something that it needs is missing. (Proton doesn't end
    then, as long as another program is running in the same bottle.)"""
    name = "".join("\\%04x" % ord(c) if not " " <= c <= "~" else "\\" + c if c in '"\\' else c
                   for c in os.path.basename(exe))
    return re.compile(rb'Importing dlls for L"(?:[^"\n]*\\)?' + re.escape(name.encode()) + rb'" failed[^\n]*', re.I)


def log_path(app_id):
    return os.path.join(LOGS, app_id + ".log")


def run(engine, bottle, exe, args=(), cwd=None, arch="win64", log_name="program", boost=False, on_problem=None):
    """Run a Windows program until it, and everything it started, has ended. Returns a Result.
    on_problem(result) is called as soon as something has gone wrong, at most once."""
    link_drives(bottle)
    cmd, env = command(engine, bottle, [exe, *args], arch, boost=boost)
    os.makedirs(LOGS, exist_ok=True)
    log = log_path(log_name)
    with contextlib.suppress(OSError):
        os.replace(log, log + ".old")
    if engine == "proton":
        env.setdefault("PROTON_CRASH_REPORT_DIR", LOGS)
        for old in sorted(glob.glob(os.path.join(LOGS, "*_crash.log")))[:-5]:
            with contextlib.suppress(OSError):
                os.remove(old)
    folder = cwd if cwd and os.path.isdir(cwd) else os.path.dirname(exe)
    res, start, reported, not_loaded = Result(), time.monotonic(), False, _not_loaded(exe)

    def report():
        res.seconds = res.seconds or time.monotonic() - start
        if on_problem and not reported:
            on_problem(res)

    with open(log, "wb", buffering=0) as f:
        version = os.path.basename(find_proton() or "") if engine == "proton" else "Wine"
        f.write(f"{time.strftime('%Y-%m-%d %H:%M')}  {exe}  with {version}"
                f"{' (Direct3D through OpenGL)' if env.get('PROTON_USE_WINED3D') == '1' else ''}\n\n".encode())
        p = subprocess.Popen(cmd, env=env, cwd=folder if os.path.isdir(folder) else None, stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        size, tail, crashed = 0, b"", 0.0
        while True:
            ready = select.select([p.stdout], [], [], 0.5 if crashed and not reported else None)[0]
            if crashed and not reported:   # does the whole program go, or only a part of it?
                res.running = p.poll() is None
                if not res.running or time.monotonic() - crashed > 4:
                    report()
                    reported = True
            if not ready:
                continue
            chunk = os.read(p.stdout.fileno(), 1 << 16)
            if not chunk:
                break
            if size < LOG_LIMIT:
                f.write(chunk)
                size += len(chunk)
            text = tail + chunk
            tail = text[-600:]
            if not res.problem and (m := CRASH.search(text)):
                res.problem, res.detail = "crash", m[0].decode("utf-8", "replace").strip()
                crashed = time.monotonic()
                res.seconds = crashed - start
            elif not res.problem and not_loaded.search(text):   # that's final: say so now
                _look_for_problems(res, text, True)
                if res.problem:
                    report()
                    reported = True
        res.code, res.running = p.wait(), False
    if not res.problem and res.code and time.monotonic() - start < 60:   # it never got going
        with open(log, "rb") as f:
            _look_for_problems(res, f.read(LOG_LIMIT), True)
    if res.problem:
        report()
    res.seconds = time.monotonic() - start
    return res
