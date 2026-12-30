"""The Razer devices that are plugged in, and whether Stoa can change their lights yet.

They type and click without it, but their lights need OpenRazer's driver ("Razer devices" in the Stoa Store). Every new
installation starts without that, so Health, the welcome window and Razer profiles offer to set it up."""
import glob
import grp
import os

SET_UP = ["fpkg", "install", "-y", "razer"]
# The devices that OpenRazer 3.7 (Ubuntu 24.04's) knows, from its 99-razer.rules.
KEYBOARDS = """
    010d 010e 010f 0111 0113 0118 011a 011b 011c 0201 0202 0203 0204 0205 0207 0208 0209 020f 0210 0211 0214 0216
    0217 021a 021e 021f 0220 0221 0224 0225 0226 0227 0228 022a 022b 022c 022d 022f 0232 0233 0234 0235 0237 0239
    023a 023b 023f 0240 0241 0243 0245 0246 024a 024c 024d 024e 0252 0253 0255 0256 0257 0258 0259 025a 025d 025e
    0266 0269 026a 026b 026c 026d 026e 026f 0270 0271 0276 0279 027a 0282 028a 028b 028c 028d 0290 0292 0294 0295
    0296 0298 029e 029f 02a0 02a2 0a24""".split()
OTHERS = """
    0013 0016 0020 0024 0025 0029 002e 002f 0032 0034 0036 0037 0038 0039 003e 003f 0040 0041 0042 0043 0044 0045
    0046 0048 004c 004f 0050 0053 0054 0059 005a 005b 005c 005e 0060 0062 0064 0065 0067 006a 006b 006c 006e 006f
    0070 0071 0072 0073 0077 0078 007a 007b 007c 007d 0080 0083 0084 0085 0086 0088 008a 008c 008d 008f 0090 0091
    0094 0095 0096 0098 0099 009a 009c 009e 009f 00a1 00a5 00a6 00aa 00ab 00b0 00b2 00b3 00b4 00b6 00b7 00b8
    0501 0504 0506 0510 0527
    0068 007e 0215 0517 0518 0c00 0c01 0c02 0c04 0f07 0f08 0f09 0f0d 0f12 0f19 0f1a 0f1d 0f1f 0f20 0f21 0f26 0f2b""".split()


def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def devices():
    """The names of the plugged-in Razer devices with lights that Stoa can change, keyboards first."""
    found = {}
    for d in glob.glob("/sys/bus/usb/devices/*"):
        product = _read(d + "/idProduct")
        if _read(d + "/idVendor") == "1532" and product in KEYBOARDS + OTHERS:
            name = _read(d + "/product") or ("Razer keyboard" if product in KEYBOARDS else "Razer device")
            found[name if "razer" in name.lower() else f"Razer {name}"] = product in OTHERS
    return sorted(found, key=lambda name: (found[name], name))


def waiting():
    """The devices whose lights can't be changed because the driver isn't there."""
    kernel = os.uname().release
    if "stoa" not in kernel or "boot=casper" in _read("/proc/cmdline").split():
        return []  # Ubuntu's spare kernel does without it (see limit_razer_driver in fpkg-helper), and so does a USB session
    driver = glob.glob(f"/lib/modules/{kernel}/updates/dkms/razerkbd.ko*")
    return [] if driver and os.path.exists("/usr/bin/openrazer-daemon") else devices()


def offer():
    """(title, text) that offers to set up the lights, or None when there's nothing to set up."""
    names = waiting()
    if not names:
        return None
    every = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"
    return (f"Set up the lights on your {names[0] if len(names) == 1 else 'Razer devices'}",
            f"Stoa can't change the lights on your {every} yet. That needs a driver, which Stoa can install for you. It "
            "takes a few minutes and needs the internet.")


def after():
    """What to say once the driver is installed. Only plugdev's members may change the lights. The installer puts people in
    it; anyone else joins it with the driver, and that counts from the next time they sign in."""
    try:
        member = grp.getgrnam("plugdev").gr_gid in os.getgroups()
    except KeyError:
        member = False
    return "Your Razer lights are ready." if member else "Sign out and back in, and your Razer lights are ready."
