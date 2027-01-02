"""Windows that lead from page to page: a title, what's on the page, and the buttons at the end (Backup, VPN)."""
import threading

import gi
gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

import newdrive_ui  # noqa: E402
import stoa_ui as ui  # noqa: E402

css = ui.css
V, H = Gtk.Orientation.VERTICAL, Gtk.Orientation.HORIZONTAL


def label(text, *classes, **options):
    return css(Gtk.Label(label=text, xalign=0, **options), *classes)


def text(words, *classes, **options):
    return label(words, *classes, wrap=True, max_width_chars=70, **options)


def button(words, clicked, style="f-ghost"):
    b = css(Gtk.Button(label=words, valign=Gtk.Align.CENTER), style)
    b.connect("clicked", lambda *_: clicked())
    return b


def row(*widgets, spacing=10, last=None):
    r = Gtk.Box(orientation=H, spacing=spacing)
    for w in widgets:
        r.pack_start(w, False, False, 0)
    if last:
        r.pack_end(last, False, False, 0)
    return r


def column(*widgets, spacing=6):
    c = Gtk.Box(orientation=V, spacing=spacing)
    for w in widgets:
        c.pack_start(w, False, False, 0)
    return c


def card(*widgets, spacing=8):
    return css(column(*widgets, spacing=spacing), "f-card")


def picture(name, size=40):
    img = Gtk.Image.new_from_icon_name(name, Gtk.IconSize.DIALOG)
    img.set_pixel_size(size)
    return img


def choice(icon, title, words, clicked):
    """A big button with a picture and what it does."""
    b = css(Gtk.Button(), "f-card")
    b.add(row(picture(icon), column(label(title, "f-h2"), text(words, "f-muted"), spacing=3), spacing=14))
    b.connect("clicked", lambda *_: clicked())
    b.get_accessible().set_name(title)
    return b


class Pages(Gtk.Window):
    def __init__(self, title, icon, width=680, height=680):
        super().__init__(title=title)
        css(self, "f-dark")
        self.set_default_size(*ui.fit_size(width, height))
        self.set_icon_name(icon)
        self.serial = 0
        self.box = None
        self.asking = None    # the question that's open
        self.back = None
        self.connect("key-press-event", self.key)

    def page(self, title, words="", back=None):
        """A fresh page: what was on it is gone, and answers to its questions are ignored from now on."""
        self.serial += 1
        self.back = back
        if self.get_child():
            self.get_child().destroy()
        outer = Gtk.Box(orientation=V, spacing=12)
        outer.set_border_width(20)
        head = [label(title, "f-title")]
        if back:
            b = css(Gtk.Button.new_from_icon_name("go-previous", Gtk.IconSize.BUTTON), "f-ghost")
            b.get_accessible().set_name("Back")
            b.connect("clicked", lambda *_: back())
            head.insert(0, b)
        outer.pack_start(row(*head, spacing=12), False, False, 0)
        if words:
            outer.pack_start(text(words, "f-muted"), False, False, 0)
        scroll = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
        self.box = Gtk.Box(orientation=V, spacing=12)
        scroll.add(self.box)
        outer.pack_start(scroll, True, True, 0)
        self.foot = Gtk.Box(orientation=V, spacing=8)
        outer.pack_start(self.foot, False, False, 0)
        self.add(outer)
        outer.show_all()
        return self.box

    def put(self, *widgets):
        for w in widgets:
            self.box.pack_start(w, False, False, 0)
            w.show_all()
        return widgets[-1]

    def bottom(self, *widgets):
        """The button at the end of a page, and what went wrong or is going on above it."""
        self.message = text("", "f-muted")
        self.message.set_no_show_all(True)
        self.wait = Gtk.Spinner()
        self.wait.set_no_show_all(True)
        self.foot.pack_start(row(self.wait, self.message), False, False, 0)
        self.foot.pack_start(row(last=row(*widgets)), False, False, 0)
        self.foot.show_all()

    def key(self, _w, e):
        if e.keyval == Gdk.KEY_Escape and self.back:
            self.back()
            return True
        return False

    def say(self, words, busy=False, error=False):
        for c in ("f-muted", "f-warn"):
            self.message.get_style_context().remove_class(c)
        css(self.message, "f-warn" if error else "f-muted")
        self.message.set_text(words)
        self.message.set_visible(bool(words))
        self.wait.set_visible(busy)
        (self.wait.start if busy else self.wait.stop)()

    def work(self, do, then, words="", failed=None, using=()):
        """do() in the background, then then(what it gave). A problem (an exception with a text for the person) goes to
        failed, or under the page."""
        serial = self.serial
        for w in using:
            w.set_sensitive(False)
        if words:
            self.say(words, busy=True)

        def ended(result):
            if serial != self.serial:
                return
            for w in using:
                w.set_sensitive(True)
            if words:
                self.say("")
            if isinstance(result, Exception) and hasattr(result, "text"):
                (failed or (lambda e: self.say(e.text, error=True)))(result)
            elif isinstance(result, Exception):
                self.say(f"That didn't work: {result}", error=True)
            else:
                then(result)

        def go():
            try:
                result = do()
            except Exception as e:  # noqa: BLE001
                result = e
            GLib.idle_add(lambda: ended(result) and False)
        threading.Thread(target=go, daemon=True).start()

    def ask(self, title, words, yes, danger=False):
        return newdrive_ui.ask(self, title, words, yes, danger)
