"""VPNs on this PC: what there is, switching them on and off, adding one from a file, and making a server of your own.

Every VPN is an ordinary NetworkManager connection, so it's in Network Connections too. A WireGuard file comes from a VPN
company or from a server of your own, which vpn-server.sh sets up. What the file says is kept, but nothing may go past the
VPN: where the file forgot about IPv6 or the look-up of names (DNS), Stoa sends them through it as well.
"""
import base64
import binascii
import contextlib
import ipaddress
import json
import os
import re
import secrets
import shlex
import subprocess
import tempfile
import urllib.request

CONF = os.path.expanduser("~/.config/stoa")
NOTES = os.path.join(CONF, "vpn.json")
KNOWN = os.path.join(CONF, "vpn-servers")              # which servers were signed in to (their host keys)
TRACE = os.environ.get("STOA_VPN_TRACE", "https://www.cloudflare.com/cdn-cgi/trace")
SERVER_SCRIPT = "/usr/lib/stoa/vpn-server.sh"
SERVER_LOG = os.path.expanduser("~/.cache/stoa/vpn-server.log")    # what the last set-up of a server said, without keys
SAY_PASSWORD = "/usr/lib/stoa/say-password"
PORT = 51820                                           # of the server
DNS = ["1.1.1.1", "1.0.0.1"]


class Problem(Exception):
    """What went wrong, in words for the person. code says what the window can offer."""
    def __init__(self, text, code=None):
        super().__init__(text)
        self.text, self.code = text, code


def nmcli(*args, timeout=120):
    """Patient: whenever a connection is saved, Ubuntu's NetworkManager has systemd read all its files again, and answers nobody meanwhile.
    Usually that's over at once, but not on a slow PC."""
    try:
        r = subprocess.run(["nmcli", "-w", "90", *args], capture_output=True, text=True, timeout=timeout, env=dict(os.environ, LC_ALL="C.UTF-8"))
    except FileNotFoundError:
        raise Problem("Stoa's network service is missing.") from None
    except subprocess.TimeoutExpired:
        raise Problem("Stoa's network service didn't answer.") from None
    if r.returncode:
        raise Problem((r.stderr or r.stdout).strip().removeprefix("Error: ") or "Stoa's network service refused.")
    return r.stdout


def fields(line):
    """The columns of one line of `nmcli -t`, where ':' and '\\' inside a value have a '\\' before them."""
    return [re.sub(r"\\(.)", r"\1", f) for f in re.findall(r"((?:[^:\\]|\\.)*)(?::|$)", line)][:line.count(":") + 1]


# ------------------------------------------------------------------ the VPNs there are

def vpns():
    """[{uuid, name, kind, on, auto}], the one used last first"""
    found = []
    for line in nmcli("-t", "-f", "UUID,TYPE,ACTIVE,AUTOCONNECT,TIMESTAMP,NAME", "connection", "show", timeout=45).splitlines():
        uuid, kind, on, auto, used, name = (fields(line) + [""] * 6)[:6]
        if kind in ("wireguard", "vpn"):
            found.append({"uuid": uuid, "kind": kind, "on": on == "yes", "auto": auto == "yes", "name": name,
                          "used": int(used) if used.isdigit() else 0})
    last = remembered().get("last")
    return sorted(found, key=lambda v: (not v["on"], v["uuid"] != last, -v["used"], v["name"].lower()))


def remembered():
    """{"last": the uuid that the switch in Quick Settings is for, "servers": {uuid: {"host", "user", "key", "by_password"}}}"""
    with contextlib.suppress(OSError, ValueError):
        with open(NOTES) as f:
            notes = json.load(f)
            if isinstance(notes, dict):
                return notes
    return {}


def remember(**what):
    with contextlib.suppress(OSError):
        os.makedirs(CONF, exist_ok=True)
        with open(NOTES + ".new", "w") as f:
            json.dump({**remembered(), **what}, f)
        os.replace(NOTES + ".new", NOTES)


def servers():
    """The VPNs that are on a server of the person's own"""
    return remembered().get("servers", {})


