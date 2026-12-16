# Slate shell (v0.7)

The Slate desktop: wallpaper, taskbar, start menu and Slate's own apps (Files, Text Editor,
Calculator, Settings, System), written as one HTML page in `renderer/index.html` and run by Electron.
Web pages open in real Chromium windows that Slate starts with a profile in a temp folder. On the
live USB image that folder is in RAM, and End session, Shut down and Restart erase it.

## Run it

Works on Windows directly, or in WSL (WSLg gives it a window). Needs Node 20 or newer, and Chromium
or Chrome for the Browser app (`SLATE_BROWSER=/path/to/chrome` if it isn't on the PATH as `chromium`).

```
npm install
npm start          # normal 1366x820 window, good for development
npm run kiosk      # fullscreen, like it will run on the USB stick
```

Outside the image there's no window manager helper, so browser windows don't show in Slate's taskbar.
Dev mode simulates shutdown: the "powered off" screen appears. Press any key to "boot" again, or
**Q** to quit. With `SLATE_LIVE=1` set (the live image does this), Shut down and Restart call
`systemctl poweroff` / `reboot`, and F5 / Ctrl+R / Ctrl+Shift+I are blocked.

## How it fits together

| File | Job |
|---|---|
| `main.js` | The desktop window, starting Chromium, the window list, keys from labwc, downloads, wipe, power, network, sound, Bluetooth, RAM metrics, config loading |
| `preload.js` | The `window.slate` bridge, the only thing the desktop can call |
| `renderer/index.html` | The desktop. Without `window.slate` it runs as the browser-only demo with a simulated browser |
| `config.json` | Boot defaults. On the stick it's read from `/run/live/medium/slate/config.json` (or `SLATE_CONFIG=path`) |

**Desktop and browser windows.** On the image, labwc stacks real windows. The Slate desktop is one
frameless window covering the screen; a 48 px margin keeps its taskbar visible under maximized
browser windows. Clicking the desktop or taskbar never brings it forward (so clicking the clock
doesn't hide your page); Slate raises itself when you open the start menu, one of its apps, a tray
popup or a dialog. The taskbar gets the window list from `slate-toplevels` (the C helper in
`slate-live/helper`) and keeps its own front-to-back order, because the protocol only reports focus.
While a browser window is in front, notifications appear inside the taskbar strip.

**No menu shortcuts.** The desktop window has no application menu, so Electron's default shortcuts
(F11 full screen, Ctrl+R reload, Ctrl+Q quit, Ctrl+W close, developer tools) do nothing there; F11
from the remote console once made the desktop full screen, which crashed it on a 4K TV. Known issue:
in labwc 0.7 (seen in testing), after a remote *control* session in which keys were typed, labwc keeps
advertising a keyboard without a key map, and Chromium-based apps that open afterwards crash on
keyboard focus. If new browser windows crash after a remote session, that is the cause.

**Crash reports.** `slate-shell-loop` restarts the desktop if it ever stops, which means a new,
empty session. It keeps the desktop's last 300 lines of output (in memory, via `tail`), its exit code
and whether the kernel's out-of-memory killer ran, in `$XDG_RUNTIME_DIR/slate-last-exit`. The next
copy reads that once and sends it with its first check-in (last 40 lines, web addresses removed), so
Slate Server can show what happened. The desktop window also refuses to close on request (a
compositor close or a stray Alt+F4); only Slate itself quits it.

**Signage.** When Slate Server puts the PC in a signage group, Slate erases the session and opens a
full-screen player window over the desktop, in its own in-memory browser profile. Web pages load
directly; images and videos are downloaded over the pinned connection, checked against their SHA-256,
kept in `/tmp`, and shown by `renderer/sign.html`. Each check-in says what to play now and whether the
screen is on; outside the screens-on hours the display is switched off with `wlopm`. Idle wipe and
session limits don't apply to a sign. When the server takes the PC out of its group, the player
closes, the screen comes back on and the desktop is an ordinary Slate PC again.

**Rules from Slate Server.** A PC that network-booted from Slate Server takes its session rules from
the server's check-in replies: an idle wipe (used unless the person picks their own, or always when IT
locks it, which greys out Settings > Session), and a longest session, warned at 5 minutes and 1 minute.
IT can also restart the PC from the server's PCs page: Slate shows a one-minute countdown with
**Restart now**, then erases the session and restarts. If the desktop doesn't respond, the main process
restarts the PC 30 seconds after the countdown would have ended.

**Display.** Settings > Display lists each screen with its resolutions (one per size, at its highest
refresh rate; the screen's own is marked recommended) and a size of 100, 125, 150, 175 or 200%, from
`wlr-randr`. A change asks *Keep these display settings?* and goes back by itself after 15 seconds
without an answer, so a picture the screen can't show fixes itself. At startup, a screen 3000 pixels
wide or more (a 4K monitor or TV) starts at 200% so text is readable. Like everything else in Slate,
changes last until the PC restarts.

**Stateless details**
- Chromium runs with `--user-data-dir` in the session's temp folder. Its first-run preferences point
  downloads at the session's `Downloads` folder, which Files mirrors.
- End session, Shut down and Restart stop every Chromium process of that profile, delete the profile
  and the downloads, then reset the desktop.
- If the shell crashes and restarts, it closes any browser left from the old session and deletes its
  files before starting.
- Chromium is started without Electron's `CHROME_DESKTOP` variable; otherwise its windows report
  Slate's own app id and vanish from the taskbar.
- Managed policies on the image (`/etc/chromium/policies/managed/slate.json`) turn off browser
  sign-in, sync, password saving, autofill, extensions and extra profiles, and keep DNS-over-HTTPS
  off so the network's DNS filtering still applies.

**Printing.** No print server and no drivers. avahi finds IPP Everywhere / AirPrint / Mopria
printers on the local network, `ipp-usb` presents USB printers the same way, and CUPS prints to them.
Chromium's Print dialog lists them. Settings > Printers lists what CUPS can reach (`lpstat`), adds a
printer by IP address (`lpadmin -m everywhere`, trying the usual IPP paths and cleaning up if none
answers), sets the default for the session (`lpoptions -d`), prints a test page (`lp`) and removes
printers added by address. The slate user is in the `lpadmin` group for this; nothing survives shutdown.

**USB drives.** Every 2.5 seconds the shell lists USB volumes with `lsblk` and mounts new ones with
`udisksctl` (polkit allows the slate user to mount and power off removable drives). The stick Slate
booted from is skipped, and a udev rule hides the PC's internal disks from udisks. Files shows the
first USB drive's top-level files and free space. Copy to USB checks free space, never overwrites
(it adds " (2)"), and runs `sync` afterwards. Copy to Downloads brings a file from the stick into RAM.
Eject syncs, unmounts and powers the drive off, and it isn't remounted until it's unplugged.

**Slate Server.** On a PC that network-booted from Slate Server, the kernel command line has
`slate.server=https://<server>` and `slate.pin=<SHA-256 of its certificate>`. The main process then
checks in every 15 seconds (MAC address, name, model, Slate version, memory, uptime), connecting with
TLS and sending nothing unless the certificate matches the pin. The answer carries the server's
broadcast messages and incident links: Info messages show as a notice and a taskbar button, Warning
and Urgent ones bring Slate to the front in a dialog, Urgent ones also stay as a red banner. Links
appear in the Start menu under From IT. Without both arguments (a USB boot), nothing is sent.
For testing, `SLATE_CMDLINE` stands in for `/proc/cmdline`.

**Remote desktop.** When Slate Server asks to see or control the screen, the shell either asks the
person (Allow / Don't allow, cancelled after 60 seconds) or, for a "connect now" request, goes ahead.
It then runs `wayvnc` on a Unix socket in the session's private folder (`-d` for view-only, so input
is turned off here) and opens a tunnel out to the server over the pinned TLS connection, joining the
two. Nothing listens on the network. A red taskbar button shows the whole time and stops it; ending
the session stops it too. `SLATE_WAYVNC` overrides the wayvnc path for testing.

**Chat with IT.** On a PC that booted from Slate Server, **Chat with IT** appears in the Start menu
and on the desktop. Messages go over the same pinned TLS connection; while a chat is open the main
process keeps one request waiting at the server, so replies arrive at once. Each Slate session has its
own random key, sent with the check-ins: **End session** makes a new one, which closes the chat on
the server, so the next person never sees it.

**Camera and mic indicator.** A red camera and an orange mic button light up in the taskbar whenever
something is using them, with the app's name on hover and click. The mic (and any PipeWire camera use)
comes from the recording streams in `pw-dump`; the camera from any process of the session holding a
`/dev/video*` device open, which is how Chromium uses it. For testing, `SLATE_PWDUMP` and
`SLATE_CAM_DEV` (a regex) stand in for those.

## Tested here (headless labwc 0.7, Electron 45.7.0, Chromium 158)

Display, with a stand-in `wlr-randr` posing as a 55-inch 4K TV: Slate started at 200%; Settings >
Display listed 3840×2160 (recommended), 2560×1440, 1920×1080 and 1280×720 and said 55″; 150% and
Keep stuck; 1280×720 with no answer went back after 15 seconds with a notice.

Printing, with a real CUPS and avahi and a virtual driverless printer (`ippeveprinter`): the printer
appeared in Settings > Printers as found on the network without being added; its test page arrived at
the printer as a PDF; a bad address and an unreachable one gave clear messages and left no half-made
queue; adding it by `address:port` worked, and Make default, Test page and Remove all did what they say.

USB, with stand-in `lsblk`, `findmnt` and `udisksctl`: a plugged-in stick was mounted while the boot
stick and an internal NVMe disk were ignored; Files listed it with free space; the shutdown warning's
"Copy 2 files to USB" wrote a downloaded zip and a Text Editor document to it and then showed them as
safe; Copy to Downloads brought a file back; Eject unmounted and powered it off; plugging it back in
remounted it.

Real pointer clicks through labwc: opening the browser, clicking an empty part of the taskbar and the
clock (browser stays in front, notification shows in the taskbar), the start menu and the System app
(desktop comes forward), taskbar buttons switching and minimizing the browser, a download landing in
Files, the power key over the browser (desktop comes forward with the erase warning listing the
download and the browser window), End session (no browser processes, profile and downloads gone),
and recovery after killing the shell.

## Tested on real hardware

Google sign-in in Chromium, Settings > Sound and Settings > Bluetooth (v0.4). Copy to and from a USB
drive with safe eject. Network boot from Slate Server on an MSI MPG B650I EDGE WIFI PC with Secure Boot
on, remote desktop, and broadcast messages and incident links from Slate Server (v0.6). Chat with IT,
the camera and mic indicator in a video call, and Wake-on-LAN after a Slate shutdown (v0.7.1).

## Not yet tested

- Microsoft sign-in and screen sharing in Chromium.
- Idle time under labwc: if the OS reports 0, idle wipe fails safe and never wipes.
- Printing on real network and USB printers, and from Chromium's Print dialog.
- Copy to USB on NTFS drives and drives formatted ext4 (Slate can't write to those unless they're
  writable by everyone).
