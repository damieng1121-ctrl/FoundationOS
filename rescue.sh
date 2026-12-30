#!/bin/bash
# Repair a Stoa PC you can't sign in to, from a Stoa USB stick. Any version of the stick will do, however old.
#
# Start the PC from the stick, connect to the internet, open the Terminal and run these two commands. (They avoid | and
# other symbols that sit on different keys on UK and US keyboards: the stick starts with the US layout.)
#   curl -O https://raw.githubusercontent.com/damieng1121-ctrl/foundationos/HEAD/rescue.sh
#   sudo bash rescue.sh
#
# It finds the Stoa installed on this PC, shows its usernames, installs the newest update into it, and can set a new
# password. Files, apps and settings stay as they are: nothing is formatted or deleted.

M=/run/stoa-rescue
R=$M/root

say()  { printf '\n\033[1;36m%s\033[0m\n' "$*"; }
stop() { printf '\n\033[1;31m%s\033[0m\n' "$*"; exit 1; }
ask()  { local answer=''; read -r -p "$1 " answer; printf '%s' "$answer"; }

attach() {  # attach DEVICE FOLDER look|use
  local type opts=rw
  type=$(lsblk -dno FSTYPE "$1")
  [ "$3" = use ] || case "$type" in  # look without touching anything, not even an unfinished journal
    ext4) opts=ro,noload ;; xfs) opts=ro,norecovery ;; *) opts=ro,rescue=nologreplay ;;
  esac
  mkdir -p "$2"
  { [ "$type" = btrfs ] && mount -o "$opts,subvol=@" "$1" "$2" 2>/dev/null; } || mount -o "$opts" "$1" "$2" 2>/dev/null
}

find_stoa() {  # a line for each Stoa on this PC: when it was last used (seconds), device, version, drive
  local dev type at used
  lsblk -rpno PATH,FSTYPE | while read -r dev type; do
    case "$type" in ext4|btrfs|xfs) ;; *) continue ;; esac
    at=$(findmnt -rno TARGET -S "$dev" | head -n 1)
    case "$at" in
      '') ;;
      /media/*|/run/media/*)  # opened in Files
        umount "$dev" 2>/dev/null || { echo "  $dev is in use. Close Files, then run this again to include it." >&2; continue; } ;;
      *) continue ;;
    esac
    attach "$dev" "$M/look" look || continue
    if [ -x "$M/look/usr/lib/stoa/fpkg-helper" ] && [ -s "$M/look/etc/passwd" ]; then
      used=$(stat -c %Y "$M"/look/var/log/{wtmp,syslog,lightdm/lightdm.log} "$M"/look/var/lib/systemd/timesync/clock \
        2>/dev/null | sort -n | tail -n 1)
      printf '%s\t%s\t%s\t%s\n' "${used:-0}" "$dev" "$(cat "$M/look/usr/share/stoa/VERSION" 2>/dev/null || echo '?')" \
        "$(lsblk -nso TYPE,SIZE,MODEL "$dev" | awk '$1 == "disk" { s = $2; $1 = $2 = ""; sub(/^ +/, ""); print $0 " (" s ")"; exit }')"
    fi
    umount "$M/look"
  done
}

people() {  # the accounts in the installed Stoa: username, full name
  awk -F: '$3 >= 1000 && $3 < 60000 && $7 !~ /(nologin|false)$/ { sub(/,.*/, "", $5); print $1 "\t" $5 }' "$R/etc/passwd"
}

in_stoa() { chroot "$R" /usr/bin/env PATH=/usr/sbin:/usr/bin:/sbin:/bin HOME=/root DEBIAN_FRONTEND=noninteractive "$@"; }

close_all() {
  cd / || return
  sync
  mountpoint -q "$M" && { umount -R "$M" 2>/dev/null || umount -Rl "$M"; }
}

