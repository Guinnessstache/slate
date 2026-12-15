# Slate live image (v0.3)

Builds `slate.iso`: Debian 13 (trixie) that boots from USB, logs in automatically and runs the Slate
shell fullscreen under `cage`. There's no other desktop, no console to switch to and no root access.
Everything runs from RAM and is gone at power-off.

## What boots

```
BIOS/UEFI (Secure Boot OK, signed shim)
 → GRUB/syslinux → live-boot: read-only squashfs + RAM overlay
 → getty auto-login as "slate" on tty1 (no other consoles)
 → ~/.bash_profile → slate-session → cage → Electron → Slate desktop
```

| Piece | Where | What it does |
|---|---|---|
| Boot options | `auto/config` | `noroot` (no sudo), user `slate`, US keyboard, America/New_York time zone |
| Packages | `config/package-lists/slate.list.chroot` | cage, Mesa, Electron libraries, fonts, NetworkManager, PipeWire, udisks2. Firmware comes from `--firmware-chroot` |
| Power key | `etc/systemd/logind.conf.d/slate.conf` | Tap: Slate's erase warning. Hold: hard power-off. No spare consoles |
| RAM cap | `etc/systemd/system/tmp.mount.d/size.conf` | `/tmp` (downloads + browser profile) capped at 25% of RAM |
| Permissions | `etc/polkit-1/rules.d/50-slate.rules` | The slate user may power off, reboot, manage Wi-Fi and mount USB drives. Nothing else |
| Internal disks | hook → udev rule | The PC's own drives are never auto-mounted |
| Firewall | `etc/nftables.conf` | Default-deny inbound: only replies to connections Slate opened, plus DHCP and essential ICMP. No answer to pings |
| Defaults | `config/includes.binary/slate/config.json` | Ends up on the stick as `/slate/config.json` |

## Build it

You need the `slate-shell` folder sitting next to `slate-live` (the zip already has them laid out that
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
(estimated 0.8–1.2 GB). `build.log` has everything if a step fails.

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

I couldn't reach Debian's mirrors from my build environment, so **this image hasn't been built or
booted yet**. What was checked: every script passes `bash -n` and `shellcheck`, and the polkit rule
parses as JavaScript. Watch these on the first build and boot:

1. **Package names.** If apt can't find one, it will say so in `build.log`. Trixie renamed some
   libraries to `…t64`, which this list already uses.
2. **The power key under cage.** A tap should show Slate's warning. If nothing happens, cage isn't
   forwarding `KEY_POWER`, and the fallback is a small evdev listener.
3. **Idle wipe.** Under Wayland the OS idle time may read 0. That fails safe: it never wipes while
   someone is active.
4. **Sign-in popups.** A Google or Microsoft sign-in popup should take over the screen, then return
   to Slate when it closes.
5. **Wi-Fi.** NetworkManager is installed, but Slate's Wi-Fi panel is still simulated. For now, a
   wired connection is the easy test.
