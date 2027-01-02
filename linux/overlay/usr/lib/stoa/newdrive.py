"""A drive that Stoa starts from by itself. Everything here runs as root.

move-system copies an installed Stoa onto one, and whole-pc puts a backup of a whole PC onto one:

    with NewDrive(disk, password) as new:     erases the drive, makes its parts and opens them at new.root
        ...put Stoa's files in new.root...
        new.finish(was)                       makes those files start from this drive

Its parts are the ones that the installer makes: start-up in old (BIOS) and new (UEFI) PCs, /boot, and Stoa itself. With
a password, Stoa's own part is encrypted (LUKS2); /boot isn't, because that's where the password is asked for.
"""
import contextlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time

from drives import human

GIB = 2**30
ENV = dict(os.environ, PATH="/usr/sbin:/usr/bin:/sbin:/bin", LC_ALL="C.UTF-8")
EFI_SIZE, BOOT_SIZE = 512 * 2**20, GIB
SPARE = 2 * GIB              # what a drive needs besides Stoa's files
LINUX_PART = "0FC63DAF-8483-4772-8E79-3D69D8477DE4"
LUKS_PART = "CA7D7CCB-63ED-4C53-861C-1742536059CC"
TESTING = bool(os.environ.get("STOA_MOVE_TEST"))   # loop devices then stand in for drives
CRYPT_HOOK = "usr/share/initramfs-tools/hooks/cryptroot"


class Stopped(Exception):
    """The window that started this doesn't want it any more."""


class Window:
    """The window that started a helper can't send it a signal, because the helper runs as root. It closes the helper's input
    instead, and that also happens when the window itself is gone."""

    def __init__(self):
        self.gone, self.p = threading.Event(), None

    def listen(self):
        def wait():
            with contextlib.suppress(OSError):
                while os.read(0, 4096):
                    pass
            self.gone.set()
            self._stop()
        threading.Thread(target=wait, daemon=True).start()

    def _stop(self):
        p = self.p
        if p:
            with contextlib.suppress(ProcessLookupError):
                p.send_signal(signal.SIGINT)   # so it can tidy up

    @contextlib.contextmanager
    def watches(self, p):
        """p is stopped as well, and then Stopped is raised."""
        self.p = p
        if self.gone.is_set():
            self._stop()
        try:
            yield
        finally:
            self.p = None
        if self.gone.is_set():
            raise Stopped


window = Window()


class Trouble(Exception):
    """What went wrong, for the person to read."""


def out(**kw):
    """One line for the window that started this."""
    print(json.dumps(kw), flush=True)


def run(*cmd, check=True, **kw):
    r = subprocess.run(cmd, capture_output=True, text=True, env=ENV, **kw)
    if check and r.returncode:
        raise Trouble(f"{' '.join(cmd[:3])}: {(r.stderr or r.stdout).strip()[-400:]}")
    return r.stdout


# ---------------------------------------------------------------- what's in this PC

def lsblk():
    devs = json.loads(run("lsblk", "-J", "-b", "-o", "NAME,PATH,TYPE,SIZE,FSTYPE,LABEL,UUID,PARTUUID,MOUNTPOINTS,MODEL,ROTA,TRAN,RM,"
                          "PKNAME,FSUSED")).get("blockdevices", [])
    for d, _ in walk(devs):
        d["mountpoint"] = min((m for m in d.get("mountpoints") or [] if m), key=len, default=None)   # folders of it come after it
        # lsblk relies on udev's records; ask the drive directly where those are missing
        if d.get("type") in ("part", "crypt") and not d.get("fstype"):
            r = run("blkid", "-p", "-s", "TYPE", "-s", "LABEL", "-s", "UUID", "-o", "export", d["path"], check=False)
            kv = dict(ln.split("=", 1) for ln in r.splitlines() if "=" in ln)
            d["fstype"], d["label"], d["uuid"] = (d.get(k) or kv.get(n) for k, n in (("fstype", "TYPE"), ("label", "LABEL"), ("uuid", "UUID")))
    return devs


def is_disk(d):
    return d.get("type") == "disk" or d.get("type") == "loop" and TESTING


