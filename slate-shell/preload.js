// Bridge between the HTML desktop and the main process. Exposes only these calls.
const { contextBridge, ipcRenderer } = require('electron');
const on = (ch, fn) => ipcRenderer.on(ch, (_e, ...a) => fn(...a));

contextBridge.exposeInMainWorld('slate', {
  env: ipcRenderer.sendSync('env:get'),
  config: ipcRenderer.sendSync('config:get'),
  // browser tabs
  create: (id, url) => ipcRenderer.invoke('view:create', id, url),
  go: (id, url) => ipcRenderer.send('view:go', id, url),
  cmd: (id, c) => ipcRenderer.send('view:cmd', id, c),
  bounds: (id, r) => ipcRenderer.send('view:bounds', id, r),
  hide: (id) => ipcRenderer.invoke('view:hide', id),
  destroy: (id) => ipcRenderer.send('view:destroy', id),
  // session + power
  endSession: () => ipcRenderer.invoke('session:end'),
  power: (kind) => ipcRenderer.invoke('power', kind),
  deleteDownload: (name) => ipcRenderer.send('dl:delete', name),
  // network (NetworkManager on the Slate image; reports available:false elsewhere)
  net: {
    status: () => ipcRenderer.invoke('net:status'),
    scan: () => ipcRenderer.invoke('net:scan'),
    connect: (ssid, password) => ipcRenderer.invoke('net:connect', ssid, password),
    disconnect: (device) => ipcRenderer.invoke('net:disconnect', device),
  },
  // info
  metrics: () => ipcRenderer.invoke('metrics'),
  idle: () => ipcRenderer.invoke('idle'),
  // events
  onState: (f) => on('view:state', f),
  onNewTab: (f) => on('tab:new', f),
  onDlStart: (f) => on('dl:start', f),
  onDlDone: (f) => on('dl:done', f),
  onPowerKey: (f) => on('power:key', f),
  onActivity: (f) => on('activity', f),
  onShortcut: (f) => on('shortcut', f),
});