def own(uuid, server):
    remember(servers={**servers(), uuid: {k: server.get(k) for k in ("host", "user", "key", "by_password")}})


def switch(uuid, on):
    """Only one is on at a time."""
    if not on:
        nmcli("connection", "down", "uuid", uuid)
        return
    for v in vpns():
        if v["on"] and v["uuid"] != uuid:
            nmcli("connection", "down", "uuid", v["uuid"])
    nmcli("connection", "up", "uuid", uuid)
    remember(last=uuid)


def always(uuid, on):
    """Switch it on by itself when the PC starts? Only one can."""
    for v in vpns() if on else ():
        if v["auto"] and v["uuid"] != uuid:
            nmcli("connection", "modify", "uuid", v["uuid"], "connection.autoconnect", "no")
    nmcli("connection", "modify", "uuid", uuid, "connection.autoconnect", "yes" if on else "no")


def remove(uuid):
    nmcli("connection", "delete", "uuid", uuid)
    remember(servers={u: s for u, s in servers().items() if u != uuid})


def country(code):
    with contextlib.suppress(OSError):
        with open("/usr/share/zoneinfo/iso3166.tab") as f:
            for line in f:
                if line.startswith(code + "\t"):
                    return {"GB": "the United Kingdom", "US": "the United States", "NL": "the Netherlands"}.get(code, line.split("\t")[1].strip())
    return code


def seen_as(timeout=8):
    """What websites see: (this PC's address, its country). Cloudflare, which many websites use, says so."""
    for _try in range(2):    # a VPN that was just switched on may still be shaking hands
        try:
            with urllib.request.urlopen(TRACE, timeout=timeout) as r:
                said = dict(line.split("=", 1) for line in r.read(4096).decode(errors="replace").splitlines() if "=" in line)
            return said["ip"], country(said.get("loc", ""))
        except (OSError, ValueError, KeyError):
            pass
    raise Problem("Nothing on the internet answers.", "silent")


# ------------------------------------------------------------------ a WireGuard file

def key(text, what):
    try:
        if len(base64.b64decode(text, validate=True)) == 32:
            return text
    except (binascii.Error, ValueError):
        pass
    raise Problem(f"The {what} in this file isn't complete. Download the file again.")


def address(text):
    try:
        return ipaddress.ip_interface(text)
    except ValueError:
        raise Problem(f"Stoa doesn't understand the address “{text}” in this file.") from None


def read(text):
    """A WireGuard file's parts that matter: {"key", "addresses", "dns", "mtu", "peers": [{...}]}"""
    if re.search(r"^\s*(client|remote\s|<ca>)", text, re.M) and "[Interface]" not in text:
        raise Problem("This is an OpenVPN file. Stoa needs the one for WireGuard; most VPN companies have both.")
    conf, peers, now = {}, [], None
    for line in text.replace("\ufeff", "").splitlines():
        line = line.split("#", 1)[0].strip()
        if re.fullmatch(r"\[interface\]", line, re.I):
            now = conf
        elif re.fullmatch(r"\[peer\]", line, re.I):
            now = {}
            peers.append(now)
        elif "=" in line and now is not None:
            name, value = (x.strip() for x in line.split("=", 1))
            name = name.lower()
            now[name] = f"{now[name]},{value}" if name in now and name in ("address", "dns", "allowedips") else value
    if not conf.get("privatekey") or not peers:
        raise Problem("This isn't a WireGuard file.")

    def several(d, name):
        return [x.strip() for x in d.get(name, "").split(",") if x.strip()]
    out = {"key": key(conf["privatekey"], "private key"), "addresses": [address(a) for a in several(conf, "address")],
           "dns": [], "search": [], "mtu": conf.get("mtu", "") if conf.get("mtu", "").isdigit() else "", "peers": []}
    for d in several(conf, "dns"):
        try:
            out["dns"].append(str(ipaddress.ip_address(d)))
        except ValueError:
            out["search"].append(d)
    for p in peers:
        end = re.fullmatch(r"(\[[0-9a-fA-F:.]+\]|[\w.-]+):(\d+)", p.get("endpoint", ""))
        if not end:
            raise Problem("This file doesn't say where the VPN's server is.")
        out["peers"].append({"public": key(p.get("publickey", ""), "server's key"), "endpoint": end[0],
                             "shared": key(p["presharedkey"], "shared key") if p.get("presharedkey") else "",
                             "nets": [address(a).network for a in several(p, "allowedips")],
                             "alive": p.get("persistentkeepalive", "") if p.get("persistentkeepalive", "").isdigit() else ""})
    if not out["addresses"]:
        raise Problem("This file doesn't say which address this PC gets.")
    return out


