# Slate shell (v0.4)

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
  sign-in, sync, password saving, autofill, extensions and extra profiles.

## Tested here (headless labwc 0.7, Electron 45.7.0, Chromium 158)

Real pointer clicks through labwc: opening the browser, clicking an empty part of the taskbar and the
clock (browser stays in front, notification shows in the taskbar), the start menu and the System app
(desktop comes forward), taskbar buttons switching and minimizing the browser, a download landing in
Files, the power key over the browser (desktop comes forward with the erase warning listing the
download and the browser window), End session (no browser processes, profile and downloads gone),
and recovery after killing the shell.

## Tested on real hardware (v0.4)

Google sign-in in Chromium, Settings > Sound and Settings > Bluetooth.

## Not yet tested

- Microsoft sign-in and screen sharing in Chromium.
- Idle time under labwc: if the OS reports 0, idle wipe fails safe and never wipes.
- Still simulated: copying files to a USB drive (next: udisks2).
