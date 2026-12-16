# Slate

**Website and live demo: https://guinnessstache.github.io/slate/**

A stateless desktop that boots from a USB stick. Slate is a small Debian system whose entire
desktop is an HTML "OS" (windows, taskbar, start menu, browser, files, text editor, calculator,
settings), running in Electron. Web pages open in real Chromium windows, so Gmail, Office 365 and
other web apps work normally, sign-in included.

Nothing is kept. Logins, cookies, downloads and settings live in RAM, and shutting down shows a
warning before everything is erased. Plug the stick into a PC, use it, power off, and the PC is
untouched.

## What's in the repo

| Folder | What it is |
|---|---|
| [`slate-shell/`](slate-shell) | The Electron app. `renderer/index.html` is the whole desktop and also runs standalone in a browser as a demo |
| [`slate-live/`](slate-live) | live-build config that turns Debian 13 + the shell into a bootable `slate.iso` |
| [`slate-server/`](slate-server) | Slate Server: the network-boot management server (in progress, steps 1–4 of 5 done: web UI, image downloads, network boot for UEFI and BIOS PCs, PC list, broadcast messages and incident links, remote desktop, updates from the dashboard) |
| `Build-Slate.ps1` / `.cmd` | One-click Windows build through WSL, with optional Hyper-V test VM and Rufus |
| `.github/workflows/build-iso.yml` | Builds the ISO on GitHub Actions and attaches it to releases |

## Try it

**Step-by-step guide with every click and PowerShell command: https://guinnessstache.github.io/slate/guide/**

### Use the ready-made ISO (no building)

1. From the [latest release](https://github.com/Guinnessstache/slate/releases/latest), download
   `slate.iso` and `SHA256SUMS` into your Downloads folder.
2. Check the download in PowerShell:
   ```powershell
   cd $HOME\Downloads
   $expected = (Get-Content .\SHA256SUMS).Split(' ')[0]
   $actual   = (Get-FileHash .\slate.iso -Algorithm SHA256).Hash.ToLower()
   if ($actual -eq $expected) { 'OK: the ISO matches' } else { 'MISMATCH: download it again' }
   ```
3. Write it to a USB stick (4 GB+, it gets erased) with [Rufus](https://rufus.ie): pick the stick,
   **SELECT** the ISO, **START**, and choose **Write in ISO Image mode**.
4. Boot the PC from the stick: tap the boot-menu key at power-on (**F12** on Dell/Lenovo/Acer,
   **F9** on HP, **F8** or **Esc** on ASUS) and pick the USB stick.

### Build the ISO on Windows

Needs Windows 10 (2004+) or 11, admin rights and about 10 GB free. The script installs WSL and
Debian if they're missing (the first time, it may ask you to restart Windows and to pick a Linux
username and password).
```powershell
cd $HOME\Documents
git clone https://github.com/Guinnessstache/slate.git
cd slate
.\Build-Slate.cmd                    # builds out\slate.iso (20-45 min the first time, 6-10 after)
.\Build-Slate.ps1 -SkipBuild -Usb    # opens Rufus with the new ISO selected
```
No Git? Use **Code → Download ZIP**, extract it, `cd` into the folder, and run
`Get-ChildItem -Recurse | Unblock-File` once before the build. Other options: `-TestVM` boots the ISO
in Hyper-V, `-CleanCache` rebuilds from scratch.

### Run the desktop in a window (no USB stick)

```powershell
winget install --id OpenJS.NodeJS.LTS   # once; then reopen PowerShell
cd slate\slate-shell
npm install
npm start
```
Web pages open in your installed Chrome or Edge. Wi-Fi, sound, Bluetooth and USB controls only work
on the real stick.

### Other ways to build

**On Linux:** `sudo bash slate-live/build.sh` on Debian 13, or `bash slate-live/docker-build.sh` anywhere with Docker.

**On GitHub (in your own fork):** Actions → *Build ISO* → *Run workflow*, or push a `v*` tag to get the ISO attached to a release in your fork.

**Verify a release more strongly.** Besides `SHA256SUMS`, each release has a build-provenance attestation signed by GitHub Actions:
```
sha256sum -c SHA256SUMS                                        # Linux / WSL (PowerShell version above)
gh attestation verify slate.iso --repo Guinnessstache/slate    # proves GitHub built it from this repo
```

**Keeping it current:** GitHub rebuilds the ISO on the 1st of each month (a `monthly-YYYY-MM` pre-release), and Dependabot opens a pull request when Electron has an update. Slate shows an "Image N days old" warning after 30 days (`maxImageAgeDays` in `config.json`).

**Write the USB stick:** use Rufus in *ISO Image mode*, so `slate/config.json` stays editable on the stick. 4 GB or larger, USB 3 recommended.

## How it works

```
USB → GRUB → live-boot (read-only squashfs + RAM overlay)
    → auto-login → labwc (window manager)
        ├─ Electron → Slate desktop: wallpaper, taskbar, Files, Text Editor, Settings
        └─ Chromium windows for the web, started by Slate with a profile in RAM
```

- Web pages open in real Chromium, so Google and Microsoft sign-in, camera, mic and screen sharing
  work as they do in Chrome. The taskbar lists browser windows next to Slate's own.
- The browser profile and downloads live in RAM; End session, Shut down and Restart close the browser
  and erase them.
- The power key goes to Slate's warning dialog. Holding it still forces power-off.
- The live user has no root access. A polkit rule allows only power, Wi-Fi and USB mounting.
- Defaults (wallpaper, accent, idle wipe, pinned sites) come from `config.json` on the stick.

## Status

Early prototype (v0.4), tested on real hardware: Google sign-in in Chromium, sound settings, Bluetooth
pairing, Wi-Fi, the firewall, and camera and mic in Teams. Copying files to and from USB drives is
built and tested with stand-in disk tools, not yet on real drives. Printing to network and USB printers
(driverless, no print server) is built and tested against a virtual printer. Not tested yet on hardware:
USB drives, printing and screen sharing. See
each folder's README for what has been tested and what hasn't.

## License

[MIT](LICENSE)