def covers_all(nets, version):
    return [str(n) for n in ipaddress.collapse_addresses(n for n in nets if n.version == version)] == [{4: "0.0.0.0/0", 6: "::/0"}[version]]


def everything(conf):
    """Does all that goes to the internet go through this VPN? (Some are only for reaching a company's own network.)"""
    return any(covers_all(p["nets"], 4) for p in conf["peers"])


def nothing_past_it(conf):
    """Send what the file forgot through the VPN too: otherwise websites with an IPv6 address would still see this PC's own,
    and the provider every name that's looked up."""
    for p in conf["peers"]:
        if covers_all(p["nets"], 4):
            six = [n for n in p["nets"] if n.version == 6]
            p["nets"] = [ipaddress.ip_network("0.0.0.0/0"), ipaddress.ip_network("::/0")] if covers_all(six, 6) or \
                not any(covers_all(q["nets"], 6) for q in conf["peers"] if q is not p) else [ipaddress.ip_network("0.0.0.0/0"), *six]
    if not any(a.version == 6 for a in conf["addresses"]):
        # With a private address, programs choose IPv4 by themselves, and don't wait for an IPv6 that leads nowhere.
        h = secrets.token_hex(5)
        conf["addresses"].append(ipaddress.ip_interface(f"fd{h[:2]}:{h[2:6]}:{h[6:10]}::2/128"))
    conf["dns"] = conf["dns"] or list(DNS)
    return conf


def write(conf):
    """The file again, with only what Stoa understood."""
    lines = ["[Interface]", f"PrivateKey = {conf['key']}", "Address = " + ", ".join(str(a) for a in conf["addresses"])]
    if conf["dns"] or conf["search"]:
        lines.append("DNS = " + ", ".join(conf["dns"] + conf["search"]))
    if conf["mtu"]:
        lines.append(f"MTU = {conf['mtu']}")
    for p in conf["peers"]:
        lines += ["", "[Peer]", f"PublicKey = {p['public']}"] + ([f"PresharedKey = {p['shared']}"] if p["shared"] else []) + \
            [f"Endpoint = {p['endpoint']}", "AllowedIPs = " + ", ".join(str(n) for n in p["nets"])] + \
            ([f"PersistentKeepalive = {p['alive']}"] if p["alive"] else [])
    return "\n".join(lines) + "\n"


def free_name(wanted, taken):
    name, n = wanted, 2
    while name.lower() in taken:
        name, n = f"{wanted} {n}", n + 1
    return name


def interface(name, taken):
    """A name for the network device: at most 15 plain characters."""
    base = re.sub(r"[^a-z0-9]+", "", name.lower())[:10] or "vpn"
    return next(d for d in [f"vpn-{base}", *(f"vpn-{base[:9]}{n}" for n in range(2, 100))] if d not in taken)


@contextlib.contextmanager
def private_file(name, content):
    """A file in memory that only this person can read, and that's gone afterwards."""
    with tempfile.TemporaryDirectory(prefix="stoa-vpn-", dir=os.environ.get("XDG_RUNTIME_DIR")) as d:
        path = os.path.join(d, name)
        with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
            f.write(content)
        yield path


