#!/usr/bin/env bash
# Build Stoa's newer graphics engine into a directory, e.g. $ROOT/usr/lib/stoa/compositor:
#
#   ./build-compositor.sh DEST
#   ./build-compositor.sh --deps     # print the Ubuntu packages the build needs
#
# The engine is labwc 0.9 with wlroots 0.19 built in, plus Xwayland 24.1: newer than Ubuntu 24.04 ships.
# What that brings:
#   - explicit sync: frames reach the screen in step with the GPU, which fixes the stutter, judder and
#     flicker NVIDIA cards have on older Wayland compositors (driver 555 or later)
#   - tearing control, so full-screen games can skip a frame of lag like they do on Windows
#   - a year and a half of labwc and wlroots fixes
# Everything lives under /usr/lib/stoa/compositor, with its own newer libwayland and pixman, which only
# the engine loads (through its RUNPATH), so apps never see them. Ubuntu's labwc stays installed as the
# fallback that stoa-session switches back to if the new engine fails.
#
# The sources are the upstream release tarballs as Ubuntu's archive serves them, checked against the
# hashes pinned below. The result is cached, keyed by this script's own hash.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
PREFIX=/usr/lib/stoa/compositor
MIRROR="${UBUNTU_MIRROR:-http://archive.ubuntu.com/ubuntu}"
log() { printf '\033[1;34m==> %s\033[0m\n' "$*"; }

# path in the archive's pool, sha256
SOURCES=(
  "main/w/wayland/wayland_1.24.0.orig.tar.gz c6d416e207d4d80d2577c316ce1554062b37f6e8776f81f25fb4f5a3515590f7"
  "main/p/pixman/pixman_0.46.4.orig.tar.gz d09c44ebc3bd5bee7021c79f922fe8fb2fb57f7320f55e97ff9914d2346a591c"
  "main/x/xorgproto/xorgproto_2025.1.orig.tar.gz d6f89f65bafb8c9b735e0515882b8a1511e8e864dde5e9513e191629369f2256"
  "main/x/xwayland/xwayland_24.1.10.orig.tar.xz 459762be8ea046c94386687d77a87add6073868bee14f02913eafebb945b7aa0"
  "universe/w/wlroots/wlroots_0.19.2.orig.tar.bz2 804bd3eab10f03556628c4e977351b0b1b17bc34084342dfaff5086c54ce1fa0"
  "universe/libs/libsfdo/libsfdo_0.1.4.orig.tar.xz 8f384d708b1882d9c04cb42700b1af77dda0921a733f583824b096038fdfe143"
  "universe/l/labwc/labwc_0.9.3.orig.tar.xz deda3c37098b03eccbe4cc82662efde96570981910f1ae910f18156cbbaa231e"
)

# Ubuntu 24.04 packages the build needs (wayland-protocols comes from noble-updates: 1.41 or later).
BUILD_DEPS=(
  meson ninja-build pkgconf gettext glslang-tools hwdata xz-utils bzip2
  libexpat1-dev libffi-dev wayland-protocols
  libdrm-dev libgbm-dev libegl-dev libgles-dev libvulkan-dev libinput-dev libseat-dev libudev-dev
  libdisplay-info-dev liblcms2-dev libxkbcommon-dev
  libxcb1-dev libxcb-composite0-dev libxcb-dri3-dev libxcb-ewmh-dev libxcb-icccm4-dev libxcb-present-dev
  libxcb-render0-dev libxcb-render-util0-dev libxcb-res0-dev libxcb-shm0-dev libxcb-xfixes0-dev
  libxcb-xinput-dev
  libxml2-dev libglib2.0-dev libcairo2-dev libpango1.0-dev librsvg2-dev libpng-dev
  libepoxy-dev libxshmfence-dev libxcvt-dev libxfont-dev libxkbfile-dev libxau-dev libxdmcp-dev
  libtirpc-dev libgcrypt20-dev libdecor-0-dev libsystemd-dev libbsd-dev xtrans-dev
  xfonts-utils mesa-common-dev
)
if [[ "${1:-}" == "--deps" ]]; then echo "${BUILD_DEPS[*]}"; exit 0; fi