def walk(devs, parent=None):
    """Every device with the drive it's on."""
    for d in devs:
        yield d, parent
        yield from walk(d.get("children") or [], d if is_disk(d) else parent)


def disk_of(path):
    """The drive that a partition (or what's unlocked from one) is on."""
    real = os.path.realpath(path)
    for d, parent in walk(lsblk()):
        if d.get("path") and os.path.realpath(d["path"]) == real:
            return parent["path"] if parent else d["path"]
    return None


def mounted_source(path):
    r = subprocess.run(["findmnt", "-n", "-o", "SOURCE", "--target", path], capture_output=True, text=True, env=ENV)
    return r.stdout.strip().split("[")[0] or None


def protected_disks():
    """Drives that must never be erased: the USB stick that Stoa is running from, and the running system."""
    found = set()
    for mp in ("/", "/cdrom", "/run/live/medium", "/isodevice"):
        if os.path.ismount(mp) or mp == "/":
            src = mounted_source(mp)
            if src and src.startswith("/dev/"):
                d = disk_of(src)
                if d:
                    found.add(d)
    return found


def disks():
    """The PC's drives, and what would be lost on them."""
    protected, found = protected_disks(), []
    for d in lsblk():
        skip = r"/dev/(zram|sr|ram)" if TESTING else r"/dev/(loop|zram|sr|ram|fd)"
        if not is_disk(d) or re.match(skip, d.get("path", "")) or not int(d.get("size") or 0):
            continue
        contents = [{"name": c["path"], "fstype": c.get("fstype") or "", "label": c.get("label") or "",
                     "size": int(c.get("size") or 0), "used": int(c["fsused"]) if c.get("fsused") else None,
                     "mounted": c.get("mountpoint")}
                    for c, _ in walk(d.get("children") or []) if c.get("type") in ("part", "crypt", "lvm")]
        if d.get("fstype"):   # no partitions, but something is on it
            contents.append({"name": d["path"], "fstype": d["fstype"], "label": d.get("label") or "", "size": int(d["size"]),
                             "used": int(d["fsused"]) if d.get("fsused") else None, "mounted": d.get("mountpoint")})
        found.append({"path": d["path"], "model": (d.get("model") or "").strip(), "size": int(d["size"]),
                      "kind": "NVMe SSD" if d.get("tran") == "nvme" else "USB drive" if d.get("tran") == "usb"
                      else "HDD" if d.get("rota") in (True, "1", 1) else "SSD",
                      "contents": contents, "protected": d["path"] in protected})
    return found


def is_uefi():
    return os.path.isdir("/sys/firmware/efi") or bool(os.environ.get("STOA_MOVE_TEST_UEFI"))


def resolve(spec):
    """UUID=…, PARTUUID=…, LABEL=… or /dev/… as the device it is now, or None."""
    if spec.startswith("/dev/"):
        return os.path.realpath(spec) if os.path.exists(spec) else None
    m = re.match(r"(UUID|PARTUUID|LABEL)=\"?([^\"]+)\"?$", spec)
    if not m:
        return None
    return run("blkid", "-t", f"{m[1]}={m[2]}", "-o", "device", check=False).split("\n")[0].strip() or None


def table(path):
    """The lines of an fstab or crypttab: [(its fields, or None for a comment, the line)]"""
    try:
        with open(path) as f:
            return [(line.split("#", 1)[0].split() or None, line) for line in f]
    except OSError:
        return []


def keyboard(root="/"):
    """The keyboard layout of a Stoa, which also counts for the password that it asks for when it starts."""
    try:
        with open(os.path.join(root, "etc/default/keyboard")) as f:
            return {k.lower(): v for k, v in re.findall(r'^XKB(LAYOUT|VARIANT|OPTIONS)="?([^"\n]*)', f.read(), re.M)}
    except OSError:
        return {}


@contextlib.contextmanager
def mounted(dev, *options):
    """Open a device in a folder of its own."""
    where = tempfile.mkdtemp(prefix="stoa-drive-")
    try:
        run("mount", *options, dev, where)
        try:
            yield where
        finally:
            run("umount", "-R", where, check=False)
    finally:
        with contextlib.suppress(OSError):
            os.rmdir(where)


# ---------------------------------------------------------------- the new drive

