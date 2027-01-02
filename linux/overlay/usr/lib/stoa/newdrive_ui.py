"""Parts of windows: choosing the drive that Stoa goes on, and encrypting a drive with a password and a recovery key.

For Move Stoa to another drive, Backup (putting a whole PC back) and Stoa Protect (encrypting this PC).
"""
import contextlib
import json
import os
import secrets
import subprocess
import threading

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

import newdrive  # noqa: E402
import stoa_ui as ui  # noqa: E402
from drives import human  # noqa: E402

V, H = Gtk.Orientation.VERTICAL, Gtk.Orientation.HORIZONTAL
KINDS = {"HDD": "hard disk"}
SHORTEST = 8


def label(text, *classes, **options):
    return ui.css(Gtk.Label(label=text, xalign=0, **options), *classes)


def words(text, *classes, **options):
    return label(text, *classes, wrap=True, max_width_chars=70, **options)


def into_view(widget):
    """Scroll until all of a widget that just grew can be seen."""
    def scroll():
        port = widget.get_ancestor(Gtk.Viewport)
        if port and widget.get_mapped():
            _x, y = widget.translate_coordinates(port.get_child(), 0, 0)
            port.get_vadjustment().clamp_page(y, y + widget.get_allocated_height())
    GLib.timeout_add(60, lambda: scroll() and False)   # once it has its new size


def name_of(disk):
    return disk["model"] or disk["path"]


def what_is_on(disk):
    """What someone loses with a drive, as far as it can be seen: ["DATA (ntfs, 690 GB of files)", ...]"""
    def what(c):
        if "luks" in c["fstype"].lower():
            return f"{c['label'] or 'something encrypted'} ({human(c['size'])})"
        return f"{c['label'] or c['name']} ({', '.join(filter(None, (c['fstype'] or 'unknown', c.get('used') and human(c['used']) + ' of files')))})"
    return [what(c) for c in disk["contents"] if c["size"] > 2**27 and "luks" not in c["fstype"].lower() or c["size"] > 2**30]


class DriveChooser(Gtk.Box):
    """The PC's drives, to choose one that's erased. chosen: the drive as newdrive.disks() has it, or None."""

    def __init__(self, changed=lambda: None):
        super().__init__(orientation=V, spacing=8)
        self.changed, self.chosen = changed, None

    def fill(self, disks, files, reasons=None):
        """files: how many bytes it has to hold. reasons: {path: why this one can't be used}"""
        for c in self.get_children():
            c.destroy()
        before, self.chosen = self.chosen, None
        need, group = newdrive.room_needed(files), Gtk.RadioButton()   # not shown: nothing is chosen at first
        for d in disks:
            why = (reasons or {}).get(d["path"]) or ("Stoa is running from this one" if d["protected"] else
                                                     f"Too small: it has to be at least {human(need)}" if d["size"] < need else "")
            pick = Gtk.RadioButton.new_with_label_from_widget(
                group, f"{name_of(d)}  ·  {human(d['size'])} {KINDS.get(d['kind'], d['kind'])}")
            held = what_is_on(d)
            small = words(why or ("Will be erased: " + ", ".join(held) if held else "There's nothing on it"), "f-muted", margin_start=26)
            card = ui.css(Gtk.Box(orientation=V, spacing=2), "f-card")
            card.pack_start(pick, False, False, 0)
            card.pack_start(small, False, False, 0)
            pick.set_sensitive(not why)
            pick.connect("toggled", self._picked, d)
            if before and before["path"] == d["path"] and not why:
                pick.set_active(True)
            self.pack_start(card, False, False, 0)
        if not any(d["path"] not in (reasons or {}) and not d["protected"] for d in disks):
            self.pack_start(words("There's no other drive in this PC. Put one in or plug one in, then look again.", "f-muted"), False, False, 0)
        self.show_all()

    def _picked(self, button, disk):
        if button.get_active():
            self.chosen = disk
            self.changed()


def question(window, title, yes, danger=False):
    """A question in Stoa's own dark style: the window, its button for yes, and where its words go."""
    d = Gtk.Dialog(title=title, transient_for=window, modal=True)
    ui.css(d, "f-dark")
    d.set_default_size(500, -1)
    d.set_resizable(False)
    ui.css(d.add_button("Cancel", Gtk.ResponseType.CANCEL), "f-ghost")
    go = ui.css(d.add_button(yes, Gtk.ResponseType.OK), "f-danger" if danger else "f-primary")
    d.set_default_response(Gtk.ResponseType.CANCEL if danger else Gtk.ResponseType.OK)
    area = d.get_content_area()
    area.set_spacing(12)
    area.set_border_width(18)
    return d, go, area


