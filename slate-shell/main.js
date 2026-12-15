// Slate shell — Electron main process.
// The HTML desktop (renderer/index.html) is the whole UI. Browser tabs are native
// WebContentsViews that the desktop positions under its own window frames.
const { app, BrowserWindow, WebContentsView, ipcMain, session, powerMonitor } = require('electron');
const path = require('path');
const fs = require('fs');
const os = require('os');
const { execFile } = require('child_process');
const { pathToFileURL, fileURLToPath } = require('url');

const LIVE = process.env.SLATE_LIVE === '1';             // set by the live image's session script
const KIOSK = LIVE || process.argv.includes('--kiosk');

// Stateless: Chromium's whole profile lives in a throwaway temp folder.
// On the live USB, /tmp is RAM (tmpfs), so nothing ever reaches a disk.
const RUN = fs.mkdtempSync(path.join(os.tmpdir(), 'slate-'));
app.setPath('userData', path.join(RUN, 'profile'));
app.setPath('sessionData', path.join(RUN, 'session'));
const DL = path.join(RUN, 'Downloads');
fs.mkdirSync(DL, { recursive: true });

function loadConfig() {
  const candidates = [
    process.env.SLATE_CONFIG,
    '/run/live/medium/slate/config.json',               // the FAT/ISO partition of the USB stick
    path.join(__dirname, 'config.json'),
  ].filter(Boolean);
  for (const p of candidates) {
    try { return { ...JSON.parse(fs.readFileSync(p, 'utf8')), _source: p }; } catch (_) { /* next */ }
  }
  return {};
}
const CONFIG = loadConfig();

let win = null;
let web = null;                // the in-memory session every browser tab shares
const views = new Map();       // tab id -> WebContentsView

