"""Sign-in settings: ~/.config/stoa/session.env, which stoa-session reads when you sign in.

Holds the graphics compatibility options (Settings > Display) and which graphics engine to use:
Ubuntu's labwc 0.7 (standard) or Stoa's newer one (labwc 0.9 with Xwayland 24.1, "new"). The new engine
runs on trial until the person confirms it works (stoa-engine-check); its progress is kept in
~/.cache/stoa/engine: "trying", "ok" or "failed <reason>".
"""
import os

CONFIG = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
CACHE = os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
PATH = os.path.join(CONFIG, "stoa", "session.env")
ENGINE_STATE = os.path.join(CACHE, "stoa", "engine")
ENGINE_LOG = os.path.join(CACHE, "stoa", "engine-failed.log")
NEW_ENGINE = "/usr/lib/stoa/compositor/bin/labwc"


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
