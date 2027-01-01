#!/usr/bin/env bash
# Build the Stoa update package: stoa-desktop_<version>_amd64.deb
#
#   ./linux/build-update.sh          # -> linux/out/stoa-desktop_<version>_amd64.deb
#
# The package holds everything Stoa adds on top of Ubuntu (overlay/, the shell's Rust helper,
# Stoa AI's Python libraries). Installing it on a running Stoa system updates the desktop, apps
# and settings in place - no reinstall:
#
#   sudo apt install ./stoa-desktop_<version>_amd64.deb
#
# It does not change the kernel or the base system; those update through `stoa update`.
# Needs: dpkg-deb, python3-pip, cargo (or a prebuilt shell/toplevels/target/release/stoa-toplevels).
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
OUT="${OUT:-$HERE/out}"
BASE="$(cat "$HERE/VERSION")"
# Every commit gets a higher version, so apt always sees a newer build as an upgrade.
COUNT="$(git -C "$HERE" rev-list --count HEAD 2>/dev/null || date -u +%Y%m%d%H%M)"
VERSION="${BASE}+${COUNT}"
PKG="stoa-desktop_${VERSION}_amd64.deb"
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

log() { printf '\033[1;34m==> %s\033[0m\n' "$*"; }

# Files Stoa replaces that belong to Ubuntu packages. They are moved aside ("diverted") so
# those packages' own updates never overwrite Stoa's versions. Keep in sync with overlay/.
DIVERTED=(
  /etc/xdg/labwc/rc.xml
  /etc/xdg/labwc/menu.xml
  /etc/xdg/labwc/autostart
  /etc/xdg/foot/foot.ini
  /etc/lightdm/lightdm-gtk-greeter.conf
  /etc/gtk-3.0/settings.ini
  /etc/xdg/Thunar/uca.xml
)

log "Staging Stoa ${VERSION}"
cp -a "$HERE/overlay/." "$STAGE/"
find "$STAGE" -name "__pycache__" -prune -exec rm -rf {} +
mkdir -p "$STAGE/usr/share/stoa"
# The update signing key's public half: from then on this PC only accepts updates signed with it.
if [ -n "${STOA_SIGNING_KEY:-}" ]; then
  "$HERE/tools/sign-manifest.sh" --public > "$STAGE/usr/share/stoa/update-key.pem"
  log "Updates from this build on must be signed"
fi
echo "$VERSION" > "$STAGE/usr/share/stoa/VERSION"
# What's new: the recent change titles, shown after updating (Updates app, sign-in notification).
git -C "$HERE" log -25 --no-merges --format='%s' 2>/dev/null \
  | grep -viE '^(ci|build|wip|merge|fixup|test)[:( ]' | head -15 | sed 's/^/• /' > "$STAGE/usr/share/stoa/whats-new.txt" || true

bin="$HERE/shell/toplevels/target/release/stoa-toplevels"
if command -v cargo >/dev/null 2>&1; then
  log "Building stoa-toplevels"
  (cd "$HERE/shell/toplevels" && cargo build --release --quiet)
fi
[[ -x "$bin" ]] || { echo "stoa-toplevels is not built: install Rust (https://rustup.rs)" >&2; exit 1; }
install -D -m 0755 "$bin" "$STAGE/usr/lib/stoa/stoa-toplevels"

"$HERE/build-llama.sh" "$STAGE/usr/lib/stoa/llama"   # Stoa AI Local engine
"$HERE/build-compositor.sh" "$STAGE/usr/lib/stoa/compositor"   # the new graphics engine (Settings > Display)

log "Adding Stoa AI libraries"
python3 -m pip install --quiet --no-cache-dir --disable-pip-version-check \
  --target "$STAGE/usr/lib/stoa/vendor" --python-version 3.12 --implementation cp \
  --platform manylinux2014_x86_64 --platform manylinux_2_17_x86_64 --only-binary=:all: \
  "anthropic==2.8.0" "openai==3.55.0"