def add(name, text):
    """A new VPN from a WireGuard file's text. Gives its uuid; it isn't on yet."""
    conf = read(text)
    whole = everything(conf)
    if whole:
        conf = nothing_past_it(conf)
    known = nmcli("-t", "-f", "NAME", "connection", "show").splitlines()
    name = free_name(" ".join(name.split()) or "VPN", {fields(n)[0].lower() for n in known})
    with contextlib.suppress(Problem):
        known += nmcli("-g", "connection.interface-name", "connection", "show", *[u for u in
                       nmcli("-g", "UUID", "connection", "show").split()]).split()
    device = interface(name, set(known) | set(os.listdir("/sys/class/net")))
    with private_file(device + ".conf", write(conf)) as path:
        said = nmcli("connection", "import", "type", "wireguard", "file", path)
    uuid = re.search(r"\(([0-9a-f]{8}-[0-9a-f-]{27})\)", said)
    if not uuid:
        raise Problem("The VPN couldn't be added.")
    uuid = uuid[1]
    # Names are only looked up through it. (By default the home router would be asked too.)
    try:
        nmcli("connection", "modify", "uuid", uuid, "connection.id", name, "connection.autoconnect", "no",
              *(["ipv4.dns-priority", "-50", "ipv6.dns-priority", "-50"] if whole else []))
    except Problem:
        with contextlib.suppress(Problem):
            remove(uuid)
        raise
    with contextlib.suppress(Problem):    # NetworkManager may have switched it on at once, with the settings from before
        nmcli("connection", "down", "uuid", uuid)
    return uuid


# ------------------------------------------------------------------ a server of your own

# What SSH says -> (what Stoa says, what the window can do about it)
SSH_SAYS = (
    (r"REMOTE HOST IDENTIFICATION HAS CHANGED|Host key verification failed",
     "Another server answers at this address than last time. That's normal if you made the server again, but not if you didn't.", "changed"),
    (r"Could not resolve hostname", "There's no server with this name. Its address is usually four numbers, such as 203.0.113.10.", "host"),
    (r"timed out|No route to host|Network is unreachable",
     "The server doesn't answer. Check its address, and that it's switched on. A new one needs a minute or two to start.", "host"),
    (r"Connection refused", "The server is there, but doesn't let anyone sign in yet. A new one needs a minute or two to start.", "host"),
    (r"not in the sudoers file|may not run sudo|not allowed to (run|execute)",
     "This user isn't allowed to change the server. Use another one: it's often ubuntu, debian or root.", "user"),
    (r"password (was provided|is required)|incorrect password attempt",
     "This user needs a password to change the server. Sign in with the password instead of the key.", "user"),
    (r"Permission denied|Too many authentication failures",
     "The server didn't let you in. Check the user name, and that the key or password belongs to this server.", "user"),
)


def ssh_problem(said):
    for pattern, text, code in SSH_SAYS:
        if re.search(pattern, said, re.I):
            return Problem(text, code)
    last = [line for line in said.splitlines() if line.strip()][-1:]
    return Problem("Setting the server up didn't work." + (f"\n{last[0].strip()}" if last else ""))


def forget_server(host, port=22):
    """The server at this address was made again: accept its new key."""
    subprocess.run(["ssh-keygen", "-f", KNOWN, "-R", host if port == 22 else f"[{host}]:{port}"], capture_output=True, check=False)


# What runs on the server: sh, whatever the person's own shell there is. The first line of its input is the password for sudo
# (or nothing), and the rest is vpn-server.sh.
SIGNED_IN = """sh -c 'IFS= read -r pw; if [ "$(id -u)" = 0 ]; then exec bash -s -- "$@"; \
elif sudo -n true 2>/dev/null; then exec sudo -n bash -s -- "$@"; \
else { printf "%s\\n" "$pw"; cat; } | sudo -S -p "" bash -s -- "$@"; fi' sh """


