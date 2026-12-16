#!/usr/bin/env bash
# Builds slate-server.iso: Debian 13's official network installer with an "Install Slate Server"
# boot entry that installs Debian unattended and sets Slate Server up on top.
#
#   sudo bash slate-server/iso/build-iso.sh [output-dir]
#
# Runs on Debian 13 (WSL works). Needs internet for the Debian installer image; the finished ISO
# also needs internet while it installs (packages come from deb.debian.org).
# SLATE_NETINST=/path/to/debian-13...-netinst.iso uses a local copy instead of downloading.
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)            # slate-server/iso
SRV=$(cd "$HERE/.." && pwd)                    # slate-server
OUT=${1:-$(cd "$SRV/.." && pwd)/out}
CACHE=${SLATE_SERVER_CACHE:-/var/cache/slate-server-iso}
MIRROR=${DEBIAN_CD_MIRROR:-https://cdimage.debian.org/debian-cd/current/amd64/iso-cd}

[ "$(id -u)" -eq 0 ] || { echo "Run as root (sudo)."; exit 1; }
need=()
command -v xorriso >/dev/null || need+=(xorriso)
command -v wget    >/dev/null || need+=(wget)
command -v openssl >/dev/null || need+=(openssl)
[ -e /etc/ssl/certs/ca-certificates.crt ] || need+=(ca-certificates)
if [ ${#need[@]} -gt 0 ]; then
  echo "==> Installing ${need[*]}"
  apt-get update -qq && apt-get install -y --no-install-recommends "${need[@]}" >/dev/null
fi
mkdir -p "$CACHE" "$OUT"

# ---------------------------------------------------------------- 1. Debian's netinst image
if [ -n "${SLATE_NETINST:-}" ]; then
  NETINST=$SLATE_NETINST
  echo "==> Using $NETINST"
else
  echo "==> Finding the current Debian 13 network installer"
  wget -q -O "$CACHE/SHA512SUMS" "$MIRROR/SHA512SUMS"
  line=$(grep -E ' debian-13\.[0-9.]+-amd64-netinst\.iso$' "$CACHE/SHA512SUMS" | head -1)
  [ -n "$line" ] || { echo "No debian-13 netinst image listed at $MIRROR"; exit 1; }
  NAME=${line##* }
  NETINST=$CACHE/$NAME
  if ! ( cd "$CACHE" && echo "$line" | sha512sum -c --status - ) 2>/dev/null; then
    echo "==> Downloading $NAME (about 750 MB)"
    rm -f "$CACHE"/debian-13*-netinst.iso
    wget -q --show-progress -O "$NETINST" "$MIRROR/$NAME"
  fi
  echo "==> Checking its SHA-512"
  ( cd "$CACHE" && echo "$line" | sha512sum -c - ) || { echo "Checksum mismatch: delete $NETINST and try again"; exit 1; }
fi

# ---------------------------------------------------------------- 2. Our files
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
PAY=$WORK/slate
mkdir -p "$PAY/slate-server"
cp -r "$SRV/app" "$SRV/systemd" "$SRV/install.sh" "$SRV/firstboot.sh" "$SRV/get-bootloaders.sh" "$SRV/update.sh" \
  "$SRV/CHANGELOG.md" "$SRV/README.md" "$PAY/slate-server/"
find "$PAY" -name '__pycache__' -prune -exec rm -rf {} +
cp "$HERE/pick-disk.sh" "$PAY/"
echo "==> Getting Debian's signed network bootloaders"
bash "$SRV/get-bootloaders.sh" "$PAY/slate-server/bootloaders"
# The admin account needs some password during the install; first boot replaces it with the
# one-time password. This throwaway one is random and never shown.
HASH=$(openssl passwd -6 "$(openssl rand -hex 24)")
sed "s|SLATE_PLACEHOLDER_HASH|$HASH|" "$HERE/preseed.cfg" > "$PAY/preseed.cfg"
VERSION=$(sed -n 's/^VERSION = "\(.*\)"/\1/p' "$SRV/app/server.py")
printf 'Slate Server %s\nBuilt %s from %s\n' "$VERSION" "$(date -u +%Y-%m-%dT%H:%MZ)" "$(basename "$NETINST")" > "$PAY/BUILD"

# ---------------------------------------------------------------- 3. Boot menus
ARGS='auto=true priority=critical preseed/file=/cdrom/slate/preseed.cfg locale=en_US.UTF-8 keymap=us hostname=slate-server domain='
xorriso -osirrox on -indev "$NETINST" -extract /boot/grub/grub.cfg "$WORK/grub.cfg" >/dev/null 2>&1
chmod u+w "$WORK/grub.cfg"
grep -q '^menuentry' "$WORK/grub.cfg" || { echo "Unexpected grub.cfg layout in $NETINST"; exit 1; }
# UEFI: our entry goes first, so it's the default
awk -v args="$ARGS" '
  !done && /^menuentry/ {
    print "menuentry --hotkey=s '"'"'Install Slate Server (erases the disk you confirm)'"'"' {"
    print "    set background_color=black"
    print "    linux    /install.amd/vmlinuz " args " ${loopback} --- quiet"
    print "    initrd   /install.amd/initrd.gz"
    print "}"
    done = 1
  }
  { print }' "$WORK/grub.cfg" > "$WORK/grub.cfg.new"
MAPS=(-map "$WORK/grub.cfg.new" /boot/grub/grub.cfg)

# Legacy BIOS (isolinux), if this image still has it
if xorriso -osirrox on -indev "$NETINST" -extract /isolinux/gtk.cfg "$WORK/gtk.cfg" >/dev/null 2>&1; then
  chmod u+w "$WORK/gtk.cfg"
  {
    printf 'label slateserver\n\tmenu label ^Install Slate Server (erases the disk you confirm)\n\tmenu default\n'
    printf '\tkernel /install.amd/vmlinuz\n\tappend %s vga=788 initrd=/install.amd/initrd.gz --- quiet\n' "$ARGS"
    grep -v 'menu default' "$WORK/gtk.cfg" | sed -E 's/^default [a-z]+$/default slateserver/'
  } > "$WORK/gtk.cfg.new"
  MAPS+=(-map "$WORK/gtk.cfg.new" /isolinux/gtk.cfg)
else
  echo "    (no isolinux in this image: UEFI boot only)"
fi

# Keep the installer's "Check the CD for defects" option honest
if xorriso -osirrox on -indev "$NETINST" -extract /md5sum.txt "$WORK/md5sum.txt" >/dev/null 2>&1; then
  chmod u+w "$WORK/md5sum.txt"
  grep -v -e ' \./boot/grub/grub\.cfg$' -e ' \./isolinux/gtk\.cfg$' "$WORK/md5sum.txt" > "$WORK/md5.new" || true
  ( cd "$WORK" && md5sum grub.cfg.new | sed 's#grub.cfg.new#./boot/grub/grub.cfg#'
    [ -f gtk.cfg.new ] && md5sum gtk.cfg.new | sed 's#gtk.cfg.new#./isolinux/gtk.cfg#'
    find slate -type f -exec md5sum {} + | sed 's#  slate/#  ./slate/#' ) >> "$WORK/md5.new"
  MAPS+=(-map "$WORK/md5.new" /md5sum.txt)
fi

# ---------------------------------------------------------------- 4. Write the ISO
# "-boot_image any replay" keeps Debian's BIOS, UEFI and hybrid-USB boot setup exactly as it was
echo "==> Writing slate-server.iso"
ISO=$OUT/slate-server.iso
rm -f "$ISO"
xorriso -indev "$NETINST" -outdev "$ISO" -map "$PAY" /slate "${MAPS[@]}" -boot_image any replay >"$WORK/xorriso.log" 2>&1 \
  || { cat "$WORK/xorriso.log"; exit 1; }
( cd "$OUT" && sha256sum slate-server.iso > slate-server.SHA256SUMS )
echo
echo "Done: $ISO ($(du -h "$ISO" | cut -f1))"
cat "$OUT/slate-server.SHA256SUMS"
