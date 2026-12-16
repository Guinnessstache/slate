# Slate Server changes

Newest first. Each section becomes the release notes the dashboard shows before you update.

## 0.3.0
- **Updates from the dashboard.** Settings > Slate Server software shows when a new version is out,
  what's in it, and installs it with one click. The download is checked against its SHA-256 first,
  and if the new version doesn't start, the server puts the previous one back by itself.
- The server checks for updates every 6 hours; the Overview page says when one is ready.

## 0.2.0
- **Network boot.** PCs on the same network can boot Slate from this server: UEFI PCs through
  Debian's signed loaders (Secure Boot can stay on), legacy BIOS PCs through PXELINUX. Your existing
  DHCP server keeps handing out addresses.
- Network boot page: turn it on, pick the network port, see PCs downloading Slate and recent boots,
  and read the boot service log.

## 0.1.0
- First version: web UI over HTTPS with a forced password change, Slate images from GitHub with a
  SHA-256 check, ISO upload, default image, activity log, and the installer ISO.