def ask(window, title, text, yes, danger=False, name=""):
    """True or False. window.asking is the question while it's open: whoever makes it pointless can answer it."""
    d, _go, area = question(window, name or window.get_title(), yes, danger)
    for w in (words(title, "f-title"), words(text, "f-muted")):
        area.pack_start(w, False, False, 0)
    d.show_all()
    window.asking = d
    answer = d.run()
    window.asking = None
    d.destroy()
    return answer == Gtk.ResponseType.OK


def sure_to_erase(window, disk, then, yes):
    """Ask once more, with what's on it. then: what happens with it afterwards. Returns True or False."""
    d, go, area = question(window, "Erase this drive?", yes, danger=True)
    held = what_is_on(disk)
    area.pack_start(words(f"Everything on {name_of(disk)} ({human(disk['size'])}) will be erased", "f-title"), False, False, 0)
    if held:
        area.pack_start(words("That includes " + ", ".join(held) + "."), False, False, 0)
    area.pack_start(words(then, "f-muted"), False, False, 0)
    sure = Gtk.CheckButton(label="I don't need anything that's on it")
    if held:
        sure.connect("toggled", lambda b: go.set_sensitive(b.get_active()))
        go.set_sensitive(False)
        area.pack_start(sure, False, False, 4)
    d.show_all()
    answer = d.run() == Gtk.ResponseType.OK
    d.destroy()
    return answer


class Passwords(Gtk.Box):
    """A new password, typed twice. password(): (the password, what's wrong with it)"""

    def __init__(self, changed=lambda: None, called="Password"):
        super().__init__(orientation=V, spacing=8)
        self.one, self.two = (ui.css(Gtk.Entry(visibility=False, hexpand=True, placeholder_text=t, activates_default=True,
                                               input_purpose=Gtk.InputPurpose.PASSWORD), "f-search") for t in (called, "The same again"))
        for w, name in ((self.one, "New password"), (self.two, "The same password again")):
            w.get_accessible().set_name(name)
            w.connect("changed", lambda *_: changed())
        show = Gtk.CheckButton(label="Show what I type")
        show.connect("toggled", lambda *_: [w.set_visibility(show.get_active()) for w in (self.one, self.two)] and None)
        show.set_active(ui.is_live())   # the stick's keyboard may not be the one that someone is used to
        line = Gtk.Box(spacing=8, homogeneous=True)
        line.pack_start(self.one, True, True, 0)
        line.pack_start(self.two, True, True, 0)
        self.pack_start(line, False, False, 0)
        self.pack_start(show, False, False, 0)

    def password(self):
        one, two = self.one.get_text(), self.two.get_text()
        if len(one) < SHORTEST:
            return None, f"Choose a password of at least {SHORTEST} characters."
        if one != two:
            return None, "Type the same password twice."
        # It's typed before Stoa is fully there, where only what a plain keyboard has is sure to work.
        if not all(" " <= c <= "~" or c in "£¬¦€äöüÄÖÜßéèàçùñÑøåæØÅÆ§°µ²³´¨" for c in one):
            return None, "Use only letters, digits and signs that are on your keyboard."
        return one, None


def use_keyboard(keyboard):
    """On the USB stick: type with the keyboard layout of the Stoa that's put on a drive. Its password is asked for with that
    one when it starts, and a UK " would otherwise become an @."""
    if ui.is_live() and keyboard.get("layout"):
        here = os.path.dirname(os.path.realpath(__file__))
        subprocess.run(["sudo", "-n", os.path.join(here, "installer/setxkbmap"), "-layout", keyboard["layout"],
                        "-variant", keyboard.get("variant", ""), "-option", keyboard.get("options", "")], capture_output=True)