find "$STAGE/usr/lib/stoa/vendor" -name "__pycache__" -prune -exec rm -rf {} +

chmod 0755 "$STAGE"/usr/bin/fpkg "$STAGE"/usr/bin/stoa-* "$STAGE"/usr/lib/stoa/fpkg-helper "$STAGE"/usr/lib/stoa/drives-helper \
  "$STAGE"/usr/lib/stoa/install-bootloader-pkg "$STAGE"/usr/lib/stoa/select-session \
  "$STAGE"/usr/lib/stoa/app-names "$STAGE"/usr/lib/stoa/fix-wine "$STAGE"/usr/lib/stoa/security-helper "$STAGE"/usr/lib/stoa/users-helper "$STAGE"/usr/lib/stoa/dualboot-check
[[ -d "$STAGE/etc/sudoers.d" ]] && find "$STAGE/etc/sudoers.d" -type f -exec chmod 0440 {} +

mkdir -p "$STAGE/DEBIAN"
size="$(du -sk --exclude=DEBIAN "$STAGE" | cut -f1)"
cat > "$STAGE/DEBIAN/control" <<EOF
Package: stoa-desktop
Version: ${VERSION}
Architecture: amd64
Maintainer: Stoa <stoa@localhost>
Installed-Size: ${size}
Depends: python3 (>= 3.12), python3-gi, python3-gi-cairo, python3-yaml, gir1.2-gtk-3.0,
 gir1.2-gtklayershell-0.1, gir1.2-webkit2-4.1, labwc, xwayland, foot, thunar, grim, slurp, swaylock,
 wl-clipboard, wlr-randr, libnotify-bin, xdg-utils, flatpak, mesa-vulkan-drivers, gamemode,
 ubuntu-drivers-common, libsdl2-2.0-0, libopengl0, cups, cups-browsed, cups-filters, ipp-usb,
 avahi-daemon, libnss-mdns, system-config-printer, simple-scan, sane-airscan,
 printer-driver-gutenprint, printer-driver-hpcups, hplip, printer-driver-brlaser,
 printer-driver-splix, printer-driver-foo2zjs, printer-driver-c2esp, printer-driver-ptouch, openprinting-ppds,
 systemd-zram-generator, ntfs-3g, os-prober, unattended-upgrades, openssl, pciutils, usbutils, p7zip-full, innoextract, unar, vulkan-tools, webp-pixbuf-loader, heif-gdk-pixbuf, libheif-plugin-libde265, libavif-gdk-pixbuf, libvulkan1, libgomp1, ufw, apparmor, apparmor-utils, clamav, clamav-freshclam, inotify-tools, cryptsetup, cryptsetup-initramfs, clevis, clevis-luks, clevis-tpm2, clevis-initramfs, tpm2-tools
Section: x11
Priority: optional
Description: Stoa desktop, apps and settings
 Stoa Shell (bar, menu, desktop), Stoa AI, the Stoa Store and package
 manager, Settings and the rest of what makes Ubuntu into Stoa.
EOF

cat > "$STAGE/DEBIAN/preinst" <<EOF
#!/bin/sh
set -e
if [ "\$1" = install ] || [ "\$1" = upgrade ]; then
  for f in ${DIVERTED[*]}; do
    dpkg-divert --package stoa-desktop --add --rename --divert "\$f.ubuntu" "\$f" >/dev/null
  done
fi
EOF

# When Ubuntu's Wine is installed again or updated, dpkg runs the postinst with "triggered".
cat > "$STAGE/DEBIAN/triggers" <<'EOF'
interest-noawait /usr/lib/x86_64-linux-gnu/wine/x86_64-windows
interest-noawait /usr/lib/i386-linux-gnu/wine/i386-windows
EOF