def make_server(host, user, devices, key_file=None, password=None, port=22, say=lambda step: None):
    """Sign in to a server, and make it a VPN for these devices. Gives [(name, WireGuard file, QR code)].
    devices: their names, with = before one that gets new keys if the server knows it already, and + before a new one."""
    devices = [d[0] + (re.sub(r"[^\w -]+", "", d[1:].replace(".", "-")).strip()[:40] or "device") for d in devices]
    host, user = host.strip().strip("[]"), user.strip()
    if not re.fullmatch(r"[0-9A-Za-z.:_-]+", host) or host.startswith("-"):
        raise Problem("Type the server's address, such as 203.0.113.10.", "host")
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", user):
        raise Problem("Type the user name for the server. It's often ubuntu, debian or root.", "user")
    os.makedirs(CONF, exist_ok=True)
    cmd = ["ssh", "-T", "-p", str(port), "-o", "ConnectTimeout=20", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=8",
           "-o", "StrictHostKeyChecking=accept-new", "-o", f"UserKnownHostsFile={KNOWN}", "-o", "HashKnownHosts=no", "-o", "LogLevel=ERROR",
           "-o", "ForwardAgent=no", "-o", "ClearAllForwardings=yes", "-F", "/dev/null"]
    env = dict(os.environ, LC_ALL="C.UTF-8")
    with contextlib.ExitStack() as clean:
        if key_file:
            try:
                with open(key_file) as f:
                    private = f.read(20000)
            except (OSError, UnicodeDecodeError):
                raise Problem("This key file can't be read.", "key") from None
            if "PRIVATE KEY-----" not in private:
                raise Problem("This is a PuTTY key. In PuTTYgen, choose Conversions → Export OpenSSH key, and use that file."
                              if private.startswith("PuTTY") else "This isn't a private key. Choose the file without “pub” in its name.", "key")
            # (SSH refuses a key that others could read, which every downloaded file is)
            path = clean.enter_context(private_file("key", private.replace("\r\n", "\n").rstrip("\n") + "\n"))
            opens = subprocess.run(["ssh-keygen", "-y", "-P", "", "-f", path], capture_output=True, text=True, check=False)
            if opens.returncode:
                raise Problem("This key file has a password of its own, and Stoa needs one without." if "passphrase" in opens.stderr
                              else "This key file is damaged. Download it again.", "key")
            cmd += ["-i", path, "-o", "IdentitiesOnly=yes", "-o", "BatchMode=yes"]
        else:
            cmd += ["-o", "PubkeyAuthentication=no", "-o", "NumberOfPasswordPrompts=1"]
            env.update(SSH_ASKPASS=SAY_PASSWORD, SSH_ASKPASS_REQUIRE="force", STOA_SAY=password or "")
        with open(SERVER_SCRIPT, "rb") as f:
            script = f.read()
        said, log, files, pictures, problem, done = [], [], [], [], None, False
        where = f"[{host}]" if ":" in host else host
        args = " ".join(shlex.quote(a) for a in [f"{where}:{PORT}", *devices])
        p = subprocess.Popen([*cmd, f"{user}@{host}", SIGNED_IN + args], env=env, stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
        clean.callback(p.wait)
        clean.callback(p.kill)
        say("Signing in to the server")
        with contextlib.suppress(BrokenPipeError):
            p.stdin.write((password or "").encode() + b"\n" + script)
            p.stdin.close()
        for raw in p.stdout:
            line = raw.decode(errors="replace").rstrip()
            what, _, rest = line.partition(" ")
            if what == "@step":
                say(rest)
            elif what == "@error":
                problem = Problem(rest)
            elif what in ("@file", "@qr"):
                data, _, device = rest.partition(" ")
                files += [(device, base64.b64decode(data).decode())] if what == "@file" else []
                pictures += [base64.b64decode(data)] if what == "@qr" else []
            elif what == "@done":
                done = True
            elif line:
                said.append(line)
            if what not in ("@file", "@qr"):    # (they hold the devices' keys)
                log.append(line)
        p.wait()
    with contextlib.suppress(OSError):
        os.makedirs(os.path.dirname(SERVER_LOG), exist_ok=True)
        with open(SERVER_LOG, "w") as f:
            f.write("\n".join(log) + "\n")
    if done and len(files) == len(pictures) == len(devices):
        return [(name, conf, png) for (name, conf), png in zip(files, pictures)]
    raise problem or ssh_problem("\n".join(said))
