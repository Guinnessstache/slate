#!/usr/bin/env bash
# Builds slate.iso. Run as root on Debian 13 (trixie): in Docker (see docker-build.sh),
# a Debian VM, or WSL2 Debian with this folder inside the Linux filesystem (not /mnt/c).
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
SHELL_SRC=$(cd "${SLATE_SHELL_SRC:-$HERE/../slate-shell}" 2>/dev/null && pwd) || {
  echo "Can't find the slate-shell folder next to slate-live (or set SLATE_SHELL_SRC)."; exit 1; }

[ "$(id -u)" -eq 0 ] || { echo "Run as root: sudo ./build.sh"; exit 1; }
case "$HERE" in
  /mnt/*) echo "Move slate-live into the Linux filesystem (e.g. ~/slate). Windows drives break the chroot."; exit 1 ;;
esac
grep -q 'ID=debian' /etc/os-release || echo "Warning: not Debian. live-build from other distros may not build trixie cleanly."

# 1. Tools
if ! command -v lb >/dev/null || ! command -v wget >/dev/null || ! command -v unzip >/dev/null \
   || ! command -v gcc >/dev/null || ! command -v wayland-scanner >/dev/null || [ ! -f /usr/include/wayland-client.h ]; then
  apt-get update
  apt-get install -y --no-install-recommends live-build wget unzip ca-certificates gcc libc6-dev libwayland-dev libwayland-bin
fi

# 2. Electron for Linux x64: the official release zip, checked against Electron's published SHA-256 sums
CACHE=$HERE/.cache
EV=$(sed -n 's/.*"electron": *"\([0-9][^"]*\)".*/\1/p' "$SHELL_SRC/package.json")
[ -n "$EV" ] || { echo "Couldn't read the Electron version from slate-shell/package.json"; exit 1; }
ZIP="electron-v$EV-linux-x64.zip"
DIST=$CACHE/electron-$EV
if [ ! -x "$DIST/electron" ]; then
  mkdir -p "$CACHE"
  BASE="https://github.com/electron/electron/releases/download/v$EV"
  echo "Downloading Electron $EV..."
  # Retries: GitHub's download servers fail a request now and then (exit code 4, network failure)
  GET="wget --tries=5 --waitretry=10 --retry-connrefused --retry-on-http-error=429,500,502,503,504 --timeout=60"
  $GET -q --show-progress -O "$CACHE/$ZIP" "$BASE/$ZIP" ||
    { echo "Couldn't download Electron $EV ($BASE/$ZIP) after 5 tries"; exit 1; }
  echo "Downloading Electron's SHA-256 sums..."
  $GET -q -O "$CACHE/SHASUMS256.txt" "$BASE/SHASUMS256.txt" ||
    { echo "Couldn't download $BASE/SHASUMS256.txt after 5 tries"; exit 1; }
  ( cd "$CACHE" && grep " \*$ZIP\$" SHASUMS256.txt | sha256sum -c - )
  rm -rf "$DIST"
  mkdir -p "$DIST"
  unzip -q "$CACHE/$ZIP" -d "$DIST"
fi

# 3. Put the shell into the image
OPT=$HERE/config/includes.chroot/opt/slate
rm -rf "$OPT"
mkdir -p "$OPT/app"
cp -r "$SHELL_SRC/main.js" "$SHELL_SRC/preload.js" "$SHELL_SRC/package.json" "$SHELL_SRC/renderer" "$OPT/app/"
cp -a "$DIST" "$OPT/electron"

# The window-list helper the taskbar uses (helper/slate-toplevels.c)
mkdir -p "$OPT/bin"
bash "$HERE/helper/build-helper.sh" "$OPT/bin/slate-toplevels"

# Build stamp: Slate shows it in Settings > About and warns when the image gets old.
APP_VERSION=$(sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' "$SHELL_SRC/package.json" | head -1)
VERSION=${SLATE_VERSION:-$APP_VERSION-local}
COMMIT=${SLATE_COMMIT:-$(git -C "$SHELL_SRC" rev-parse --short HEAD 2>/dev/null || echo unknown)}
BUILT=$(date -u +%Y-%m-%dT%H:%M:%SZ)
printf '{"version":"%s","built":"%s","commit":"%s","electron":"%s"}\n' "$VERSION" "$BUILT" "${COMMIT:0:12}" "$EV" > "$OPT/app/build.json"
echo "Build stamp: $(cat "$OPT/app/build.json")"
chmod 755 "$HERE"/config/includes.chroot/usr/local/bin/* "$HERE"/config/hooks/normal/*.hook.chroot "$HERE/auto/config"

# 4. Build
cd "$HERE"
lb clean
lb config
lb build 2>&1 | tee build.log

ISO=$(ls -1t ./*.iso 2>/dev/null | head -1 || true)
[ -n "$ISO" ] || { echo "Build failed: see build.log"; exit 1; }
mv "$ISO" slate.iso
echo
echo "Done: $(du -h slate.iso | cut -f1)  $HERE/slate.iso"
