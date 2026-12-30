"""The PC's drives in plain words: for the Drives window, and for the drive letters in Windows programs."""
import json
import os
import re
import subprocess

GIB = 2**30
FS_NAMES = {"ntfs": "Windows (NTFS)", "exfat": "exFAT", "vfat": "FAT32", "ext4": "Linux (ext4)", "ext3": "Linux (ext3)",
            "btrfs": "Linux (Btrfs)", "xfs": "Linux (XFS)", "iso9660": "Disc image", "udf": "Disc"}
MOUNT_TYPES = ("ntfs3", "ntfs", "fuseblk", "exfat", "vfat", "ext4", "ext3", "btrfs", "xfs")
PLACES = ("/mnt/", "/media/", "/run/media/")   # where Stoa and Files open drives
GAMES = "Games"   # the folder for games on a drive whose top level belongs to the system
SYSTEM_PART = re.compile(r"EFI|reserved|recovery|BIOS boot|swap|diagnostic", re.I)
LETTERS = "defghijklmnopqruvwxy"   # Proton uses S: and T: itself; A: and B: are for floppy discs
LETTER_FILE = os.path.join(os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share"),
                           "stoa", "drive-letters.json")


def human(n):
    for unit, size in (("TB", 1024 * GIB), ("GB", GIB), ("MB", 2**20)):
        if n >= size:
            v = n / size
            return f"{v:.1f} {unit}" if v < 10 and unit != "MB" else f"{v:.0f} {unit}"
    return f"{n // 1024} KB"


def _os_name(top):
    """The name of the system that's installed on an opened drive ("Stoa", "Windows"...), or ""."""
    try:
        with open(os.path.join(top, "etc/os-release"), errors="replace") as f:
            m = re.search(r'^NAME="?([^"\n]+)', f.read(), re.M)
        return "Stoa" if os.path.exists(os.path.join(top, "usr/share/stoa/VERSION")) else m[1] if m else "Linux"
    except OSError:
        return "Windows" if os.path.isdir(os.path.join(top, "Windows/System32")) else ""


def _volume(d, encrypted=False):
    size, mounts = int(d.get("size") or 0), [m for m in d.get("mountpoints") or [] if m]
    # The shortest is the drive itself; others are folders of it that are shown elsewhere too.
    mount = min((m for m in mounts if m.startswith("/")), key=len, default="")
    v = {"path": d.get("path"), "uuid": d.get("uuid") or "", "fs": d.get("fstype") or "", "label": d.get("label") or "",
         "bytes": size, "size": size, "mount": mount, "used": None, "free": None, "encrypted": encrypted, "readonly": bool(d.get("ro")),
         "os": "", "letter": "", "system": False}
    if mount:
        try:
            st = os.statvfs(mount)
            v.update(size=st.f_blocks * st.f_frsize, free=st.f_bavail * st.f_frsize,
                     used=(st.f_blocks - st.f_bfree) * st.f_frsize)
        except OSError:
            pass
        v["os"] = "Stoa" if mount == "/" else _os_name(mount)
    v["system"] = bool("[SWAP]" in mounts or mount in ("/boot", "/boot/efi") or v["fs"] == "swap"
                       or SYSTEM_PART.search(d.get("parttypename") or "")
                       or (size < 2 * GIB and v["label"] in ("boot", "EFI", "ESP")))
    return v


def _volumes(d, encrypted=False):
    """The volumes on a drive or partition, with those inside encrypted ones in their place."""
    children = d.get("children") or []
    if d.get("fstype") == "crypto_LUKS":
        inside = [v for c in children for v in _volumes(c, True)]
        return inside or [{**_volume(d, True), "locked": True}]
    if children:
        return [v for c in children for v in _volumes(c, encrypted)]
    return [_volume(d, encrypted)] if d.get("fstype") or d.get("type") == "part" else []


