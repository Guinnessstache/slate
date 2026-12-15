# Slate shell (v0.3)

A stateless desktop. The HTML desktop in `renderer/index.html` is the whole UI; Electron runs it
fullscreen and gives its Browser app real Chromium tabs. Everything (logins, cookies, downloads,
settings) lives in a temp folder that is deleted when the session ends. On the live USB image that
folder is in RAM.

## Run it

Works on Windows directly, or in WSL (WSLg gives it a window). Needs Node 20 or newer.

```
npm install
npm start          # normal 1366x820 window, good for development
npm run kiosk      # fullscreen kiosk, like it will run on the USB stick
```

Dev mode simulates shutdown: the "powered off" screen appears. Press any key to "boot" again, or
**Q** to quit the app. With `SLATE_LIVE=1` set (the live image does this), Shut down and Restart call
`systemctl poweroff` / `reboot` instead, and F5 / Ctrl+R / Ctrl+Shift+I are blocked.

## How it fits together

| File | Job |
|---|---|
| `main.js` | Window, in-memory browser session, one `WebContentsView` per tab, downloads, wipe, power, RAM metrics, config loading |
| `preload.js` | The `window.slate` bridge, the only thing the desktop can call |
| `renderer/index.html` | The desktop. Without `window.slate` it runs as the browser-only demo |
| `config.json` | Boot defaults. On the stick it's read from `/run/live/medium/slate/config.json` (or `SLATE_CONFIG=path`) |

**Native tabs vs HTML windows.** Native views always draw on top of HTML, so every animation frame
the desktop lines each visible tab's view up with its window's content area. If anything covers that
area (another window, the start menu, a dialog, a toast) it hides the view and shows a snapshot of it
in its place until the area is clear again.

**Stateless details**
- Browser session uses a partition without `persist:`, so it lives in memory only. Chromium's profile
  dir is moved to a temp folder too.
- End session, Shut down and Restart all run `clearStorageData`, `clearCache`, `clearAuthCache`, close
  sign-in popups and delete downloads.
- Downloads go to the temp folder and show up in Files. PDFs and images open in a Browser tab.
- The user agent drops the `Electron/…` token, because Google blocks sign-in from browsers that
  advertise Electron.
- `window.open` popups (Microsoft and Google sign-in) stay real popups so `window.opener` works.
  `target=_blank` links open as Slate tabs.
- Ctrl+T, Ctrl+W and Ctrl+L work inside web pages.
- The System app and the tray show live RAM: OS, shell, browser tabs, RAM disk.

## Tested here (headless Linux, Electron 45.7.0)

Loaded a real page in a tab, downloaded a file into Downloads, opened a `target=_blank` link as a new
tab, covered the tab with the start menu, then ran Shut down: 0 views and 0 cookies remained, with no
console errors.

## Not yet tested / still simulated

- **Gmail and Office 365 sign-in on real hardware.** This is the first thing to try. If Google still
  refuses, the next fix is spoofing `Sec-CH-UA` client hints too.
- **Power key and idle time under `cage` (Wayland).** Both depend on how cage passes `XF86PowerOff` and
  on `powerMonitor.getSystemIdleTime()`. Idle wipe fails safe: if the OS reports 0, it never wipes
  while someone is typing in a page.
- **Popups under cage.** cage shows one toplevel at a time, so a sign-in popup should take over the
  screen and then close back to Slate. This needs checking.
- **The snapshot shown behind menus** rendered blank in the headless (no-GPU) test. Check it on real
  hardware.
- **Still simulated:** USB drive copy (next: udisks2), the Wi-Fi panel (next: NetworkManager over
  D-Bus) and volume.

## Next: step 3, the bootable image

Debian 13 + `live-build`: auto-login, start `cage -- slate-shell` with `SLATE_LIVE=1`, logind set to
`HandlePowerKey=ignore`, `firmware-nonfree`, and `config.json` on the stick's partition.
