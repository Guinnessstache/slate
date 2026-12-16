# Slate live image (v0.4)

Builds `slate.iso`: Debian 13 (trixie) that boots from USB, logs in automatically and runs the Slate
desktop under the `labwc` window manager, with web pages in real Chromium windows. There's no other
desktop, no terminal, no console to switch to and no root access.
Everything runs from RAM and is gone at power-off.

## What boots

```
BIOS/UEFI (Secure Boot OK, signed shim)
 → GRUB/syslinux → live-boot: read-only squashfs + RAM overlay
 → getty auto-login as "slate" on tty1 (no other consoles)
 → ~/.bash_profile → slate-session → labwc
     ├─ Electron → Slate desktop (wallpaper, taskbar, Files, Settings…)
     └─ Chromium windows for web pages, opened by Slate, profile in RAM
```

| Piece | Where | What it does |
|---|---|---|
| Boot options | `auto/config` | `noroot` (no sudo), user `slate`, US keyboard, America/New_York time zone |
| Packages | `config/package-lists/slate.list.chroot` | labwc, Chromium, Mesa, Electron libraries, fonts, NetworkManager, PipeWire, BlueZ, the screen-sharing portal, udisks2. Firmware comes from `--firmware-chroot` |
| Window manager | `etc/slate/labwc/` | `rc.xml`: a 48 px margin keeps the taskbar above maximized windows; the Slate desktop never comes forward on a click, only when Slate raises it; only Alt+Tab, Alt+F4 (browser windows), Super and the volume/power keys are bound. No desktop or window menus |
| Taskbar helper | `helper/slate-toplevels.c` | Built by `build.sh` into `/opt/slate/bin`. Lists windows through `wlr-foreign-toplevel` and switches, minimizes and closes them for the taskbar |
| Keys | `usr/local/bin/slate-ctl` | labwc runs it for volume, mic-mute, power and Super, whichever window has focus, and it tells the shell through a FIFO |
| Browser policy | `etc/chromium/policies/managed/slate.json` | No encrypted DNS (so the network's DNS filter still applies), no browser sign-in or sync, no password saving or autofill, no extensions, no guest or extra profiles, `file://` blocked except Slate's own downloads |
| Printing | package list, hook, `etc/nftables.conf` | CUPS, cups-browsed, avahi and `ipp-usb`: driverless printing to network and USB printers, no print server. The firewall lets in mDNS from the local link only; avahi announces Slate's name but not what it runs. `slate` is in `lpadmin` so Settings can add printers |
| Screen sharing | `etc/xdg-desktop-portal/`, `etc/xdg/xdg-desktop-portal-wlr/` | Teams, Meet and Zoom on the web share the whole screen through `xdg-desktop-portal-wlr`. Not tested yet |
| Power key | `etc/systemd/logind.conf.d/slate.conf` | logind ignores a tap; labwc passes it to Slate's erase warning. Hold: hard power-off. No spare consoles |
| RAM cap | `etc/systemd/system/tmp.mount.d/size.conf` | `/tmp` (downloads + browser profile) capped at 25% of RAM |
| Permissions | `etc/polkit-1/rules.d/50-slate.rules` | The slate user may power off, reboot, manage Wi-Fi, and mount and power off USB drives. Nothing else |
| Internal disks | hook → udev rule | The PC's own drives are never auto-mounted |
| Sound + Bluetooth | package list, hook | PipeWire (`wpctl`, `pw-dump`) and BlueZ (`bluetoothctl`) drive Settings > Sound and Settings > Bluetooth; `slate` is in the `bluetooth` group |
| Firewall | `etc/nftables.conf` | Default-deny inbound: only replies to connections Slate opened, plus DHCP, essential ICMP and link-local mDNS (printer discovery). No answer to pings |
| Defaults | `config/includes.binary/slate/config.json` | Ends up on the stick as `/slate/config.json` |

## Build it

The build compiles one small C helper, so it also installs `gcc` and the Wayland headers on the build
machine (both build scripts do this for you). You need the `slate-shell` folder sitting next to `slate-live` (the zip already has them laid out that
way). Choose one option:

**A. Docker (simplest).** From WSL, with Docker Desktop's WSL integration turned on:
```
cd ~/slate/slate-live        # Linux filesystem, not /mnt/c
bash ./docker-build.sh
```

**B. WSL2 Debian or a Debian 13 VM.**
```
sudo bash ./build.sh
```

Expect 15–40 minutes and roughly 3–5 GB of temporary disk space. The output is `slate-live/slate.iso`
(about 1.3 GB with Chromium). `build.log` has everything if a step fails.

## Try it in a VM first

- **Hyper-V** needs Windows Pro or better, with the feature turned on (`Enable-WindowsOptionalFeature -Online -FeatureName Microsoft-Hyper-V -All`, then restart). Having WSL doesn't mean Hyper-V is on. `Build-Slate.ps1 -TestVM` sets the VM up for you.
- **Hyper-V or VirtualBox (Windows):** new VM, 4 GB RAM, attach `slate.iso` as the CD, enable EFI.
  Turn off Secure Boot in Hyper-V, or set its template to "Microsoft UEFI Certificate Authority".
- **QEMU:** `qemu-system-x86_64 -enable-kvm -m 4096 -cdrom slate.iso`

## Put it on a USB stick

- **Rufus in "ISO Image mode" (recommended):** the stick ends up as normal FAT32, so you can edit
  `slate/config.json` on any Windows PC to change the defaults.
- **Rufus "DD Image mode", balenaEtcher or `dd`:** boots the same, but the stick is read-only ISO9660,
  so changing `config.json` means rebuilding.

If Rufus says **"The selected cluster size is not valid for this device"**, pick a different
cluster size (8192 bytes or 16 KB). If that fails too, clear the stick's partitions with `diskpart`
(`list disk`, `select disk N`, `detail disk` to confirm it's the stick, then `clean`) and try again,
or use DD Image mode.

To keep the whole system in RAM so the stick can be pulled out after boot, press `e` at the boot menu
and add `toram` to the `linux` line. This uses about 1 GB more RAM.

## Checked vs not yet checked

Built and booted on real hardware up to v0.3 (cage). v0.4 replaces cage with labwc and the built-in
browser tabs with Chromium. Tested headless with labwc 0.7, Electron 45.7 and Chromium: the desktop
fills the screen, browser windows open maximized above the taskbar, clicking the taskbar never hides
the page, the start menu, Slate's apps and the power key bring the desktop forward, taskbar buttons
switch and minimize browser windows, downloads appear in Files, and End session closes the browser
and erases its profile and downloads. If the shell crashes, the restarted shell closes the orphaned
browser and erases its files.

Watch these on the first v0.4 boot:

1. **labwc 0.8 vs 0.7.** Debian 13 ships a newer labwc than the one tested. `onRelease` on the Super
   key only exists there; if Super does nothing, it's that line in `rc.xml`.
2. **Google sign-in in Chromium.** Tested on hardware: works. Sound and Bluetooth also work.
3. **Screen sharing** in Teams or Meet: it should share the whole screen without asking which one.
4. **Idle wipe.** Under Wayland the OS idle time may read 0. That fails safe: it never wipes while
   someone is active.