main() {
  local -a found
  local i n used dev version drive free at log why='' user names
  [ "$(id -u)" = 0 ] || stop "This needs sudo: run the whole line as shown."
  grep -q boot=casper /proc/cmdline || [ "$(findmnt -no FSTYPE /)" = overlay ] || stop "Start this PC from the Stoa USB stick first, then run this there."
  trap close_all EXIT
  mkdir -p "$M"
  # Drives are opened below a private folder. Otherwise the USB session's services each keep a copy open.
  mountpoint -q "$M" || { mount -t tmpfs tmpfs "$M" && mount --make-private "$M"; } || stop "The drives couldn't be opened."

  say "Looking for Stoa on this PC's drives..."
  mapfile -t found < <(find_stoa | sort -rn)
  if [ "${#found[@]}" = 0 ]; then
    if lsblk -rno FSTYPE | grep -q crypto_LUKS; then
      stop "One of the drives is encrypted. Open it in Files first (it asks for the password), then run this again."
    fi
    stop "There's no installed Stoa on this PC's drives."
  fi
  for i in "${!found[@]}"; do
    IFS=$'\t' read -r used dev version drive <<< "${found[i]}"
    printf '  %s. Stoa %s on %s\n     last used %s\n' "$((i + 1))" "$version" "$drive" "$(date -d "@$used" '+%A %-d %B %Y, %H:%M')"
  done
  n=1
  if [ "${#found[@]}" -gt 1 ]; then
    n=$(ask "Which one? Type its number, or press Enter for 1 (the last one used):")
    case "${n:=1}" in *[!0-9]*) stop "That isn't one of the numbers. Nothing was changed." ;; esac
    { [ "$n" -ge 1 ] && [ "$n" -le "${#found[@]}" ]; } || stop "That isn't one of the numbers. Nothing was changed."
  fi
  IFS=$'\t' read -r used dev version drive <<< "${found[n - 1]}"

  # An ext4 drive that was switched off mid-write: repair what's safe to repair, as every start-up does.
  if [ "$(lsblk -dno FSTYPE "$dev")" = ext4 ]; then
    e2fsck -p "$dev" > "$M/check" 2>&1
    [ $? -lt 4 ] || { cat "$M/check"; stop "The drive has errors that need a closer look. Nothing was changed."; }
  fi
  attach "$dev" "$R" use || stop "That drive couldn't be opened."
  mount --rbind /dev "$R/dev" && mount --make-rslave "$R/dev"
  mount --rbind /sys "$R/sys" && mount --make-rslave "$R/sys"
  mount -t proc proc "$R/proc"
  mount -t tmpfs tmpfs "$R/run"
  mkdir -p "$R/run/lock" "$R/run/systemd/resolve"
  cat /etc/resolv.conf > "$R/run/systemd/resolve/stub-resolv.conf"
  for at in /boot /boot/efi /home; do  # only where they're on their own
    awk -v at="$at" '$1 !~ /^#/ && $2 == at { found = 1 } END { exit !found }' "$R/etc/fstab" || continue
    in_stoa mount "$at" 2>/dev/null || [ "$at" != /boot ] || stop "Its start-up partition couldn't be opened. Nothing was changed."
  done

  names=$(people | awk -F'\t' '{ print "  " $1 ($2 != "" && $2 != $1 ? "  (" $2 ")" : "") }')
  say "Usernames on it:"
  echo "$names"
  # What stopped the desktop last time, before the update replaces the log.
  log=$(find "$R/home" -mindepth 3 -maxdepth 3 -path '*/.cache/stoa-session.log' -printf '%T@ %p\n' 2>/dev/null | sort -rn | head -n 1 | cut -d' ' -f2-)
  [ -z "$log" ] || why=$(grep -av "Warning\|not a boolean\|xkbcomp\|XKEYBOARD" "$log" | tail -n 12 | cut -c1-150)

  free=$(df -BM --output=avail "$R" | tail -n 1 | tr -dc 0-9)
  if [ "${free:-0}" -lt 1500 ]; then
    stop "Only ${free} MB is free on that drive. That alone can stop people signing in, and the update needs 1500 MB. Open the drive in Files, clear some space, then run this again."
  fi

  say "Installing the newest Stoa into it. This takes a few minutes, and the last step can look stuck for a while."
  in_stoa dpkg --configure -a  # finish anything an interrupted update left half done
  in_stoa /usr/lib/stoa/fpkg-helper os-update || stop "The update didn't finish: the reason is just above. It's safe to run this again."
  # The login screen remembers which kind of desktop was picked last. Go back to the normal one.
  for at in "$R"/var/cache/lightdm/dmrc/*.dmrc "$R"/home/*/.dmrc "$R"/var/lib/AccountsService/users/*; do
    [ ! -f "$at" ] || sed -i 's/^\(X\?Session\)=.*/\1=stoa/' "$at"
  done
  at=$R/var/lib/lightdm/.cache/lightdm-gtk-greeter/state
  [ ! -f "$at" ] || sed -i 's/^last-session=.*/last-session=stoa/' "$at"

  user=$(people | cut -f1)
  if [ "$(wc -l <<< "$user")" -gt 1 ]; then
    user=$(ask "To set a new password, type the username it's for, or press Enter to skip:")
    [ -z "$user" ] || people | cut -f1 | grep -qxF -- "$user" || { echo "There's no username \"$user\"."; user=''; }
  else
    case "$(ask "Set a new password for $user? Type y for yes, or press Enter to keep the old one:")" in [yY]*) ;; *) user='' ;; esac
  fi
  if [ -n "$user" ]; then
    echo "Use only letters and numbers for now: symbols can sit on different keys here than on your login screen."
    echo "Nothing shows while you type it."
    in_stoa passwd "$user" || in_stoa passwd "$user" || echo "The password wasn't changed."
  fi

  if [ -n "$why" ]; then
    say "What the desktop said last time (send a photo of this if it still doesn't start):"
    echo "$why"
  fi
  say "Done: Stoa on $drive is now version $(cat "$R/usr/share/stoa/VERSION"). Usernames on it:"
  echo "$names"
  echo
  echo "Now restart the PC, and take the USB stick out when it asks."
}

main "$@" < /dev/tty
exit