def _health():
    """{"/dev/sda": {"failing": False, "temperature": 34, "hours": 12000}}, as far as the drives report it."""
    try:
        import gi
        gi.require_version("Gio", "2.0")
        from gi.repository import Gio, GLib
        bus = Gio.bus_get_sync(Gio.BusType.SYSTEM)
        objects = bus.call_sync("org.freedesktop.UDisks2", "/org/freedesktop/UDisks2",
                                "org.freedesktop.DBus.ObjectManager", "GetManagedObjects", None,
                                GLib.VariantType("(a{oa{sa{sv}}})"), Gio.DBusCallFlags.NONE, 4000).unpack()[0]
    except Exception:  # noqa: BLE001 - no udisks here: everything else still works
        return {}
    facts = {}
    for path, ifaces in objects.items():
        ata, nvme = (ifaces.get("org.freedesktop.UDisks2." + n) for n in ("Drive.Ata", "NVMe.Controller"))
        f = {}
        if ata and ata.get("SmartEnabled") and ata.get("SmartUpdated"):
            f = {"failing": bool(ata.get("SmartFailing")), "temperature": ata.get("SmartTemperature") or 0,
                 "hours": (ata.get("SmartPowerOnSeconds") or 0) // 3600, "bad": ata.get("SmartNumBadSectors") or 0}
        elif nvme and nvme.get("SmartUpdated"):
            f = {"failing": bool(nvme.get("SmartCriticalWarning")), "temperature": nvme.get("SmartTemperature") or 0,
                 "hours": nvme.get("SmartPowerOnHours") or 0, "bad": 0}
        if f:
            f["temperature"] = round(f["temperature"] - 273.15) if f["temperature"] > 273 else None
            facts[path] = f
    out = {}
    for ifaces in objects.values():
        block = ifaces.get("org.freedesktop.UDisks2.Block")
        if block and block.get("Drive") in facts and "org.freedesktop.UDisks2.Partition" not in ifaces:
            out[bytes(block["Device"]).rstrip(b"\0").decode()] = facts[block["Drive"]]
    return out


def drives():
    """Every drive in the PC, with what's on it."""
    r = subprocess.run(["lsblk", "-J", "-b", "-o", "NAME,PATH,TYPE,SIZE,FSTYPE,LABEL,UUID,MOUNTPOINTS,PARTTYPENAME,"
                        "MODEL,ROTA,RM,HOTPLUG,TRAN,RO"], capture_output=True, text=True)
    try:
        devices = json.loads(r.stdout).get("blockdevices") or []
    except ValueError:
        devices = []
    health, letters, out = _health(), {p: n for n, p in drive_letters().items()}, []
    for d in devices:
        size = int(d.get("size") or 0)
        if d.get("type") != "disk" or size < 2**24 or re.match(r"(zram|ram|loop|fd|nbd)", d.get("name") or ""):
            continue
        usb = d.get("tran") == "usb"
        volumes = _volumes(d)
        for v in volumes:
            place = v["mount"] and place_for_programs(v["mount"])
            v["letter"] = "C" if v["mount"] == "/" else letters.get(place, "").upper() if place else ""
        unused = size - sum(int(c.get("size") or 0) for c in d.get("children") or []) if d.get("children") else 0
        out.append({"path": d.get("path"), "name": re.sub(r"\s+", " ", d.get("model") or "").strip() or
                    ("USB drive" if usb else "Drive"), "size": size, "usb": usb,
                    "removable": bool(d.get("rm") or d.get("hotplug")) and (usb or bool(d.get("rm"))),
                    "kind": "USB drive" if usb else "NVMe SSD" if (d.get("name") or "").startswith("nvme") else
                    "Hard disk" if d.get("rota") else "SSD",
                    "volumes": volumes, "unused": unused if unused > GIB else 0,
                    "blank": not d.get("children") and not d.get("fstype"), "health": health.get(d.get("path")) or {}})
    # The one that Stoa runs from comes first, then the others that are always there.
    return sorted(out, key=lambda d: (not any(v["mount"] == "/" for v in d["volumes"]), d["usb"], d["path"]))


# ------------------------------------------------------------------ drive letters

def place_for_programs(mount):
    """Where the person can put programs on an opened drive: its top level, or the Games folder on it. None: nowhere."""
    for place in (mount, os.path.join(mount, GAMES)):
        if os.path.isdir(place) and os.access(place, os.W_OK | os.X_OK):
            return place
    return None


def _opened():
    """[(uuid, where it's open)] of the drives besides Stoa's own, in a steady order."""
    ids = {}
    try:
        for n in os.listdir("/dev/disk/by-uuid"):
            ids[os.path.realpath(os.path.join("/dev/disk/by-uuid", n))] = n
        with open("/proc/self/mountinfo") as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    found = {}
    for line in lines:
        left, _sep, right = line.partition(" - ")
        root, mount = left.split()[3:5]
        kind, source = right.split()[:2]
        mount = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), mount)
        mount = mount.encode("latin-1", "replace").decode("utf-8", "replace") if not mount.isascii() else mount
        uuid = ids.get(os.path.realpath(source))
        if uuid and root == "/" and kind in MOUNT_TYPES and mount.startswith(PLACES) and \
                (uuid not in found or mount.startswith("/mnt/")):  # open twice: its lasting place counts
            found[uuid] = mount
    return sorted(found.items(), key=lambda x: (not x[1].startswith("/mnt/"), x[1]))


