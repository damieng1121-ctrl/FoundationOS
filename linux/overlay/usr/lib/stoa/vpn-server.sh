#!/bin/bash
# Makes this server a private VPN (WireGuard), or adds devices to the one it made before.
# Stoa runs it over SSH, as: bash -s -- ADDRESS:PORT =DEVICE +DEVICE...   Lines that start with @ are for Stoa (/usr/lib/stoa/vpn.py).
#
# What stays on the server: WireGuard with the public keys of the devices, the firewall rules that the VPN needs while it's
# on, and automatic security updates. The devices' private keys aren't kept here.
set -u
export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a LC_ALL=C.UTF-8
umask 077

ENDPOINT=$1
shift
PORT=${ENDPOINT##*:}
NET4=10.183.42
NET6=fd53:746f:6100:
DIR=/etc/wireguard
CONF=$DIR/stoa.conf

say() { echo "@step $*"; }
die() { echo "@error $*"; exit 1; }

[ "$(id -u)" = 0 ] || die "This user can't make changes on the server."
. /etc/os-release
case " $ID ${ID_LIKE:-} " in
    *" debian "* | *" ubuntu "*) ;;
    *) die "This server runs ${PRETTY_NAME:-another system}. Stoa can set up servers with Ubuntu or Debian." ;;
esac

say "Installing WireGuard on the server"
# A new server is still busy with its own first start, and would be in the way.
command -v cloud-init >/dev/null && timeout 300 cloud-init status --wait >/dev/null 2>&1
apt="apt-get -qq -o DPkg::Lock::Timeout=300 -o Dpkg::Options::=--force-confold"
have() { dpkg-query -W -f '${db:Status-Status}' "$1" 2>/dev/null | grep -qx installed; }
fresh=
need() {
    missing=
    for p; do have "$p" || missing="$missing $p"; done
    [ -n "$missing" ] || return 0
    [ -n "$fresh" ] || $apt update || die "The server can't reach its package service. Try again in a few minutes."
    fresh=yes
    $apt install -y --no-install-recommends $missing >/dev/null
}
need wireguard-tools iptables || die "WireGuard couldn't be installed on the server."
need unattended-upgrades
need qrencode    # without it there's only the file, and no picture for a phone
modprobe wireguard 2>/dev/null
ip link add stoatest type wireguard 2>/dev/null || die "This kind of server can't run WireGuard. Choose one with its own Linux (often called KVM), not a container."
ip link del stoatest

say "Setting up the VPN"
OUT=$(ip -4 route show default | sed -n 's/.* dev \([^ ]*\).*/\1/p' | head -n1)
[ -n "$OUT" ] || die "The server has no internet connection."
# (A server that forwards would stop listening to its router's IPv6 announcements, so it's told to go on.)
cat >/etc/sysctl.d/60-stoa-vpn.conf <<END
net.ipv4.ip_forward = 1
net.ipv6.conf.all.forwarding = 1
net.ipv6.conf.$OUT.accept_ra = 2
END
sysctl -q -p /etc/sysctl.d/60-stoa-vpn.conf 2>/dev/null
[ "$(cat /proc/sys/net/ipv4/ip_forward)" = 1 ] || die "This kind of server can't pass traffic on."

# The firewall rules that the VPN needs. They go first, because some clouds' servers refuse everything else at the end.
cat >$DIR/stoa-rules <<'END'
#!/bin/sh
# stoa-rules up|down PORT: the firewall rules for Stoa's VPN. WireGuard runs this when it starts and stops.
out=$(ip -4 route show default | sed -n 's/.* dev \([^ ]*\).*/\1/p' | head -n1)
[ "$1" = up ] && do=-I || do=-D
rule() {
    t=$1; shift; c=$1; shift
    [ $do = -I ] && $ipt -w -t $t -C $c "$@" 2>/dev/null && return
    $ipt -w -t $t $do $c "$@" 2>/dev/null
}
for ipt in iptables ip6tables; do
    rule filter INPUT -p udp --dport "$2" -j ACCEPT
    rule filter FORWARD -o stoa -m conntrack --ctstate RELATED,ESTABLISHED -j ACCEPT
    rule filter FORWARD -i stoa -o "$out" -j ACCEPT
    rule mangle FORWARD -i stoa -p tcp --tcp-flags SYN,RST SYN -j TCPMSS --clamp-mss-to-pmtu
    rule mangle FORWARD -o stoa -p tcp --tcp-flags SYN,RST SYN -j TCPMSS --clamp-mss-to-pmtu
