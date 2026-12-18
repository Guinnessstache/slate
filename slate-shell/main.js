// Slate shell — Electron main process.
// The HTML desktop (renderer/index.html) is the desktop: wallpaper, taskbar, start menu and
// Slate's own apps (Files, Text Editor, Settings…). Web pages open in real Chromium windows,
// which the labwc window manager stacks above the desktop. slate-toplevels reports those
// windows so the taskbar can list, switch and minimize them.
const { app, BrowserWindow, Menu, ipcMain, powerMonitor, screen, session } = require('electron');
const path = require('path');
const fs = require('fs');
const os = require('os');
const net = require('net');
const { execFile, execFileSync, spawn } = require('child_process');
const { pathToFileURL } = require('url');

const LIVE = process.env.SLATE_LIVE === '1';             // set by the live image's session script
// Only one Slate desktop per PC. A second copy would draw a second desktop underneath and check in
// with its own session key, so Slate Server would see the session change back and forth (and close
// the person's chat with IT each time).
if (LIVE && !app.requestSingleInstanceLock()) {
  console.error('Slate is already running; this copy is leaving.');
  app.exit(3);
}
const KIOSK = LIVE || process.argv.includes('--kiosk');

// Stateless: the shell, the browser profile and downloads all live in one throwaway temp
// folder. On the live USB, /tmp is RAM (tmpfs), so nothing ever reaches a disk.
const RUN = fs.mkdtempSync(path.join(os.tmpdir(), 'slate-'));
app.setPath('userData', path.join(RUN, 'shell'));
app.setPath('sessionData', path.join(RUN, 'shell-session'));
const DL = path.join(RUN, 'Downloads');
const BPROFILE = path.join(RUN, 'browser');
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

// The image uses Debian's Chromium. Dev runs on Windows or macOS fall back to Chrome or Edge.
const BROWSER = process.env.SLATE_BROWSER || [
  '/usr/bin/chromium',
  path.join(process.env.ProgramFiles || 'C:\\Program Files', 'Google\\Chrome\\Application\\chrome.exe'),
  path.join(process.env['ProgramFiles(x86)'] || 'C:\\Program Files (x86)', 'Microsoft\\Edge\\Application\\msedge.exe'),
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
].find((p) => fs.existsSync(p)) || 'chromium';
const TOPLEVELS = process.env.SLATE_TOPLEVELS
  || [path.join(__dirname, '..', 'bin', 'slate-toplevels'), '/opt/slate/bin/slate-toplevels'].find((p) => fs.existsSync(p));

let win = null;
const send = (ch, ...a) => { if (win && !win.isDestroyed()) win.webContents.send(ch, ...a); };
const fromShell = (e) => win && e.sender === win.webContents;   // ignore IPC from anything else
const webUrl = (u) => /^https?:\/\//i.test(String(u));
const downloadUrl = (u) => String(u).startsWith(pathToFileURL(DL).href + '/');

function createWindow() {
  // On the image the desktop covers the whole screen, taskbar strip included; labwc keeps
  // that 48 px strip free of maximized browser windows (rc.xml <margin>).
  const full = screen.getPrimaryDisplay().size;
  win = new BrowserWindow({
    width: LIVE ? full.width : 1366, height: LIVE ? full.height : 820,
    frame: !LIVE, fullscreen: KIOSK && !LIVE, resizable: !LIVE, movable: !LIVE,
    minimizable: !LIVE, maximizable: !LIVE, closable: !LIVE,
    autoHideMenuBar: true, backgroundColor: '#000000', title: 'Slate',
    webPreferences: { preload: path.join(__dirname, 'preload.js'), contextIsolation: true, sandbox: true },
  });
  win.loadFile(path.join(__dirname, 'renderer', 'index.html'));
  if (LIVE) for (const ev of ['display-metrics-changed', 'display-added', 'display-removed']) screen.on(ev, () => fitDesktop());

  // The shell page never navigates away; web links it opens go to the browser.
  win.webContents.on('will-navigate', (e) => e.preventDefault());
  win.webContents.setWindowOpenHandler(({ url }) => { if (webUrl(url)) openBrowser(url); return { action: 'deny' }; });
  // No application menu, so none of its shortcuts: in Electron's default menu F11 makes the desktop
  // full screen (which crashed it on a 4K TV when F11 came through the remote console), Ctrl+R reloads
  // it and Ctrl+Q / Ctrl+W quit or close it, each of which would end the person's session.
  if (LIVE) { Menu.setApplicationMenu(null); win.setMenu(null); win.setFullScreenable(false); win.on('enter-full-screen', () => win.setFullScreen(false)); }
  // The desktop never closes on request (a compositor close, a stray Alt+F4): losing it would end the
  // session. Slate quits it only on purpose.
  if (LIVE) win.on('close', (e) => { if (!QUITTING) e.preventDefault(); });

  win.webContents.on('before-input-event', (e, i) => {
    if (i.type !== 'keyDown') return;
    if (LIVE && (i.key === 'F5' || ((i.control || i.meta) && /^[rR]$/.test(i.key)) || (i.control && i.shift && /^[iI]$/.test(i.key)))) e.preventDefault();
    // On the image labwc takes these keys first (slate-ctl); this is for dev runs.
    if (i.key === 'PowerOff' || i.key === 'Power' || i.code === 'Power') { e.preventDefault(); send('power:key'); }
    if (/^AudioVolume(Up|Down|Mute)$/.test(i.key)) { e.preventDefault(); send('media-key', i.key, false); }
  });
  win.on('closed', () => { win = null; });
}

/* ---------- the browser: real Chromium, profile in RAM ---------- */
function seedBrowserProfile() {
  const def = path.join(BPROFILE, 'Default');
  if (fs.existsSync(path.join(def, 'Preferences'))) return;
  fs.mkdirSync(def, { recursive: true });
  fs.writeFileSync(path.join(BPROFILE, 'First Run'), '');
  fs.writeFileSync(path.join(def, 'Preferences'), JSON.stringify({
    download: { default_directory: DL, prompt_for_download: false, directory_upgrade: true },
    savefile: { default_directory: DL },
    browser: { has_seen_welcome_page: true },
  }));
}
function openBrowser(url) {
  if (url && !webUrl(url) && !downloadUrl(url)) return false;
  seedBrowserProfile();
  const args = [`--user-data-dir=${BPROFILE}`, '--no-first-run', '--no-default-browser-check',
    '--password-store=basic', '--start-maximized', '--disable-session-crashed-bubble'];
  if (process.platform === 'linux' && process.env.WAYLAND_DISPLAY) args.push('--ozone-platform=wayland');
  if (!LIVE && process.getuid && process.getuid() === 0) args.push('--no-sandbox');   // dev containers only
  args.push(url || '--new-window');
  // Chromium names its windows after CHROME_DESKTOP, which Electron sets for itself; without
  // this the browser would report the app id "slate-shell" and look like part of the desktop.
  const env = { ...process.env };
  for (const k of Object.keys(env)) if (k === 'CHROME_DESKTOP' || k.startsWith('ELECTRON_') || k === 'GOOGLE_API_KEY') delete env[k];
  // Chromium keeps one process per profile: later calls hand the URL over and exit.
  const p = spawn(BROWSER, args, { stdio: 'ignore', env });
  p.on('error', (err) => send('toast', `Couldn't start the browser: ${err.message}`));
  return true;
}
function browserPids() {
  if (process.platform !== 'linux') return [];
  // Chromium rewrites its process title, so arguments may be split by spaces instead of NULs.
  const mark = `--user-data-dir=${BPROFILE}`, pids = [];
  for (const d of fs.readdirSync('/proc')) {
    if (!/^\d+$/.test(d) || +d === process.pid) continue;
    try { if (fs.readFileSync(`/proc/${d}/cmdline`, 'utf8').split(/[\0 ]/).includes(mark)) pids.push(+d); } catch (_) {}
  }
  return pids;
}
async function closeBrowser() {
  const kill = (sig) => { for (const pid of browserPids()) { try { process.kill(pid, sig); } catch (_) {} } };
  kill('SIGTERM');
  for (let i = 0; i < 20 && browserPids().length; i++) await new Promise((r) => setTimeout(r, 100));
  kill('SIGKILL');
}
ipcMain.on('browser:open', (e, url) => { if (fromShell(e)) openBrowser(url ? String(url) : ''); });

/* ---------- the window list (labwc via slate-toplevels) ---------- */
// The protocol reports focus but not stacking, so Slate keeps its own front-to-back order:
// a browser window that appears or gets focus comes to the front (clicks raise browser
// windows), a minimized one goes to the back, and the desktop only moves up when Slate
// raises it itself. Clicking the desktop focuses it without raising (rc.xml).
const wins = new Map();                                  // id -> {id, app, title, act, min, max}
const isSelf = (w) => w.app === 'slate-shell';
let order = [];                                          // ids, front first
const toFront = (id) => { order = [id, ...order.filter((x) => x !== id)]; };
const toBack = (id) => { order = [...order.filter((x) => x !== id), id]; };
function frontWindow() {                                 // null = the Slate desktop is in front
  for (const id of order) {
    const w = wins.get(id);
    if (!w || w.min) continue;
    return isSelf(w) ? null : id;
  }
  return null;
}
let tl = null, tlTimer = null;
function pushWins() {
  if (tlTimer) return;
  tlTimer = setTimeout(() => {
    tlTimer = null;
    send('wins', [...wins.values()].filter((w) => !isSelf(w))
      .map(({ id, app: a, title, min, max }) => ({ id, app: a, title, min: !!min, max: !!max })), frontWindow());
  }, 40);
}
function onWin(m) {
  const old = wins.get(m.id);
  wins.set(m.id, m);
  if (!old) { if (isSelf(m)) order.push(m.id); else toFront(m.id); }
  else if (m.min && !old.min) toBack(m.id);
  else if (!isSelf(m) && m.act && (!old.act || old.min)) toFront(m.id);
}
function startToplevels() {
  if (!TOPLEVELS || process.platform !== 'linux' || !process.env.WAYLAND_DISPLAY) return;
  const p = spawn(TOPLEVELS, [], { stdio: ['pipe', 'pipe', 'ignore'] });
  tl = p;
  let buf = '';
  p.stdout.on('data', (d) => {
    buf += d;
    let i;
    while ((i = buf.indexOf('\n')) >= 0) {
      const line = buf.slice(0, i); buf = buf.slice(i + 1);
      let m; try { m = JSON.parse(line); } catch (_) { continue; }
      if (m.ev === 'win') onWin(m);
      else if (m.ev === 'gone') { wins.delete(m.id); order = order.filter((x) => x !== m.id); }
      pushWins();
    }
  });
  p.on('error', () => {});
  p.on('exit', () => { if (tl === p) tl = null; wins.clear(); order = []; pushWins(); if (win) setTimeout(startToplevels, 2000); });
}
const tlSend = (cmd) => { if (tl && tl.stdin.writable) tl.stdin.write(cmd + '\n'); };
function raiseSelf() {
  for (const w of wins.values()) if (isSelf(w)) { tlSend(`activate ${w.id}`); toFront(w.id); }
  pushWins();
}
ipcMain.on('win:act', (e, id, action) => {
  const w = fromShell(e) && wins.get(Number(id));
  if (!w || isSelf(w) || !['activate', 'minimize', 'close'].includes(action)) return;
  tlSend(`${action} ${w.id}`);
  if (action === 'activate') { toFront(w.id); pushWins(); }
});
ipcMain.on('win:raise-self', (e) => { if (fromShell(e)) raiseSelf(); });
ipcMain.handle('win:list', (e) => (fromShell(e)
  ? { list: [...wins.values()].filter((w) => !isSelf(w)), front: frontWindow() } : { list: [], front: null }));

