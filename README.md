# Slate

**Website and live demo: https://guinnessstache.github.io/slate/**

A stateless desktop that boots from a USB stick. Slate is a small Debian system whose entire
desktop is an HTML "OS" (windows, taskbar, start menu, browser, files, text editor, calculator,
settings), running fullscreen in Electron. Browser tabs are real Chromium, so Gmail, Office 365
and other web apps work normally.

Nothing is kept. Logins, cookies, downloads and settings live in RAM, and shutting down shows a
warning before everything is erased. Plug the stick into a PC, use it, power off, and the PC is
untouched.

## What's in the repo

| Folder | What it is |
|---|---|
| [`slate-shell/`](slate-shell) | The Electron app. `renderer/index.html` is the whole desktop and also runs standalone in a browser as a demo |
| [`slate-live/`](slate-live) | live-build config that turns Debian 13 + the shell into a bootable `slate.iso` |
| `Build-Slate.ps1` / `.cmd` | One-click Windows build through WSL, with optional Hyper-V test VM and Rufus |
| `.github/workflows/build-iso.yml` | Builds the ISO on GitHub Actions and attaches it to releases |

## Quick start

**Try the desktop in a window** (Windows, macOS or Linux, Node 22+):
```
cd slate-shell
npm install
npm start
```

**Build the bootable ISO on Windows:**
```powershell
.\Build-Slate.ps1            # builds out\slate.iso through WSL Debian
.\Build-Slate.ps1 -TestVM    # ...then boots it in Hyper-V
.\Build-Slate.ps1 -SkipBuild -Usb   # opens Rufus to write a stick
```

**Build on Linux:** `sudo bash slate-live/build.sh` on Debian 13, or `bash slate-live/docker-build.sh` anywhere with Docker.

**Or let GitHub build it:** Actions → *Build ISO* → *Run workflow*, or push a `v*` tag to get the ISO attached to a release.

**Verify the download** before trusting it. Each release has a `SHA256SUMS` file and a build-provenance attestation signed by GitHub Actions:
```
sha256sum -c SHA256SUMS                                        # Linux / WSL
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
built and tested with stand-in disk tools, not yet on real drives. Not tested yet: screen sharing. See
each folder's README for what has been tested and what hasn't.

## License

[MIT](LICENSE)
