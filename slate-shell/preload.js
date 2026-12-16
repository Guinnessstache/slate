// Bridge between the HTML desktop and the main process. Exposes only these calls.
const { contextBridge, ipcRenderer } = require('electron');
const on = (ch, fn) => ipcRenderer.on(ch, (_e, ...a) => fn(...a));

contextBridge.exposeInMainWorld('slate', {
  env: ipcRenderer.sendSync('env:get'),
  config: ipcRenderer.sendSync('config:get'),
  // the browser: real Chromium windows with a profile in RAM
  browser: { open: (url) => ipcRenderer.send('browser:open', url || '') },
  // other windows (browser windows) as the window manager reports them
  windows: {
    list: () => ipcRenderer.invoke('win:list'),
    act: (id, action) => ipcRenderer.send('win:act', id, action),   // activate | minimize | close
    raiseSelf: () => ipcRenderer.send('win:raise-self'),
  },
  // session + power
  endSession: () => ipcRenderer.invoke('session:end'),
  power: (kind) => ipcRenderer.invoke('power', kind),
  downloads: () => ipcRenderer.invoke('dl:list'),
  deleteDownload: (name) => ipcRenderer.send('dl:delete', name),
  // network (NetworkManager on the Slate image; reports available:false elsewhere)
  net: {
    status: () => ipcRenderer.invoke('net:status'),
    scan: () => ipcRenderer.invoke('net:scan'),
    connect: (ssid, password) => ipcRenderer.invoke('net:connect', ssid, password),
    disconnect: (device) => ipcRenderer.invoke('net:disconnect', device),
  },
  // sound (PipeWire) and Bluetooth (BlueZ): available:false outside the Slate image
  audio: {
    state: () => ipcRenderer.invoke('audio:state'),
    set: (kind, change) => ipcRenderer.invoke('audio:set', kind, change),
  },
  bt: {
    state: () => ipcRenderer.invoke('bt:state'),
    scan: () => ipcRenderer.invoke('bt:scan'),
    power: (on) => ipcRenderer.invoke('bt:power', on),
    act: (action, mac) => ipcRenderer.invoke('bt:act', action, mac),
  },
  // USB drives (udisks2): available:false outside the Slate image
  usb: {
    state: () => ipcRenderer.invoke('usb:state'),
    copy: (dev, items) => ipcRenderer.invoke('usb:copy', dev, items),
    import: (dev, name) => ipcRenderer.invoke('usb:import', dev, name),
    eject: (dev) => ipcRenderer.invoke('usb:eject', dev),
  },
  onUsb: (f) => on('usb', f),
  // printers (CUPS): available:false outside the Slate image
  print: {
    state: () => ipcRenderer.invoke('print:state'),
    add: (host) => ipcRenderer.invoke('print:add', host),
    setDefault: (name) => ipcRenderer.invoke('print:default', name),
    test: (name) => ipcRenderer.invoke('print:test', name),
    remove: (name) => ipcRenderer.invoke('print:remove', name),
  },
  // Slate Server (PCs that network-booted): broadcast messages and incident links
  fleet: {
    state: () => ipcRenderer.invoke('fleet:state'),
    seen: (id) => ipcRenderer.send('fleet:seen', id),
  },
  onFleet: (f) => on('fleet', f),
  onRestart: (f) => on('it:restart', f),
  onSignage: (f) => on('signage', f),            // this PC became a sign (or stopped being one)          // IT restarts this PC from Slate Server
  // chat with IT (Slate Server)
  chat: {
    state: () => ipcRenderer.invoke('chat:state'),
    send: (text, name, where) => ipcRenderer.invoke('chat:send', text, name, where),
    window: (open) => ipcRenderer.send('chat:window', open),
  },
  onChat: (f) => on('chat', f),
  // display: resolution and size
  display: {
    state: () => ipcRenderer.invoke('display:state'),
    apply: (name, w, h, hz, scale) => ipcRenderer.invoke('display:apply', name, w, h, hz, scale),
    keep: () => ipcRenderer.invoke('display:keep'),
    revert: () => ipcRenderer.invoke('display:revert'),
  },
  onDisplay: (f) => on('display', f),
  // camera and mic in use
  privacy: () => ipcRenderer.invoke('privacy:state'),
  onPrivacy: (f) => on('privacy', f),
  // remote assist: IT asks to see or control this screen
  remote: {
    answer: (id, allow) => ipcRenderer.send('remote:answer', id, allow),
    stop: () => ipcRenderer.send('remote:stop'),
    state: () => ipcRenderer.invoke('remote:state'),
  },
  onRemoteAsk: (f) => on('remote:ask', f),
  onRemoteAsked: (f) => on('remote:asked', f),
  onRemoteState: (f) => on('remote:state', f),
  // info
  metrics: () => ipcRenderer.invoke('metrics'),
  idle: () => ipcRenderer.invoke('idle'),
  // events
  onWindows: (f) => on('wins', f),
  onDownloads: (f) => on('dl:list', f),
  onToast: (f) => on('toast', f),
  onPowerKey: (f) => on('power:key', f),
  onMenuKey: (f) => on('menu:key', f),
  onMediaKey: (f) => on('media-key', f),    // (key, alreadyApplied)
});