/* ---------- keys labwc catches anywhere (slate-ctl writes them to a FIFO) ---------- */
function startControl() {
  const dir = process.env.XDG_RUNTIME_DIR;
  if (process.platform !== 'linux' || !dir) return;
  const fifo = path.join(dir, 'slate-ctl');
  try {
    fs.rmSync(fifo, { force: true });
    execFileSync('mkfifo', ['-m', '600', fifo]);
    // Opened read-write so it never sees end-of-file between writers.
    const fd = fs.openSync(fifo, fs.constants.O_RDWR | fs.constants.O_NONBLOCK);
    const s = new net.Socket({ fd, readable: true, writable: false });
    let buf = '';
    s.on('data', (d) => {
      buf += d;
      let i;
      while ((i = buf.indexOf('\n')) >= 0) {
        const cmd = buf.slice(0, i).trim(); buf = buf.slice(i + 1);
        if (cmd === 'power') { raiseSelf(); send('power:key'); }
        else if (cmd === 'menu') { raiseSelf(); send('menu:key'); }
        else if (/^(vol-up|vol-down|vol-mute|mic-mute)$/.test(cmd)) send('media-key', cmd, true);
      }
    });
    s.on('error', () => {});
  } catch (_) { /* no FIFO: keys still work inside the Slate window */ }
}

/* ---------- downloads (Chromium saves into DL) ---------- */
function listDownloads() {
  let names = [];
  try { names = fs.readdirSync(DL); } catch (_) { return []; }
  const out = [];
  for (const name of names) {
    try {
      const st = fs.statSync(path.join(DL, name));
      if (!st.isFile()) continue;
      out.push({ name, kb: Math.max(1, Math.ceil(st.size / 1024)), url: pathToFileURL(path.join(DL, name)).href,
        partial: /\.(crdownload|part)$/i.test(name) || /^\.com\.google\.Chrome\./.test(name) });
    } catch (_) {}
  }
  return out;
}
let dlSig = '';
setInterval(() => {
  const list = listDownloads(), sig = JSON.stringify(list);
  if (sig !== dlSig) { dlSig = sig; send('dl:list', list); }
}, 1200);
ipcMain.handle('dl:list', (e) => (fromShell(e) ? listDownloads() : []));
ipcMain.on('dl:delete', (e, name) => {
  if (!fromShell(e)) return;
  fs.rmSync(path.join(DL, path.basename(String(name))), { force: true });
});

/* ---------- the stateless parts ---------- */
async function wipeAll(why = 'end') {
  // a new session means a new person: their chat with IT ends (the server closes it when it sees the
  // new session key) and whatever they were sharing with IT stops
  FLEET.session = newSessionKey();
  Object.assign(CHAT, { n: 0, msgs: [], state: 'none', win: false });
  send('chat', chatPublic());
  if (FLEET.srv) setTimeout(() => checkIn(true).catch(() => {}), 500);      // tell the server now
  // A remote session ends with the person's session, except when the PC is becoming a sign: IT asked
  // for both, and may well want to watch the sign take over.
  const becomingSign = SIGN.cfg && Date.now() - (SIGN.since || 0) < 60000;
  if (RMT.cur && !(becomingSign && RMT.cur.state !== 'asking')) {
    await (RMT.cur.state === 'asking' ? remoteAnswer(RMT.cur.id, false, false)
      : remoteStop(RMT.cur, { state: 'stopped', error: becomingSign ? 'sign' : why }));   // tells the server why
  }
  await closeBrowser();
  for (const w of BrowserWindow.getAllWindows()) if (w !== win && w !== SIGN.win) w.destroy();   // a sign keeps showing
  fs.rmSync(BPROFILE, { recursive: true, force: true });
  for (const f of fs.readdirSync(DL)) fs.rmSync(path.join(DL, f), { recursive: true, force: true });
  dlSig = '';
}
ipcMain.handle('session:end', (e) => fromShell(e) && wipeAll());
ipcMain.handle('power', async (e, kind) => {
  if (!fromShell(e)) return false;
  await wipeAll(RESTART.id && kind === RESTART.kind ? 'it-' + kind : kind);
  if (kind === 'quit') { app.quit(); return true; }
  if (LIVE) { execFile('systemctl', [kind === 'restart' ? 'reboot' : 'poweroff']); return true; }
  return false;                                         // dev mode: the desktop simulates it
});

/* ---------- network: NetworkManager through nmcli (Slate image only) ---------- */
// Connection profiles NetworkManager saves land in /etc on the RAM overlay, so Wi-Fi
// passwords are forgotten at power-off like everything else.
const NMCLI = '/usr/bin/nmcli';
const hasNM = () => process.platform === 'linux' && fs.existsSync(NMCLI);
function nm(args, timeout = 20000) {
  return new Promise((resolve) => execFile(NMCLI, args, { timeout }, (err, stdout, stderr) =>
    resolve({ ok: !err, out: String(stdout || ''), err: String(stderr || (err && err.message) || '').trim() })));
}
// nmcli -t prints fields split by ':', with ':' and '\' inside values escaped by '\'.
function nmRows(text) {
  return text.split('\n').filter(Boolean).map((line) => {
    const fields = [];
    let cur = '';
    for (let i = 0; i < line.length; i++) {
      const c = line[i];
      if (c === '\\' && i + 1 < line.length) { cur += line[++i]; continue; }
      if (c === ':') { fields.push(cur); cur = ''; continue; }
      cur += c;
    }
    fields.push(cur);
    return fields;
  });
}
ipcMain.handle('net:status', async (e) => {
  if (!fromShell(e)) return null;
  if (!hasNM()) return { available: false };
  const d = await nm(['-t', '-f', 'DEVICE,TYPE,STATE,CONNECTION', 'device']);
  const devices = nmRows(d.out).map(([device, type, state, connection]) => ({ device, type, state, connection }));
  const c = await nm(['-t', 'networking', 'connectivity']);   // full | portal | limited | none | unknown
  return { available: true, devices, connectivity: c.out.trim() };
});
ipcMain.handle('net:scan', async (e) => {
  if (!fromShell(e) || !hasNM()) return [];
  const r = await nm(['-t', '-f', 'IN-USE,SSID,SIGNAL,SECURITY', 'device', 'wifi', 'list', '--rescan', 'yes'], 30000);
  const best = new Map();                                      // one row per network name, strongest access point
  for (const [inUse, ssid, signal, security] of nmRows(r.out)) {
    if (!ssid) continue;                                       // hidden networks
    const n = { ssid, signal: Number(signal) || 0, secure: Boolean(security) && security !== '--', active: inUse === '*' };
    const old = best.get(ssid);
    if (!old || n.active || (!old.active && n.signal > old.signal)) best.set(ssid, n);
  }
  return [...best.values()].sort((a, b) => (b.active - a.active) || (b.signal - a.signal));
});
ipcMain.handle('net:connect', async (e, ssid, password) => {
  if (!fromShell(e) || !hasNM()) return { ok: false, err: 'Network control only works on the Slate USB image.' };
  const args = ['device', 'wifi', 'connect', String(ssid)];
  if (password) args.push('password', String(password));
  const r = await nm(args, 45000);
  return { ok: r.ok, err: r.ok ? '' : (r.err.split('\n').filter(Boolean).pop() || 'Could not connect') };
});
ipcMain.handle('net:disconnect', async (e, device) => {
  if (!fromShell(e) || !hasNM()) return { ok: false, err: '' };
  const r = await nm(['device', 'disconnect', String(device)]);
  return { ok: r.ok, err: r.err };
});

/* ---------- sound: PipeWire through wpctl / pw-dump (Slate image only) ---------- */
const WPCTL = process.env.SLATE_WPCTL || '/usr/bin/wpctl', PWDUMP = process.env.SLATE_PWDUMP || '/usr/bin/pw-dump';
const hasPW = () => process.platform === 'linux' && fs.existsSync(WPCTL) && fs.existsSync(PWDUMP);
function run(cmd, args, timeout = 15000) {
  return new Promise((resolve) => execFile(cmd, args, { timeout, maxBuffer: 16 * 1024 * 1024 }, (err, stdout, stderr) =>
    resolve({ ok: !err, out: String(stdout || ''), err: String(stderr || (err && err.message) || '').trim() })));
}
function parseVolume(text) {                                  // "Volume: 0.40" or "Volume: 0.40 [MUTED]"
  const m = /Volume:\s*([\d.]+)(.*MUTED)?/.exec(text);
  return m ? { volume: Number(m[1]), muted: Boolean(m[2]) } : { volume: null, muted: false };
}
function parsePwDump(json) {
  let list; try { list = JSON.parse(json); } catch (_) { return { sinks: [], sources: [], defaults: {} }; }
  const nodes = (cls) => list
    .filter((o) => o.type === 'PipeWire:Interface:Node' && o.info && o.info.props && o.info.props['media.class'] === cls)
    .map((o) => ({ id: o.id, name: o.info.props['node.name'], desc: o.info.props['node.description'] || o.info.props['node.nick'] || o.info.props['node.name'] }));
  const defaults = {};
  for (const o of list) {
    if (o.type !== 'PipeWire:Interface:Metadata' || !o.props || o.props['metadata.name'] !== 'default' || !Array.isArray(o.metadata)) continue;
    for (const m of o.metadata) {
      let v = m.value; if (typeof v === 'string') { try { v = JSON.parse(v); } catch (_) {} }
      if (m.key === 'default.audio.sink') defaults.sink = v && v.name;
      if (m.key === 'default.audio.source') defaults.source = v && v.name;
    }
  }
  return { sinks: nodes('Audio/Sink'), sources: nodes('Audio/Source'), defaults };
}
ipcMain.handle('audio:state', async (e) => {
  if (!fromShell(e)) return null;
  if (!hasPW()) return { available: false };
  const [dump, out, mic] = await Promise.all([run(PWDUMP, []), run(WPCTL, ['get-volume', '@DEFAULT_AUDIO_SINK@']), run(WPCTL, ['get-volume', '@DEFAULT_AUDIO_SOURCE@'])]);
  const d = parsePwDump(dump.out);
  return { available: true, sinks: d.sinks, sources: d.sources, defaultSink: d.defaults.sink, defaultSource: d.defaults.source, output: parseVolume(out.out), input: parseVolume(mic.out) };
});
ipcMain.handle('audio:set', async (e, kind, change) => {
  if (!fromShell(e) || !hasPW() || !change) return false;
  const target = kind === 'input' ? '@DEFAULT_AUDIO_SOURCE@' : '@DEFAULT_AUDIO_SINK@';
  if (Number.isInteger(change.defaultId)) await run(WPCTL, ['set-default', String(change.defaultId)]);
  if (typeof change.volume === 'number' && isFinite(change.volume)) await run(WPCTL, ['set-volume', '-l', '1.0', target, String(Math.max(0, Math.min(1, change.volume)).toFixed(2))]);
  if (typeof change.muted === 'boolean') await run(WPCTL, ['set-mute', target, change.muted ? '1' : '0']);
  return true;
});