class EncryptChoice(Gtk.Box):
    """Encrypt the new drive? answer(): (the password or None, what's wrong)"""

    def __init__(self, possible=True):
        super().__init__(orientation=V, spacing=8)
        self.quiet = False
        self.check = Gtk.CheckButton(label="Encrypt it with a password")
        self.fields = Passwords()
        self.pack_start(self.check, False, False, 0)
        self.pack_start(words("Then nobody can read your files without it, also not if the PC or the drive is stolen. Stoa asks for it "
                              "every time the PC starts.", "f-muted", margin_start=26), False, False, 0)
        self.fields.set_margin_start(26)
        self.fields.show_all()
        self.fields.set_no_show_all(True)
        self.fields.hide()
        self.pack_start(self.fields, False, False, 0)
        self.check.connect("toggled", self._toggled)
        self.possible(possible)

    def _toggled(self, check):
        self.fields.set_visible(check.get_active())
        if check.get_active() and not self.quiet:
            into_view(self)
            self.fields.one.grab_focus()

    def tick(self):
        """Ticked from the start, because what's copied is encrypted now. The page stays where it is."""
        self.quiet = True
        self.check.set_active(True)
        self.quiet = False

    def possible(self, yes):
        self.set_sensitive(yes)
        if not yes:
            self.check.set_active(False)

    def answer(self):
        if not self.check.get_active():
            return None, None
        password, wrong = self.fields.password()
        if wrong:
            into_view(self)
            self.fields.one.grab_focus()
        return password, wrong


# ---------------------------------------------------------------- the recovery key

def new_recovery_key():
    """A second password, made by chance: 40 digits, because those are the same on (nearly) every keyboard."""
    return "-".join(f"{secrets.randbelow(100000):05d}" for _ in range(8))


def as_typed(key):
    """The ways in which someone may type it."""
    return [key, key.replace("-", "")]


def _print(window, text):
    """On paper, for those with a printer."""
    from gi.repository import Pango, PangoCairo
    job = Gtk.PrintOperation(n_pages=1, job_name="Stoa recovery key")

    def page(_job, where, _n):
        cr = where.get_cairo_context()
        layout = where.create_pango_layout()
        layout.set_font_description(Pango.FontDescription("Monospace 12"))
        layout.set_width(int(where.get_width() * Pango.SCALE))
        layout.set_text(text, -1)
        PangoCairo.show_layout(cr, layout)
    job.connect("draw-page", page)
    job.run(Gtk.PrintOperationAction.PRINT_DIALOG, window)


class RecoveryKey(Gtk.Box):
    """Shows the recovery key and ways to keep it. kept(): has the person done something with it?"""

    def __init__(self, window, key, of, avoid=()):
        """of: what it opens, such as the name of the PC. avoid: folders that are on the encrypted drive itself."""
        super().__init__(orientation=V, spacing=10)
        self.window, self.key, self.of, self.avoid = window, key, of, tuple(avoid)
        groups = key.split("-")
        shown = label("-".join(groups[:4]) + "-\n" + "-".join(groups[4:]), selectable=True, justify=Gtk.Justification.CENTER)
        shown.set_xalign(0.5)
        shown.set_markup(f"<span font_family='monospace' size='x-large' weight='bold'>{shown.get_text()}</span>")
        shown.get_accessible().set_name("Recovery key")
        shown.connect_after("focus-in-event", lambda *_: GLib.idle_add(lambda: shown.select_region(0, 0)) and False)
        self.pack_start(ui.css(shown, "f-card"), False, False, 0)
        self.note = words("", "f-muted")
        buttons = Gtk.Box(spacing=8)
        for text, clicked in (("Save it as a file…", self._save), ("Print it…", self._print), ("Copy it", self._copy)):
            b = ui.css(Gtk.Button(label=text), "f-ghost")
            b.connect("clicked", lambda _b, c=clicked: c())
            buttons.pack_start(b, False, False, 0)
        self.pack_start(buttons, False, False, 0)
        self.pack_start(self.note, False, False, 0)

    def text(self):
        return (f"Recovery key for {self.of}\n\n    {self.key}\n\nIt opens the encrypted drive if the password is forgotten: type it where "
                "Stoa asks for the\npassword when the PC starts, with or without the dashes. Keep it somewhere safe, and not\non that PC: "
                "whoever has it can open the drive.\n")

    def _copy(self):
        Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD).set_text(self.key, -1)
        self.note.set_text("Copied. Paste it somewhere that isn't on this PC, such as a password manager on your phone.")

    def _print(self):
        _print(self.window, self.text())

    def _save(self):
        d = Gtk.FileChooserDialog(title="Save the recovery key", transient_for=self.window, action=Gtk.FileChooserAction.SAVE,
                                  do_overwrite_confirmation=True)
        ui.css(d.add_button("Cancel", Gtk.ResponseType.CANCEL), "f-ghost")
        ui.css(d.add_button("Save", Gtk.ResponseType.OK), "f-primary")
        d.set_current_name(f"Recovery key for {self.of}.txt".replace("/", "-"))
        for place in ("/media/" + os.path.basename(os.path.expanduser("~")), "/mnt"):   # a USB stick, if there's one
            opened = [os.path.join(place, n) for n in (os.listdir(place) if os.path.isdir(place) else [])]
            if opened:
                d.set_current_folder(opened[0])
                break
        path = d.get_filename() if d.run() == Gtk.ResponseType.OK else None
        d.destroy()
        if not path:
            return
        try:
            with open(path, "w") as f:
                f.write(self.text())
        except OSError as e:
            self.note.set_text(f"That didn't work: {e.strerror}.")
            return
        same = any(self._device(path) == self._device(a) for a in self.avoid)
        self.note.set_text("Saved, but on the drive that it's for. If you can't open that, you can't read the key either: save it on a "
                           "USB stick as well, or write it down." if same else f"Saved as “{os.path.basename(path)}”.")

    @staticmethod
    def _device(path):
        try:
            return os.stat(path).st_dev
        except OSError:
            return None