const send = (ch, ...a) => { if (win && !win.isDestroyed()) win.webContents.send(ch, ...a); };
const fromShell = (e) => win && e.sender === win.webContents;   // ignore IPC from anything else
const allowedUrl = (u) => {
  if (/^https?:\/\//i.test(u)) return true;
  if (/^file:/i.test(u)) { try { return fileURLToPath(u).startsWith(DL); } catch (_) { return false; } }
  return false;
};
// Google refuses sign-in from browsers that announce themselves as Electron.
const cleanUA = (ua) => ua.replace(/\s(Electron|slate-shell)\/\S+/g, '');

function createWindow() {
  web = session.fromPartition('slate-web');             // no "persist:" prefix = memory only
  web.setUserAgent(cleanUA(web.getUserAgent()));
  web.setPermissionRequestHandler((_wc, perm, cb) =>
    cb(['notifications', 'clipboard-sanitized-write', 'fullscreen', 'media', 'pointerLock'].includes(perm)));

  web.on('will-download', (_e, item) => {
    const name = item.getFilename().replace(/[\\/]/g, '_');
    const ext = path.extname(name), base = path.basename(name, ext);
    let p = path.join(DL, name), i = 2;
    while (fs.existsSync(p)) p = path.join(DL, `${base} (${i++})${ext}`);
    item.setSavePath(p);
    send('dl:start', { name: path.basename(p) });
    item.once('done', (_ev, state) => send('dl:done', {
      name: path.basename(p), url: pathToFileURL(p).href,
      kb: Math.max(1, Math.ceil(item.getReceivedBytes() / 1024)), ok: state === 'completed',
    }));
  });

  win = new BrowserWindow({
    width: 1366, height: 820, kiosk: KIOSK, fullscreen: KIOSK, autoHideMenuBar: true,
    backgroundColor: '#000000', title: 'Slate',
    webPreferences: { preload: path.join(__dirname, 'preload.js'), contextIsolation: true, sandbox: true },
  });
  win.loadFile(path.join(__dirname, 'renderer', 'index.html'));

  // The shell page never navigates away; links it opens become Slate tabs.
  win.webContents.on('will-navigate', (e) => e.preventDefault());
  win.webContents.setWindowOpenHandler(({ url }) => { if (allowedUrl(url)) send('tab:new', url); return { action: 'deny' }; });

  win.webContents.on('before-input-event', (e, i) => {
    if (i.type !== 'keyDown') return;
    if (LIVE && (i.key === 'F5' || ((i.control || i.meta) && /^[rR]$/.test(i.key)) || (i.control && i.shift && /^[iI]$/.test(i.key)))) e.preventDefault();
    // With logind's HandlePowerKey=ignore, the power key arrives here as a key event.
    if (i.key === 'PowerOff' || i.key === 'Power' || i.code === 'Power') { e.preventDefault(); send('power:key'); }
  });
  win.on('closed', () => { win = null; });
}

/* ---------- browser tabs ---------- */
function destroyView(id) {
  const v = views.get(id);
  if (!v) return;
  views.delete(id);
  try { win?.contentView.removeChildView(v); } catch (_) {}
  try { v.webContents.close(); } catch (_) {}
}

let lastActivity = 0;
ipcMain.handle('view:create', (e, id, url) => {
  if (!fromShell(e) || views.has(id) || !allowedUrl(url)) return false;
  const v = new WebContentsView({ webPreferences: { session: web, sandbox: true, contextIsolation: true, plugins: true } });
  v.setVisible(false);
  win.contentView.addChildView(v);
  views.set(id, v);
  const wc = v.webContents;
  const state = () => {
    if (wc.isDestroyed()) return;
    const h = wc.navigationHistory;
    send('view:state', id, { url: wc.getURL(), title: wc.getTitle(), loading: wc.isLoading(), back: h.canGoBack(), fwd: h.canGoForward() });
  };
  ['did-navigate', 'did-navigate-in-page', 'page-title-updated', 'did-start-loading', 'did-stop-loading'].forEach((ev) => wc.on(ev, state));

  wc.setWindowOpenHandler(({ url, disposition }) => {
    // window.open() popups (Microsoft/Google sign-in) stay real popups so window.opener keeps working.
    if (disposition === 'new-window') return { action: 'allow', overrideBrowserWindowOptions: { parent: win, width: 520, height: 700, autoHideMenuBar: true } };
    if (allowedUrl(url)) send('tab:new', url);          // target=_blank links become Slate tabs
    return { action: 'deny' };
  });
  wc.on('before-input-event', (ev, i) => {
    const now = Date.now();
    if (now - lastActivity > 1000) { lastActivity = now; send('activity'); }  // keeps idle-wipe honest
    if (i.type === 'keyDown' && (i.control || i.meta) && /^[twlTWL]$/.test(i.key)) { ev.preventDefault(); send('shortcut', id, i.key.toLowerCase()); }
    if (i.type === 'keyDown' && (i.key === 'PowerOff' || i.key === 'Power' || i.code === 'Power')) { ev.preventDefault(); send('power:key'); }
  });
  wc.loadURL(url);
  return true;
});

ipcMain.on('view:go', (e, id, url) => { if (fromShell(e) && allowedUrl(url)) views.get(id)?.webContents.loadURL(url); });
ipcMain.on('view:cmd', (e, id, c) => {
  const wc = fromShell(e) && views.get(id)?.webContents;
  if (!wc) return;
  const h = wc.navigationHistory;
  if (c === 'back' && h.canGoBack()) h.goBack();
  if (c === 'fwd' && h.canGoForward()) h.goForward();
  if (c === 'reload') wc.reload();
  if (c === 'stop') wc.stop();
});
ipcMain.on('view:bounds', (e, id, r) => {
  const v = fromShell(e) && views.get(id);
  if (!v || !r) return;
  v.setBounds({ x: Math.round(r.x), y: Math.round(r.y), width: Math.max(1, Math.round(r.w)), height: Math.max(1, Math.round(r.h)) });
  v.setVisible(true);
});
// Native views always draw above the HTML. When a menu, dialog or another window covers a tab,
// the desktop hides the view and shows this snapshot in its place.
ipcMain.handle('view:hide', async (e, id) => {
  const v = fromShell(e) && views.get(id);
  if (!v) return null;
  let url = null;
  try { url = (await v.webContents.capturePage()).toDataURL(); } catch (_) {}
  if (views.get(id) === v) v.setVisible(false);
  return url;
});
ipcMain.on('view:destroy', (e, id) => { if (fromShell(e)) destroyView(id); });

/* ---------- the stateless parts ---------- */
async function wipeAll() {
  for (const id of [...views.keys()]) destroyView(id);
  for (const w of BrowserWindow.getAllWindows()) if (w !== win) w.destroy();   // stray sign-in popups
  await web.clearStorageData();
  await web.clearCache();
  await web.clearAuthCache();
  for (const f of fs.readdirSync(DL)) fs.rmSync(path.join(DL, f), { recursive: true, force: true });
}
ipcMain.handle('session:end', (e) => fromShell(e) && wipeAll());
ipcMain.handle('power', async (e, kind) => {
  if (!fromShell(e)) return false;
  await wipeAll();
  if (kind === 'quit') { app.quit(); return true; }
  if (LIVE) { execFile('systemctl', [kind === 'restart' ? 'reboot' : 'poweroff']); return true; }
  return false;                                         // dev mode: the desktop simulates it
});
ipcMain.on('dl:delete', (e, name) => {
  if (!fromShell(e)) return;
  const p = path.join(DL, path.basename(String(name)));
  fs.rmSync(p, { force: true });
});

/* ---------- info for the desktop ---------- */
ipcMain.on('env:get', (e) => { e.returnValue = { live: LIVE, kiosk: KIOSK, platform: process.platform, electron: process.versions.electron }; });
ipcMain.on('config:get', (e) => { e.returnValue = CONFIG; });
ipcMain.handle('idle', () => powerMonitor.getSystemIdleTime());   // 0 where unsupported (some Wayland setups)
ipcMain.handle('metrics', () => {
  const tabPids = new Set([...views.values()].map((v) => { try { return v.webContents.getOSProcessId(); } catch (_) { return -1; } }));
  let tabs = 0, shell = 0;
  for (const p of app.getAppMetrics()) {
    const mb = p.memory.workingSetSize / 1024;
    if (tabPids.has(p.pid)) tabs += mb; else shell += mb;
  }
  const total = os.totalmem() / 1048576, used = total - os.freemem() / 1048576;
  return { total, used, tabs, shell, other: Math.max(0, used - tabs - shell), tabCount: views.size };
});

app.whenReady().then(createWindow);
app.on('window-all-closed', () => app.quit());
app.on('quit', () => { try { fs.rmSync(RUN, { recursive: true, force: true }); } catch (_) {} });