// Sound set from Slate Server: the PC reports its outputs with each check-in, and IT can choose one
// (and a volume) per PC. Slate applies that choice when it starts, when the chosen output appears
// (a TV switched on after the PC) and when IT changes it, but not in between, so a person at the
// PC can still change the sound for their session.
const AUDIO = { applied: null, seen: new Set(), last: null };
async function audioReport() {
  if (!hasPW()) return null;
  const [dump, out] = await Promise.all([run(PWDUMP, [], 8000), run(WPCTL, ['get-volume', '@DEFAULT_AUDIO_SINK@'], 5000)]);
  const d = parsePwDump(dump.out);
  AUDIO.last = d;
  return { sinks: d.sinks.slice(0, 20).map((x) => ({ name: x.name, desc: x.desc })), default: d.defaults.sink || null, volume: parseVolume(out.out).volume };
}
async function audioApply(pref) {
  if (!hasPW() || !AUDIO.last) return;
  const want = pref && typeof pref === 'object' ? { sink: typeof pref.sink === 'string' ? pref.sink : null, volume: Number.isFinite(pref.volume) ? pref.volume : null } : { sink: null, volume: null };
  const key = JSON.stringify(want), names = new Set(AUDIO.last.sinks.map((x) => x.name));
  const appeared = want.sink && names.has(want.sink) && !AUDIO.seen.has(want.sink);
  AUDIO.seen = names;
  if (key === AUDIO.applied && !appeared) return;                 // nothing new: leave the person's choice alone
  const sink = want.sink && AUDIO.last.sinks.find((x) => x.name === want.sink);
  if (sink && AUDIO.last.defaults.sink !== sink.name) await run(WPCTL, ['set-default', String(sink.id)]);
  if (want.volume !== null && (key !== AUDIO.applied || appeared)) await run(WPCTL, ['set-volume', '-l', '1.0', '@DEFAULT_AUDIO_SINK@', String(Math.max(0, Math.min(1, want.volume)).toFixed(2))]);
  if (!want.sink || sink) AUDIO.applied = key;                    // a chosen output not plugged in yet: try again when it appears
}

/* ---------- display: resolution and size (scale) through wlr-randr ---------- */
// labwc applies the change to everything at once: the desktop and the Chromium windows. A change is
// kept only if the person confirms it within 15 s; otherwise it goes back, so a mode the screen can't
// show never leaves it black. Like everything in Slate, it lasts until the PC restarts.
const WLR_RANDR = process.env.SLATE_WLR_RANDR || '/usr/bin/wlr-randr';
const SCALES = [1, 1.25, 1.5, 1.75, 2];
function parseRandr(text) {
  const outs = [];
  let cur = null, inModes = false;
  for (const line of String(text).split('\n')) {
    if (/^\S/.test(line)) {                         // a new output: NAME "description"
      const m = line.match(/^(\S+)(?:\s+"(.*)")?/);
      cur = { name: m[1], desc: m[2] || '', make: '', model: '', enabled: true, scale: 1, sizeMm: null, modes: [], current: null, preferred: null, pos: [0, 0], turned: false };
      outs.push(cur); inModes = false; continue;
    }
    if (!cur) continue;
    const t = line.trim();
    if (/^Modes:/.test(t)) { inModes = true; continue; }
    const md = t.match(/^(\d+)x(\d+) px(?:, ([\d.]+) Hz)?(?: \((.*)\))?$/);
    if (inModes && md) {
      const mode = { w: +md[1], h: +md[2], hz: md[3] || '', flags: md[4] || '' };
      cur.modes.push(mode);
      if (/current/.test(mode.flags)) cur.current = mode;
      if (/preferred/.test(mode.flags)) cur.preferred = mode;
      continue;
    }
    inModes = false;
    let m;
    if ((m = t.match(/^Make: (.*)$/))) cur.make = m[1] === '(null)' ? '' : m[1];
    else if ((m = t.match(/^Model: (.*)$/))) cur.model = m[1] === '(null)' ? '' : m[1];
    else if ((m = t.match(/^Enabled: (yes|no)$/))) cur.enabled = m[1] === 'yes';
    else if ((m = t.match(/^Scale: ([\d.]+)$/))) cur.scale = +(+m[1]).toFixed(2);
    else if ((m = t.match(/^Physical size: (\d+)x(\d+) mm$/))) cur.sizeMm = [+m[1], +m[2]];
    else if ((m = t.match(/^Position: (-?\d+),(-?\d+)$/))) cur.pos = [+m[1], +m[2]];
    else if ((m = t.match(/^Transform: (.*)$/))) cur.turned = /90|270/.test(m[1]);
  }
  return outs;
}
async function displays() {
  if (!fs.existsSync(WLR_RANDR)) return { available: false, outputs: [] };
  const r = await run(WLR_RANDR, [], 5000);
  return { available: r.ok, outputs: r.ok ? parseRandr(r.out) : [], pending: !!DISP.pending };
}
const DISP = { pending: null };
const modeArg = (m) => (m.hz ? `${m.w}x${m.h}@${m.hz}Hz` : `${m.w}x${m.h}`);
async function setOutput(name, mode, scale) {
  const args = ['--output', name];
  if (mode) args.push('--mode', modeArg(mode));
  if (scale) args.push('--scale', String(scale));
  const r = await run(WLR_RANDR, args, 8000);
  fitDesktop();
  return r;
}
// The desktop window must cover the screen exactly, or the taskbar ends up off the bottom (or short
// of it). Electron under Wayland doesn't always hear about a new resolution or size, so after every
// change Slate works out the screen's size itself (pixels ÷ size, as the compositor does) and resizes
// its window; a few times, because the compositor takes a moment to settle.
function fitDesktop() {
  if (!LIVE) return;
  for (const ms of [150, 700, 2000]) {
    setTimeout(async () => {
      if (!win || win.isDestroyed()) return;
      let size = null;
      try {
        const outs = (await displays()).outputs.filter((o) => o.enabled && o.current);
        const o = outs.find((x) => x.pos[0] === 0 && x.pos[1] === 0) || outs[0];
        if (o) {
          const w = Math.round(o.current.w / o.scale), h = Math.round(o.current.h / o.scale);
          size = o.turned ? { width: h, height: w } : { width: w, height: h };
        }
      } catch (_) {}
      if (!size) size = screen.getPrimaryDisplay().size;
      const b = win.getBounds();
      if (b.width === size.width && b.height === size.height) return;
      win.setResizable(true);                          // a fixed-size window ignores setSize
      win.setBounds({ x: 0, y: 0, ...size });
      win.setResizable(false);
    }, ms);
  }
}
ipcMain.handle('display:state', async (e) => (fromShell(e) ? displays() : null));
ipcMain.handle('display:apply', async (e, name, w, h, hz, scale) => {
  if (!fromShell(e)) return { ok: false };
  const st = await displays();
  const out = st.outputs.find((o) => o.name === String(name));
  if (!out || !out.current) return { ok: false, err: 'That screen is no longer connected.' };
  const mode = out.modes.find((m) => m.w === +w && m.h === +h && m.hz === String(hz));
  if (!mode) return { ok: false, err: "That screen doesn't offer that resolution." };
  if (!SCALES.includes(+scale)) return { ok: false, err: 'Unknown size.' };
  if (DISP.pending) { clearTimeout(DISP.pending.timer); }
  const before = DISP.pending ? DISP.pending.before : { name: out.name, mode: out.current, scale: out.scale };
  const r = await setOutput(out.name, mode, +scale);
  if (!r.ok) return { ok: false, err: (r.err || 'The screen refused that setting.').trim().slice(0, 200) };
  DISP.pending = { before, timer: setTimeout(async () => {
    const b = DISP.pending && DISP.pending.before;
    DISP.pending = null;
    if (b) { await setOutput(b.name, b.mode, b.scale); send('display', { reverted: true }); }
  }, 15000) };
  return { ok: true };
});
ipcMain.handle('display:keep', (e) => {
  if (!fromShell(e) || !DISP.pending) return { ok: false };
  clearTimeout(DISP.pending.timer); DISP.pending = null;
  return { ok: true };
});
ipcMain.handle('display:revert', async (e) => {
  if (!fromShell(e) || !DISP.pending) return { ok: false };
  const b = DISP.pending.before;
  clearTimeout(DISP.pending.timer); DISP.pending = null;
  await setOutput(b.name, b.mode, b.scale);
  return { ok: true };
});
// At startup: screens wider than 3,000 px (4K TVs and monitors) start at 200%, so text isn't tiny.
async function displayAuto() {
  try {
    const st = await displays();
    for (const o of st.outputs) {
      if (o.enabled && o.current && o.current.w >= 3000 && o.scale === 1) await setOutput(o.name, null, 2);
    }
  } catch (_) {}
}

/* ---------- camera and mic in use: shown in the taskbar ---------- */
// Mic (and PipeWire camera use): any recording stream in PipeWire's graph, with the app that owns it.
// Camera: any process of this session with a /dev/video* device open (Chromium opens it directly).
// PipeWire's own services are skipped: they only hold a device for an app already counted above.
const PRIV_PWDUMP = process.env.SLATE_PWDUMP || PWDUMP;
const CAM_DEV = new RegExp(process.env.SLATE_CAM_DEV || '^/dev/video\\d+$');
const appLabel = (name) => {
  const n = String(name || '').toLowerCase();
  if (/chrom|chrome/.test(n)) return 'the browser';
  if (/electron|slate/.test(n)) return 'Slate';
  return String(name || 'an app').slice(0, 40);
};
function cameraUsers() {
  const users = new Set();
  let pids = [];
  try { pids = fs.readdirSync('/proc').filter((d) => /^\d+$/.test(d)); } catch (_) { return []; }
  for (const pid of pids) {
    let fds;
    try { fds = fs.readdirSync(`/proc/${pid}/fd`); } catch (_) { continue; }     // other users' processes: not ours
    for (const fd of fds) {
      let target;
      try { target = fs.readlinkSync(`/proc/${pid}/fd/${fd}`); } catch (_) { continue; }
      if (!CAM_DEV.test(target)) continue;
      let comm = '';
      try { comm = fs.readFileSync(`/proc/${pid}/comm`, 'utf8').trim(); } catch (_) {}
      if (!/^(pipewire|wireplumber)/.test(comm)) users.add(appLabel(comm));
      break;
    }
  }
  return [...users];
}
async function streamUsers() {
  if (!fs.existsSync(PRIV_PWDUMP)) return { mic: [], cam: [] };
  const r = await run(PRIV_PWDUMP, [], 5000);
  let list; try { list = JSON.parse(r.out); } catch (_) { return { mic: [], cam: [] }; }
  const out = { mic: new Set(), cam: new Set() };
  for (const o of list) {
    const pr = o.type === 'PipeWire:Interface:Node' && o.info && o.info.props;
    if (!pr) continue;
    const who = appLabel(pr['application.name'] || pr['application.process.binary'] || pr['node.name']);
    if (pr['media.class'] === 'Stream/Input/Audio') out.mic.add(who);
    if (pr['media.class'] === 'Stream/Input/Video') out.cam.add(who);
  }
  return { mic: [...out.mic], cam: [...out.cam] };
}
let privLast = '';
async function privacyPoll() {
  try {
    const s = await streamUsers();
    const st = { camera: [...new Set([...cameraUsers(), ...s.cam])], mic: s.mic };
    const key = JSON.stringify(st);
    if (key !== privLast) { privLast = key; send('privacy', st); }
  } catch (_) {}
  setTimeout(privacyPoll, 2000);
}
ipcMain.handle('privacy:state', (e) => (fromShell(e) ? JSON.parse(privLast || '{"camera":[],"mic":[]}') : null));