cat > "$STAGE/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
if [ "$1" = configure ] || [ "$1" = triggered ]; then /usr/lib/stoa/fix-wine || true; fi
[ "$1" = configure ] || exit 0
systemctl daemon-reload 2>/dev/null || true
systemctl enable stoa-refresh.timer stoa-select-session.service stoa-encrypt.service 2>/dev/null || true
gtk-update-icon-cache -f /usr/share/icons/hicolor 2>/dev/null || true
/usr/lib/stoa/app-names || true
update-alternatives --install /usr/bin/x-terminal-emulator x-terminal-emulator /usr/bin/stoa-terminal 60 >/dev/null || true
update-desktop-database /usr/share/applications 2>/dev/null || true
update-mime-database /usr/share/mime 2>/dev/null || true
dconf update 2>/dev/null || true
# Stoa start-up screen (Plymouth): set it up once the spinner theme's images are available.
if [ -d /usr/share/plymouth/themes/spinner ] && [ -f /usr/share/plymouth/themes/stoa/stoa.plymouth ]; then
  for f in /usr/share/plymouth/themes/spinner/*.png; do
    case "$(basename "$f")" in bgrt-fallback.png|watermark.png) ;; *) [ -e "/usr/share/plymouth/themes/stoa/$(basename "$f")" ] || cp "$f" /usr/share/plymouth/themes/stoa/ ;; esac
  done
  if [ "$(readlink -f /etc/alternatives/default.plymouth 2>/dev/null)" != /usr/share/plymouth/themes/stoa/stoa.plymouth ]; then
    update-alternatives --install /usr/share/plymouth/themes/default.plymouth default.plymouth \
      /usr/share/plymouth/themes/stoa/stoa.plymouth 200 >/dev/null
    update-alternatives --set default.plymouth /usr/share/plymouth/themes/stoa/stoa.plymouth >/dev/null
    update-initramfs -u >/dev/null 2>&1 || true
  fi
fi
sysctl --system >/dev/null 2>&1 || true
# Disk schedulers (/etc/udev/rules.d/60-stoa-iosched.rules): apply now, no restart needed.
modprobe bfq >/dev/null 2>&1 || true
udevadm control --reload >/dev/null 2>&1 || true
udevadm trigger --subsystem-match=block --action=change >/dev/null 2>&1 || true
# Security updates install by themselves (every edition).
[ -f /etc/apt/apt.conf.d/20auto-upgrades ] || printf 'APT::Periodic::Update-Package-Lists "1";\nAPT::Periodic::Unattended-Upgrade "1";\n' > /etc/apt/apt.conf.d/20auto-upgrades
# NVIDIA: the display-mode setting (/etc/modprobe.d/stoa-nvidia.conf) must be in the start-up image too.
if dpkg-query -W -f '${Status}' 'nvidia-driver-*' 2>/dev/null | grep -q "ok installed"; then
  update-initramfs -u >/dev/null 2>&1 || true
fi
# Start-up menu: find Windows alongside Stoa (GRUB settings in /etc/default/grub.d/60-stoa-dualboot.cfg).
[ -f /boot/grub/grub.cfg ] && update-grub >/dev/null 2>&1 || true
# Xfce's "Set as wallpaper" in Files only works with Xfce's desktop; Stoa has its own (Files > right-click >
# "Set as desktop wallpaper"), so switch the Xfce one off.
P=/usr/lib/x86_64-linux-gnu/thunarx-3/thunar-wallpaper-plugin.so
[ -e "$P.stoa-disabled" ] || dpkg-divert --package stoa-desktop --rename --divert "$P.stoa-disabled" --add "$P" >/dev/null

# Security defaults, once: firewall on (incoming blocked), daily virus signature updates.
if [ ! -e /var/lib/stoa/security-defaults ]; then
  ufw --force enable >/dev/null 2>&1 || true
  systemctl enable --now clamav-freshclam.service >/dev/null 2>&1 || true
  mkdir -p /var/lib/stoa && touch /var/lib/stoa/security-defaults
fi
# Installers before 0.2.0+73 left /, /etc, /usr and Stoa's own files belonging to user number 1001: the PC's second
# account could change them, and systemd won't set up /tmp, /run and /var below folders a person owns. Put that right,
# once. (/usr/local is where people put their own things.)
if [ ! -e /var/lib/stoa/owners-fixed ]; then
  [ "$(stat -c %u /)" != 1001 ] || chown root / || true
  [ "$(stat -c %g /)" != 1001 ] || chgrp root / || true
  find /etc /usr -xdev -path /usr/local -prune -o -uid 1001 -exec chown -h root {} + 2>/dev/null || true
  find /etc /usr -xdev -path /usr/local -prune -o -gid 1001 -exec chgrp -h root {} + 2>/dev/null || true
  if [ -d /etc/polkit-1/rules.d ] && getent group polkitd >/dev/null; then  # as Ubuntu sets it up
    chown root:polkitd /etc/polkit-1/rules.d && chmod 0750 /etc/polkit-1/rules.d || true
  fi
  mkdir -p /var/lib/stoa && touch /var/lib/stoa/owners-fixed
fi
glib-compile-schemas /usr/share/glib-2.0/schemas 2>/dev/null || true
# Memory setting (/usr/lib/tmpfiles.d/stoa-memory.conf): apply now, no restart needed.
systemd-tmpfiles --create stoa-memory.conf >/dev/null 2>&1 || true
# Precompile Stoa's Python and the libraries it bundles. People can't write to /usr/lib/stoa, so without this
# every Stoa app recompiles its code each time it starts (Stoa AI: about 2 seconds more). Bytecode left over
# from files an earlier version had is removed first; unchanged files aren't compiled again.
python3 - >/dev/null 2>&1 <<'PY' || true
import os
for d, _dirs, files in os.walk("/usr/lib/stoa"):
    if os.path.basename(d) == "__pycache__":
        for f in files:
            if not os.path.exists(os.path.join(os.path.dirname(d), f.split(".")[0] + ".py")):
                os.remove(os.path.join(d, f))
PY
python3 -m compileall -q -j0 /usr/lib/stoa >/dev/null 2>&1 || true
# Packages this version makes use of and an older installation doesn't have: they follow as soon as apt is free.
[ ! -d /run/systemd/system ] || systemd-run --quiet --collect --no-block --unit=stoa-extras /usr/lib/stoa/fpkg-helper extras \
  >/dev/null 2>&1 || true
echo
echo "Stoa is updated to $(cat /usr/share/stoa/VERSION). Sign out and back in to use the new version."
EOF

cat > "$STAGE/DEBIAN/prerm" <<'EOF'
#!/bin/sh
set -e
if [ "$1" = remove ] && [ -e /etc/stoa/encrypt ]; then
  echo "Stoa is encrypting this PC's drive, and without Stoa it wouldn't start any more. Let that finish first." >&2
  exit 1
fi
# The Python bytecode postinst made: remove it so dpkg can remove Stoa's folders cleanly.
if [ "$1" = remove ]; then
  update-alternatives --remove x-terminal-emulator /usr/bin/stoa-terminal >/dev/null 2>&1 || true
  find /usr/lib/stoa -name __pycache__ -type d -prune -exec rm -rf {} + 2>/dev/null || true
fi
EOF

cat > "$STAGE/DEBIAN/postrm" <<EOF
#!/bin/sh
set -e
if [ "\$1" = remove ] || [ "\$1" = purge ]; then
  for f in ${DIVERTED[*]}; do
    dpkg-divert --package stoa-desktop --remove --rename --divert "\$f.ubuntu" "\$f" >/dev/null || true
  done
  P=/usr/lib/x86_64-linux-gnu/thunarx-3/thunar-wallpaper-plugin.so
  dpkg-divert --package stoa-desktop --remove --rename --divert "\$P.stoa-disabled" "\$P" >/dev/null 2>&1 || true
fi
EOF
chmod 0755 "$STAGE"/DEBIAN/{preinst,postinst,prerm,postrm}

mkdir -p "$OUT"
dpkg-deb --root-owner-group -Zxz --build "$STAGE" "$OUT/$PKG" >/dev/null
log "Done: $OUT/$PKG ($(du -h "$OUT/$PKG" | cut -f1))"