done
ipt=iptables; rule nat POSTROUTING -s 10.183.42.0/24 -o "$out" -j MASQUERADE
ipt=ip6tables; rule nat POSTROUTING -s fd53:746f:6100::/64 -o "$out" -j MASQUERADE
exit 0
END
chmod 700 $DIR/stoa-rules

if ! [ -s $CONF ]; then
    cat >$CONF <<END
# Stoa's VPN. To add a device, use "A server of your own" in Stoa again.
[Interface]
PrivateKey = $(wg genkey)
Address = $NET4.1/24, ${NET6}:1/64
ListenPort = $PORT
MTU = 1420
PostUp = $DIR/stoa-rules up $PORT
PostDown = $DIR/stoa-rules down $PORT
END
fi
SERVER=$(sed -n 's/^PrivateKey = //p' $CONF | head -n1 | wg pubkey)
PORT=$(sed -n 's/^ListenPort = //p' $CONF | head -n1)

# =NAME: if it's there already, it gets new keys and keeps its address. +NAME: another one, with a number if need be.
add_device() {
    name=${1#?}
    if [ "${1%"$name"}" = + ]; then
        number=2
        while grep -qxF "# device $name" $CONF; do name="${1#?} $number"; number=$((number + 1)); done
    fi
    n=$(sed -n "/^# device $name\$/,/^AllowedIPs/s/^AllowedIPs = $NET4\.\([0-9]*\).*/\1/p" $CONF)
    if [ -n "$n" ]; then
        sed -i "/^# device $name\$/,/^AllowedIPs/d" $CONF
    else
        for n in $(seq 2 254) none; do grep -q "^AllowedIPs = $NET4\.$n/" $CONF || break; done
        [ "$n" != none ] || die "This VPN has no room for more devices."
    fi
    private=$(wg genkey)
    shared=$(wg genpsk)
    cat >>$CONF <<END
# device $name
[Peer]
PublicKey = $(echo "$private" | wg pubkey)
PresharedKey = $shared
AllowedIPs = $NET4.$n/32, ${NET6}:$n/128
END
    file="[Interface]
PrivateKey = $private
Address = $NET4.$n/32, ${NET6}:$n/128
DNS = 1.1.1.1, 1.0.0.1

[Peer]
PublicKey = $SERVER
PresharedKey = $shared
Endpoint = ${ENDPOINT%:*}:$PORT
AllowedIPs = 0.0.0.0/0, ::/0
PersistentKeepalive = 25"
    echo "@file $(echo "$file" | base64 -w0) $name"
    echo "@qr $(command -v qrencode >/dev/null && echo "$file" | qrencode -t PNG -s 6 -m 3 -o - | base64 -w0) $name"
}
for device in "$@"; do add_device "$device"; done

say "Switching the VPN on"
systemctl enable -q wg-quick@stoa 2>/dev/null
if ip link show stoa >/dev/null 2>&1; then
    wg-quick strip stoa | wg syncconf stoa /dev/stdin    # the other devices stay connected
else
    systemctl restart wg-quick@stoa
fi
ip link show stoa >/dev/null 2>&1 || die "WireGuard doesn't start on the server."
# Security updates by itself, with a restart at night if one needs it: nobody looks after this server.
cat >/etc/apt/apt.conf.d/52stoa-vpn <<'END'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
Unattended-Upgrade::Automatic-Reboot "true";
Unattended-Upgrade::Automatic-Reboot-Time "04:30";
END
chmod 644 /etc/apt/apt.conf.d/52stoa-vpn /etc/sysctl.d/60-stoa-vpn.conf
echo "@done"