# ---------------------------------------------------------------- doing it

class HelperRun(Gtk.Box):
    """Runs one of Stoa's helpers as root, and shows how far it is. ended(everything it said, in one dictionary)"""

    def __init__(self, cmd, request, ended):
        super().__init__(orientation=V, spacing=8)
        self.bar = ui.css(Gtk.ProgressBar(show_text=True, text=""), "f-bar")
        self.step, self.small = words("Starting…"), words("", "f-muted")
        for w in (self.bar, self.step, self.small):
            self.pack_start(w, False, False, 0)
        self.p, self.stopping, self.over = None, False, False
        self.at, self.next = 0, None       # how far, and how far it will be at the next step (in percent), if that's known
        GLib.timeout_add_seconds(1, self._creep)
        threading.Thread(target=self._run, args=(cmd, request, ended), daemon=True).start()

    def _run(self, cmd, request, ended):
        said, errors = {}, []
        # A PC that goes to sleep halfway would leave half a drive.
        self.p = p = subprocess.Popen(["systemd-inhibit", "--what=sleep:idle", "--who=Stoa", "--why=A drive is being written", "pkexec", *cmd],
                                      stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1)
        reader = threading.Thread(target=lambda: errors.append(p.stderr.read()), daemon=True)
        reader.start()
        with contextlib.suppress(OSError):
            p.stdin.write(json.dumps(request) + "\n")   # and it stays open: see stop()
            p.stdin.flush()
        for line in p.stdout:
            with contextlib.suppress(ValueError):
                m = json.loads(line)
                said.update(m)
                GLib.idle_add(lambda m=m: self._show(m) and False)
        reader.join()
        rc = p.wait()
        if self.stopping and not said.get("done"):
            said["stopped"] = True
        elif not said.get("done") and not said.get("error"):
            said["error"] = "Stoa needs the administrator's password for that." if rc in (126, 127) else \
                (errors[0].strip() or "It stopped, and gave no reason.")[-400:]
        self.over = True
        GLib.idle_add(lambda: ended(said) and False)

    def _creep(self):
        """A step that takes a minute without a word shouldn't look stuck."""
        if self.next and not self.stopping:
            self._bar(max(self.at, min(self.at + (self.next - self.at) * 0.03, self.next - 1)))
        return not self.over

    def _bar(self, percent):
        self.at = min(100, percent)
        self.bar.set_fraction(self.at / 100)
        self.bar.set_text(f"{self.at:.0f}%")

    def _show(self, m):
        if "progress" in m:
            self.next = m.get("next")
            self._bar(m["progress"])
        if m.get("step") and not self.stopping:
            self.step.set_text(m["step"] + "…" if m["step"][-1].isalpha() else m["step"])
        self.small.set_text(f"{human(m['done_bytes'])} of {human(m['total_bytes'])}" if m.get("total_bytes") else "")

    def stop(self):
        """A helper that runs as root can't be sent a signal. It stops when its input is closed."""
        if self.p:
            self.stopping = True
            self.step.set_text("Stopping…")
            with contextlib.suppress(OSError):
                self.p.stdin.close()


def how_to_start(model, encrypted=False):
    """What to do once Stoa is on its new drive."""
    return ["1.  Take the USB stick out and restart.",
            f"2.  The PC should now start from {model}. If it starts something else, open its start-up menu while it starts (usually "
            f"with F8, F11 or F12) and choose {model} or “stoa”. Then put it first in the BIOS, under the order to start from."] + (
            ["3.  Stoa asks for the drive's password every time the PC starts. The recovery key opens it too."] if encrypted else [])


def restart():
    subprocess.Popen(["systemctl", "reboot"])