/* ---------- Bluetooth: BlueZ through bluetoothctl (Slate image only) ---------- */
// Pairings live in /var/lib/bluetooth on the RAM overlay, so they are forgotten at power-off.
const BTCTL = '/usr/bin/bluetoothctl';
const hasBT = () => process.platform === 'linux' && fs.existsSync(BTCTL);
const MAC = /^([0-9A-F]{2}:){5}[0-9A-F]{2}$/i;
const stripAnsi = (s) => s.replace(/\x1b\[[0-9;]*[A-Za-z]/g, '').replace(/\r/g, '');
function btDevices(text) {                                     // "Device AA:BB:CC:DD:EE:FF Some Name"
  const out = new Map();
  for (const line of stripAnsi(text).split('\n')) {
    const m = /Device\s+(([0-9A-F]{2}:){5}[0-9A-F]{2})\s*(.*)$/i.exec(line);
    if (m) out.set(m[1].toUpperCase(), m[3].trim() || m[1]);
  }
  return out;
}
async function btState() {
  const list = await run(BTCTL, ['list']);
  if (!/Controller\s/.test(stripAnsi(list.out))) return { available: true, adapter: false };
  const [show, all, paired, connected] = await Promise.all([
    run(BTCTL, ['show']), run(BTCTL, ['devices']), run(BTCTL, ['devices', 'Paired']), run(BTCTL, ['devices', 'Connected'])]);
  const p = btDevices(paired.out), c = btDevices(connected.out);
  const devices = [...btDevices(all.out)].map(([mac, name]) => ({ mac, name, paired: p.has(mac), connected: c.has(mac) }))
    .filter((d) => d.paired || d.connected || !/^([0-9A-F]{2}[-:]){5}[0-9A-F]{2}$/i.test(d.name))   // hide nameless beacons
    .sort((a, b) => (b.connected - a.connected) || (b.paired - a.paired) || a.name.localeCompare(b.name));
  return { available: true, adapter: true, powered: /Powered:\s*yes/.test(stripAnsi(show.out)), devices };
}
ipcMain.handle('bt:state', async (e) => (!fromShell(e) ? null : hasBT() ? btState() : { available: false }));
ipcMain.handle('bt:scan', async (e) => {
  if (!fromShell(e) || !hasBT()) return null;
  await run(BTCTL, ['power', 'on']);
  await run(BTCTL, ['--timeout', '10', 'scan', 'on'], 20000);
  return btState();
});
ipcMain.handle('bt:power', async (e, on) => {
  if (!fromShell(e) || !hasBT()) return null;
  await run(BTCTL, ['power', on ? 'on' : 'off']);
  return btState();
});
ipcMain.handle('bt:act', async (e, action, mac) => {
  if (!fromShell(e) || !hasBT() || !MAC.test(String(mac))) return { ok: false, err: 'Unknown device' };
  if (action === 'connect') {                                  // pair (if needed), trust, then connect
    const st = await btState();
    const d = (st.devices || []).find((x) => x.mac === mac.toUpperCase());
    if (!d || !d.paired) {
      const p = await run(BTCTL, ['--agent', 'NoInputNoOutput', '--timeout', '25', 'pair', mac], 35000);
      if (!/Pairing successful|AlreadyExists/i.test(stripAnsi(p.out + p.err))) return { ok: false, err: 'Pairing failed. Put the device in pairing mode and try again.' };
    }
    await run(BTCTL, ['trust', mac]);
    const c = await run(BTCTL, ['--timeout', '15', 'connect', mac], 25000);
    const ok = /Connection successful|Already connected/i.test(stripAnsi(c.out + c.err));
    return { ok, err: ok ? '' : 'Connected to pairing, but the device did not accept the connection.' };
  }
  if (action === 'disconnect') { const r = await run(BTCTL, ['disconnect', mac]); return { ok: r.ok, err: r.err }; }
  if (action === 'forget') { const r = await run(BTCTL, ['remove', mac]); return { ok: r.ok, err: r.err }; }
  return { ok: false, err: 'Unknown action' };
});

/* ---------- USB drives: udisks2 through lsblk / udisksctl (Slate image only) ---------- */
// Slate never touches the PC's own disks (a udev rule hides them from udisks). A USB stick
// that is plugged in gets mounted, listed in Files, and is where "Copy to USB" writes.
// The stick Slate booted from is never offered.
const LSBLK = '/usr/bin/lsblk', UDCTL = '/usr/bin/udisksctl';
const hasUD = () => process.platform === 'linux' && fs.existsSync(LSBLK) && fs.existsSync(UDCTL);
let bootDisk;                                            // undefined = not looked up yet
async function findBootDisk() {
  const src = (await run('/usr/bin/findmnt', ['-n', '-o', 'SOURCE', '/run/live/medium'])).out.trim();
  if (!src) return null;
  const pk = (await run(LSBLK, ['-n', '-d', '-o', 'PKNAME', src])).out.trim();
  return pk ? `/dev/${pk}` : src;
}
async function usbVolumes() {
  if (bootDisk === undefined) bootDisk = await findBootDisk();
  const r = await run(LSBLK, ['-J', '-b', '-o', 'NAME,PATH,TYPE,TRAN,RM,HOTPLUG,SIZE,LABEL,FSTYPE,MOUNTPOINT,MODEL']);
  let j; try { j = JSON.parse(r.out); } catch (_) { return []; }
  const yes = (v) => v === true || v === '1' || v === 1;
  const out = [];
  const walk = (dev, disk) => {
    if (dev.type === 'disk') disk = dev;
    const usb = disk && (disk.tran === 'usb' || yes(disk.hotplug));
    if (usb && dev.fstype && disk.path !== bootDisk && dev.path !== bootDisk
        && !/^(swap|crypto_LUKS|LVM2_member|iso9660|squashfs|udf)$/.test(dev.fstype)) {
      out.push({ dev: dev.path, disk: disk.path, label: dev.label || (disk.model || '').trim() || 'USB drive',
        size: Number(dev.size) || 0, fstype: dev.fstype, mount: dev.mountpoint || null });
    }
    for (const c of dev.children || []) walk(c, disk);
  };
  for (const d of j.blockdevices || []) walk(d, null);
  return out;
}
function listDir(dir) {
  const files = [];
  try {
    for (const name of fs.readdirSync(dir)) {
      if (name.startsWith('.') || /^(System Volume Information|\$RECYCLE\.BIN)$/i.test(name)) continue;
      try { const st = fs.statSync(path.join(dir, name)); if (st.isFile()) files.push({ name, kb: Math.max(1, Math.ceil(st.size / 1024)) }); } catch (_) {}
    }
  } catch (_) {}
  return files.sort((a, b) => a.name.localeCompare(b.name));
}
const ejected = new Set();                               // ejected by the user: don't remount until unplugged
let usbDrives = [], usbSig = '';
async function usbScan() {
  if (!hasUD()) return { available: false, drives: [] };
  let vols = await usbVolumes();
  for (const d of [...ejected]) if (!vols.some((v) => v.dev === d)) ejected.delete(d);
  let mounted = false;
  for (const v of vols) {
    if (v.mount || ejected.has(v.dev)) continue;
    const m = await run(UDCTL, ['mount', '-b', v.dev, '--no-user-interaction'], 20000);
    if (!m.ok) { v.error = m.err.split('\n').pop(); ejected.add(v.dev); } else mounted = true;
  }
  if (mounted) vols = await usbVolumes();
  usbDrives = vols.filter((v) => v.mount && !ejected.has(v.dev)).map((v) => {
    let free = 0; try { const s = fs.statfsSync(v.mount); free = s.bavail * s.bsize; } catch (_) {}
    return { ...v, free, files: listDir(v.mount) };
  });
  return { available: true, drives: usbDrives };
}
let usbBusy = false;
async function usbPoll() {
  if (usbBusy || !hasUD()) return;
  usbBusy = true;
  try {
    const st = await usbScan(), sig = JSON.stringify(st);
    if (sig !== usbSig) { usbSig = sig; send('usb', st); }
  } finally { usbBusy = false; }
}
const usbDrive = (dev) => usbDrives.find((d) => d.dev === dev && d.mount);
function freeName(dir, name) {
  const ext = path.extname(name), base = path.basename(name, ext);
  let n = name, i = 2;
  while (fs.existsSync(path.join(dir, n))) n = `${base} (${i++})${ext}`;
  return n;
}
ipcMain.handle('usb:state', async (e) => (fromShell(e) ? usbScan() : null));
// items: [{ name, download: true }] copies from the session's Downloads; [{ name, text }] writes text
ipcMain.handle('usb:copy', async (e, dev, items) => {
  const d = fromShell(e) && usbDrive(String(dev));
  if (!d || !Array.isArray(items)) return { ok: false, err: 'That USB drive is no longer available.' };
  let need = 0;
  for (const it of items) {
    if (it.download) { try { need += fs.statSync(path.join(DL, path.basename(String(it.name)))).size; } catch (_) {} }
    else need += Buffer.byteLength(String(it.text ?? ''));
  }
  let free = 0; try { const s = fs.statfsSync(d.mount); free = s.bavail * s.bsize; } catch (_) {}
  if (need > free) return { ok: false, err: `Not enough space on ${d.label}: needs ${Math.ceil(need / 1048576)} MB, ${Math.floor(free / 1048576)} MB free.` };
  const copied = [];
  try {
    for (const it of items) {
      const name = path.basename(String(it.name)).replace(/[<>:"\\|?*]/g, '_');   // also valid on FAT/exFAT/NTFS
      const dest = path.join(d.mount, freeName(d.mount, name));
      if (it.download) await fs.promises.copyFile(path.join(DL, path.basename(String(it.name))), dest);
      else await fs.promises.writeFile(dest, String(it.text ?? ''));
      copied.push({ from: String(it.name), to: path.basename(dest) });
    }
    await run('/usr/bin/sync', []);
  } catch (err) {
    return { ok: false, copied, err: /EROFS|EACCES|EPERM/.test(err.code || '') ? `${d.label} is read-only or Slate isn't allowed to write to it.` : `Copy failed: ${err.message}` };
  } finally { usbSig = ''; usbPoll(); }
  return { ok: true, copied };
});
// Bring a file from the stick into this session's Downloads (in RAM)
ipcMain.handle('usb:import', async (e, dev, name) => {
  const d = fromShell(e) && usbDrive(String(dev));
  if (!d) return { ok: false, err: 'That USB drive is no longer available.' };
  const src = path.join(d.mount, path.basename(String(name)));
  try {
    const dest = path.join(DL, freeName(DL, path.basename(src)));
    await fs.promises.copyFile(src, dest);
    return { ok: true, name: path.basename(dest) };
  } catch (err) { return { ok: false, err: `Couldn't copy it: ${err.message}` }; }
});
ipcMain.handle('usb:eject', async (e, dev) => {
  const d = fromShell(e) && usbDrive(String(dev));
  if (!d) return { ok: false, err: 'That USB drive is no longer available.' };
  await run('/usr/bin/sync', []);
  const u = await run(UDCTL, ['unmount', '-b', d.dev, '--no-user-interaction'], 30000);
  if (!u.ok) return { ok: false, err: /busy/i.test(u.err) ? 'The drive is busy. Close anything using it and try again.' : u.err.split('\n').pop() };
  ejected.add(d.dev);
  await run(UDCTL, ['power-off', '-b', d.disk, '--no-user-interaction'], 20000);   // fine if it refuses: it's unmounted
  usbSig = ''; await usbPoll();
  return { ok: true };
});
setInterval(usbPoll, 2500);

/* ---------- printing: CUPS through lpstat / lpadmin / lpoptions / lp (Slate image only) ---------- */
// No print server and no drivers: avahi finds IPP Everywhere / AirPrint printers on the local
// network, ipp-usb does the same for USB printers, and CUPS prints to them directly. Chromium
// lists the same printers in its Print dialog. Anything added here is forgotten at shutdown.
const LPSTAT = '/usr/bin/lpstat', LPADMIN = '/usr/sbin/lpadmin', LPOPT = '/usr/bin/lpoptions', LP = '/usr/bin/lp';
const hasCUPS = () => process.platform === 'linux' && fs.existsSync(LPSTAT) && fs.existsSync(LPADMIN);
const runC = (cmd, args, timeout = 20000) => new Promise((resolve) => execFile(cmd, args,
  { timeout, env: { ...process.env, LC_ALL: 'C', LANG: 'C' } },
  (err, stdout, stderr) => resolve({ ok: !err, out: String(stdout || ''), err: String(stderr || (err && err.message) || '').trim() })));
const QUEUE = /^[A-Za-z0-9_.-]{1,127}$/;
function labelFor(name, u) {                                       // "Printer at 10.1.2.50" for ones added by address
  if (/^Printer_/.test(name) && u) { try { return `Printer at ${new URL(u.replace(/^ipps?:/, 'http:')).host}`; } catch (_) {} }
  return name.replace(/_/g, ' ');
}
async function printState() {
  const [e, v, p, d, o] = await Promise.all([
    runC(LPSTAT, ['-e']), runC(LPSTAT, ['-v']), runC(LPSTAT, ['-p']), runC(LPSTAT, ['-d']), runC(LPSTAT, ['-o'])]);
  const uri = new Map(), status = new Map(), jobs = new Map();
  for (const l of v.out.split('\n')) { const m = /^device for (\S+): (.+)$/.exec(l.trim()); if (m) uri.set(m[1], m[2]); }
  for (const l of p.out.split('\n')) {
    const m = /^printer (\S+) (?:is )?(idle|now printing|disabled)/.exec(l.trim());
    if (m) status.set(m[1], m[2] === 'now printing' ? 'printing' : m[2]);
  }
  for (const l of o.out.split('\n')) { const m = /^(\S+)-\d+\s/.exec(l.trim()); if (m) jobs.set(m[1], (jobs.get(m[1]) || 0) + 1); }
  const def = (/destination: (\S+)/.exec(d.out) || [])[1] || null;
  const names = new Set([...e.out.split('\n').map((s) => s.trim()).filter(Boolean), ...uri.keys()]);
  const kind = (u) => !u ? 'network' : /^(ipp|ipps):\/\/(localhost|127\.0\.0\.1|\[::1\])/.test(u) ? 'usb'
    : /^(dnssd|implicitclass|ipp|ipps):/.test(u) ? 'network' : 'other';
  const printers = [...names].filter((n) => QUEUE.test(n)).map((name) => ({
    name, label: labelFor(name, uri.get(name)), uri: uri.get(name) || null, kind: kind(uri.get(name)),
    // "found": announced on the network; CUPS sets it up the first time something prints to it
    status: status.get(name) || (uri.has(name) ? 'idle' : 'found'), jobs: jobs.get(name) || 0,
    isDefault: name === def, manual: /^Printer_/.test(name),                       // added by address in Settings
  })).sort((a, b) => (b.isDefault - a.isDefault) || a.label.localeCompare(b.label));
  return { available: true, printers };
}
ipcMain.handle('print:state', async (e) => (!fromShell(e) ? null : hasCUPS() ? printState() : { available: false }));
// Add a printer by its IP address (for networks where announcements don't get through).
// "-m everywhere" asks the printer itself what it can do, so no driver is needed.
ipcMain.handle('print:add', async (e, host) => {
  if (!fromShell(e) || !hasCUPS()) return { ok: false, err: 'Printing works on the Slate USB image.' };
  const h = String(host || '').trim();
  if (!/^(\d{1,3}(\.\d{1,3}){3}|[A-Za-z0-9][A-Za-z0-9.-]{0,252})(:\d{1,5})?$/.test(h)) return { ok: false, err: 'Type the printer\'s IP address, like 10.1.2.50 (or 10.1.2.50:8631 for another port).' };
  const name = `Printer_${h.replace(/[^A-Za-z0-9]/g, '_')}`.slice(0, 120);
  let last = '';
  for (const path_ of ['ipp/print', 'ipp', 'printers/ipp']) {       // common IPP Everywhere paths
    const r = await runC(LPADMIN, ['-p', name, '-E', '-v', `ipp://${h}/${path_}`, '-m', 'everywhere'], 45000);
    if (r.ok) return { ok: true, name };
    last = r.err;
  }
  await runC(LPADMIN, ['-x', name]);                               // lpadmin can leave a half-made queue behind
  return { ok: false, err: /Unable to connect|No such|timed out|Unable to get printer attributes/i.test(last)
    ? `No IPP printer answered at ${h}. Check the address, or the printer may need a driver Slate doesn't have.`
    : (last.split('\n').pop() || 'Could not add the printer') };
});
ipcMain.handle('print:default', async (e, name) => {
  if (!fromShell(e) || !hasCUPS() || !QUEUE.test(String(name))) return { ok: false };
  const r = await runC(LPOPT, ['-d', String(name)]);                // per-user default, no admin rights needed
  return { ok: r.ok, err: r.err };
});
ipcMain.handle('print:test', async (e, name) => {
  if (!fromShell(e) || !hasCUPS() || !QUEUE.test(String(name))) return { ok: false };
  const page = ['/usr/share/cups/data/testprint', '/usr/share/cups/data/default-testpage.pdf'].find((p) => fs.existsSync(p));
  if (!page) return { ok: false, err: 'No test page in this image.' };
  const r = await runC(LP, ['-d', String(name), '-t', 'Slate test page', page], 60000);
  return { ok: r.ok, err: r.ok ? '' : (r.err.split('\n').pop() || 'The printer did not accept the job') };
});
ipcMain.handle('print:remove', async (e, name) => {
  if (!fromShell(e) || !hasCUPS() || !QUEUE.test(String(name))) return { ok: false };
  const r = await runC(LPADMIN, ['-x', String(name)]);
  return { ok: r.ok, err: r.err };
});

/* ---------- info for the desktop ---------- */
let BUILD = null;                                        // written by slate-live/build.sh into the image
try { BUILD = JSON.parse(fs.readFileSync(path.join(__dirname, 'build.json'), 'utf8')); } catch (_) {}
ipcMain.on('env:get', (e) => { e.returnValue = { live: LIVE, kiosk: KIOSK, platform: process.platform, electron: process.versions.electron, build: BUILD }; });
ipcMain.on('config:get', (e) => { e.returnValue = CONFIG; });
ipcMain.handle('idle', () => powerMonitor.getSystemIdleTime());   // 0 where unsupported (some Wayland setups)
ipcMain.handle('metrics', () => {
  // Shell memory from Electron; browser memory from /proc for every process of our profile.
  let shell = 0, tabs = 0;
  for (const p of app.getAppMetrics()) shell += p.memory.workingSetSize / 1024;
  for (const pid of browserPids()) {
    try { tabs += Number(fs.readFileSync(`/proc/${pid}/statm`, 'utf8').split(' ')[1]) * 4096 / 1048576; } catch (_) {}
  }
  const total = os.totalmem() / 1048576, used = total - os.freemem() / 1048576;
  const windows = [...wins.values()].filter((w) => !isSelf(w)).length;
  return { total, used, tabs, shell, other: Math.max(0, used - tabs - shell), tabCount: windows };
});

// ---------- Slate Server: check in, get broadcast messages and incident links ----------
// A PC that network-booted from Slate Server gets slate.server=https://<ip> and slate.pin=<SHA-256 of
// the server's certificate> on its kernel command line. The shell checks in every 15 s and trusts
// the connection only if the server shows exactly that certificate, so nobody else on the network
// can push messages or links. PCs started from USB have neither and don't check in.
const tls = require('tls');
const http = require('http');
function fleetServer() {
  let cl = process.env.SLATE_CMDLINE || '';
  if (!cl) { try { cl = fs.readFileSync('/proc/cmdline', 'utf8'); } catch (_) {} }
  const arg = (k) => (cl.match(new RegExp(`(?:^|\\s)${k.replace('.', '\\.')}=(\\S+)`)) || [])[1];
  const pin = (arg('slate.pin') || '').toLowerCase();
  let u;
  try { u = new URL(arg('slate.server') || ''); } catch (_) { return null; }
  if (u.protocol !== 'https:' || !/^[0-9a-f]{64}$/.test(pin)) return null;
  return { url: u.origin, host: u.hostname, port: +u.port || 443, pin };
}
const newSessionKey = () => require('crypto').randomBytes(12).toString('hex');
const FLEET = { session: newSessionKey(), mac: null, srv: fleetServer(), connected: false, fails: 0, messages: [], links: [], seen: new Set(), skew: 0, error: null };

// POST JSON over TLS, but only after checking the certificate against the pin
function pinnedPost(srv, urlPath, body, ms = 10000) {
  return new Promise((resolve, reject) => {
    const data = Buffer.from(JSON.stringify(body));
    const sock = tls.connect({ host: srv.host, port: srv.port, rejectUnauthorized: false });
    const fail = (e) => { clearTimeout(timer); sock.destroy(); reject(e); };
    const timer = setTimeout(() => fail(new Error('timed out')), ms);
    sock.once('error', fail);
    sock.once('secureConnect', () => {
      const fp = String(sock.getPeerCertificate().fingerprint256 || '').replace(/:/g, '').toLowerCase();
      if (fp !== srv.pin) return fail(new Error("the server's certificate doesn't match the one it was booted with"));
      const req = http.request({
        createConnection: () => sock, method: 'POST', path: urlPath,
        headers: { Host: srv.host, 'Content-Type': 'application/json', 'Content-Length': data.length, 'X-Slate': '1', Connection: 'close' },
      }, (res) => {
        const chunks = []; let n = 0;
        res.on('data', (c) => { n += c.length; if (n > 262144) fail(new Error('reply too large')); else chunks.push(c); });
        res.on('end', () => {
          clearTimeout(timer);
          if (res.statusCode !== 200) return reject(new Error(`server answered ${res.statusCode}`));
          try { resolve(JSON.parse(Buffer.concat(chunks).toString('utf8'))); } catch (e) { reject(e); }
        });
        res.on('error', fail);
      });
      req.on('error', fail);
      req.end(data);
    });
  });
}

const ip4 = (a) => a.split('.').reduce((n, x) => n * 256 + (+x), 0);
function fleetNic(serverHost) {
  // the network port on the same network as the server (its MAC is this PC's ID)
  const all = Object.entries(os.networkInterfaces()).flatMap(([name, list]) => (list || [])
    .filter((x) => x.family === 'IPv4' && !x.internal && x.mac && x.mac !== '00:00:00:00:00:00').map((x) => ({ name, ...x })));
  const sv = /^\d+\.\d+\.\d+\.\d+$/.test(serverHost) ? ip4(serverHost) : null;
  return all.find((x) => sv != null && (ip4(x.address) & ip4(x.netmask)) >>> 0 === (sv & ip4(x.netmask)) >>> 0) || all[0] || null;
}
const readSys = (f) => { try { return fs.readFileSync(f, 'utf8').trim(); } catch (_) { return ''; } };
// How the previous copy of the desktop ended, written by slate-shell-loop (see there). Reported once to
// Slate Server, so a crash shows up on its Activity page instead of as a mysteriously new session.
const LAST_EXIT = (() => {
  if (!LIVE) return null;
  const f = path.join(process.env.XDG_RUNTIME_DIR || '/tmp', 'slate-last-exit');
  try {
    const t = fs.readFileSync(f, 'utf8'); fs.rmSync(f, { force: true });
    const v = Object.fromEntries([...t.matchAll(/(\w+)=(-?\d+)/g)].map((m) => [m[1], +m[2]]));
    if (v.rc === 3) return null;                                               // a duplicate copy that left
    let log = '';
    try { log = fs.readFileSync(f + '.out', 'utf8'); } catch (_) {}
    // its last output, minus anything that looks like a web address (pages the person had open)
    log = log.split('\n').filter((l) => l.trim()).slice(-40).join('\n').replace(/\b(?:https?|wss?|file):\/\/\S+/g, '[address]').slice(-4000);
    return { rc: v.rc, oom: v.oom || 0, ran: v.ran || 0, at: v.at || 0, log };
  } catch (_) { return null; }
})();
let QUITTING = false;
app.on('before-quit', () => { QUITTING = true; });
function memUsedMb() {
  try {
    const m = fs.readFileSync('/proc/meminfo', 'utf8'), kb = (k) => +((m.match(new RegExp(`^${k}:\\s+(\\d+)`, 'm')) || [])[1] || 0);
    return Math.round((kb('MemTotal') - kb('MemAvailable')) / 1024);
  } catch (_) { return 0; }
}
const MODEL = [readSys('/sys/class/dmi/id/sys_vendor'), readSys('/sys/class/dmi/id/product_name')]
  .filter((x) => x && !/to be filled|default string|system product name/i.test(x)).join(' ').slice(0, 80);

function fleetState() {
  const now = Date.now() / 1000 + FLEET.skew;                    // server time
  return { enabled: !!FLEET.srv, server: FLEET.srv && FLEET.srv.url, connected: FLEET.connected, error: FLEET.error,
    messages: FLEET.messages.filter((m) => !m.expires || m.expires > now), links: FLEET.links, policy: FLEET.policy || null };
}
function cleanFleet(r) {
  const str = (v, n) => String(v == null ? '' : v).replace(/[\x00-\x08\x0b-\x1f\x7f]/g, '').slice(0, n);
  const messages = (Array.isArray(r.messages) ? r.messages : []).slice(0, 20)
    .filter((m) => /^[0-9a-f]{1,16}$/.test(m.id) && ['info', 'warning', 'urgent'].includes(m.level))
    .map((m) => ({ id: m.id, level: m.level, text: str(m.text, 600), created: +m.created || 0, expires: +m.expires || null }));
  const links = (Array.isArray(r.links) ? r.links : []).slice(0, 12)
    .filter((l) => /^[0-9a-f]{1,16}$/.test(l.id) && webUrl(l.url))
    .map((l) => ({ id: l.id, title: str(l.title, 60), url: str(l.url, 500) }));
  // Session rules set on the server: idle wipe (seconds; null = the PC decides), the longest a session
  // may last (seconds; 0 = no limit), and whether people may change the idle wipe on the PC.
  const secs = (v, max) => (Number.isFinite(+v) && +v >= 0 ? Math.min(Math.round(+v), max) : 0);
  const p = r.policy && typeof r.policy === 'object' ? r.policy : null;
  const policy = p ? { idle: p.idle == null ? null : secs(p.idle, 86400), max: secs(p.max, 7 * 86400), locked: !!p.locked } : null;
  return { messages, links, policy };
}
// ---------- digital signage ----------
// Slate Server can make this PC a sign: with each check-in it says which group the PC is in, whether
// the screen should be on, and the playlist to show now. Slate erases the session, then shows the
// playlist full-screen in its own window (a separate, in-memory browser profile): web pages load
// directly; images and videos are downloaded over the pinned connection, checked against their
// SHA-256, and kept in memory (/tmp) while the PC is a sign. Outside the screens-on hours the display
// is switched off with wlopm. If the server can't be reached, the sign carries on with what it has.
const SIGN_CACHE = path.join(os.tmpdir(), 'slate-signage');
const WLOPM = process.env.SLATE_WLOPM || '/usr/bin/wlopm';
const SIGN = { cfg: null, rev: '', screen: 'on', list: [], idx: 0, timer: null, win: null, token: 0, status: '' };

function pinnedDownload(srv, urlPath, dest, sha, ms = 30 * 60 * 1000) {
  return new Promise((resolve, reject) => {
    const sock = tls.connect({ host: srv.host, port: srv.port, rejectUnauthorized: false });
    const part = dest + '.part';
    const fail = (e) => { clearTimeout(timer); sock.destroy(); fs.rm(part, { force: true }, () => reject(e)); };
    const timer = setTimeout(() => fail(new Error('timed out')), ms);
    sock.once('error', fail);
    sock.once('secureConnect', () => {
      const fp = String(sock.getPeerCertificate().fingerprint256 || '').replace(/:/g, '').toLowerCase();
      if (fp !== srv.pin) return fail(new Error("the server's certificate doesn't match the one it was booted with"));
      const req = http.request({ createConnection: () => sock, method: 'GET', path: urlPath, headers: { Host: srv.host, Connection: 'close' } }, (res) => {
        if (res.statusCode !== 200) { res.resume(); return fail(new Error(`server answered ${res.statusCode}`)); }
        const h = require('crypto').createHash('sha256'), out = fs.createWriteStream(part);
        res.on('data', (c) => h.update(c));
        res.pipe(out);
        out.on('finish', () => {
          clearTimeout(timer);
          if (h.digest('hex') !== sha) return fail(new Error('the file arrived damaged'));
          fs.rename(part, dest, (e) => (e ? reject(e) : resolve(dest)));
        });
        res.on('error', fail); out.on('error', fail);
      });
      req.on('error', fail);
      req.end();
    });
  });
}

function signApply(sign) {
  if (!sign) { if (SIGN.cfg) signStop(); return; }
  if (!/^[0-9a-f]{8}$/.test(String(sign.group)) || !sign.playlist || !Array.isArray(sign.playlist.items)) return;
  const first = !SIGN.cfg;
  SIGN.cfg = sign;
  if (first) {
    SIGN.since = Date.now();
    send('signage', { on: true, name: String(sign.name || '').slice(0, 60) });   // the desktop erases its session
    signWindow();
  }
  const screenNow = sign.screen === 'off' ? 'off' : 'on';
  if (screenNow !== SIGN.screen || first) { SIGN.screen = screenNow; signPower(screenNow); signShow(); }
  if (sign.playlist.rev !== SIGN.rev || (SIGN.retryAt && Date.now() > SIGN.retryAt)) signLoad(sign.playlist);
}
function signStop() {
  SIGN.token++; clearTimeout(SIGN.timer);
  Object.assign(SIGN, { cfg: null, rev: '', list: [], idx: 0, screen: 'on' });
  signPower('on');
  const w = SIGN.win; SIGN.win = null;
  if (w && !w.isDestroyed()) w.destroy();
  fs.rm(SIGN_CACHE, { recursive: true, force: true }, () => {});
  send('signage', { on: false });
}
function signPower(state) {
  if (fs.existsSync(WLOPM)) execFile(WLOPM, [state === 'off' ? '--off' : '--on', '*'], () => {});
}
function signWindow() {
  if (SIGN.win && !SIGN.win.isDestroyed()) return SIGN.win;
  const ses = session.fromPartition('slate-signage');            // in memory: nothing survives
  ses.setPermissionRequestHandler((wc, perm, cb) => cb(perm === 'fullscreen'));
  ses.removeAllListeners('will-download');
  // YouTube's player must be told which site it's on (see signYouTube); set it on those requests only
  ses.webRequest.onBeforeSendHeaders({ urls: [`${YT_BASE}/embed/*`] }, (d, cb) => cb({ requestHeaders: { ...d.requestHeaders, Referer: YT_REFERRER } }));
  ses.on('will-download', (e) => e.preventDefault());
  const w = new BrowserWindow({
    fullscreen: true, frame: false, show: true, backgroundColor: '#000000', alwaysOnTop: true, skipTaskbar: true, title: 'Slate signage',
    webPreferences: { session: ses, sandbox: true, contextIsolation: true, nodeIntegration: false, backgroundThrottling: false,
      autoplayPolicy: 'no-user-gesture-required', spellcheck: false },
  });
  w.setMenu(null);
  w.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  w.webContents.on('page-title-updated', (e, t) => { if (t === 'slate-sign:ended' && SIGN.list.length > 1) signNext(); });
  w.webContents.on('render-process-gone', () => setTimeout(() => SIGN.cfg && signShow(), 3000));
  w.webContents.on('did-fail-load', (e, code, desc, url, main) => {          // a page that won't load: move on
    if (main && code !== -3 && SIGN.list.length > 1) { clearTimeout(SIGN.timer); SIGN.timer = setTimeout(signNext, 10000); }
  });
  w.on('closed', () => { if (SIGN.win === w) SIGN.win = null; if (SIGN.cfg) setTimeout(() => { if (SIGN.cfg) { signWindow(); signShow(); } }, 2000); });
  SIGN.win = w;
  return w;
}
const signPage = (q) => pathToFileURL(path.join(__dirname, 'renderer', 'sign.html')).href + '?' + new URLSearchParams(q);
function signShow() {
  clearTimeout(SIGN.timer);
  const w = signWindow();
  if (SIGN.screen === 'off') return w.loadURL(signPage({ t: 'off' }));
  if (!SIGN.list.length) return w.loadURL(signPage({ t: 'note', msg: SIGN.status || 'Nothing to show yet', name: SIGN.cfg ? SIGN.cfg.name : '' }));
  const it = SIGN.list[SIGN.idx % SIGN.list.length], many = SIGN.list.length > 1;
  if (it.t === 'page') w.loadURL(it.url).catch(() => {});
  else if (it.t === 'youtube') return signYouTube(w, it, many);
  else w.loadURL(signPage({ t: it.t, src: pathToFileURL(it.file).href, fit: it.fit, sound: it.sound ? 1 : 0, loop: many ? 0 : 1, tr: it.tr }));
  if (!many) return;                                    // one item stays on screen (a lone video loops)
  const secs = it.t === 'video' && !it.secs ? 6 * 3600 : it.secs;   // 0: the video's end moves on
  SIGN.timer = setTimeout(signNext, Math.max(3, secs) * 1000);
}
// YouTube: its own embed player, full screen. YouTube only plays embeds that say which site they're on
// (an HTTP Referer; without one it shows "Error 153"), so the sign names Slate's website. A lone video
// loops; in a playlist it plays to its end (0 s) or for its time, and a video YouTube won't play
// (removed, private, embedding turned off) is skipped after 10 s.
const YT_BASE = process.env.SLATE_YT_BASE || 'https://www.youtube-nocookie.com';
const YT_REFERRER = 'https://guinnessstache.github.io/';
function signYouTube(w, it, many) {
  const q = new URLSearchParams({ autoplay: '1', mute: it.sound ? '0' : '1', controls: '0', rel: '0', playsinline: '1',
    iv_load_policy: '3', disablekb: '1', fs: '0', ...(many ? {} : { loop: '1', playlist: it.id }) });
  w.loadURL(`${YT_BASE}/embed/${it.id}?${q}`, { httpReferrer: YT_REFERRER }).catch(() => {});
  if (!many) return;
  const started = Date.now(), token = SIGN.token, idx = SIGN.idx;
  const check = async () => {
    if (SIGN.token !== token || SIGN.idx !== idx || !SIGN.win || SIGN.win.isDestroyed()) return;
    let st = null;
    try {
      st = await SIGN.win.webContents.executeJavaScript(`(() => { const v = document.querySelector('video');
        return { ended: !!(v && v.ended), playing: !!(v && v.currentTime > 0), error: !!document.querySelector('.ytp-error, .ytp-error-content') }; })()`, true);
    } catch (_) {}
    const secs = (Date.now() - started) / 1000;
    if ((it.secs && secs >= it.secs) || (st && st.ended) || (st && st.error && secs > 10) || (!it.secs && !(st && st.playing) && secs > 45)) return signNext();
    SIGN.timer = setTimeout(check, 1000);
  };
  SIGN.timer = setTimeout(check, 1500);
}
function signNext() { SIGN.idx = (SIGN.idx + 1) % Math.max(1, SIGN.list.length); signShow(); }
async function signLoad(pl) {
  const token = ++SIGN.token;
  SIGN.rev = pl.rev; SIGN.retryAt = 0;
  fs.mkdirSync(SIGN_CACHE, { recursive: true });
  const items = [], need = new Set();
  let failed = 0;
  for (const raw of pl.items.slice(0, 200)) {
    if (raw.t === 'page' && /^https?:\/\//.test(String(raw.url))) { items.push({ t: 'page', url: String(raw.url), secs: +raw.secs || 60 }); continue; }
    if (raw.t === 'youtube' && /^[A-Za-z0-9_-]{11}$/.test(String(raw.id))) { items.push({ t: 'youtube', id: String(raw.id), secs: +raw.secs || 0, sound: !!raw.sound }); continue; }
    if (!['image', 'video'].includes(raw.t) || !/^[0-9a-f]{64}$/.test(raw.media) || !/^(jpg|png|gif|webp|mp4|webm)$/.test(raw.ext)) continue;
    const file = path.join(SIGN_CACHE, `${raw.media}.${raw.ext}`);
    need.add(path.basename(file));
    if (!fs.existsSync(file)) {
      SIGN.status = `Downloading ${items.length + 1} of ${pl.items.length}…`;
      if (!SIGN.list.length) signShow();
      try { await pinnedDownload(FLEET.srv, `/api/client/media/${raw.media}?id=${encodeURIComponent(FLEET.mac)}`, file, raw.media); }
      catch (e) { failed++; console.error('signage download', raw.media, e.message); if (token !== SIGN.token) return; continue; }
    }
    if (token !== SIGN.token) return;                    // a newer playlist arrived meanwhile
    items.push({ t: raw.t, file, secs: +raw.secs || 0, fit: raw.fit === 'cover' ? 'cover' : 'contain', sound: !!raw.sound, tr: raw.transition === 'cut' ? 'cut' : 'fade' });
  }
  if (token !== SIGN.token) return;
  SIGN.retryAt = failed ? Date.now() + 120000 : 0;      // try missing files again in 2 minutes
  SIGN.status = items.length ? '' : failed ? "Couldn't download this playlist's files" : 'This playlist is empty';
  SIGN.list = items; SIGN.idx = 0;
  signShow();
  // keep memory down: drop files no playlist here needs any more
  for (const f of fs.readdirSync(SIGN_CACHE)) if (!need.has(f)) fs.rm(path.join(SIGN_CACHE, f), { force: true }, () => {});
}

// ---------- restart or shut down from Slate Server ----------
// IT can restart or shut down a PC (or all of them) from the PCs page. The person gets a countdown; when it ends
// the session is erased and the PC restarts. The PC tells the server it got the request (restartAck in
// its check-ins) so it isn't repeated. A fallback restarts it even if the desktop doesn't respond.
const RESTART = { id: null, kind: 'restart', timer: null };
function restartFromServer(r, kind = 'restart') {
  const id = String(r.id || '');
  if (!/^[0-9a-f]{8,32}$/.test(id) || RESTART.id === id) return;
  RESTART.id = id;
  RESTART.kind = kind === 'shutdown' ? 'shutdown' : 'restart';
  const delay = Math.max(10, Math.min(600, +r.delay || 60));
  const by = String(r.by || 'IT').replace(/[\x00-\x1f\x7f]/g, '').slice(0, 40);
  send('it:restart', { delay, by, kind: RESTART.kind });
  clearTimeout(RESTART.timer);
  RESTART.timer = setTimeout(async () => {             // the desktop normally does this itself at 0 s
    if (!LIVE) return;
    try { await wipeAll('it-' + RESTART.kind); } catch (_) {}
    execFile('systemctl', [RESTART.kind === 'shutdown' ? 'poweroff' : 'reboot']);
  }, (delay + 30) * 1000);
}
let fleetLast = '';
async function checkIn(once) {
  let wait = 15;
  const nic = fleetNic(FLEET.srv.host);
  if (nic) {
    const mac = nic.mac.toLowerCase(), host = os.hostname();
    FLEET.mac = mac;
    try {
      const r = await pinnedPost(FLEET.srv, '/api/client/checkin', {
        id: mac, hostname: !host || host === 'slate' ? `slate-${mac.replace(/:/g, '').slice(-6)}` : host,
        image: (BUILD && BUILD.version) || 'dev', model: MODEL, ram_mb: Math.round(os.totalmem() / 1048576), mem_used_mb: memUsedMb(), audio: await audioReport().catch(() => null),
        ...(LAST_EXIT && !FLEET.exitSent ? { lastExit: LAST_EXIT } : {}),
        uptime: Math.round(os.uptime()), boot: 'network', seen: [...FLEET.seen],
        features: [...(fs.existsSync(WAYVNC) ? ['remote'] : []), 'chat', 'restart', 'shutdown', 'policy', 'signage'], session: FLEET.session,
        ...(RESTART.id ? { restartAck: RESTART.id } : {}),
      });
      Object.assign(FLEET, cleanFleet(r), { connected: true, fails: 0, error: null });
      if (r.remote) remoteOffer(r.remote);
      FLEET.exitSent = true;
      audioApply(r.audio).catch(() => {});
      if (r.restart) restartFromServer(r.restart);
      else if (r.shutdown) restartFromServer(r.shutdown, 'shutdown');
      signApply(r.sign && typeof r.sign === 'object' ? r.sign : null);
      if (r.chat && r.chat.last > CHAT.n) chatKick();
      if (+r.now) FLEET.skew = +r.now - Date.now() / 1000;
      const ids = new Set(FLEET.messages.map((m) => m.id));
      for (const id of FLEET.seen) if (!ids.has(id)) FLEET.seen.delete(id);
      wait = Math.max(5, Math.min(300, +r.interval || 15));
    } catch (e) {
      // keep showing what we had: if the server is down, its messages still matter
      FLEET.fails += 1; FLEET.error = String(e.message || e);
      if (FLEET.fails >= 3) FLEET.connected = false;
    }
  }
  const st = JSON.stringify(fleetState());
  if (st !== fleetLast) { fleetLast = st; send('fleet', fleetState()); }
  if (!once) setTimeout(checkIn, wait * 1000);
}
ipcMain.handle('fleet:state', (e) => (fromShell(e) ? fleetState() : null));

// ---------- chat with IT ----------
// One conversation per Slate session, held by the server. While a chat is open (or its window is),
// the shell keeps one request waiting at the server (up to 25 s), so replies arrive at once.
const CHAT = { n: 0, msgs: [], state: 'none', win: false, loop: false };
const chatPublic = () => ({ enabled: !!FLEET.srv, state: CHAT.state, msgs: CHAT.msgs, connected: FLEET.connected });
function chatMerge(r) {
  if (!r || typeof r !== 'object') return;
  const str = (v, n) => String(v == null ? '' : v).replace(/[\x00-\x08\x0b-\x1f\x7f]/g, '').slice(0, n);
  const fresh = (Array.isArray(r.msgs) ? r.msgs : []).filter((m) => +m.n > CHAT.n && ['pc', 'it', 'system'].includes(m.from))
    .map((m) => ({ n: +m.n, from: m.from, by: str(m.by, 40), text: str(m.text, 1000), t: +m.t || 0 }));
  if (r.state === 'none' && CHAT.state !== 'none') { CHAT.n = 0; CHAT.msgs = []; }
  CHAT.msgs = CHAT.msgs.concat(fresh).slice(-300);
  if (fresh.length) CHAT.n = fresh[fresh.length - 1].n;
  CHAT.state = ['open', 'closed', 'none'].includes(r.state) ? r.state : CHAT.state;
  if (fresh.length || r.state) send('chat', chatPublic());
}
function chatPost(extra, ms) {
  return pinnedPost(FLEET.srv, '/api/client/chat', { id: FLEET.mac, session: FLEET.session, since: CHAT.n, ...extra }, ms);
}
async function chatLoop() {
  if (CHAT.loop || !FLEET.srv) return;
  CHAT.loop = true;
  const key = FLEET.session;
  while (FLEET.srv && FLEET.session === key && (CHAT.state === 'open' || CHAT.win)) {
    try {
      if (!FLEET.mac) { await new Promise((r) => setTimeout(r, 2000)); continue; }
      const r = await chatPost({ wait: true }, 35000);
      if (FLEET.session === key) chatMerge(r);
      if (CHAT.state !== 'open') await new Promise((res) => setTimeout(res, 4000));   // window open, no chat yet
    } catch (_) {
      await new Promise((res) => setTimeout(res, 3000));
    }
  }
  CHAT.loop = false;
}
async function chatKick() {
  try { chatMerge(await chatPost({}, 10000)); } catch (_) {}
  chatLoop();
}
ipcMain.handle('chat:state', (e) => (fromShell(e) ? chatPublic() : null));
ipcMain.on('chat:window', (e, open) => { if (fromShell(e)) { CHAT.win = !!open; if (open) chatKick(); } });
ipcMain.handle('chat:send', async (e, text, name, where) => {
  if (!fromShell(e) || !FLEET.srv || !FLEET.mac) return { ok: false, err: "Slate Server can't be reached right now." };
  try {
    const r = await chatPost({ send: String(text || '').slice(0, 1000), name: String(name || '').slice(0, 60), where: String(where || '').slice(0, 80) }, 10000);
    if (r.error) return { ok: false, err: r.error };
    chatMerge(r); chatLoop();
    return { ok: true };
  } catch (err) {
    return { ok: false, err: /answered 429/.test(err.message) ? 'Too many messages. Wait a minute.' : "The message couldn't be sent. Is the network up?" };
  }
});

// ---------- remote assist: share this screen with IT through Slate Server ----------
// wayvnc listens on a Unix socket in this session's private folder (nothing on the network). The
// shell opens a tunnel out to the server over the same pinned TLS as the check-in and joins the two.
// A view-only session runs wayvnc with -d, so input from the viewer is ignored here, on the PC.
const WAYVNC = process.env.SLATE_WAYVNC || '/usr/bin/wayvnc';
const RMT = { cur: null };
const rmtSend = () => {
  const c = RMT.cur;
  send('remote:state', c ? { active: true, state: c.state, control: c.control, by: c.by } : { active: false });
};
async function remoteReport(c, state, error) {
  // a few tries: right after a dropped connection the network may still be coming back
  for (let i = 0; i < 4; i++) {
    try { return await pinnedPost(FLEET.srv, '/api/client/remote', { id: c.id, token: c.token, state, error }); }
    catch (_) { if (state !== 'failed') return; await new Promise((r) => setTimeout(r, 5000)); }
  }
}
function remoteOffer(o) {
  if (!o || !/^[0-9a-f]{16}$/.test(o.id) || typeof o.token !== 'string' || o.token.length > 80
      || !['ask', 'now'].includes(o.mode)) return;
  const c = { id: o.id, token: o.token, mode: o.mode, control: !!o.control, by: String(o.by || 'IT').slice(0, 40) };
  if (RMT.cur) { if (RMT.cur.id !== c.id) remoteReport(c, 'failed', 'another remote session is already running'); return; }
  if (!fs.existsSync(WAYVNC)) { remoteReport(c, 'failed', 'wayvnc is not installed on this Slate image'); return; }
  RMT.cur = c;
  if (c.mode === 'ask') {
    c.state = 'asking';
    c.timer = setTimeout(() => remoteAnswer(c.id, false, true), 60000);
    send('remote:ask', { id: c.id, control: c.control, by: c.by });
  } else {
    remoteShare(c);
  }
}
function remoteAnswer(id, allow, timedOut) {
  const c = RMT.cur;
  if (!c || c.id !== id || c.state !== 'asking') return;
  clearTimeout(c.timer);
  if (allow) return remoteShare(c);
  RMT.cur = null;
  remoteReport(c, timedOut ? 'timeout' : 'denied');
  send('remote:asked', { id, timedOut: !!timedOut });
}
async function remoteStop(c, why) {
  if (!c || c.stopped) return;
  c.stopped = true;
  if (RMT.cur === c) RMT.cur = null;
  clearTimeout(c.timer);
  try { c.vnc && c.vnc.kill('SIGTERM'); } catch (_) {}            // the screen stops being sent right away
  if (why) await remoteReport(c, why.state, why.error);           // tell the server why, then hang up
  for (const k of ['tunnel', 'local']) { try { c[k] && c[k].destroy(); } catch (_) {} }
  rmtSend();
}
async function remoteShare(c) {
  c.state = 'connecting'; rmtSend();
  const sockPath = path.join(RUN, 'vnc.sock'), cfg = path.join(RUN, 'wayvnc.cfg');
  try { fs.rmSync(sockPath, { force: true }); fs.writeFileSync(cfg, ''); } catch (_) {}
  c.vnc = spawn(WAYVNC, ['-u', '-r', '-C', cfg, '-S', path.join(RUN, 'wayvnc-ctl.sock'), ...(c.control ? [] : ['-d']), sockPath],
    { stdio: ['ignore', 'ignore', 'pipe'] });
  let vncErr = '';
  c.vnc.stderr.on('data', (d) => { vncErr = (vncErr + d).slice(-300); });
  c.vnc.on('exit', () => { if (!c.stopped) remoteStop(c, { state: 'failed', error: vncErr.trim() || 'wayvnc stopped' }); });
  for (let i = 0; i < 50 && !fs.existsSync(sockPath) && !c.stopped; i++) await new Promise((r) => setTimeout(r, 100));
  if (c.stopped) return;
  if (!fs.existsSync(sockPath)) return remoteStop(c, { state: 'failed', error: vncErr.trim() || 'wayvnc did not start' });
  const srv = FLEET.srv;
  const t = tls.connect({ host: srv.host, port: srv.port, rejectUnauthorized: false });
  c.tunnel = t;
  // If the connection to the server drops, say how: the socket error, and whether the network link
  // went down meanwhile (the NIC's carrier_changes counter), so the server's log isn't just "closed".
  const nic = fleetNic(srv.host), carrier = () => +readSys(`/sys/class/net/${nic && nic.name}/carrier_changes`) || 0;
  const flapsAt = carrier(), started = Date.now();
  let tErr = null;
  const dropped = () => {
    if (c.stopped) return;
    const flaps = carrier() - flapsAt, secs = Math.round((Date.now() - started) / 1000);
    const why = `the connection to Slate Server dropped after ${secs} s (${tErr ? tErr.code || tErr.message : 'closed from the other end'})`
      + (flaps > 0 ? `; this PC's network link (${nic.name}) went down ${Math.ceil(flaps / 2)} time${flaps > 2 ? 's' : ''} meanwhile` : '');
    remoteStop(c, c.state === 'live' ? { state: 'failed', error: why } : null);
  };
  t.on('error', (e) => { tErr = e; dropped(); });
  t.on('close', dropped);
  t.once('secureConnect', () => {
    const fp = String(t.getPeerCertificate().fingerprint256 || '').replace(/:/g, '').toLowerCase();
    if (fp !== srv.pin) return remoteStop(c, null);
    t.write(`POST /api/client/tunnel HTTP/1.1\r\nHost: ${srv.host}\r\nX-Slate: 1\r\nX-Remote-Id: ${c.id}\r\n`
      + `X-Remote-Token: ${c.token}\r\nContent-Length: 0\r\nConnection: Upgrade\r\nUpgrade: slate-tunnel\r\n\r\n`);
    let head = Buffer.alloc(0);
    const onHead = (d) => {
      head = Buffer.concat([head, d]);
      const end = head.indexOf('\r\n\r\n');
      if (end < 0) { if (head.length > 8192) remoteStop(c, null); return; }
      t.off('data', onHead);
      if (!/^HTTP\/1\.[01] 101 /.test(head.toString('latin1', 0, 20))) return remoteStop(c, null);
      const rest = head.subarray(end + 4);
      const local = net.connect(sockPath);
      c.local = local;
      local.on('error', () => remoteStop(c, null));
      local.on('close', () => { if (!c.stopped) remoteStop(c, { state: 'failed', error: 'the screen sharing stopped' }); });
      local.once('connect', () => {
        if (rest.length) local.write(rest);
        // end:false: when wayvnc goes away the tunnel stays up long enough for remoteStop to say why
        t.pipe(local); local.pipe(t, { end: false });
        c.state = 'live'; rmtSend();
      });
    };
    t.on('data', onHead);
  });
}
ipcMain.on('remote:answer', (e, id, allow) => { if (fromShell(e)) remoteAnswer(String(id), !!allow, false); });
ipcMain.on('remote:stop', (e) => { if (fromShell(e) && RMT.cur) {
  const c = RMT.cur;
  if (c.state === 'asking') remoteAnswer(c.id, false, false); else remoteStop(c, { state: 'stopped' });
} });
ipcMain.handle('remote:state', (e) => (fromShell(e) && RMT.cur ? { active: true, state: RMT.cur.state, control: RMT.cur.control, by: RMT.cur.by } : { active: false }));
ipcMain.on('fleet:seen', (e, id) => {
  if (fromShell(e) && FLEET.messages.some((m) => m.id === id)) FLEET.seen.add(String(id));
});

// If the shell crashed and slate-shell-loop restarted it, the old session's browser and files
// are still around. They belong to nobody now: close them and erase them (image only).
function sweepOldSessions() {
  if (!LIVE || process.platform !== 'linux') return;
  const prefix = path.join(os.tmpdir(), 'slate-');
  for (const d of fs.readdirSync('/proc')) {
    if (!/^\d+$/.test(d) || +d === process.pid) continue;
    try {
      const args = fs.readFileSync(`/proc/${d}/cmdline`, 'utf8').split(/[\0 ]/);
      if (args.some((a) => a.startsWith(`--user-data-dir=${prefix}`) && !a.startsWith(`--user-data-dir=${RUN}`))) process.kill(+d, 'SIGKILL');
    } catch (_) {}
  }
  for (const n of fs.readdirSync(os.tmpdir())) {
    const p = path.join(os.tmpdir(), n);
    if (n.startsWith('slate-') && p !== RUN) { try { fs.rmSync(p, { recursive: true, force: true }); } catch (_) {} }
  }
}

app.whenReady().then(() => {
  sweepOldSessions(); createWindow(); startToplevels(); startControl();
  if (FLEET.srv) setTimeout(checkIn, 3000);
  if (process.platform === 'linux') setTimeout(privacyPoll, 1500);
  if (process.platform === 'linux' && process.env.WAYLAND_DISPLAY) displayAuto();
});
app.on('window-all-closed', () => app.quit());
app.on('before-quit', () => { try { tl?.kill(); } catch (_) {} });
app.on('quit', () => {
  try { RMT.cur && RMT.cur.vnc && RMT.cur.vnc.kill('SIGKILL'); } catch (_) {}
  for (const pid of browserPids()) { try { process.kill(pid, 'SIGKILL'); } catch (_) {} }
  try { fs.rmSync(RUN, { recursive: true, force: true }); } catch (_) {}
});
