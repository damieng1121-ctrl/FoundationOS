"""Sign-in settings: ~/.config/stoa/session.env, which stoa-session reads when you sign in.

Holds the graphics compatibility options (Settings > Display) and which graphics engine to use:
Ubuntu's labwc 0.7 (standard) or Stoa's newer one (labwc 0.9 with Xwayland 24.1, "new"). The new engine
runs on trial until the person confirms it works (stoa-engine-check); its progress is kept in
~/.cache/stoa/engine: "trying", "ok" or "failed <reason>".

Also the other half of stoa-session's record of whether the desktop works on this PC (~/.cache/stoa/sign-in):
if it isn't known to have worked, the next sign-in uses safe graphics.
"""
import os
import time

CONFIG = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
CACHE = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
PATH = os.path.join(CONFIG, "stoa", "session.env")
ENGINE_STATE = os.path.join(CACHE, "stoa", "engine")
ENGINE_LOG = os.path.join(CACHE, "stoa", "engine-failed.log")
NEW_ENGINE = "/usr/lib/stoa/compositor/bin/labwc"
SIGN_IN = os.path.join(CACHE, "stoa", "sign-in")
SIGN_IN_PROBLEMS = os.path.join(CACHE, "stoa", "sign-in-problems.log")
SESSION_LOG = os.path.join(CACHE, "stoa-session.log")


def read(path=PATH):
    env = {}
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if "=" in line and not line.startswith("#"):
                    k, v = line.split("=", 1)
                    env[k.strip()] = v.strip()
    except OSError:
        pass
    return env


def update(**changes):
    """Set keys (a value of None removes the key) and keep everything else."""
    env = read()
    for k, v in changes.items():
        if v is None:
            env.pop(k, None)
        else:
            env[k] = str(v)
    os.makedirs(os.path.dirname(PATH), exist_ok=True)
    tmp = PATH + ".tmp"
    with open(tmp, "w") as f:
        f.write("# Sign-in settings (Settings > Display). Read when you sign in.\n")
        for k, v in env.items():
            f.write(f"{k}={v}\n")
    os.replace(tmp, PATH)


# ------------------------------------------------------------------ graphics engine

def engine_installed():
    return os.access(NEW_ENGINE, os.X_OK)


def engine_wanted():
    """True when the new engine is switched on (by the person, or for every account in /etc/stoa/session.env)."""
    want = read("/etc/stoa/session.env").get("STOA_ENGINE", "")
    return read().get("STOA_ENGINE", want) == "new"


def engine_state():
    try:
        with open(ENGINE_STATE) as f:
            return f.read().strip()
    except OSError:
        return ""


def set_engine_state(state):
    os.makedirs(os.path.dirname(ENGINE_STATE), exist_ok=True)
    if state:
        with open(ENGINE_STATE, "w") as f:
            f.write(state + "\n")
    elif os.path.exists(ENGINE_STATE):
        os.remove(ENGINE_STATE)


def set_engine(on):
    """Switch the new engine on or off from the next sign-in, starting a fresh trial."""
    update(STOA_ENGINE="new" if on else "standard")
    set_engine_state("")


def engine_running():
    """'new' or 'standard': the engine this session runs on (None outside a Stoa session)."""
    pid = os.environ.get("LABWC_PID", "")
    if not pid.isdigit():
        return None
    try:
        exe = os.path.realpath(f"/proc/{pid}/exe")
    except OSError:
        return None
    return "new" if exe == NEW_ENGINE else "standard"


def engine_failure():
    """Why the new engine was switched off, in plain words ('' if it wasn't)."""
    state = engine_state()
    if not state.startswith("failed"):
        return ""
    reason = state.split()[1] if len(state.split()) > 1 else ""
    return {"crashed": "it stopped unexpectedly",
            "start": "it couldn't start on this PC",
            "not-confirmed": "nobody confirmed it was working after signing in",
            }.get(reason, "it had a problem")


# ------------------------------------------------------------------ NVIDIA driver updates

NVIDIA_RUNNING = "/sys/module/nvidia/version"
NVIDIA_FILES = "/usr/lib/x86_64-linux-gnu/libEGL_nvidia.so.0"  # a link to libEGL_nvidia.so.<version>


def nvidia_update():
    """NVIDIA's driver was updated since the PC started: (the version still running, the new one), otherwise None.
    Until a restart, programs opened from then on can't use the graphics card, and after signing out nor can the
    desktop. (stoa-session checks the same.)"""
    try:
        with open(NVIDIA_RUNNING) as f:
            running = f.read().strip()
    except OSError:
        return None
    new = os.path.realpath(NVIDIA_FILES).rpartition(".so.")[2]
    return (running, new) if running and "." in new and new != running else None


def sign_in_again():
    """What makes the desktop use something new. Usually signing out and in is enough."""
    return "Restart the PC" if nvidia_update() else "Sign out and back in"


# ------------------------------------------------------------------ does the desktop work on this PC?

def sign_in_state():
    """(state, what it was tried with): state is 'starting', 'ok', 'retry', 'safe:<reason>' or ''."""
    try:
        with open(SIGN_IN) as f:
            state, _, setup = f.read().strip().partition(" ")
            return state, setup
    except OSError:
        return "", ""


def desktop_works():
    """The person is using the desktop, so it can be seen: don't treat this sign-in as a failed one, however short."""
    state, setup = sign_in_state()
    if state == "starting":
        try:
            with open(SIGN_IN, "w") as f:
                f.write(f"ok {setup}\n")
        except OSError:
            pass


def safe_graphics():
    """Why this account signs in with safe graphics, in plain words ('' if it doesn't)."""
    state, _setup = sign_in_state()
    if not state.startswith("safe:"):
        return ""
    return {"gpu-renderer-failed": "the desktop stopped twice in a row while signing in",
            "not-confirmed": "the PC was switched off soon after signing in, which usually means the screen "
                             "stayed black or froze",
            }.get(state[5:], "the desktop had a problem while signing in")


def use_normal_graphics():
    """Try this PC's graphics card again from the next sign-in."""
    for path in (SIGN_IN, os.path.join(CACHE, "stoa", "software-rendering")):
        if os.path.exists(path):
            os.remove(path)


def sign_in_problems(days=1):
    """The times the desktop didn't start, or stopped, in the last few days."""
    since = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - days * 86400))
    try:
        with open(SIGN_IN_PROBLEMS, errors="replace") as f:
            return [line.strip() for line in f if line[:4].isdigit() and line[:19] >= since]
    except OSError:
        return []


def session_logs(lines=25):
    """The ends of the last few sign-ins' logs, newest first, without the routine warnings."""
    out = []
    for name in (SESSION_LOG, SESSION_LOG + ".1", SESSION_LOG + ".2"):
        try:
            with open(name, errors="replace") as f:
                kept = [line for line in f if "Warning" not in line]
        except OSError:
            continue
        out.append(f"== {os.path.basename(name)} ==\n" + "".join(kept[-lines:]))
    return "\n".join(out)