def part_path(disk, n):
    return f"{disk}p{n}" if re.search(r"\d$", disk) else f"{disk}{n}"


def wait_for(path, seconds=15):
    end = time.time() + seconds
    while time.time() < end and not os.path.exists(path):
        run("udevadm", "settle", "--timeout=3", check=False)
        time.sleep(0.3)
    return os.path.exists(path)


def _is_open(dev):
    with open("/proc/self/mountinfo") as f:
        return any(os.path.realpath(ln.split(" - ")[1].split()[1]) == os.path.realpath(dev) for ln in f)


def uuid_of(dev):
    return run("blkid", "-p", "-s", "UUID", "-o", "value", dev).strip()


def named_by_uuid(uuid, dev):
    """The start-up menu names a drive by its ID only if it's in this folder, which can take udev a moment (or else it
    writes down something like /dev/sdb4, which can change)."""
    link = f"/dev/disk/by-uuid/{uuid}"
    if not os.path.exists(link):
        os.makedirs("/dev/disk/by-uuid", exist_ok=True)
        with contextlib.suppress(OSError):
            os.symlink(os.path.relpath(os.path.realpath(dev), "/dev/disk/by-uuid"), link)


def room_needed(files):
    """How big a drive must be for this many bytes of files. ext4 keeps 5% for itself, and a little more goes to its tables."""
    return int(files * 1.07) + EFI_SIZE + BOOT_SIZE + SPARE


def check(path, files=0):
    """The drive at this path as disks() has it. Raises Trouble if it can't be used."""
    disk = next((d for d in disks() if d["path"] == os.path.realpath(path)), None)
    if not disk:
        raise Trouble(f"{path} isn't a drive in this PC.")
    if disk["protected"]:
        raise Trouble("That's the drive that Stoa is running from right now. Pick another one.")
    if disk["size"] < room_needed(files):
        raise Trouble(f"That drive is too small: Stoa needs {human(room_needed(files))}, and it has {human(disk['size'])}.")
    return disk


