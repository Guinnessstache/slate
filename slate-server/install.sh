#!/usr/bin/env bash
# Turns a fresh Debian 13 (trixie) machine or VM into a Slate Server.
#   sudo bash install.sh               install or update in place (settings and images are kept)
#   bash install.sh --installer        used by the Slate Server ISO inside the Debian installer:
#                                      sets up everything but starts nothing (first boot does that)
# Run it from the slate-server folder of the Slate repo.
set -euo pipefail
INSTALLER=0
[ "${1:-}" = "--installer" ] && INSTALLER=1

HERE=$(cd "$(dirname "$0")" && pwd)
APP=/opt/slate-server
DATA=/var/lib/slate-server
BOOT=/var/lib/slate-boot
ISSUE=/etc/issue.d/slate-server.issue

[ "$(id -u)" -eq 0 ] || { echo "Run as root: sudo bash install.sh"; exit 1; }
[ -f "$HERE/app/server.py" ] || { echo "Run this from the slate-server folder (app/server.py not found)."; exit 1; }
. /etc/os-release
if [ "${ID:-}" != debian ]; then
  echo "Warning: this is ${PRETTY_NAME:-not Debian}. Slate Server is built and tested on Debian 13."
fi

if [ "$INSTALLER" = 1 ]; then
  # The Debian installer already put these on (pkgsel/include). apt can't run here: the package
  # list still points at the install stick, which isn't reachable from inside the new system.
  for c in python3 openssl ip xorriso dnsmasq curl soffice pdftoppm; do command -v "$c" >/dev/null || echo "Warning: $c is missing"; done
else
  echo "==> Installing packages"
  apt-get update -qq
  apt-get install -y --no-install-recommends python3 openssl ca-certificates iproute2 xorriso dnsmasq-base curl iputils-ping ifupdown >/dev/null
  # Signage slide decks: LibreOffice (no GUI) turns PowerPoint and OpenDocument decks into PDF, poppler
  # draws the pages; Carlito and Caladea stand in for Calibri and Cambria so slides keep their layout.
  # Not fatal: everything else works without them, and decks say what's missing.
  apt-get install -y --no-install-recommends libreoffice-impress-nogui poppler-utils fonts-crosextra-carlito fonts-crosextra-caladea fonts-liberation2 fonts-dejavu-core >/dev/null ||
    echo "Warning: couldn't install the slide deck tools (LibreOffice, poppler-utils); signage decks won't convert"
fi

echo "==> Creating the slate-server user"
id slate-server >/dev/null 2>&1 || useradd --system --home-dir "$DATA" --shell /usr/sbin/nologin slate-server
install -d -o slate-server -g slate-server -m 700 "$DATA"
# Boot files are public by nature (PCs fetch them without signing in), so this folder is readable
install -d -o slate-server -g slate-server -m 755 "$BOOT"
# Until the server writes real settings, the boot service starts with this "off" file (rather than
# failing to start because the file isn't there yet)
[ -f "$BOOT/dnsmasq.conf" ] || { printf '# Network boot is off.\nport=0\n' > "$BOOT/dnsmasq.conf"; chown slate-server:slate-server "$BOOT/dnsmasq.conf"; }
usermod -aG systemd-journal slate-server
# The dashboard asks for updates by writing a file here; slate-server-update.service (root) does them
install -d -o slate-server -g slate-server -m 700 "$DATA/update"
install -d -o slate-server -g slate-server -m 700 "$DATA/net"     # network address changes (netapply.py)
install -d -o slate-server -g slate-server -m 700 "$DATA/power"   # restart requests (slate-server-reboot)

echo "==> Update settings"
mkdir -p /etc/slate-server
if [ ! -f /etc/slate-server/update.conf ]; then
  cat > /etc/slate-server/update.conf <<'CONF'
# Where the dashboard's Update button gets Slate Server releases from.
# Only root can change this file, so the web UI can't be pointed at someone else's code.
repo=Guinnessstache/slate
download=https://github.com
CONF
fi
chmod 644 /etc/slate-server/update.conf

echo "==> Network bootloaders (Debian's signed shim + GRUB, pxelinux)"
if [ -f "$HERE/bootloaders/bootx64.efi" ]; then
  install -m 644 "$HERE"/bootloaders/* "$BOOT/"       # bundled on the Slate Server ISO
else
  bash "$HERE/get-bootloaders.sh" "$BOOT"
fi
chown slate-server:slate-server "$BOOT"/*

echo "==> Copying the app to $APP"
rm -rf "$APP.new"
mkdir -p "$APP.new"
cp -r "$HERE/app" "$APP.new/"
cp "$HERE/firstboot.sh" "$HERE/get-bootloaders.sh" "$HERE/update.sh" "$HERE/netapply.py" "$APP.new/"
[ -f "$HERE/CHANGELOG.md" ] && cp "$HERE/CHANGELOG.md" "$APP.new/"
chown -R root:root "$APP.new"
chmod -R a+rX,go-w "$APP.new"
rm -rf "$APP.old"
[ -d "$APP" ] && mv "$APP" "$APP.old"
mv "$APP.new" "$APP"

echo "==> Console message"
mkdir -p /etc/issue.d
touch "$ISSUE"
chown slate-server:slate-server "$ISSUE"
chmod 644 "$ISSUE"

echo "==> Service"
install -m 644 "$HERE/systemd/slate-server.service" /etc/systemd/system/slate-server.service
install -m 644 "$HERE/systemd/slate-dnsmasq.service" "$HERE/systemd/slate-dnsmasq.path" \
  "$HERE/systemd/slate-dnsmasq-restart.service" \
  "$HERE/systemd/slate-server-update.service" "$HERE/systemd/slate-server-update.path" \
  "$HERE/systemd/slate-server-net.service" "$HERE/systemd/slate-server-net.path" \
  "$HERE/systemd/slate-server-net-boot.service" \
  "$HERE/systemd/slate-server-reboot.service" "$HERE/systemd/slate-server-reboot.path" /etc/systemd/system/
if [ "$INSTALLER" = 1 ]; then
  # Inside the Debian installer: enable for first boot, don't start anything in the chroot
  install -m 644 "$HERE/systemd/slate-server-firstboot.service" /etc/systemd/system/
  systemctl enable slate-server-firstboot.service slate-server.service slate-dnsmasq.service slate-dnsmasq.path \
    slate-server-update.path slate-server-net.path slate-server-net-boot.service slate-server-reboot.path >/dev/null
  echo "Slate Server will start on first boot."
  exit 0
fi
systemctl daemon-reload
systemctl enable slate-server.service slate-dnsmasq.service slate-dnsmasq.path slate-server-update.path slate-server-net.path \
  slate-server-net-boot.service slate-server-reboot.path >/dev/null
systemctl restart slate-server.service
systemctl start slate-server-update.path slate-server-net.path slate-server-reboot.path
systemctl restart slate-dnsmasq.path slate-dnsmasq.service

# Give it a moment to create the certificate and first password, then show what it printed
for _ in $(seq 1 30); do
  [ -s "$ISSUE" ] && break
  sleep 1
done
sleep 1
echo
journalctl -u slate-server.service -n 12 --no-pager -o cat | sed -n '/^Slate Server/,$p' | head -8
echo "The same message appears above the login prompt on this machine's screen."