DEST="${1:?usage: build-compositor.sh DEST | --deps}"
KEY="$(sha256sum "$0" | cut -c1-16)"
CACHE="${COMPOSITOR_CACHE:-$HERE/work/compositor}"
OUT="$CACHE/out"

if [[ "$(cat "$OUT/.key" 2>/dev/null)" != "$KEY" ]]; then
  log "Building the new graphics engine (labwc 0.9.3, wlroots 0.19.2, Xwayland 24.1.10)"
  DL="$CACHE/dl" SRC="$CACHE/src" BLD="$CACHE/build" STAGE="$CACHE/stage" TOOLS="$CACHE/tools" PC="$CACHE/pc"
  rm -rf "$SRC" "$BLD" "$STAGE" "$TOOLS" "$PC" "$OUT"
  mkdir -p "$DL" "$SRC" "$BLD" "$STAGE" "$PC"

  for s in "${SOURCES[@]}"; do
    read -r path sum <<<"$s"
    f="$DL/$(basename "$path")"
    if ! echo "$sum  $f" | sha256sum -c --quiet 2>/dev/null; then
      curl -fsSL --retry 4 --retry-delay 5 -o "$f.part" "$MIRROR/pool/$path"
      echo "$sum  $f.part" | sha256sum -c --quiet || { echo "checksum mismatch: $path" >&2; exit 1; }
      mv "$f.part" "$f"
    fi
    tar -xf "$f" -C "$SRC"
  done

  # Ubuntu's system copies are older than this needs; the build sees the new ones first.
  export PKG_CONFIG_PATH="$PC:$TOOLS/share/pkgconfig"
  LINK="-Wl,-rpath,$PREFIX/lib -Wl,--enable-new-dtags"
  common=(--prefix="$PREFIX" --libdir=lib --buildtype=release --wrap-mode=nodownload)
  build() {  # build NAME SRCDIR [meson options...]: build and install into the staging tree
    local name="$1" dir="$2"; shift 2
    log "  $name"
    meson setup "$BLD/$name" "$dir" "${common[@]}" -Dc_link_args="$LINK" "$@" >"$BLD/$name.log" 2>&1 \
      || { tail -40 "$BLD/$name.log"; exit 1; }
    ninja -C "$BLD/$name" >>"$BLD/$name.log" 2>&1 || { tail -60 "$BLD/$name.log"; exit 1; }
    DESTDIR="$STAGE" meson install -C "$BLD/$name" --no-rebuild --skip-subprojects >>"$BLD/$name.log" 2>&1
  }
  stage_pc() {  # let later steps build against the staged libraries
    local f
    for f in "$STAGE$PREFIX"/{lib,share}/pkgconfig/*.pc; do
      [[ -e "$f" ]] || continue
      sed "s|^prefix=.*|prefix=$STAGE$PREFIX|" "$f" > "$PC/$(basename "$f")"
    done
  }

  build wayland "$SRC/wayland-1.24.0" -Ddocumentation=false -Dtests=false -Ddtd_validation=false \
    -Dicon_directory=/usr/share/icons
  stage_pc
  build pixman "$SRC/pixman-0.46.4" -Dtests=disabled -Ddemos=disabled -Dgtk=disabled -Dlibpng=disabled \
    -Dopenmp=disabled
  stage_pc

  log "  xorgproto (headers for building Xwayland only)"
  meson setup "$BLD/xorgproto" "$SRC/xorgproto-2025.1" --prefix="$TOOLS" >"$BLD/xorgproto.log" 2>&1
  meson install -C "$BLD/xorgproto" >>"$BLD/xorgproto.log" 2>&1

  # No libei: it passes simulated input through a desktop portal that labwc doesn't provide.
  build xwayland "$SRC/xwayland-24.1.10" -Dxwayland_ei=false -Dxvfb=false \
    -Ddocs=false -Ddevel-docs=false -Ddocs-pdf=false \
    -Dxkb_dir=/usr/share/X11/xkb -Dxkb_output_dir=/var/lib/xkb -Dxkb_bin_dir=/usr/bin \
    -Dbuilder_string="Stoa graphics engine"
  # wlroots runs Xwayland from the path in this file, so it keeps the real install path.
  cp "$STAGE$PREFIX/lib/pkgconfig/xwayland.pc" "$PC/xwayland.pc"

  # wlroots and libsfdo are built into labwc (statically), as labwc's own build supports.
  mv "$SRC/wlroots-0.19.2" "$SRC/labwc-0.9.3/subprojects/wlroots"
  mv "$SRC/libsfdo-0.1.4" "$SRC/labwc-0.9.3/subprojects/libsfdo"
  build labwc "$SRC/labwc-0.9.3" -Dxwayland=enabled -Dsvg=enabled -Dicon=enabled -Dnls=enabled \
    -Dman-pages=disabled \
    --force-fallback-for=wlroots-0.19,libsfdo-basedir,libsfdo-desktop,libsfdo-icon \
    -Dwlroots:xwayland=enabled -Dwlroots:backends=drm,libinput,x11 -Dwlroots:renderers=gles2,vulkan \
    -Dwlroots:session=enabled -Dwlroots:libliftoff=disabled -Dwlroots:xcb-errors=disabled \
    -Dwlroots:color-management=enabled -Dwlroots:icon_directory=/usr/share/icons

  log "  collecting"
  mkdir -p "$OUT/bin" "$OUT/lib" "$OUT/share/licenses"
  cp -a "$STAGE$PREFIX/bin/labwc" "$STAGE$PREFIX/bin/Xwayland" "$OUT/bin/"
  for f in "$STAGE$PREFIX/bin/labwc-"*; do [[ -e "$f" ]] && cp -a "$f" "$OUT/bin/"; done
  cp -a "$STAGE$PREFIX"/lib/lib{wayland-client,wayland-server,wayland-cursor,wayland-egl,pixman-1}.so.* "$OUT/lib/"
  [[ -d "$STAGE$PREFIX/lib/xorg" ]] && cp -a "$STAGE$PREFIX/lib/xorg" "$OUT/lib/"
  [[ -d "$STAGE$PREFIX/share/locale" ]] && cp -a "$STAGE$PREFIX/share/locale" "$OUT/share/"
  lic() { mkdir -p "$OUT/share/licenses/$1"; cp "$2" "$OUT/share/licenses/$1/"; }
  lic labwc "$SRC/labwc-0.9.3/LICENSE"
  lic wlroots "$SRC/labwc-0.9.3/subprojects/wlroots/LICENSE"
  lic libsfdo "$SRC/labwc-0.9.3/subprojects/libsfdo/LICENSE"
  lic wayland "$SRC/wayland-1.24.0/COPYING"
  lic pixman "$SRC/pixman-0.46.4/COPYING"
  lic xwayland "$SRC/xwayland-24.1.10/COPYING"
  {
    echo "Stoa graphics engine: labwc 0.9.3 (with wlroots 0.19.2 and libsfdo 0.1.4 built in), Xwayland 24.1.10,"
    echo "libwayland 1.24.0 and pixman 0.46.4, built unmodified from these source tarballs:"
    for s in "${SOURCES[@]}"; do read -r path sum <<<"$s"; echo "  $MIRROR/pool/$path"; echo "    sha256 $sum"; done
    echo "The build script is linux/build-compositor.sh in Stoa's source."
  } > "$OUT/share/licenses/SOURCES"
  strip --strip-unneeded "$OUT"/bin/* "$OUT"/lib/*.so.* 2>/dev/null || true
  echo "labwc 0.9.3, wlroots 0.19.2, Xwayland 24.1.10" > "$OUT/VERSION"
  echo "$KEY" > "$OUT/.key"
  rm -rf "$SRC" "$BLD" "$STAGE" "$TOOLS" "$PC"
fi

log "Installing the new graphics engine into $DEST"
rm -rf "$DEST"
mkdir -p "$DEST"
cp -a "$OUT/." "$DEST/"
rm -f "$DEST/.key"
du -sh "$DEST" | cut -f1 | xargs -I{} echo "graphics engine size: {}"