class NewDrive:
    def __init__(self, path, password=None, recovery=None):
        """password: encrypt it with this one. recovery: a second, long one that opens it too."""
        self.path, self.password, self.recovery = path, password, recovery
        self.root = self.luks = None
        self.was_luks = False     # was it on an encrypted drive before?
        self.undo = []

    def __enter__(self):
        try:
            self._make()
        except BaseException:
            self.__exit__()
            raise
        return self

    def __exit__(self, *_):
        while self.undo:
            self.undo.pop()()

    def _mount(self, dev, where, *options):
        os.makedirs(where, exist_ok=True)
        run("mount", *options, dev, where)
        self.undo.append(lambda: self._umount(where))

    @staticmethod
    def _umount(where):
        for _ in range(20):
            if subprocess.run(["umount", where], capture_output=True, env=ENV).returncode == 0 or not os.path.ismount(where):
                return
            time.sleep(0.5)
        run("umount", "-l", where, check=False)

    def _make(self):
        if self.password is not None and not os.path.exists("/sbin/cryptsetup"):
            raise Trouble("This Stoa can't encrypt drives: its part for that is missing.")
        t = self.path
        here = [d for d, parent in walk(lsblk()) if d["path"] == t or parent and parent["path"] == t]
        here.reverse()   # what's unlocked from a part comes before the part itself
        for d in here:
            if d.get("mountpoint") == "[SWAP]":
                run("swapoff", d["path"], check=False)
            elif d.get("mountpoint") and run("umount", "-A", d["path"], check=False) == "" and _is_open(d["path"]):
                raise Trouble("Something on that drive is open. Close the windows that show it, and try again.")
        out(erasing=True)   # from here on, what was on it is gone
        for d in here:
            if d.get("type") == "crypt":
                run("cryptsetup", "close", d["path"], check=False)
            else:
                run("wipefs", "-a", d["path"], check=False)
        run("wipefs", "-a", t)
        run("sgdisk", "--zap-all", t, check=False)
        run("sgdisk", "-n", "1:1M:+1M", "-t", "1:EF02", "-c", "1:BIOS boot",
            "-n", f"2:0:+{EFI_SIZE >> 20}M", "-t", "2:EF00", "-c", "2:EFI system",
            "-n", f"3:0:+{BOOT_SIZE >> 20}M", "-t", f"3:{LINUX_PART}", "-c", "3:boot",
            "-n", "4:0:0", "-t", f"4:{LUKS_PART if self.password is not None else LINUX_PART}", "-c", "4:stoa", t)
        for cmd in (["partprobe", t], ["partx", "-u", t], ["partx", "-a", t]):   # tell the system about the new parts
            with contextlib.suppress(OSError):
                subprocess.run(cmd, capture_output=True, env=ENV)
        self.efi, self.boot, whole = (part_path(t, n) for n in (2, 3, 4))
        if not all(map(wait_for, (self.efi, self.boot, whole))):
            raise Trouble("The new drive's parts didn't turn up. Restart from the USB stick and try again.")
        run("mkfs.vfat", "-F", "32", "-n", "STOA-EFI", self.efi)
        run("mkfs.ext4", "-F", "-q", "-L", "boot", self.boot)
        self.dev = whole
        if self.password is not None:
            self._encrypt(whole)
        run("mkfs.ext4", "-F", "-q", "-L", "stoa", self.dev)
        run("udevadm", "settle", "--timeout=10", check=False)
        self.uuid, self.boot_uuid, self.efi_uuid = map(uuid_of, (self.dev, self.boot, self.efi))
        for uuid, dev in ((self.uuid, self.dev), (self.boot_uuid, self.boot), (self.efi_uuid, self.efi), (self.luks, whole)):
            if uuid:
                named_by_uuid(uuid, dev)
        self.root = tempfile.mkdtemp(prefix="stoa-drive-")
        self.undo.append(lambda: os.rmdir(self.root))
        self._mount(self.dev, self.root)
        self._mount(self.boot, os.path.join(self.root, "boot"))

    def _encrypt(self, part):
        run("modprobe", "dm-crypt", check=False)
        run("cryptsetup", "luksFormat", "-q", "--type", "luks2", "--key-file", "-", part, input=self.password)
        if self.recovery:
            add_recovery(part, self.password, self.recovery)
        self.luks = run("cryptsetup", "luksUUID", part).strip()
        self.name = name_for(self.luks)
        run("cryptsetup", "open", "--type", "luks2", "--allow-discards", "--key-file", "-", part, self.name, input=self.password)
        self.undo.append(lambda: run("cryptsetup", "close", self.name, check=False))
        self.dev = f"/dev/mapper/{self.name}"

    # ------------------------------------------------------------ making it start

    def chroot(self, *cmd, check=True):
        return run("chroot", self.root, *cmd, check=check)

    def finish(self, was, say=lambda percent, step: None):
        """Make the Stoa in self.root start from this drive. was: what belonged to its old one, as
        {"devices": paths, "ids": UUIDs and mapper names, "places": mount points, "swap": [(file, size)]}"""
        say(0, "Setting up the new drive to start Stoa")
        self._swap(was.get("swap") or ())
        self._tables(was)
        uefi = is_uefi()
        try:
            self._mount(self.efi, os.path.join(self.root, "boot/efi"))
        except Trouble:
            if uefi:   # an old PC doesn't need it to start; it's only there for later
                raise
        for d in ("dev", "dev/pts", "proc", "sys", "run"):
            self._mount("/" + d, os.path.join(self.root, d), "--bind")
        efivars = "sys/firmware/efi/efivars"
        if os.path.isdir("/" + efivars):
            with contextlib.suppress(Trouble):
                self._mount("efivarfs", os.path.join(self.root, efivars), "-t", "efivarfs")
        note = self._boot_loader(uefi)
        self._start_files(say, 30, 85)
        say(85, "Making the start-up menu")
        self.chroot("update-grub")
        say(95, "Writing everything to the drive")
        run("sync")
        return {"uefi": uefi, "note": note}

    def _start_files(self, say, start, end):
        """The start-up file (initrd) of each kernel, for this drive. If one can't be made, the kernel's own one still does, which
        came along with everything else, unless an encrypted drive has to be opened with it."""
        boot = os.path.join(self.root, "boot")
        kernels = sorted(n.partition("-")[2] for n in os.listdir(boot) if n.startswith("vmlinuz-"))
        kernels = [k for k in kernels if os.path.isdir(os.path.join(self.root, "lib/modules", k))]
        if not kernels:
            raise Trouble("There's no kernel in it that could start the PC.")
        self.chroot("ldconfig", check=False)    # the list of libraries, which goes wrong if it names one that isn't there
        for i, k in enumerate(kernels):
            say(round(start + (end - start) * i / len(kernels)), "Making the start-up files")
            there = os.path.exists(f"{boot}/initrd.img-{k}")
            try:
                self.chroot("update-initramfs", "-u" if there else "-c", "-k", k)
            except Trouble as wrong:
                print(f"start-up file for {k}: {wrong}", file=sys.stderr)
                if there and not self.luks and not self.was_luks:
                    continue
                why = [line for line in str(wrong).splitlines() if line.startswith("E: ")] or str(wrong).splitlines()
                raise Trouble(f"The start-up file for Linux {k} couldn't be made ({why[-1].strip()}). " + (
                    "An encrypted drive can't start without it. Do it again without encryption: that works without this step, and "
                    "you can encrypt the drive later." if self.luks and not self.was_luks else "")) from wrong

    def _swap(self, files):
        """A swap file is made again rather than copied: what's in it is worth nothing."""
        for path, size in files:
            new = os.path.join(self.root, path.lstrip("/"))
            os.makedirs(os.path.dirname(new), exist_ok=True)
            with contextlib.suppress(OSError):
                os.remove(new)
            if subprocess.run(["fallocate", "-l", str(size), new], capture_output=True, env=ENV).returncode == 0:
                os.chmod(new, 0o600)
                run("mkswap", new, check=False)

    def _tables(self, was):
        devices, ids = set(was.get("devices") or ()), set(was.get("ids") or ())
        places = {"/", "/boot", "/boot/efi", *(was.get("places") or ())}
        today = time.strftime("%Y-%m-%d")

        def old(spec):
            name = re.sub(r'^(UUID|PARTUUID|LABEL)=|"', "", spec)
            return name in ids or os.path.basename(name) in ids or resolve(spec) in devices

        # fstab: what's open where
        root = f"/dev/mapper/{self.name}" if self.luks else f"UUID={self.uuid}"
        new = [f"# Stoa was put on this drive on {today}.\n",
               f"{root}  /          ext4  defaults,noatime  0 1\n",
               f"UUID={self.boot_uuid}  /boot      ext4  defaults,noatime  0 2\n",
               f"UUID={self.efi_uuid}  /boot/efi  vfat  umask=0077  0 1\n"]
        swap = {p for p, _size in was.get("swap") or ()}
        for f, line in table(os.path.join(self.root, "etc/fstab")):
            if f and len(f) >= 3 and f[0] not in swap:
                options = f[3] if len(f) > 3 else "defaults"
                if f[1] in places or old(f[0]):
                    line = "# (the drive that Stoa was on before) " + line
                elif re.match(r"/dev/|(UUID|PARTUUID|LABEL)=", f[0]) and not resolve(f[0]) and \
                        not {"nofail", "noauto"} & set(options.split(",")):
                    # A drive that isn't there now mustn't stop Stoa from starting.
                    line = "  ".join([*f[:3], options + ",nofail", *f[4:]]) + "\n"
            new.append(line if line.endswith("\n") else line + "\n")
        self._write("etc/fstab", "".join(new))

        # crypttab: what has to be unlocked at the start
        kept, lines = False, []
        for f, line in table(os.path.join(self.root, "etc/crypttab")):
            if f and len(f) >= 2:
                mine = f[0] in ids or old(f[1])
                self.was_luks = self.was_luks or mine
                if mine or not resolve(f[1]):
                    line = "# (not in this PC now) " + line
            kept = kept or bool(f) and not line.startswith("#")
            lines.append(line if line.endswith("\n") else line + "\n")
        if self.luks:
            lines.append(f"{self.name}  UUID={self.luks}  none  luks,discard,initramfs\n")
        if lines:
            self._write("etc/crypttab", "".join(lines))
        hook = os.path.join(self.root, "etc/cryptsetup-initramfs/conf-hook")
        if self.luks:
            if not os.path.exists(os.path.join(self.root, CRYPT_HOOK)):
                raise Trouble("This Stoa can't start from an encrypted drive yet. Put it there without encryption first, and "
                              "install the latest update.")
            self._write("etc/cryptsetup-initramfs/conf-hook", "CRYPTSETUP=y\n")
        elif os.path.exists(hook) and not kept:
            self._write("etc/cryptsetup-initramfs/conf-hook", "")
        for gone in ("etc/stoa/tpm-unlock", "crypto_keyfile.bin", "var/lib/stoa/encrypt.json"):   # of the old drive's encryption
            with contextlib.suppress(OSError):
                os.remove(os.path.join(self.root, gone))
        for gone in ("etc/stoa/encrypt", "boot/stoa-encrypt"):
            shutil.rmtree(os.path.join(self.root, gone), ignore_errors=True)
        if os.path.exists(os.path.join(self.root, "etc/initramfs-tools/conf.d/resume")):
            self._write("etc/initramfs-tools/conf.d/resume", "RESUME=none\n")

    def _write(self, rel, text):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def _boot_loader(self, uefi):
        """GRUB for the kind of start-up that this PC has, and for the other kind where that's possible."""
        def grub(*args):
            r = subprocess.run(["chroot", self.root, "grub-install", *args], capture_output=True, text=True, env=ENV)
            return None if r.returncode == 0 else r.stderr.strip()[-300:]
        note = None
        efi = ("--target=x86_64-efi", "--efi-directory=/boot/efi", "--bootloader-id=stoa")
        if uefi:
            # An entry in the PC's own start-up list, and the place where every PC looks when it has forgotten that entry.
            named, plain = grub(*efi, "--recheck"), grub(*efi, "--removable", "--no-nvram")
            if named and plain:
                raise Trouble("Couldn't make the new drive start: " + named)
            note = "nvram" if named else None
        elif os.path.ismount(os.path.join(self.root, "boot/efi")):
            grub(*efi, "--removable", "--no-nvram")   # so that it also starts in a newer PC
        if os.path.isdir(os.path.join(self.root, "usr/lib/grub/i386-pc")):
            wrong = grub("--target=i386-pc", self.path)
            if wrong and not uefi:
                raise Trouble("Couldn't make the new drive start: " + wrong)
        elif not uefi:
            raise Trouble("This PC starts the old way (BIOS), and the Stoa that was put on the drive can't.")
        return note


