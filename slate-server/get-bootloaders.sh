#!/usr/bin/env bash
# Puts the network bootloaders into a folder:
#   bootx64.efi   Debian's shim, signed by Microsoft's UEFI CA (so Secure Boot PCs accept it)
#   grubx64.efi   Debian's signed network GRUB (shim loads it, then it reads grub/grub.cfg)
#   pxelinux.0 + ldlinux.c32   for legacy BIOS PCs
# Usage: get-bootloaders.sh <out-dir>     (Debian 13; uses apt-get download, installs nothing)
set -euo pipefail
OUT=${1:?output folder}
mkdir -p "$OUT"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
chmod 777 "$TMP"                       # apt's download sandbox user must be able to write here
( cd "$TMP" && apt-get download -q shim-signed grub-efi-amd64-signed pxelinux syslinux-common >/dev/null )
for deb in "$TMP"/*.deb; do dpkg-deb -x "$deb" "$TMP/x"; done
pick() { for f in "$@"; do [ -f "$f" ] && { echo "$f"; return 0; }; done; return 1; }
SHIM=$(pick "$TMP"/x/usr/lib/shim/shimx64.efi.signed "$TMP"/x/usr/lib/shim/shimx64.efi.signed.latest) \
  || { echo "shim not found in shim-signed"; exit 1; }
GRUB=$(pick "$TMP"/x/usr/lib/grub/x86_64-efi-signed/grubnetx64.efi.signed) \
  || { echo "grubnetx64 not found in grub-efi-amd64-signed"; exit 1; }
install -m 644 "$SHIM" "$OUT/bootx64.efi"
install -m 644 "$GRUB" "$OUT/grubx64.efi"
install -m 644 "$TMP"/x/usr/lib/PXELINUX/pxelinux.0 "$OUT/pxelinux.0"
install -m 644 "$TMP"/x/usr/lib/syslinux/modules/bios/ldlinux.c32 "$OUT/ldlinux.c32"
# Record where this GRUB looks for its menu (its built-in prefix), for troubleshooting
strings "$GRUB" 2>/dev/null | grep -m1 -E '^\(?[a-z]*\)?/.*grub$' > "$OUT/grub-prefix.txt" || true
echo "Bootloaders in $OUT: $(cd "$OUT" && ls | tr '\n' ' ')"