def _known_letters():
    try:
        with open(LETTER_FILE) as f:
            return {u: n for u, n in json.load(f).items() if isinstance(n, str) and n in LETTERS and len(n) == 1}
    except (OSError, ValueError, AttributeError):
        return {}


def _keep_letters(known):
    try:
        os.makedirs(os.path.dirname(LETTER_FILE), exist_ok=True)
        with open(LETTER_FILE + ".new", "w") as f:
            json.dump(known, f, indent=1)
        os.replace(LETTER_FILE + ".new", LETTER_FILE)
    except OSError:
        pass


def forget_letter(uuid):
    """This drive is gone for good (it was erased): its letter is free again."""
    known = _known_letters()
    if known.pop(uuid, None):
        _keep_letters(known)


def drive_letters():
    """{"d": "/mnt/DATA", ...}: the letters that Windows programs find the PC's other drives at. A drive keeps its letter,
    also while it's not plugged in."""
    known = _known_letters()
    out, before = {}, dict(known)
    for uuid, mount in _opened():
        try:
            st = os.statvfs(mount)
        except OSError:
            continue
        place = place_for_programs(mount) if st.f_blocks * st.f_frsize >= GIB else None
        if not place:
            continue
        if uuid not in known:
            free = [n for n in LETTERS if n not in known.values()]
            if not free:
                continue
            known[uuid] = free[0]
        out[known[uuid]] = place
    if known != before:
        _keep_letters(known)
    return out


def letter_name(place):
    """What a drive with a letter is called: "DATA" for /mnt/DATA and for /mnt/DATA/Games."""
    return os.path.basename(os.path.dirname(place) if os.path.basename(place) == GAMES else place)


def room_note(home):
    """Where a Windows installer finds more room: a sentence for its window, or "" if there's only one drive."""
    others = []
    for letter, place in sorted(drive_letters().items()):
        try:
            st = os.statvfs(place)
            others.append(f"{letter.upper()}: is {letter_name(place)}, with {human(st.f_bavail * st.f_frsize)} free")
        except OSError:
            continue
    if not others:
        return ""
    st = os.statvfs(home)
    return (f"C: is on the drive that Stoa runs from, which has {human(st.f_bavail * st.f_frsize)} free. If it needs more, "
            f"press Browse in the installer and choose another letter: {'; '.join(others)}.")