# ---------------------------------------------------------------- passwords of encrypted drives

def name_for(luks):
    """What an encrypted Stoa is called once it's open: /dev/mapper/Stoa, unless something else has that name just now."""
    return f"luks-{luks}" if os.path.exists("/dev/mapper/Stoa") else "Stoa"


RECOVERY = "stoa-recovery"               # a note in an encrypted drive's header: which key slots are the recovery key's


def add_key(dev, password, new, quick=True):
    """Let another password open an encrypted drive. 'quick' is for a long random one, which needn't be slow to check."""
    options = ("--pbkdf", "pbkdf2", "--pbkdf-force-iterations", "1000") if quick else ()
    pipes = []
    try:
        for secret in (password, new):
            r, w = os.pipe()
            pipes.append(r)
            os.write(w, secret.encode())
            os.close(w)
        run("cryptsetup", "luksAddKey", "-q", *options, "--key-file", f"/dev/fd/{pipes[0]}", dev, f"/dev/fd/{pipes[1]}",
            pass_fds=pipes)
    finally:
        for r in pipes:
            os.close(r)


def header(dev):
    """What's written in an encrypted drive's header (nothing secret)."""
    return json.loads(run("cryptsetup", "luksDump", "--dump-json-metadata", dev))


def add_recovery(dev, password, keys):
    """Let a recovery key open the drive, in each of the ways it can be typed, and note which key slots that are."""
    before = set(header(dev)["keyslots"])
    for key in keys:
        add_key(dev, password, key)
    note = {"type": RECOVERY, "keyslots": sorted(set(header(dev)["keyslots"]) - before)}
    run("cryptsetup", "token", "import", "--json-file", "-", dev, input=json.dumps(note))
