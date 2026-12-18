#!/usr/bin/env python3
"""Slate Server: the management web UI for network-booting PCs into Slate.

Python standard library only, so the appliance needs nothing beyond Debian's python3.
HTTPS sign-in with a forced password change, pulling Slate images from GitHub (checked against
the release's SHA-256), uploading an ISO for offline use, choosing the default image, an audit
log, and network boot (proxy DHCP + TFTP + HTTP, see netboot.py).
"""
import base64
import datetime
import zoneinfo
import hashlib
import tempfile
import zlib
import hmac
import http.server
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from netboot import Netboot

VERSION = "0.15.0"
HERE = Path(__file__).resolve().parent
DATA = Path(os.environ.get("SLATE_SERVER_DATA", "/var/lib/slate-server"))
PORT = int(os.environ.get("SLATE_SERVER_PORT", "443"))
ISSUE = Path(os.environ.get("SLATE_SERVER_ISSUE", "/etc/issue.d/slate-server.issue"))
STATE = DATA / "state.json"
IMAGES = DATA / "images"
AUDIT = DATA / "audit.jsonl"
CERT, KEY = DATA / "tls" / "cert.pem", DATA / "tls" / "key.pem"
BOOT = Path(os.environ.get("SLATE_SERVER_BOOT", "/var/lib/slate-boot"))      # TFTP + HTTP boot files (world-readable)
BOOT_HTTP_PORT = int(os.environ.get("SLATE_SERVER_BOOT_PORT", "80"))
FIRST_PW = DATA / "first-password"         # the one-time password, until it's changed (0600)

DEFAULT_SETTINGS = {
    "repo": "Guinnessstache/slate",       # where Slate releases come from
    "channel": "stable",                  # stable | monthly | all
    "keep": 3,                            # images kept on disk (the default one is never removed)
    "api": "https://api.github.com",      # overridable for testing or a mirror
    "default_image": None,
    "netboot": {"enabled": False, "iface": None, "timeout": 5, "default": "slate", "subnets": []},
    # Sessions on Slate PCs: idle wipe in seconds (None: each PC decides), the longest a session may
    # last in seconds (0: no limit), and whether people may change the idle wipe on the PC.
    "sessions": {"idle": None, "max": 0, "locked": False},
}
IDLE_CHOICES = (None, 0, 300, 600, 900, 1800, 3600)
MAX_CHOICES = (0, 1800, 3600, 7200, 14400, 28800)
RESTART_DELAY = 60                        # seconds of warning a person gets before IT's restart
MIN_PASSWORD = 12
SESSION_HOURS = 8

lock = threading.RLock()                  # guards STATE writes and the jobs table
jobs = {}                                 # tag -> {"state", "done", "total", "error"}
sessions = {}                             # token -> {"user", "expires"}
failures = {}                             # client ip -> [timestamps of failed sign-ins]


# ---------------------------------------------------------------- state + audit
def load_state():
    try:
        s = json.loads(STATE.read_text())
    except (FileNotFoundError, ValueError):
        s = {}
    s.setdefault("users", {})
    s["settings"] = {**DEFAULT_SETTINGS, **s.get("settings", {})}
    return s


def save_state(s):
    if "RESTORING" in globals() and RESTORING.is_set():   # a restore has written state.json; don't undo it
        return
    tmp = STATE.with_suffix(".tmp")
    tmp.write_text(json.dumps(s, indent=2))
    os.chmod(tmp, 0o600)
    tmp.replace(STATE)


def audit(user, ip, action):
    with lock, AUDIT.open("a") as f:
        f.write(json.dumps({"t": int(time.time()), "user": user, "ip": ip, "action": action}) + "\n")


nb = None                                 # the Netboot object, made in main()


def refresh_netboot():
    """Make sure the default image's boot files exist, then rewrite menus and dnsmasq.conf."""
    if nb is None:
        return None
    s = load_state()
    tag = s["settings"].get("default_image")
    if tag and not nb.ready(tag) and (IMAGES / tag / "slate.iso").exists():
        nb.prepare(tag, IMAGES / tag / "slate.iso", on_done=lambda _t: refresh_netboot())
    return nb.write_config(s["settings"], tag)


def read_audit(n=200):
    try:
        lines = AUDIT.read_text().splitlines()[-n:]
    except FileNotFoundError:
        return []
    out = []
    for line in reversed(lines):
        try:
            out.append(json.loads(line))
        except ValueError:
            pass
    return out


# ---------------------------------------------------------------- passwords
def hash_pw(pw, salt=None):
    salt = salt or secrets.token_hex(16)
    h = hashlib.scrypt(pw.encode(), salt=bytes.fromhex(salt), n=2 ** 15, r=8, p=1, maxmem=2 ** 26).hex()
    return {"salt": salt, "hash": h}


def check_pw(user, pw):
    return hmac.compare_digest(hash_pw(pw, user["salt"])["hash"], user["hash"])


def addresses():
    """IPv4 addresses people can reach the UI on (for the console message and dashboard)."""
    out = []
    try:
        r = subprocess.run(["ip", "-j", "-4", "addr"], capture_output=True, text=True, timeout=5)
        for iface in json.loads(r.stdout or "[]"):
            for a in iface.get("addr_info", []):
                if not a.get("local", "").startswith("127."):
                    out.append(a["local"])
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    if not out:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("192.0.2.1", 9))      # no packet is sent; picks the outgoing interface
                out.append(s.getsockname()[0])
        except OSError:
            pass
    return out


def has_console_admin():
    try:
        import pwd
        pwd.getpwnam("slateadmin")
        return True
    except (ImportError, KeyError):
        return False


def issue_text(url, first_password):
    console = has_console_admin()
    if first_password:
        return (f"\nSlate Server {VERSION}\n  Manage it from a browser: {url}\n"
                f"  One-time password: {first_password}\n"
                f"    Web UI:              user  admin\n"
                + ("    This screen and SSH: user  slateadmin\n" if console else "")
                + ("  Each account uses it once, then asks for its own new password.\n"
                   "  Changing one doesn't change the other.\n\n" if console else
                   "  It works once, then asks for your own new password.\n\n"))
    return f"\nSlate Server {VERSION}\n  Manage it from a browser: {url}\n\n"


def write_issue(first_password=None):
    """The text above the login prompt on the server's own screen. The login prompt fills in
    \\4 with the current IPv4 address itself, and redraws when the address changes."""
    try:
        ISSUE.parent.mkdir(parents=True, exist_ok=True)
        ISSUE.write_text(issue_text("https://\\4/", first_password))
    except OSError:
        pass
    url = " or ".join(f"https://{a}/" for a in addresses()) or "https://<this server's IP>/"
    return issue_text(url, first_password)        # for the journal / terminal, with real addresses


def first_run():
    """No admin yet: make one with a random one-time password and show it on the console.
    It stays on the console (also after a restart) until someone signs in and changes it."""
    with lock:
        s = load_state()
        if s["users"]:
            pending = s["users"].get("admin", {}).get("must_change") and FIRST_PW.exists()
            print(write_issue(FIRST_PW.read_text().strip() if pending else None), flush=True)
            return
        # From the ISO, first boot already chose it (shared with the console account); else make one
        pw = FIRST_PW.read_text().strip() if FIRST_PW.exists() else ""
        if not re.fullmatch(r"[0-9a-f]{4}(-[0-9a-f]{4}){3}", pw):
            pw = "-".join(secrets.token_hex(2) for _ in range(4))      # e.g. 3fa1-09bc-77d2-e410
        s["users"]["admin"] = {**hash_pw(pw), "must_change": True}
        save_state(s)
        FIRST_PW.write_text(pw + "\n")
        os.chmod(FIRST_PW, 0o600)
    print(write_issue(pw), flush=True)
    audit("system", "-", "Created the admin account with a one-time password (shown on the server console)")


# ---------------------------------------------------------------- TLS
def ensure_cert():
    if CERT.exists() and KEY.exists():
        return
    CERT.parent.mkdir(parents=True, exist_ok=True)
    host = socket.gethostname()
    san = [f"DNS:{host}", "DNS:localhost", "IP:127.0.0.1"] + [f"IP:{a}" for a in addresses()]
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:3072", "-sha256", "-days", "3650", "-nodes",
                    "-keyout", str(KEY), "-out", str(CERT), "-subj", f"/CN={host}",
                    "-addext", "subjectAltName=" + ",".join(san)], check=True, capture_output=True)
    os.chmod(KEY, 0o600)


# ---------------------------------------------------------------- GitHub releases
TAG_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def gh_get(url, timeout=20):
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": f"slate-server/{VERSION}"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def list_releases(settings):
    """Releases that have slate.iso and SHA256SUMS. /releases/latest is not used on purpose:
    it never returns pre-releases, which is what the monthly rebuilds are."""
    data = gh_get(f"{settings['api']}/repos/{settings['repo']}/releases?per_page=30")
    out = []
    for r in data:
        if r.get("draft"):
            continue
        monthly = bool(r.get("prerelease"))
        if settings["channel"] == "stable" and monthly:
            continue
        if settings["channel"] == "monthly" and not monthly:
            continue
        assets = {a["name"]: a for a in r.get("assets", [])}
        if "slate.iso" not in assets or "SHA256SUMS" not in assets or not TAG_RE.match(r.get("tag_name", "")):
            continue
        out.append({"tag": r["tag_name"], "name": r.get("name") or r["tag_name"],
                    "date": r.get("published_at"), "monthly": monthly,
                    "size": assets["slate.iso"]["size"],
                    "iso_url": assets["slate.iso"]["browser_download_url"],
                    "sums_url": assets["SHA256SUMS"]["browser_download_url"],
                    "notes": (r.get("body") or "")[:600]})
    return out


# ---------------------------------------------------------------- updates to Slate Server itself
# Releases tagged server-vX.Y.Z with slate-server-X.Y.Z.tar.gz and SHA256SUMS. This process only
# finds them and asks: it writes the tag to update/request, and slate-server-update.service (root)
# downloads, checks and installs it (update.sh). The repository comes from a root-owned file, so the
# web UI can't point updates at other code.
UPDATE_CONF = Path(os.environ.get("SLATE_UPDATE_CONF", "/etc/slate-server/update.conf"))
UPDATE_DIR = DATA / "update"
SERVER_TAG_RE = re.compile(r"^server-v(\d+)\.(\d+)\.(\d+)$")
upd = {"checked": None, "latest": None, "error": None}     # result of the last check


def vtuple(v):
    return tuple(int(x) for x in v.split("."))


def update_repo():
    repo = "Guinnessstache/slate"
    try:
        for line in UPDATE_CONF.read_text().splitlines():
            k, _, v = line.partition("=")
            v = v.split("#")[0].strip()
            if k.strip() == "repo" and re.fullmatch(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+", v):
                repo = v
    except OSError:
        pass
    return repo


def check_server_update():
    try:
        data = gh_get(f"{load_state()['settings']['api']}/repos/{update_repo()}/releases?per_page=50")
        best = None
        for r in data:
            m = SERVER_TAG_RE.match(r.get("tag_name", ""))
            if not m or r.get("draft") or r.get("prerelease"):
                continue
            ver = ".".join(m.groups())
            names = {a.get("name") for a in r.get("assets", [])}
            if f"slate-server-{ver}.tar.gz" not in names or "SHA256SUMS" not in names:
                continue
            if best is None or vtuple(ver) > vtuple(best["version"]):
                best = {"tag": r["tag_name"], "version": ver, "date": r.get("published_at"),
                        "notes": (r.get("body") or "")[:4000], "url": r.get("html_url")}
        with lock:
            upd.update(checked=time.time(), latest=best, error=None)
    except Exception as e:                       # network, GitHub rate limit, bad JSON
        with lock:
            upd.update(checked=time.time(), error=f"Couldn't check GitHub: {e}")


def update_checker():
    time.sleep(15)
    while True:
        check_server_update()
        time.sleep(6 * 3600)


def update_status():
    try:
        st = json.loads((UPDATE_DIR / "status.json").read_text())
    except (OSError, ValueError):
        st = None
    if st and st.get("state") == "running" and time.time() - st.get("time", 0) > 1800:
        st = {**st, "state": "failed",
              "message": "The update stopped without finishing (the server may have restarted). You can try again."}
    latest = upd["latest"]
    return {"current": VERSION, "repo": update_repo(), "checked": upd["checked"], "error": upd["error"],
            "latest": latest, "available": bool(latest and vtuple(latest["version"]) > vtuple(VERSION)),
            "status": st}


def request_update(tag):
    st = update_status()
    if not st["available"] or st["latest"]["tag"] != tag:
        raise ValueError("that isn't a newer Slate Server release; check for updates again")
    if st["status"] and st["status"].get("state") == "running":
        raise ValueError("an update is already running")
    UPDATE_DIR.mkdir(exist_ok=True)
    tmp = UPDATE_DIR / ".status.tmp"
    tmp.write_text(json.dumps({"state": "running", "version": st["latest"]["version"],
                               "message": "Starting the update", "time": int(time.time())}))
    os.replace(tmp, UPDATE_DIR / "status.json")
    tmp = UPDATE_DIR / ".request.tmp"
    tmp.write_text(tag + "\n")
    os.replace(tmp, UPDATE_DIR / "request")        # slate-server-update.path fires on this


def update_log():
    try:
        return (UPDATE_DIR / "log.txt").read_text(errors="replace").splitlines()[-300:]
    except OSError:
        return []


# ---------------------------------------------------------------- Slate PCs: check-in, messages, links
# Slate PCs that booted from this server get slate.server=https://<ip> and slate.pin=<certificate
# SHA-256> on their kernel command line. They check in every 15 s over HTTPS, trusting only this
# certificate, and get back the active broadcast messages and incident links. No sign-in: any PC on
# the network can check in, so everything they send is validated, capped and rate-limited.
CHECKIN_SECS = 15
ONLINE_SECS = 45                          # missed 3 check-ins: shown as offline
MAX_CLIENTS = 5000
MAX_LINKS = 12
LEVELS = ("info", "warning", "urgent")
MAC_RE = re.compile(r"^[0-9a-f]{2}(:[0-9a-f]{2}){5}$")
clients = {}                              # MAC -> what the PC last reported (memory only)
checkins = {}                             # ip -> recent check-in times, for the rate limit


def cert_pin():
    try:
        return hashlib.sha256(ssl.PEM_cert_to_DER_cert(CERT.read_text())).hexdigest()
    except (OSError, ValueError):
        return None


def clean(v, n):
    return re.sub(r"[\x00-\x1f\x7f]", "", str(v if v is not None else ""))[:n].strip()


def num(v, hi):
    try:
        return max(0, min(hi, int(v)))
    except (TypeError, ValueError):
        return 0


def active_messages(s, now=None):
    now = now or time.time()
    return [m for m in s.get("messages", []) if not m.get("ended") and (not m.get("expires") or m["expires"] > now)]


def session_policy(s):
    p = {**DEFAULT_SETTINGS["sessions"], **(s["settings"].get("sessions") or {})}
    return {"idle": p["idle"], "max": p["max"], "locked": bool(p["locked"])}


def client_payload(s, mac=None):
    offer = remote_offer(mac) if mac else None
    ch = chat_brief(mac) if mac else None
    with lock:
        rs = restarts.get(mac) if mac else None
        if rs and (time.time() - rs["at"] > 600 or (rs["acked"] and time.time() - rs["at"] > RESTART_DELAY + 120)):
            restarts.pop(mac, None)                      # done, or a PC that never answered
            rs = None
        elif rs and rs["acked"]:                          # it has it: don't send it again (or after it restarts)
            rs = None
    return {**({"remote": offer} if offer else {}), **({"chat": ch} if ch else {}),
            # a shut-down goes under its own key, so a PC too old to know it ignores it instead of restarting
            **({rs.get("action", "restart"): {"id": rs["id"], "by": rs["by"], "delay": RESTART_DELAY}} if rs else {}),
            **({"sign": sg} if (sg := sign_for(s, mac) if mac else None) else {}),
            **({"audio": ap} if (ap := (clients.get(mac) or {}).get("audio_pref") if mac else None) else {}),
            "policy": session_policy(s), "interval": CHECKIN_SECS, "now": time.time(),
            "messages": [{k: m[k] for k in ("id", "text", "level", "created", "expires")} for m in active_messages(s)],
            "links": [{k: l[k] for k in ("id", "title", "url")} for l in s.get("links", [])]}


def record_checkin(ip, b):
    """Returns the PC's MAC, or False when this address is checking in too often."""
    now = time.time()
    dup = crashed = None
    mac = clean(b.get("id"), 17).lower()
    if not MAC_RE.match(mac):
        raise ValueError("id must be a MAC address")
    with lock:
        recent = [t for t in checkins.get(ip, []) if now - t < 10]
        if len(recent) >= 4:
            return False
        checkins[ip] = recent + [now]
        if len(checkins) > 20000:                      # forget addresses that stopped checking in
            for k in [k for k, v in checkins.items() if now - v[-1] > 60]:
                del checkins[k]
        if mac not in clients and len(clients) >= MAX_CLIENTS:
            del clients[min(clients, key=lambda k: clients[k]["last"])]
        c = clients.get(mac) or {"first": now}
        seen = b.get("seen") if isinstance(b.get("seen"), list) else []
        c.update(mac=mac, ip=ip, last=now, hostname=clean(b.get("hostname"), 63),
                 image=clean(b.get("image"), 64), model=clean(b.get("model"), 80), ram_mb=num(b.get("ram_mb"), 10 ** 7),
                 uptime=num(b.get("uptime"), 10 ** 8), boot=clean(b.get("boot"), 16),
                 seen=[clean(x, 16) for x in seen[:50]],
                 features=[f for f in (b.get("features") if isinstance(b.get("features"), list) else [])
                           if f in ("remote", "chat", "restart", "shutdown", "policy", "signage")])
        c["mem_used_mb"] = num(b.get("mem_used_mb"), 10 ** 7)
        au = b.get("audio") if isinstance(b.get("audio"), dict) else None
        if au is not None:                              # the PC's sound outputs, for the Sound dialog
            sinks = [{"name": clean(x.get("name"), 200), "desc": clean(x.get("desc"), 120)}
                     for x in (au.get("sinks") if isinstance(au.get("sinks"), list) else [])[:20] if isinstance(x, dict) and x.get("name")]
            vol = au.get("volume")
            c["audio"] = {"sinks": sinks, "default": clean(au.get("default"), 200) or None,
                          "volume": round(float(vol), 2) if isinstance(vol, (int, float)) and 0 <= vol <= 1.5 else None}
        le = b.get("lastExit") if isinstance(b.get("lastExit"), dict) else None
        if le:
            crash = {"at": num(le.get("at"), 10 ** 10) or now, "rc": int(num(le.get("rc"), 1000)), "oom": int(num(le.get("oom"), 10 ** 6)),
                     "ran": num(le.get("ran"), 10 ** 8),
                     "log": re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", str(le.get("log") or ""))[-4000:]}
            if crash["at"] != (c.get("crash") or {}).get("at"):
                c["crash"] = crash
                crashed = (c.get("hostname") or mac, crash)
        ack = clean(b.get("restartAck"), 32)
        if ack and mac in restarts and restarts[mac]["id"] == ack:
            restarts[mac]["acked"] = now
        sess = clean(b.get("session"), 32)
        if re.fullmatch(r"[0-9a-f]{16,32}", sess or "") and sess != c.get("session"):
            prev = c.get("_prev_session")
            if prev and prev[0] == sess and now - prev[1] < 300 and not c.get("_dup_logged"):
                # an earlier session came back: two copies of Slate are running on this PC
                c["_dup_logged"] = True
                dup = c.get("hostname") or mac
            c["_prev_session"] = (c.get("session"), now)
            c["session"] = sess
            chat_session_changed(mac, c)
        new = mac not in clients
        clients[mac] = c
    if crashed:
        audit("system", ip, f"The Slate desktop on {crashed[0]} stopped unexpectedly and restarted with a new session: "
                            f"{exit_reason(crashed[1])}. Details are on the PCs page.")
    if dup:
        audit("system", ip, f"Two copies of Slate seem to be running on {dup}: its session keeps switching between two. "
                            "Restart that PC; Slate v0.9.1 prevents this.")
    if new or c.get("hostname") != c.get("_saved_name") or c.get("ip") != c.get("_saved_ip"):
        c["_saved_name"], c["_saved_ip"] = c.get("hostname"), c.get("ip")
        pcs_dirty.set()
    elif time.time() - c.get("_saved_at", 0) > 600:          # keep "last seen" roughly current on disk
        c["_saved_at"] = time.time()
        pcs_dirty.set()
    return mac


# Known PCs are saved, so the list (and Wake-on-LAN) survives a server restart. Only what's needed to
# recognise and wake a PC is kept; messages "seen" and uptime live in memory.
PCS_FILE = DATA / "pcs.json"
PC_KEEP = ("mac", "hostname", "model", "ip", "image", "first", "last", "features", "sign", "crash", "audio_pref")
pcs_dirty = threading.Event()
RESTORING = threading.Event()                          # set once a restore has written its files


def load_pcs():
    try:
        saved = json.loads(PCS_FILE.read_text())
    except (OSError, ValueError):
        return
    with lock:
        for mac, c in list(saved.items())[:MAX_CLIENTS]:
            if MAC_RE.match(str(mac)) and isinstance(c, dict):
                clients.setdefault(mac, {**{k: c.get(k) for k in PC_KEEP}, "mac": mac, "uptime": 0, "ram_mb": c.get("ram_mb", 0),
                                         "seen": [], "boot": "", "last": float(c.get("last") or 0), "hostname": str(c.get("hostname") or "")})


def pcs_saver():
    while True:
        pcs_dirty.wait()
        time.sleep(5)                                  # batch a burst of check-ins into one write
        pcs_dirty.clear()
        with lock:
            if RESTORING.is_set():                     # a restore wrote the PC list; leave it for the restart
                continue
            data = {m: {**{k: c.get(k) for k in PC_KEEP}, "ram_mb": c.get("ram_mb", 0)} for m, c in clients.items()}
        tmp = PCS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(data))
        tmp.replace(PCS_FILE)


SIGNALS = {4: "an illegal instruction", 5: "a crash check in Chromium (SIGTRAP)", 6: "an abort (SIGABRT)",
           7: "a bus error", 9: "being killed (SIGKILL)", 11: "a crash (segmentation fault)", 15: "being told to stop (SIGTERM)"}


def exit_reason(c):
    rc = c.get("rc", -1)
    if c.get("oom"):
        return "the PC ran out of memory and the kernel stopped it"
    if rc > 128:
        return SIGNALS.get(rc - 128, f"signal {rc - 128}")
    if rc == 0:
        return "it quit without being asked to"
    return f"it exited with error code {rc}"


# ---------------------------------------------------------------- this server's network address
# The dashboard can't change the network itself (it runs unprivileged). It writes NET_DIR/request and
# netapply.py (root, via slate-server-net.path) checks it, applies it, and waits for NET_DIR/confirm,
# which is written only when someone signs in at the new address and clicks Keep. Otherwise it goes back.
NET_DIR = DATA / "net"
POWER_DIR = DATA / "power"                  # slate-server-reboot.path watches for a file here
IFACES_FILE = Path(os.environ.get("SLATE_NET_INTERFACES", "/etc/network/interfaces"))


def net_status():
    try:
        return json.loads((NET_DIR / "status.json").read_text())
    except (OSError, ValueError):
        return {}


def net_current():
    """What the dashboard shows: each wired port's address, the gateway, DNS, and DHCP or fixed."""
    try:
        text = IFACES_FILE.read_text()
    except OSError:
        text = None
    gw = {}
    try:
        r = subprocess.run(["ip", "-j", "-4", "route", "show", "default"], capture_output=True, text=True, timeout=5)
        for x in json.loads(r.stdout or "[]"):
            gw.setdefault(x.get("dev"), x.get("gateway"))
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    try:
        dns = re.findall(r"^nameserver\s+([\d.]+)", Path("/etc/resolv.conf").read_text(), re.M)[:3]
    except OSError:
        dns = []
    out = []
    for i in (nb.interfaces() if nb else []):
        m = re.search(rf"^iface\s+{re.escape(i['name'])}\s+inet\s+(\w+)", text or "", re.M)
        out.append({**i, "gateway": gw.get(i["name"]), "mode": m.group(1) if m else "unknown"})
    return {"interfaces": out, "dns": dns, "managed": text is not None, "status": net_status()}


def net_watch():
    """Log how a network change ended, and point network boot at the new address when it's kept."""
    logged = DATA / "net-logged"               # the last outcome already in the Activity log
    try:
        seen = tuple(json.loads(logged.read_text()))
    except (OSError, ValueError, TypeError):
        st = net_status()                       # nothing logged yet: only a revert made at startup is news
        seen = None if st.get("at_boot") else (st.get("id"), st.get("state"))
    first = True
    while True:
        if not first:
            time.sleep(3)
        first = False
        st = net_status()
        key = (st.get("id"), st.get("state"))
        if key == seen:
            continue
        seen = key
        if st.get("state") in ("kept", "reverted", "failed"):
            try:
                logged.write_text(json.dumps(list(key)))
            except OSError:
                pass
        new = st.get("new") or {}
        what = "DHCP" if new.get("mode") == "dhcp" else f"{new.get('address')}/{new.get('prefix')}"
        if st.get("state") == "kept":
            audit("system", "", f"Network: {new.get('iface')} now uses {what} (confirmed)")
            try:
                refresh_netboot()
            except Exception:                   # network boot catches up at its next refresh
                pass
            write_issue(None)
        elif st.get("state") in ("reverted", "failed"):
            audit("system", "", f"Network: change to {what} on {new.get('iface') or '?'} not made: {st.get('message')}")
            try:
                refresh_netboot()
            except Exception:
                pass


def clean_subnets(raw):
    """Other subnets (VLANs) served through a DHCP relay. Each: {cidr, name, wake}."""
    if not isinstance(raw, list) or len(raw) > 64:
        raise ValueError("Up to 64 subnets")
    own = []
    for i in nb.interfaces():
        try:
            own.append(ipaddress.ip_network(f"{i['network']}/{i['prefix']}", strict=False))
        except (ValueError, KeyError):
            pass
    out = []
    for x in raw:
        text = str((x or {}).get("cidr") or "").strip()
        try:
            net = ipaddress.ip_network(text, strict=False)
        except ValueError:
            raise ValueError(f"“{text[:40]}” isn't a subnet. Write it like 10.20.0.0/24")
        if net.version != 4 or not 8 <= net.prefixlen <= 30:
            raise ValueError(f"{text}: use an IPv4 subnet between /8 and /30")
        if any(net.overlaps(o) for o in own):
            raise ValueError(f"{net} is (or overlaps) a network this server is on, so it's already served")
        if any(net.overlaps(ipaddress.ip_network(o["cidr"])) for o in out):
            raise ValueError(f"{net} overlaps another subnet in the list")
        out.append({"cidr": str(net), "name": clean((x or {}).get("name"), 40).strip(), "wake": bool((x or {}).get("wake", True))})
    return out


def wol_packet(mac):
    return b"\xff" * 6 + bytes.fromhex(mac.replace(":", "")) * 16


def wol_targets(last_ip):
    """Broadcast addresses to send to: the subnet the PC was last on (if this server has an address
    there), the network-boot interface's subnet, and the plain broadcast address."""
    out = []
    try:
        for i in nb.interfaces():
            net = ipaddress.ip_network(f"{i['network']}/{i['prefix']}", strict=False)
            if (last_ip and ipaddress.ip_address(last_ip) in net) or i["name"] == load_state()["settings"]["netboot"].get("iface"):
                out.append(str(net.broadcast_address))
    except (ValueError, OSError, KeyError):
        pass
    # a PC last seen on one of the relayed subnets: its subnet's broadcast address, which the router
    # passes on only if directed broadcasts are allowed on that VLAN
    try:
        for sub in load_state()["settings"]["netboot"].get("subnets") or []:
            net = ipaddress.ip_network(sub["cidr"])
            if sub.get("wake") and last_ip and ipaddress.ip_address(last_ip) in net:
                out.append(str(net.broadcast_address))
    except (ValueError, KeyError):
        pass
    return list(dict.fromkeys(out + ["255.255.255.255"]))


def wake(macs):
    sent = 0
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sk:
        sk.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for mac in macs:
            with lock:
                c = clients.get(mac)
            pkt = wol_packet(mac)
            for dst in wol_targets(c and c.get("ip")):
                for port in (9, 7):
                    try:
                        sk.sendto(pkt, (dst, port))
                    except OSError:
                        pass
            sent += 1
    return sent


def client_list():
    remote_sweep()                                  # requests for PCs that went away expire here too
    now = time.time()
    with lock:
        out = [{**{k: v for k, v in c.items() if not k.startswith("_")}, "online": now - c["last"] < ONLINE_SECS,
                "restarting": (restarts[c["mac"]].get("action", "restart") if c["mac"] in restarts
                               and now - restarts[c["mac"]]["at"] < RESTART_DELAY + 120 else False),
                "remote": remote_for(c["mac"]), "woken": c.get("_woken", 0)} for c in clients.values()]
    return sorted(out, key=lambda c: (not c["online"], c["hostname"].lower(), c["ip"]))


# ---------------------------------------------------------------- digital signage
# A signage group has playlists (web pages, images and videos, each shown for a set time) and a
# schedule: which playlist plays when, and the hours its screens are on. PCs are assigned to a group on
# the PCs page. With each check-in a sign gets what it should show right now (this server works out the
# schedule, in the time zone of the browser that last saved signage), and downloads media it doesn't
# have yet. Media lives in DATA/signage, named by its SHA-256.
SIGN_DIR = DATA / "signage"
SIGN_MAX_BYTES = 4 << 30                   # per file
SIGN_KEEP_FREE = 2 << 30                   # never fill the disk past this
SIGN_TYPES = {"jpg": "image/jpeg", "png": "image/png", "gif": "image/gif", "webp": "image/webp",
              "mp4": "video/mp4", "webm": "video/webm"}
# Slide decks: kept as uploaded, turned into one PNG per slide (LibreOffice makes a PDF, poppler
# draws its pages). The slides are stored like other media, by SHA-256, and listed in the deck's entry.
DECK_TYPES = {"pptx": "PowerPoint", "ppsx": "PowerPoint", "ppt": "PowerPoint", "pps": "PowerPoint",
              "odp": "OpenDocument presentation", "pdf": "PDF"}
DECK_MAX_SLIDES = 300
TRANSITIONS = ("fade", "cut")
HHMM = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d")
ID8 = re.compile(r"[0-9a-f]{8}")
SHA = re.compile(r"[0-9a-f]{64}")


def sniff_media(head):
    """The file type from its first bytes (never from its name)."""
    if head[:3] == b"\xff\xd8\xff":
        return "jpg"
    if head[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head[4:8] == b"ftyp":
        return "mp4"
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "webm"
    return None


def youtube_id(url):
    """The 11-character video ID from any usual YouTube link, or None."""
    try:
        u = urllib.parse.urlsplit(url if "://" in url else "https://" + url)
    except ValueError:
        return None
    host = (u.hostname or "").lower()
    if host.startswith("www.") or host.startswith("m."):
        host = host.split(".", 1)[1]
    vid = None
    if host == "youtu.be":
        vid = u.path.strip("/").split("/")[0]
    elif host in ("youtube.com", "youtube-nocookie.com", "music.youtube.com"):
        q = urllib.parse.parse_qs(u.query)
        if u.path == "/watch":
            vid = (q.get("v") or [""])[0]
        else:
            m = re.match(r"/(?:embed|shorts|live|v)/([^/?#]+)", u.path)
            vid = m and m.group(1)
    return vid if vid and re.fullmatch(r"[A-Za-z0-9_-]{11}", vid) else None


def sniff_deck(head, name):
    """A slide deck from its first bytes, with the name's extension to tell apart zip-based formats."""
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if head[:5] == b"%PDF-":
        return "pdf"
    if head[:4] == b"PK\x03\x04" and ext in ("pptx", "ppsx", "odp"):
        return ext
    if head[:8] == bytes.fromhex("d0cf11e0a1b11ae1") and ext in ("ppt", "pps"):
        return ext
    return None


def deck_tools():
    return shutil.which("pdftoppm"), shutil.which("soffice") or shutil.which("libreoffice")


def convert_deck(sha):
    """Turn an uploaded deck into slide PNGs (in a background thread). Updates its media entry."""
    def done(**kw):
        with lock:
            s = load_state()
            sg = sign_state(s)
            if sha in sg["media"]:
                sg["media"][sha].update(kw)
                s["signage"] = sg
                save_state(s)
    with lock:
        meta = dict(sign_state(load_state())["media"].get(sha) or {})
    if not meta:
        return
    pdftoppm, soffice = deck_tools()
    src = SIGN_DIR / f"{sha}.{meta['ext']}"
    try:
        with tempfile.TemporaryDirectory(dir=SIGN_DIR) as d:
            d = Path(d)
            if meta["ext"] == "pdf":
                pdf = src
            else:
                if not soffice:
                    raise ValueError("this server doesn't have LibreOffice yet; update Slate Server to add it")
                (d / "in").mkdir()
                inp = d / "in" / f"deck.{meta['ext']}"
                shutil.copyfile(src, inp)
                # its own throwaway profile, no network-facing parts; macros never run in a conversion
                r = subprocess.run(["nice", "-n", "10", soffice, "--headless", "--norestore", "--nolockcheck",
                                    f"-env:UserInstallation=file://{d}/profile", "--convert-to", "pdf", "--outdir", str(d), str(inp)],
                                   capture_output=True, timeout=600, env={**os.environ, "HOME": str(d)})
                pdf = d / "deck.pdf"
                if r.returncode != 0 or not pdf.exists():
                    raise ValueError("LibreOffice couldn't open it" + (f" ({clean(r.stderr.decode(errors='replace'), 120)})" if r.stderr else ""))
            if not pdftoppm:
                raise ValueError("this server is missing poppler-utils; update Slate Server to add it")
            r = subprocess.run(["nice", "-n", "10", pdftoppm, "-png", "-scale-to", "1920", "-l", str(DECK_MAX_SLIDES), str(pdf), str(d / "s")],
                               capture_output=True, timeout=600)
            pages = sorted(d.glob("s-*.png"), key=lambda f: int(f.stem.rsplit("-", 1)[1]))
            if r.returncode != 0 or not pages:
                raise ValueError("its pages couldn't be drawn")
            slides = []
            for f in pages:
                h = hashlib.sha256(f.read_bytes()).hexdigest()
                f.replace(SIGN_DIR / f"{h}.png")
                slides.append({"sha": h, "size": (SIGN_DIR / f"{h}.png").stat().st_size})
        done(state="ready", slides=slides, error="")
        audit("system", "", f"Signage: {meta['name']} is ready ({len(slides)} slide{'s' if len(slides) != 1 else ''})")
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        done(state="failed", slides=[], error=str(e) if isinstance(e, ValueError) else f"the conversion failed ({e.__class__.__name__})")


def media_file(sg, sha):
    """The stored file for a media sha: a library item, or a slide of a deck. Returns {ext} or None."""
    if sha in sg["media"] and sg["media"][sha]["type"] != "slides":
        return sg["media"][sha]
    for m in sg["media"].values():
        if m["type"] == "slides" and any(x["sha"] == sha for x in m.get("slides") or []):
            return {"ext": "png"}
    return None


def group_media(g, media):
    """Every stored file a group's playlists use (decks count as their slides)."""
    out = set()
    for p in g["playlists"]:
        for it in p["items"]:
            m = media.get(it.get("media") or "")
            if m and m["type"] == "slides":
                out.update(x["sha"] for x in m.get("slides") or [])
            elif m:
                out.add(it["media"])
    return out


def sign_state(s):
    sg = s.get("signage") or {}
    return {"groups": sg.get("groups") or [], "media": sg.get("media") or {}, "tz": sg.get("tz") or "UTC"}


def clean_group(g, media, existing_ids):
    """Check a group from the dashboard. Returns the cleaned group or raises ValueError."""
    if not isinstance(g, dict):
        raise ValueError("Not a signage group")
    gid = str(g.get("id") or "")
    if not ID8.fullmatch(gid):
        gid = secrets.token_hex(4)
    name = clean(g.get("name"), 60).strip()
    if not name:
        raise ValueError("Give the group a name")
    pls, pids = [], set()
    for pl in (g.get("playlists") or [])[:20]:
        pid = str(pl.get("id") or "")
        if not ID8.fullmatch(pid) or pid in pids:
            pid = secrets.token_hex(4)
        pids.add(pid)
        items = []
        for it in (pl.get("items") or [])[:200]:
            t = it.get("t")
            secs = int(it.get("secs") or 0)
            if t == "page":
                url = str(it.get("url") or "").strip()
                if not re.fullmatch(r"https?://[^\s<>\"]{1,2000}", url):
                    raise ValueError(f"“{url[:60]}” isn't a web address (it should start with https://)")
                items.append({"t": "page", "url": url, "secs": max(5, min(secs or 60, 86400))})
            elif t == "youtube":
                url = str(it.get("url") or "").strip()
                vid = youtube_id(url)
                if not vid:
                    raise ValueError(f"“{url[:60]}” isn't a YouTube video link (like https://www.youtube.com/watch?v=…)")
                items.append({"t": "youtube", "url": url, "id": vid, "secs": max(0, min(secs, 86400)), "sound": bool(it.get("sound"))})
            elif t in ("image", "video", "slides"):
                m = str(it.get("media") or "")
                if m not in media or media[m]["type"] != t:
                    raise ValueError("A playlist uses a file that isn't in the media library any more")
                tr = it.get("transition") if it.get("transition") in TRANSITIONS else "fade"
                if t == "image":
                    items.append({"t": "image", "media": m, "secs": max(3, min(secs or 10, 86400)), "fit": "cover" if it.get("fit") == "cover" else "contain",
                                  "transition": tr})
                elif t == "slides":                # the time is per slide
                    items.append({"t": "slides", "media": m, "secs": max(2, min(secs or 8, 86400)), "fit": "cover" if it.get("fit") == "cover" else "contain",
                                  "transition": tr})
                else:                              # 0: play to the end
                    items.append({"t": "video", "media": m, "secs": max(0, min(secs, 86400)), "fit": "cover" if it.get("fit") == "cover" else "contain",
                                  "sound": bool(it.get("sound"))})
        pls.append({"id": pid, "name": clean(pl.get("name"), 60).strip() or "Playlist", "items": items})
    if not pls:
        raise ValueError("A group needs at least one playlist")
    default = g.get("default") if g.get("default") in pids else pls[0]["id"]
    days = lambda v: sorted({int(d) for d in (v if isinstance(v, list) else []) if str(d).isdigit() and 0 <= int(d) <= 6})
    rules = []
    for r in (g.get("rules") or [])[:30]:
        if r.get("playlist") not in pids or not HHMM.fullmatch(str(r.get("start"))) or not HHMM.fullmatch(str(r.get("end"))):
            raise ValueError("Each timed playlist needs a playlist, a start time and an end time")
        if r["start"] == r["end"] or not days(r.get("days")):
            raise ValueError("Each timed playlist needs at least one day, and an end time different from its start")
        rules.append({"playlist": r["playlist"], "start": r["start"], "end": r["end"], "days": days(r.get("days"))})
    hours = g.get("hours")
    if hours:
        if not HHMM.fullmatch(str(hours.get("start"))) or not HHMM.fullmatch(str(hours.get("end"))) or hours["start"] == hours["end"]:
            raise ValueError("Screens-on hours need a start and a different end time")
        hours = {"start": hours["start"], "end": hours["end"], "days": days(hours.get("days"))}
    return {"id": gid, "name": name, "playlists": pls, "default": default, "rules": rules, "hours": hours or None}


def within(start, end, days, wday, mins):
    """Is this minute of the week inside a daily window? Windows may run past midnight (22:00-06:00)."""
    s = int(start[:2]) * 60 + int(start[3:])
    e = int(end[:2]) * 60 + int(end[3:])
    if s < e:
        return wday in days and s <= mins < e
    return (wday in days and mins >= s) or ((wday - 1) % 7 in days and mins < e)


def sign_local_now(tz):
    try:
        return datetime.datetime.now(zoneinfo.ZoneInfo(tz))
    except (zoneinfo.ZoneInfoNotFoundError, ValueError):
        return datetime.datetime.now(datetime.timezone.utc)


def sign_resolve(g, media, tz):
    """What a sign in this group shows right now."""
    now = sign_local_now(tz)
    wday, mins = now.weekday(), now.hour * 60 + now.minute
    h = g.get("hours")
    on = not h or within(h["start"], h["end"], h["days"], wday, mins)
    pid = next((r["playlist"] for r in g.get("rules", []) if within(r["start"], r["end"], r["days"], wday, mins)), g["default"])
    pl = next((p for p in g["playlists"] if p["id"] == pid), g["playlists"][0])
    items = []
    for it in pl["items"]:
        if it["t"] in ("page", "youtube"):
            items.append(it)
        elif it.get("media") in media:
            m = media[it["media"]]
            if m["type"] == "slides":               # a deck: its slides, one image item each
                for x in m.get("slides") or []:
                    items.append({"t": "image", "media": x["sha"], "ext": "png", "size": x["size"], "secs": it["secs"],
                                  "fit": it.get("fit", "contain"), "transition": it.get("transition", "fade")})
            else:
                items.append({**it, "ext": m["ext"], "size": m["size"]})
    rev = hashlib.sha256(json.dumps([pl["id"], items], sort_keys=True).encode()).hexdigest()[:16]
    return {"group": g["id"], "name": g["name"], "screen": "on" if on else "off",
            "playlist": {"id": pl["id"], "name": pl["name"], "rev": rev, "items": items}}


def sign_for(s, mac):
    with lock:
        gid = (clients.get(mac) or {}).get("sign")
    if not gid:
        return None
    sg = sign_state(s)
    g = next((g for g in sg["groups"] if g["id"] == gid), None)
    return g and sign_resolve(g, sg["media"], sg["tz"])


def media_users(sg, sha):
    return [g["name"] for g in sg["groups"] if any(it.get("media") == sha for p in g["playlists"] for it in p["items"])]


# ---------------------------------------------------------------- restart from the PCs page
# A restart request waits here until the PC's next check-in picks it up (within 15 s); the PC then
# counts down for a minute so the person can save files, erases the session and restarts.
restarts = {}                               # MAC -> {"id", "by", "at", "acked", "action"}


def request_restart(macs, user, action="restart"):
    now = time.time()
    with lock:
        for m in macs:
            restarts[m] = {"id": secrets.token_hex(8), "by": user, "at": now, "acked": 0, "action": action}


def seen_count(mid):
    now = time.time()
    with lock:
        return sum(1 for c in clients.values() if mid in c.get("seen", []) and now - c["last"] < 3600)


# ---------------------------------------------------------------- chat with IT
# One conversation per PC, tied to the Slate session that started it (a key the PC makes at the start
# of each session and sends with its check-ins). When the session ends, its chat closes, so the next
# person at that PC never sees it. Chats live in memory only.
chats = {}                                  # MAC -> chat
chat_cv = threading.Condition(lock)         # wakes PCs waiting for new messages
CHAT_MAX_MSGS = 300


def chat_session_changed(mac, c):
    """Called under lock when a PC starts a new Slate session."""
    ch = chats.get(mac)
    if ch and ch["state"] == "open" and ch["session"] != c["session"]:
        chat_add(ch, "system", "", "The Slate session on this PC ended, so this chat was closed.")
        ch["state"] = "closed"


def chat_add(ch, frm, by, text):
    ch["n"] += 1
    ch["msgs"].append({"n": ch["n"], "from": frm, "by": by, "text": text, "t": time.time()})
    ch["msgs"] = ch["msgs"][-CHAT_MAX_MSGS:]
    ch["updated"] = time.time()
    if frm == "pc":
        ch["unread"] += 1
    chat_cv.notify_all()


def chat_new(mac, c, opened_by):
    ch = {"mac": mac, "session": c["session"], "host": c.get("hostname") or mac, "name": "", "where": "",
          "state": "open", "opened_by": opened_by, "created": time.time(), "updated": time.time(),
          "n": 0, "msgs": [], "unread": 0, "sends": []}
    chats[mac] = ch
    return ch


def chat_brief(mac):
    with lock:
        ch = chats.get(mac)
        c = clients.get(mac)
        if not ch or not c or ch["session"] != c.get("session"):
            return None
        return {"last": ch["n"], "state": ch["state"]}


def chat_public(ch, since=0):
    return {k: ch[k] for k in ("mac", "host", "name", "where", "state", "opened_by", "created", "updated", "unread", "n")} | {
        "msgs": [m for m in ch["msgs"] if m["n"] > since]}


def chat_from_pc(b):
    """A PC sends a message and/or waits for new ones. Returns (body, status)."""
    mac = clean(b.get("id"), 17).lower()
    sess = clean(b.get("session"), 32)
    since = num(b.get("since"), 10 ** 9)
    text = re.sub(r"[\x00-\x09\x0b-\x1f\x7f]", "", str(b.get("send") or ""))[:1001].strip()
    with lock:
        c = clients.get(mac)
        if not c or not sess or c.get("session") != sess:
            return {"error": "Check in first"}, 409
        ch = chats.get(mac)
        if ch and ch["session"] != sess:
            ch = None
        if text:
            if len(text) > 1000:
                return {"error": "Keep messages under 1,000 characters"}, 400
            now = time.time()
            if ch is None or ch["state"] != "open":
                ch = chat_new(mac, c, "pc")
                new_chat = True
            else:
                new_chat = False
            ch["sends"] = [t for t in ch["sends"] if now - t < 60]
            if len(ch["sends"]) >= 30:
                return {"error": "Too many messages. Wait a minute."}, 429
            ch["sends"].append(now)
            ch["name"] = clean(b.get("name"), 60) or ch["name"]
            ch["where"] = clean(b.get("where"), 80) or ch["where"]
            chat_add(ch, "pc", "", text)
        else:
            new_chat = False
        if not text and b.get("wait") and ch:
            deadline = time.time() + 25
            while ch["n"] <= since and ch["state"] == "open" and time.time() < deadline and chats.get(mac) is ch:
                chat_cv.wait(deadline - time.time())
        out = chat_public(ch, since) if ch else {"state": "none", "msgs": [], "n": 0}
        out.pop("unread", None)
    if new_chat:
        audit(f"the person at {c.get('hostname') or mac}", c.get("ip"), f"Started a chat with IT from {c.get('hostname') or mac}")
    return out, 200


# ---------------------------------------------------------------- backup and restore
# A backup is everything needed to bring this server back on a fresh install: settings, sign-in
# accounts (password hashes), messages, links, the PC list, the activity log, and the HTTPS
# certificate and key (so PCs and browsers keep trusting it). Slate images aren't included; they're
# downloaded again. The file is compressed, then encrypted with AES-256 by openssl with a passphrase
# (PBKDF2, 600,000 rounds); the passphrase reaches openssl through a pipe, never a command line.
BACKUP_MAGIC = b"SLATE-SERVER-BACKUP 1\n"
BACKUP_FORMAT = 1


def openssl_crypt(data, passphrase, decrypt):
    r, w = os.pipe()
    os.write(w, passphrase.encode() + b"\n")
    os.close(w)
    try:
        p = subprocess.run(["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", "600000", "-md", "sha256",
                            *(["-d"] if decrypt else ["-salt"]), "-pass", f"fd:{r}"],
                           input=data, capture_output=True, pass_fds=(r,), timeout=120)
    finally:
        os.close(r)
    if p.returncode != 0:
        raise ValueError("wrong passphrase, or not a Slate Server backup")
    return p.stdout


def make_backup(passphrase):
    with lock:
        state = load_state()
        pcs = {m: {**{k: c.get(k) for k in PC_KEEP}, "ram_mb": c.get("ram_mb", 0)} for m, c in clients.items()}
    try:
        audit_lines = AUDIT.read_text(errors="replace").splitlines()[-50000:]
    except OSError:
        audit_lines = []
    body = {"format": BACKUP_FORMAT, "created": time.time(), "server_version": VERSION, "hostname": socket.gethostname(),
            "state": state, "pcs": pcs, "audit": audit_lines,
            "tls": {"cert": CERT.read_text(), "key": KEY.read_text()}}
    raw = json.dumps(body).encode()
    inner = json.dumps({"sha256": hashlib.sha256(raw).hexdigest()}).encode() + b"\n" + raw
    return BACKUP_MAGIC + openssl_crypt(zlib.compress(inner, 9), passphrase, False)


def read_backup(blob, passphrase):
    """Decrypt and check a backup. Returns its contents, or raises ValueError with a plain reason."""
    if not blob.startswith(BACKUP_MAGIC):
        raise ValueError("that file isn't a Slate Server backup")
    try:
        inner = zlib.decompress(openssl_crypt(blob[len(BACKUP_MAGIC):], passphrase, True))
    except zlib.error:
        raise ValueError("wrong passphrase, or the file is damaged")
    head, _, raw = inner.partition(b"\n")
    try:
        if json.loads(head)["sha256"] != hashlib.sha256(raw).hexdigest():
            raise ValueError
        b = json.loads(raw)
    except (ValueError, KeyError, TypeError):
        raise ValueError("the backup is damaged")
    if not isinstance(b, dict) or b.get("format") != BACKUP_FORMAT:
        raise ValueError("this backup is from a newer or unknown version of Slate Server")
    st = b.get("state")
    if not isinstance(st, dict) or not isinstance(st.get("users"), dict) or not st["users"]:
        raise ValueError("the backup has no sign-in accounts")
    for name, u in st["users"].items():
        if not (isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9._-]{1,32}", name) and isinstance(u, dict)
                and re.fullmatch(r"[0-9a-f]{32}", str(u.get("salt"))) and re.fullmatch(r"[0-9a-f]{128}", str(u.get("hash")))):
            raise ValueError("an account in the backup isn't valid")
    if not isinstance(st.get("settings", {}), dict) or not all(isinstance(st.get(k, []), list) for k in ("messages", "links")):
        raise ValueError("the backup's settings aren't valid")
    tls = b.get("tls") or {}
    cert, key = str(tls.get("cert", "")), str(tls.get("key", ""))
    if "-----BEGIN CERTIFICATE-----" not in cert or "PRIVATE KEY-----" not in key:
        raise ValueError("the backup's certificate is missing")
    with tempfile.TemporaryDirectory() as d:                     # the key must belong to the certificate
        Path(d, "c").write_text(cert); Path(d, "k").write_text(key)
        try:
            ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(Path(d, "c"), Path(d, "k"))
        except ssl.SSLError:
            raise ValueError("the backup's certificate and key don't match")
    if not isinstance(b.get("pcs", {}), dict) or not isinstance(b.get("audit", []), list):
        raise ValueError("the backup's PC list isn't valid")
    return b


def apply_backup(b, user, ip):
    """Write a checked backup over this server's data. The caller restarts the server afterwards."""
    st = b["state"]
    notes = []
    settings = {**DEFAULT_SETTINGS, **st.get("settings", {})}
    nbs = {**DEFAULT_SETTINGS["netboot"], **(settings.get("netboot") or {})}
    names = [i["name"] for i in (nb.interfaces() if nb else [])]
    if nbs.get("iface") and nbs["iface"] not in names:
        notes.append(f"The network port {nbs['iface']} isn't on this server, so network boot now uses the first one it finds. "
                     "Check the Network boot page.")
        nbs["iface"] = None
    settings["netboot"] = nbs
    tag = settings.get("default_image")
    if tag and not (IMAGES / str(tag) / "slate.iso").exists():
        notes.append(f"The default image {tag} isn't on this server yet. Download it on the Images page; until then, network boot is off.")
    new_state = {**{k: v for k, v in st.items() if k not in ("settings",)}, "settings": settings}
    with lock:
        save_state(new_state)
        RESTORING.set()                                  # from here on nothing overwrites the restored files
        tmp = PCS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps({k: v for k, v in b.get("pcs", {}).items() if MAC_RE.match(str(k))}))
        tmp.replace(PCS_FILE)
        lines = [l for l in b.get("audit", []) if isinstance(l, str)][-50000:]
        AUDIT.write_text("".join(l + "\n" for l in lines))
        for path, text in ((CERT, b["tls"]["cert"]), (KEY, b["tls"]["key"])):
            t = path.with_suffix(".new")
            t.write_text(text)
            os.chmod(t, 0o600)
            t.replace(path)
        FIRST_PW.unlink(missing_ok=True)                     # the restored accounts have their own passwords
    write_issue(None)
    created = time.strftime("%Y-%m-%d %H:%M", time.localtime(b.get("created") or 0))
    audit(user, ip, f"Restored a backup made {created} on {clean(b.get('hostname'), 63)} (Slate Server {clean(b.get('server_version'), 16)}); restarting")
    return notes


def restart_soon():
    """Exit with a failure code once the reply is out; systemd (Restart=on-failure) starts us again."""
    def go():
        time.sleep(1.5)
        os._exit(75)
    threading.Thread(target=go, daemon=True).start()


# ---------------------------------------------------------------- remote assist
# The admin asks for a session with one PC. The PC learns about it on its next check-in (with a
# one-time token) and, if the person allows it or the admin chose "connect now", starts wayvnc on a
# private socket and opens a tunnel out to this server over its pinned TLS connection. The browser's
# noVNC connects to /api/remote/<id>/ws (signed in, same origin), and this server joins the two.
# The PC never listens on the network; a view-only session runs wayvnc with input turned off.
REMOTE_PICKUP = 30            # seconds for the PC to pick the request up (one check-in is 15 s)
REMOTE_ANSWER = 75            # and for the person to answer (the PC gives up at 60 s)
REMOTE_ACTIVE = ("waiting", "asking", "connecting", "live")
remotes = {}                  # id -> session


def remote_for(mac):
    with lock:
        r = next((r for r in remotes.values() if r["mac"] == mac and r["state"] in REMOTE_ACTIVE), None)
    return r and {"id": r["id"], "state": r["state"], "by": r["by"], "control": r["control"]}


def remote_public(r):
    return {k: r[k] for k in ("id", "mac", "host", "mode", "control", "by", "state", "message",
                              "created", "started", "ended")}


def remote_finish(r, state, message, who=None):
    """End a session once: record why, close both sides, log it."""
    with lock:
        if r["state"] not in REMOTE_ACTIVE:
            return
        was_live = r["state"] == "live"
        r.update(state=state, message=message, ended=time.time())
    r["done"].set()
    for k in ("pc_sock", "ws_sock"):
        sk = r.get(k)
        if sk:
            try:
                sk.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
    what = "control of" if r["control"] else "view of"
    if was_live:
        audit(who or r["by"], r["admin_ip"], f"Remote {what} {r['host']} ended after {int(r['ended'] - r['started'])} s: {message}")
    else:
        audit(who or r["by"], r["admin_ip"], f"Remote {what} {r['host']} didn't start: {message}")


def remote_sweep():
    now = time.time()
    with lock:
        todo = [r for r in remotes.values() if r["state"] in ("waiting", "asking", "connecting")]
        for k in [k for k, r in remotes.items() if r["state"] not in REMOTE_ACTIVE and now - r["ended"] > 3600]:
            del remotes[k]
    for r in todo:
        if r["state"] == "waiting" and now - r["created"] > REMOTE_PICKUP:
            remote_finish(r, "failed", "The PC didn't pick up the request. Is it still on?")
        elif r["state"] in ("asking", "connecting") and now - r["created"] > REMOTE_PICKUP + REMOTE_ANSWER:
            remote_finish(r, "timeout", "Nobody answered on the PC.")


def remote_start(mac, mode, control, user, ip):
    remote_sweep()
    with lock:
        c = clients.get(mac)
        if not c or time.time() - c["last"] >= ONLINE_SECS:
            raise ValueError("that PC isn't online")
        if "remote" not in c.get("features", []):
            raise ValueError("that PC's Slate can't share its screen (it needs Slate v0.6.0 or newer)")
    if remote_for(mac):
        raise ValueError("there's already a remote session with that PC")
    r = {"id": secrets.token_hex(8), "token": secrets.token_urlsafe(32), "mac": mac,
         "host": c["hostname"] or mac, "mode": mode, "control": bool(control), "by": user, "admin_ip": ip,
         "state": "waiting", "message": "Waiting for the PC to check in (up to 15 s)", "created": time.time(),
         "started": None, "ended": None, "done": threading.Event(), "pc_ready": threading.Event()}
    with lock:
        remotes[r["id"]] = r
    audit(user, ip, f"Asked for remote {'control' if control else 'view'} of {r['host']} ({mac}), "
                    f"{'asking the person first' if mode == 'ask' else 'connecting without asking'}")
    return r


def remote_offer(mac):
    """What a PC's check-in answer says about a session waiting for it."""
    remote_sweep()
    with lock:
        r = next((r for r in remotes.values() if r["mac"] == mac and r["state"] == "waiting"), None)
        if not r:
            return None
        r["state"] = "asking" if r["mode"] == "ask" else "connecting"
        r["message"] = "Waiting for the person at the PC to allow it" if r["mode"] == "ask" else "Connecting"
    return {"id": r["id"], "token": r["token"], "mode": r["mode"], "control": r["control"], "by": r["by"]}


def remote_by_token(rid, token):
    with lock:
        r = remotes.get(str(rid or ""))
    if not r or not hmac.compare_digest(r["token"], str(token or "")):
        return None
    return r


def remote_report(b):
    """The PC reports: the person declined, nobody answered, or the PC stopped the session."""
    r = remote_by_token(b.get("id"), b.get("token"))
    if not r:
        return {"error": "Unknown session"}, 404
    state = b.get("state")
    who = f"the person at {r['host']}"
    if state == "denied":
        remote_finish(r, "denied", "The person at the PC said no.", who)
    elif state == "timeout":
        remote_finish(r, "timeout", "Nobody answered on the PC.")
    elif state == "stopped":
        # why the PC stopped it: the person, or something that erased the session on its own
        why = {"it-restart": ("IT restarted the PC.", "system"), "it-shutdown": ("IT shut the PC down.", "system"), "restart": ("The person at the PC restarted it.", who),
               "shutdown": ("The person at the PC shut it down.", who), "sign": ("The PC became a sign.", "system"),
               "end": ("The Slate session on the PC ended (ended by the person, or by the idle or session-length rules).", "system")}.get(str(b.get("error") or ""), ("Stopped from the PC.", who))
        remote_finish(r, "ended", why[0], why[1])
    elif state == "failed":
        err = clean(b.get("error"), 300)
        with lock:
            late = r["state"] not in REMOTE_ACTIVE and time.time() - (r.get("ended") or 0) < 600 and not r.get("pc_said")
            r["pc_said"] = True
        if late:        # already over (the server saw the connection close first): log the PC's side
            audit("system", r.get("admin_ip"), f"Remote session with {r['host']} that ended: the PC says {err}")
        else:
            remote_finish(r, "failed", "The PC couldn't share its screen: " + err)
    else:
        return {"error": "Unknown state"}, 400
    return {"ok": True}, 200


def ws_frame(payload, opcode=0x2):
    n = len(payload)
    head = bytes([0x80 | opcode]) + (bytes([n]) if n < 126 else bytes([126]) + n.to_bytes(2, "big") if n < 65536
                                     else bytes([127]) + n.to_bytes(8, "big"))
    return head + payload


def ws_read(rfile):
    """One message from the browser: (opcode, payload), or None when it's gone."""
    h = rfile.read(2)
    if len(h) < 2:
        return None
    op, n = h[0] & 0x0F, h[1] & 0x7F
    if not h[1] & 0x80:
        return None                                    # browsers must mask; anything else isn't one
    if n == 126:
        n = int.from_bytes(rfile.read(2), "big")
    elif n == 127:
        n = int.from_bytes(rfile.read(8), "big")
    if n > 16 << 20:
        return None
    mask = rfile.read(4)
    data = bytearray(rfile.read(n))
    if len(data) < n or len(mask) < 4:
        return None
    for i in range(n):
        data[i] ^= mask[i & 3]
    return op, bytes(data)


def local_images():
    out = []
    if not IMAGES.exists():
        return out
    for d in sorted(IMAGES.iterdir()):
        meta = d / "meta.json"
        if d.is_dir() and meta.exists():
            try:
                out.append(json.loads(meta.read_text()))
            except ValueError:
                pass
    return sorted(out, key=lambda m: m.get("added", 0), reverse=True)


def prune(settings):
    """Keep the newest `keep` images, never deleting the default one or one being added."""
    imgs = local_images()
    keep = max(1, int(settings.get("keep", 3)))
    for m in imgs[keep:]:
        if m["tag"] != settings.get("default_image") and m["tag"] not in jobs:
            shutil.rmtree(IMAGES / m["tag"], ignore_errors=True)
            if nb:
                nb.remove(m["tag"])


def finish_image(tag, tmp_iso, sha, size, source, verified, user, ip):
    dest = IMAGES / tag
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    tmp_iso.replace(dest / "slate.iso")
    meta = {"tag": tag, "sha256": sha, "size": size, "source": source, "verified": verified,
            "added": int(time.time())}
    (dest / "meta.json").write_text(json.dumps(meta, indent=2))
    with lock:
        s = load_state()
        if not s["settings"]["default_image"]:
            s["settings"]["default_image"] = tag
            save_state(s)
        prune(s["settings"])
    refresh_netboot()
    audit(user, ip, f"Added image {tag} ({source}; SHA-256 {'verified' if verified else 'not verified'})")


def download_release(rel, user, ip):
    tag = rel["tag"]
    tmp = IMAGES / f".{tag}.part"
    try:
        with lock:
            jobs[tag] = {"state": "checksum", "done": 0, "total": rel["size"], "error": None}
        req = urllib.request.Request(rel["sums_url"], headers={"User-Agent": f"slate-server/{VERSION}"})
        with urllib.request.urlopen(req, timeout=30) as r:
            sums = r.read(65536).decode(errors="replace")
        m = re.search(r"\b([0-9a-fA-F]{64})\s+\*?slate\.iso\b", sums)
        if not m:
            raise ValueError("SHA256SUMS has no line for slate.iso")
        expected = m.group(1).lower()
        jobs[tag]["state"] = "downloading"
        h = hashlib.sha256()
        IMAGES.mkdir(parents=True, exist_ok=True)
        req = urllib.request.Request(rel["iso_url"], headers={"User-Agent": f"slate-server/{VERSION}"})
        with urllib.request.urlopen(req, timeout=60) as r, tmp.open("wb") as f:
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
                h.update(chunk)
                jobs[tag]["done"] += len(chunk)
                if jobs[tag].get("cancel"):
                    raise InterruptedError("Cancelled")
        got = h.hexdigest()
        if got != expected:
            raise ValueError(f"Checksum mismatch: the download doesn't match the release's SHA256SUMS. Nothing was kept.")
        jobs[tag]["state"] = "saving"
        finish_image(tag, tmp, got, jobs[tag]["done"], f"GitHub {rel.get('name', tag)}", True, user, ip)
        with lock:
            jobs.pop(tag, None)
    except Exception as e:  # noqa: BLE001  (any failure ends the job with a readable message)
        tmp.unlink(missing_ok=True)
        msg = str(e) if not isinstance(e, urllib.error.URLError) else f"Download failed: {e.reason}"
        with lock:
            jobs[tag] = {**jobs.get(tag, {}), "state": "failed", "error": msg}
        audit(user, ip, f"Image {tag} failed: {msg}")


# ---------------------------------------------------------------- system info
def system_info():
    try:
        du = shutil.disk_usage(DATA)
        disk = {"free": du.free, "total": du.total}
    except OSError:
        disk = None
    try:
        up = float(Path("/proc/uptime").read_text().split()[0])
    except (OSError, ValueError):
        up = None
    return {"version": VERSION, "hostname": socket.gethostname(), "addresses": addresses(),
            "disk": disk, "uptime": up}


# ---------------------------------------------------------------- HTTP
class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "SlateServer"
    sys_version = ""
    timeout = 120                                  # seconds of silence before a connection is dropped

    # -------- helpers
    def client_ip(self):
        return self.client_address[0]

    def send_json(self, obj, code=200, headers=None):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Strict-Transport-Security", "max-age=31536000")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
                         "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'")
        super().end_headers()

    def body_json(self, limit=65536):
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            raise ValueError("too large")
        raw = self.rfile.read(n) if n else b"{}"
        return json.loads(raw or b"{}")

    def session(self):
        c = self.headers.get("Cookie") or ""
        m = re.search(r"(?:^|;\s*)ss=([A-Za-z0-9_-]{20,})", c)
        if not m:
            return None, None
        tok = m.group(1)
        with lock:
            sess = sessions.get(tok)
            if not sess or sess["expires"] < time.time():
                sessions.pop(tok, None)
                return None, None
            sess["expires"] = time.time() + SESSION_HOURS * 3600
        return tok, sess

    def log_message(self, fmt, *args):            # quieter journal: only errors
        if args and str(args[1] if len(args) > 1 else "").startswith(("4", "5")):
            sys.stderr.write("%s %s\n" % (self.client_ip(), fmt % args))

    # -------- routing
    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if path in ("/", "/index.html"):
            return self.static("index.html", "text/html; charset=utf-8")
        m = re.fullmatch(r"/novnc/((?:core|vendor)/[A-Za-z0-9_./-]+\.js)", path)
        if m and ".." not in m.group(1):
            return self.static("novnc/" + m.group(1), "text/javascript; charset=utf-8")
        m = re.fullmatch(r"/api/remote/([0-9a-f]{16})/ws", path)
        if m and (self.headers.get("Upgrade") or "").lower() == "websocket":
            return self.viewer_ws(m.group(1))
        if path.startswith("/api/"):
            return self.api("GET", path)
        self.send_error(404)

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        if not path.startswith("/api/"):
            return self.send_error(404)
        # CSRF: browsers can't add a custom header to a cross-site request without CORS, which we never allow
        if self.headers.get("X-Slate") != "1":
            return self.send_json({"error": "Missing request header"}, 403)
        return self.api("POST", path)

    def static(self, name, ctype):
        try:
            body = (HERE / "static" / name).read_bytes()
        except OSError:
            return self.send_error(404)
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def api(self, method, path):
        ip = self.client_ip()
        try:
            if method == "POST" and path == "/api/login":
                return self.login(ip)
            if method == "POST" and path == "/api/client/checkin":
                mac = record_checkin(ip, self.body_json(limit=8192))
                if not mac:
                    return self.send_json({"error": "Too many check-ins"}, 429)
                return self.send_json(client_payload(load_state(), mac))
            if method == "POST" and path == "/api/client/chat":
                return self.send_json(*chat_from_pc(self.body_json(limit=8192)))
            if method == "POST" and path == "/api/client/remote":
                return self.send_json(*remote_report(self.body_json(limit=4096)))
            if method == "POST" and path == "/api/client/tunnel":
                return self.pc_tunnel()
            m = re.fullmatch(r"/api/client/media/([0-9a-f]{64})", path)
            if method == "GET" and m:                       # a sign downloading a file its playlists use
                mac = clean(urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("id", [""])[0], 17).lower()
                sg = sign_state(load_state())
                with lock:
                    c = clients.get(mac) or {}
                    ok = c.get("ip") == ip and any(g["id"] == c.get("sign") and m.group(1) in group_media(g, sg["media"]) for g in sg["groups"])
                f = media_file(sg, m.group(1))
                if not ok or not f:
                    return self.send_json({"error": "Not found"}, 404)
                return self.send_media(m.group(1), f)
            tok, sess = self.session()
            if not sess:
                return self.send_json({"error": "Sign in first", "signedIn": False}, 401)
            user = sess["user"]
            s = load_state()
            must_change = s["users"].get(user, {}).get("must_change", False)

            if method == "GET" and path == "/api/me":
                return self.send_json({"user": user, "mustChange": must_change, "version": VERSION})
            if method == "POST" and path == "/api/logout":
                with lock:
                    sessions.pop(tok, None)
                audit(user, ip, "Signed out")
                return self.send_json({"ok": True}, headers={"Set-Cookie": "ss=; Path=/; Max-Age=0; Secure; HttpOnly; SameSite=Strict"})
            if method == "POST" and path == "/api/password":
                return self.change_password(user, ip)
            if must_change:
                return self.send_json({"error": "Choose a new password first", "mustChange": True}, 403)

            if method == "GET" and path == "/api/status":
                d = s["settings"].get("default_image")
                net = {**nb.status(), "ready": bool(d and nb.ready(d)),
                       "on": bool(s["settings"]["netboot"].get("enabled") and d and nb.ready(d))}
                u = update_status()
                fleet = client_list()
                return self.send_json({**system_info(), "settings": s["settings"], "images": local_images(),
                                       "jobs": dict(jobs), "netboot": net,
                                       "chats": {"open": sum(1 for ch in chats.values() if ch["state"] == "open"),
                                                 "unread": sum(ch["unread"] for ch in chats.values())},
                                       "fleet": {"online": sum(c["online"] for c in fleet), "total": len(fleet),
                                                 "messages": len(active_messages(s)), "links": len(s.get("links", []))},
                                       "update": {"available": u["available"], "status": u["status"],
                                                  "version": u["latest"] and u["latest"]["version"]}})
            if method == "GET" and path == "/api/clients":
                return self.send_json({"clients": client_list(), "now": time.time(), "online_secs": ONLINE_SECS})
            if method == "POST" and path == "/api/clients/forget":
                b = self.body_json()
                with lock:
                    if b.get("offline"):
                        now = time.time()
                        gone = [k for k, c in clients.items() if now - c["last"] >= ONLINE_SECS]
                    else:
                        gone = [k for k in [clean(b.get("id"), 17).lower()] if k in clients]
                    for k in gone:
                        del clients[k]
                pcs_dirty.set()
                return self.send_json({"ok": True, "removed": len(gone)})
            if method == "POST" and path == "/api/clients/wake":
                b = self.body_json()
                now = time.time()
                with lock:
                    if b.get("offline"):
                        macs = [k for k, c in clients.items() if now - c["last"] >= ONLINE_SECS]
                    else:
                        macs = [k for k in [clean(b.get("id"), 17).lower()] if k in clients]
                    for k in macs:
                        clients[k]["_woken"] = now
                    names = [clients[k]["hostname"] or k for k in macs]
                if not macs:
                    return self.send_json({"error": "No offline PCs to wake" if b.get("offline") else "Unknown PC"}, 400)
                wake(macs)
                audit(user, ip, f"Sent Wake-on-LAN to {len(macs)} PC{'s' if len(macs) != 1 else ''}: {', '.join(names[:10])}"
                                + (" …" if len(names) > 10 else ""))
                return self.send_json({"ok": True, "woken": len(macs)})
            if method == "GET" and path == "/api/signage":
                sg = sign_state(s)
                with lock:
                    now = time.time()
                    pcs = [{"mac": k, "hostname": c.get("hostname") or k, "sign": c.get("sign"), "online": now - c["last"] < ONLINE_SECS,
                            "player": "signage" in (c.get("features") or [])} for k, c in clients.items()]
                SIGN_DIR.mkdir(parents=True, exist_ok=True)
                return self.send_json({"groups": sg["groups"], "tz": sg["tz"], "pcs": pcs,
                                       "media": [{"sha": k, **v, "used_by": media_users(sg, k)} for k, v in
                                                 sorted(sg["media"].items(), key=lambda kv: -kv[1]["added"])],
                                       "free": shutil.disk_usage(SIGN_DIR).free,
                                       "now": {g["id"]: sign_resolve(g, sg["media"], sg["tz"]) for g in sg["groups"]}})
            if method == "POST" and path == "/api/signage/group":
                b = self.body_json(limit=262144)
                tz = str(b.get("tz") or "")
                try:
                    zoneinfo.ZoneInfo(tz)
                except (zoneinfo.ZoneInfoNotFoundError, ValueError):
                    tz = None
                with lock:
                    s = load_state()
                    sg = sign_state(s)
                    try:
                        g = clean_group(b.get("group"), sg["media"], [x["id"] for x in sg["groups"]])
                    except (ValueError, TypeError, AttributeError) as e:
                        return self.send_json({"error": str(e) if isinstance(e, ValueError) else "That group isn't valid"}, 400)
                    old = next((i for i, x in enumerate(sg["groups"]) if x["id"] == g["id"]), None)
                    if old is None and len(sg["groups"]) >= 50:
                        return self.send_json({"error": "That's the most groups this server keeps (50)"}, 400)
                    if old is None:
                        sg["groups"].append(g)
                    else:
                        sg["groups"][old] = g
                    s["signage"] = {**sg, "tz": tz or sg["tz"]}
                    save_state(s)
                audit(user, ip, f"{'Changed' if old is not None else 'Made'} signage group {g['name']}")
                return self.send_json({"ok": True, "group": g})
            if method == "POST" and path == "/api/signage/group/delete":
                gid = str(self.body_json().get("id") or "")
                with lock:
                    s = load_state()
                    sg = sign_state(s)
                    g = next((x for x in sg["groups"] if x["id"] == gid), None)
                    if not g:
                        return self.send_json({"error": "No such group"}, 404)
                    sg["groups"].remove(g)
                    s["signage"] = sg
                    save_state(s)
                    for c in clients.values():
                        if c.get("sign") == gid:
                            c["sign"] = None
                    pcs_dirty.set()
                audit(user, ip, f"Deleted signage group {g['name']}; its PCs went back to being ordinary PCs")
                return self.send_json({"ok": True})
            if method == "POST" and path == "/api/signage/media":
                return self.media_upload(user, ip)
            if method == "POST" and path == "/api/signage/media/delete":
                sha = str(self.body_json().get("sha") or "")
                with lock:
                    s = load_state()
                    sg = sign_state(s)
                    if sha not in sg["media"]:
                        return self.send_json({"error": "No such file"}, 404)
                    users = media_users(sg, sha)
                    if users:
                        return self.send_json({"error": "Remove it from the playlists of " + ", ".join(users) + " first"}, 400)
                    m = sg["media"].pop(sha)
                    s["signage"] = sg
                    save_state(s)
                (SIGN_DIR / f"{sha}.{m['ext']}").unlink(missing_ok=True)
                if m["type"] == "slides":
                    still = {x["sha"] for o in sg["media"].values() if o["type"] == "slides" for x in o.get("slides") or []}
                    for x in m.get("slides") or []:
                        if x["sha"] not in still and x["sha"] not in sg["media"]:
                            (SIGN_DIR / f"{x['sha']}.png").unlink(missing_ok=True)
                audit(user, ip, f"Deleted signage file {m['name']}")
                return self.send_json({"ok": True})
            m = re.fullmatch(r"/api/signage/media/([0-9a-f]{64})", path)
            if method == "GET" and m:
                f = media_file(sign_state(s), m.group(1))
                if not f:
                    return self.send_json({"error": "Not found"}, 404)
                return self.send_media(m.group(1), f)
            if method == "POST" and path == "/api/clients/sign":
                b = self.body_json()
                gid = b.get("group") or None
                groups = {g["id"]: g["name"] for g in sign_state(s)["groups"]}
                if gid is not None and gid not in groups:
                    return self.send_json({"error": "No such signage group"}, 400)
                ids = [clean(x, 17).lower() for x in (b.get("ids") or [])][:MAX_CLIENTS]
                with lock:
                    macs = [k for k in ids if k in clients]
                    for k in macs:
                        clients[k]["sign"] = gid
                    names = [clients[k].get("hostname") or k for k in macs]
                    pcs_dirty.set()
                if not macs:
                    return self.send_json({"error": "No such PC"}, 400)
                audit(user, ip, (f"Made {', '.join(names[:10])} a sign in {groups[gid]}" if gid else
                                 f"Made {', '.join(names[:10])} an ordinary PC again (no signage)"))
                return self.send_json({"ok": True})
            if method == "GET" and path == "/api/network":
                return self.send_json({**net_current(), "here": self.connection.getsockname()[0]})
            if method == "POST" and path == "/api/network":
                b = self.body_json()
                st = net_status()
                if st.get("state") in ("applying", "waiting") or (NET_DIR / "request").exists():
                    return self.send_json({"error": "A network change is already waiting to be confirmed"}, 409)
                iface = str(b.get("iface") or "")
                if iface not in [i["name"] for i in (nb.interfaces() if nb else [])]:
                    return self.send_json({"error": "Unknown network port"}, 400)
                req = {"iface": iface, "mode": "dhcp" if b.get("mode") == "dhcp" else "static"}
                if req["mode"] == "static":
                    try:
                        ipi = ipaddress.ip_interface(f"{str(b.get('address')).strip()}/{int(b.get('prefix'))}")
                        gw = ipaddress.ip_address(str(b.get("gateway")).strip())
                        dns = [str(ipaddress.ip_address(x.strip())) for x in str(b.get("dns") or "").replace(",", " ").split() if x.strip()][:3]
                    except (ValueError, TypeError):
                        return self.send_json({"error": "Check the address, prefix, gateway and DNS servers"}, 400)
                    if ipi.version != 4 or not 8 <= ipi.network.prefixlen <= 30:
                        return self.send_json({"error": "Use an IPv4 address with a prefix from /8 to /30"}, 400)
                    if ipi.ip in (ipi.network.network_address, ipi.network.broadcast_address):
                        return self.send_json({"error": f"{ipi.ip} is the network's own or broadcast address on {ipi.network}"}, 400)
                    if gw not in ipi.network or gw == ipi.ip:
                        return self.send_json({"error": f"The gateway has to be another address on {ipi.network}"}, 400)
                    req.update(address=str(ipi.ip), prefix=ipi.network.prefixlen, gateway=str(gw), dns=dns)
                req["id"] = secrets.token_hex(8)
                NET_DIR.mkdir(parents=True, exist_ok=True)
                tmp = NET_DIR / "request.tmp"
                tmp.write_text(json.dumps(req))
                os.replace(tmp, NET_DIR / "request")              # slate-server-net.path fires on this
                what = "DHCP" if req["mode"] == "dhcp" else f"{req['address']}/{req['prefix']}, gateway {req['gateway']}"
                audit(user, ip, f"Network: asked to change {iface} to {what} (it goes back unless confirmed from the new address)")
                return self.send_json({"ok": True, "id": req["id"]})
            if method == "POST" and path == "/api/network/confirm":
                b = self.body_json()
                st = net_status()
                if st.get("state") != "waiting" or b.get("id") != st.get("id"):
                    return self.send_json({"error": "No network change is waiting"}, 409)
                keep = b.get("answer") == "keep"
                new = st.get("new") or {}
                here = self.connection.getsockname()[0]
                if keep and new.get("mode") == "static" and here != new.get("address"):
                    return self.send_json({"error": f"Open the dashboard at https://{new.get('address')} to keep it, so we know it works"}, 400)
                (NET_DIR / "confirm").write_text(f"{st['id']} {'keep' if keep else 'revert'}")
                audit(user, ip, "Network: " + ("kept the new settings" if keep else "asked to go back to the previous settings"))
                return self.send_json({"ok": True})
            if method == "POST" and path == "/api/clients/audio":
                b = self.body_json()
                mac = clean(b.get("id"), 17).lower()
                sink = b.get("sink") or None
                vol = b.get("volume")
                if sink is not None and (not isinstance(sink, str) or len(sink) > 200):
                    return self.send_json({"error": "Unknown output"}, 400)
                if vol is not None and not (isinstance(vol, (int, float)) and 0 <= vol <= 100):
                    return self.send_json({"error": "Volume is 0 to 100"}, 400)
                with lock:
                    c = clients.get(mac)
                    if not c:
                        return self.send_json({"error": "No such PC"}, 400)
                    c["audio_pref"] = {"sink": sink, "volume": None if vol is None else round(vol / 100, 2)} if (sink or vol is not None) else None
                    desc = next((x["desc"] for x in (c.get("audio") or {}).get("sinks", []) if x["name"] == sink), sink)
                    host = c.get("hostname") or mac
                    pcs_dirty.set()
                audit(user, ip, f"Sound on {host}: " + (("output " + desc if sink else "any output")
                      + ("" if vol is None else f", volume {int(vol)}%") if (sink or vol is not None) else "back to the PC's own choice"))
                return self.send_json({"ok": True})
            if method == "POST" and path == "/api/clients/restart":
                b = self.body_json()
                action = "shutdown" if b.get("action") == "shutdown" else "restart"
                need, verb = ("v0.14.0", "shut down") if action == "shutdown" else ("v0.9.0", "restarted")
                now = time.time()
                with lock:
                    online = [k for k, c in clients.items() if now - c["last"] < ONLINE_SECS]
                    macs = online if b.get("all") else [k for k in [clean(b.get("id"), 17).lower()] if k in online]
                    old = [k for k in macs if action not in clients[k].get("features", [])]
                    macs = [k for k in macs if k not in old]
                    names = [clients[k]["hostname"] or k for k in macs]
                if not macs:
                    return self.send_json({"error": (f"That PC needs Slate {need} or newer to be {verb} from here" if old and not b.get("all") else
                                                     f"None of the online PCs can be {verb} from here: they need Slate {need} or newer" if old else
                                                     "No online PCs" if b.get("all") else "That PC isn't online")}, 400)
                request_restart(macs, user, action)
                audit(user, ip, f"{'Shut down' if action == 'shutdown' else 'Restarted'} {len(macs)} PC{'s' if len(macs) != 1 else ''}: "
                                f"{', '.join(names[:10])}" + (" …" if len(names) > 10 else ""))
                return self.send_json({"ok": True, "restarting": len(macs), "skipped": len(old), "need": need})
            if method == "GET" and path == "/api/messages":
                now = time.time()
                with lock:
                    online = sum(1 for c in clients.values() if now - c["last"] < ONLINE_SECS)
                act = {m["id"] for m in active_messages(s, now)}
                msgs = [{**m, "active": m["id"] in act, "seen": seen_count(m["id"])}
                        for m in reversed(s.get("messages", []))]
                return self.send_json({"messages": msgs, "links": s.get("links", []), "online": online})
            if method == "POST" and path == "/api/messages":
                return self.send_message(user, ip)
            if method == "POST" and path == "/api/messages/end":
                mid = clean(self.body_json().get("id"), 16)
                with lock:
                    s = load_state()
                    m = next((m for m in s.get("messages", []) if m["id"] == mid), None)
                    if not m:
                        return self.send_json({"error": "No such message"}, 404)
                    m["ended"] = time.time()
                    save_state(s)
                audit(user, ip, f"Ended message: {m['text'][:80]}")
                return self.send_json({"ok": True})
            if method == "POST" and path == "/api/links":
                return self.add_link(user, ip)
            if method == "POST" and path == "/api/links/remove":
                lid = clean(self.body_json().get("id"), 16)
                with lock:
                    s = load_state()
                    l = next((l for l in s.get("links", []) if l["id"] == lid), None)
                    if not l:
                        return self.send_json({"error": "No such link"}, 404)
                    s["links"].remove(l)
                    save_state(s)
                audit(user, ip, f"Removed link: {l['title']} ({l['url']})")
                return self.send_json({"ok": True})
            if method == "GET" and path == "/api/chats":
                now = time.time()
                with lock:
                    out = [{**{k: ch[k] for k in ("mac", "host", "name", "where", "state", "updated", "unread", "opened_by")},
                            "last": (ch["msgs"][-1]["text"][:90] if ch["msgs"] else ""),
                            "online": now - clients.get(ch["mac"], {}).get("last", 0) < ONLINE_SECS}
                           for ch in chats.values()]
                out.sort(key=lambda x: (x["state"] != "open", -x["updated"]))
                return self.send_json({"chats": out, "unread": sum(x["unread"] for x in out)})
            m = re.fullmatch(r"/api/chats/((?:[0-9a-f]{2}:){5}[0-9a-f]{2})(/read|/close)?", path)
            if m:
                mac, act = m.group(1), m.group(2)
                if method == "GET":
                    since = num(urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("since", ["0"])[0], 10 ** 9)
                    with lock:
                        ch = chats.get(mac)
                        return self.send_json(chat_public(ch, since) if ch else {"error": "No chat"}, 200 if ch else 404)
                b = self.body_json()
                with lock:
                    ch, c = chats.get(mac), clients.get(mac)
                    if act == "/read":
                        if ch:
                            ch["unread"] = 0
                        return self.send_json({"ok": True})
                    if act == "/close":
                        if not ch or ch["state"] != "open":
                            return self.send_json({"error": "That chat isn't open"}, 409)
                        chat_add(ch, "system", user, f"{user} ended the chat.")
                        ch["state"] = "closed"
                        host = ch["host"]
                    else:
                        text = re.sub(r"[\x00-\x09\x0b-\x1f\x7f]", "", str(b.get("text") or "")).strip()
                        if not text or len(text) > 1000:
                            return self.send_json({"error": "Write a message of up to 1,000 characters"}, 400)
                        started = False
                        if not ch or ch["state"] != "open" or (c and ch["session"] != c.get("session")):
                            if not c or time.time() - c["last"] >= ONLINE_SECS or not c.get("session"):
                                return self.send_json({"error": "That PC isn't online"}, 409)
                            if "chat" not in c.get("features", []):
                                return self.send_json({"error": "That PC's Slate can't chat (it needs Slate v0.7.0 or newer)"}, 409)
                            ch = chat_new(mac, c, "it")
                            started = True
                        chat_add(ch, "it", user, text)
                        ch["unread"] = 0
                        host = ch["host"]
                if act == "/close":
                    audit(user, ip, f"Ended the chat with {host}")
                elif started:
                    audit(user, ip, f"Started a chat with {host}")
                return self.send_json({"ok": True})
            if method == "POST" and path == "/api/remote":
                b = self.body_json()
                mode = b.get("mode")
                if mode not in ("ask", "now"):
                    return self.send_json({"error": "Unknown mode"}, 400)
                try:
                    r = remote_start(clean(b.get("mac"), 17).lower(), mode, bool(b.get("control")), user, ip)
                except ValueError as e:
                    return self.send_json({"error": f"Can't connect: {e}."}, 409)
                return self.send_json(remote_public(r))
            m = re.fullmatch(r"/api/remote/([0-9a-f]{16})(/end)?", path)
            if m:
                remote_sweep()
                with lock:
                    r = remotes.get(m.group(1))
                if not r:
                    return self.send_json({"error": "No such session"}, 404)
                if m.group(2) and method == "POST":
                    remote_finish(r, "ended", f"Ended by {user}.", user)
                return self.send_json(remote_public(r))
            if method == "POST" and path == "/api/backup":
                pw = str(self.body_json().get("passphrase") or "")
                if len(pw) < 8:
                    return self.send_json({"error": "Use a passphrase of at least 8 characters"}, 400)
                try:
                    blob = make_backup(pw)
                except (OSError, subprocess.SubprocessError, ValueError) as e:
                    return self.send_json({"error": f"Couldn't make the backup: {e}"}, 500)
                audit(user, ip, "Downloaded a backup")
                name = f"slate-server-backup-{re.sub(r'[^A-Za-z0-9-]', '', socket.gethostname())[:30]}-{time.strftime('%Y-%m-%d')}.slatebak"
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", f'attachment; filename="{name}"')
                self.send_header("Content-Length", str(len(blob)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(blob)
                return
            if method == "POST" and path == "/api/restore":
                n = int(self.headers.get("Content-Length") or 0)
                if not 0 < n <= 64 << 20:
                    return self.send_json({"error": "That file is too big to be a Slate Server backup"}, 400)
                blob = self.rfile.read(n)
                try:
                    pw = base64.b64decode(self.headers.get("X-Backup-Passphrase") or "", validate=True).decode()
                except ValueError:                       # not base64, or not text
                    return self.send_json({"error": "Can't restore: the passphrase couldn't be read."}, 400)
                try:
                    b = read_backup(blob, pw)
                except (ValueError, OSError, subprocess.SubprocessError) as e:
                    msg = str(e) if type(e) is ValueError else "the backup couldn't be read"
                    audit(user, ip, f"Tried to restore a backup: {msg}")
                    return self.send_json({"error": f"Can't restore: {msg}."}, 400)
                notes = apply_backup(b, user, ip)
                self.send_json({"ok": True, "notes": notes,
                                "created": b.get("created"), "hostname": clean(b.get("hostname"), 63)})
                restart_soon()
                return
            if method == "GET" and path == "/api/update":
                return self.send_json(update_status())
            if method == "POST" and path == "/api/update/check":
                check_server_update()
                return self.send_json(update_status())
            if method == "GET" and path == "/api/update/log":
                return self.send_json({"lines": update_log()})
            if method == "POST" and path == "/api/server/restart":
                if ((update_status().get("status") or {}).get("state")) == "running" or (UPDATE_DIR / "request").exists():
                    return self.send_json({"error": "An update is being installed. Restart once it's done."}, 409)
                try:
                    POWER_DIR.mkdir(exist_ok=True)
                    tmp = POWER_DIR / "reboot.tmp"
                    tmp.write_text(f"{user} {int(time.time())}\n")
                    tmp.replace(POWER_DIR / "reboot")
                except OSError as e:
                    return self.send_json({"error": f"Can't ask for a restart: {e}"}, 500)
                audit(user, ip, "Restarted the server")
                return self.send_json({"ok": True})
            if method == "POST" and path == "/api/update":
                tag = str(self.body_json().get("tag", ""))
                try:
                    request_update(tag)
                except ValueError as e:
                    return self.send_json({"error": f"Can't update: {e}."}, 409)
                audit(user, ip, f"Started updating Slate Server {VERSION} to {tag}")
                return self.send_json(update_status())
            if method == "GET" and path == "/api/netboot/log":
                return self.send_json({"lines": nb.dnsmasq_log()})
            if method == "POST" and path == "/api/netboot":
                b = self.body_json()
                with lock:
                    s = load_state()
                    n = s["settings"]["netboot"]
                    if "enabled" in b:
                        n["enabled"] = bool(b["enabled"])
                    if "iface" in b:
                        names = [i["name"] for i in nb.interfaces()]
                        if b["iface"] not in names:
                            return self.send_json({"error": "No such network interface"}, 400)
                        n["iface"] = b["iface"]
                    if "timeout" in b:
                        n["timeout"] = max(0, min(60, int(b["timeout"])))
                    if "default" in b:
                        if b["default"] not in ("slate", "local"):
                            return self.send_json({"error": "Unknown choice"}, 400)
                        n["default"] = b["default"]
                    if "subnets" in b:
                        try:
                            n["subnets"] = clean_subnets(b["subnets"])
                        except ValueError as e:
                            return self.send_json({"error": str(e)}, 400)
                    save_state(s)
                r = refresh_netboot()
                if "subnets" in b:
                    audit(user, ip, "Network boot subnets: " + (", ".join(f"{x['cidr']}" + (f" ({x['name']})" if x["name"] else "")
                                                                         for x in n["subnets"]) or "this server's own subnet only"))
                else:
                    audit(user, ip, f"Network boot {'on' if n['enabled'] else 'off'}"
                          f" (interface {n.get('iface') or 'automatic'}, menu {n['timeout']} s, "
                          f"{'starts the PC' + chr(39) + 's own system' if n.get('default') == 'local' else 'starts Slate'})")
                return self.send_json({"ok": True, **(r or {})})
            if method == "GET" and path == "/api/releases":
                try:
                    rels = list_releases(s["settings"])
                except (urllib.error.URLError, OSError, ValueError) as e:
                    return self.send_json({"error": f"Couldn't reach GitHub: {getattr(e, 'reason', e)}"}, 502)
                have = {m["tag"] for m in local_images()}
                for r in rels:
                    r["have"] = r["tag"] in have
                return self.send_json({"releases": rels})
            if method == "POST" and path == "/api/images/download":
                return self.start_download(s, user, ip)
            if method == "POST" and path == "/api/images/cancel":
                tag = str(self.body_json().get("tag", ""))
                with lock:
                    if tag in jobs and jobs[tag]["state"] in ("checksum", "downloading"):
                        jobs[tag]["cancel"] = True
                    elif tag in jobs:
                        jobs.pop(tag)
                return self.send_json({"ok": True})
            if method == "POST" and path == "/api/images/upload":
                return self.upload(user, ip)
            if method == "POST" and path == "/api/images/default":
                tag = str(self.body_json().get("tag", ""))
                if not (IMAGES / tag / "meta.json").exists() or not TAG_RE.match(tag):
                    return self.send_json({"error": "No such image"}, 404)
                with lock:
                    s = load_state()
                    s["settings"]["default_image"] = tag
                    save_state(s)
                refresh_netboot()
                audit(user, ip, f"Set the default boot image to {tag}")
                return self.send_json({"ok": True})
            if method == "POST" and path == "/api/images/delete":
                tag = str(self.body_json().get("tag", ""))
                if not TAG_RE.match(tag) or not (IMAGES / tag).is_dir():
                    return self.send_json({"error": "No such image"}, 404)
                if tag == s["settings"]["default_image"]:
                    return self.send_json({"error": "That's the default image. Choose another default first."}, 409)
                shutil.rmtree(IMAGES / tag, ignore_errors=True)
                nb.remove(tag)
                audit(user, ip, f"Deleted image {tag}")
                return self.send_json({"ok": True})
            if method == "POST" and path == "/api/settings":
                return self.save_settings(user, ip)
            if method == "GET" and path == "/api/audit":
                return self.send_json({"entries": read_audit()})
            return self.send_json({"error": "Not found"}, 404)
        except (ValueError, KeyError) as e:
            return self.send_json({"error": f"Bad request: {e}"}, 400)

    # -------- handlers
    def login(self, ip):
        now = time.time()
        with lock:
            recent = [t for t in failures.get(ip, []) if now - t < 300]
            failures[ip] = recent
        if len(recent) >= 5:
            return self.send_json({"error": "Too many failed sign-ins. Wait 5 minutes and try again."}, 429)
        b = self.body_json()
        name, pw = str(b.get("user", "")), str(b.get("password", ""))
        s = load_state()
        u = s["users"].get(name)
        if not u or not check_pw(u, pw):
            with lock:
                failures[ip].append(now)
            audit(name or "?", ip, "Failed sign-in")
            time.sleep(0.5)
            return self.send_json({"error": "Wrong user name or password"}, 401)
        tok = secrets.token_urlsafe(32)
        with lock:
            sessions[tok] = {"user": name, "expires": now + SESSION_HOURS * 3600}
            failures.pop(ip, None)
        audit(name, ip, "Signed in")
        return self.send_json({"ok": True, "mustChange": u.get("must_change", False)},
                              headers={"Set-Cookie": f"ss={tok}; Path=/; Secure; HttpOnly; SameSite=Strict"})

    def change_password(self, user, ip):
        b = self.body_json()
        cur, new = str(b.get("current", "")), str(b.get("new", ""))
        with lock:
            s = load_state()
            u = s["users"][user]
            if not check_pw(u, cur):
                return self.send_json({"error": "The current password is wrong"}, 403)
            if len(new) < MIN_PASSWORD:
                return self.send_json({"error": f"Use at least {MIN_PASSWORD} characters"}, 400)
            if new == cur:
                return self.send_json({"error": "Choose a password different from the current one"}, 400)
            first = u.get("must_change", False)
            s["users"][user] = {**hash_pw(new), "must_change": False}
            save_state(s)
            # every other session of this user ends
            for t in [t for t, v in sessions.items() if v["user"] == user]:
                sessions.pop(t, None)
            tok = secrets.token_urlsafe(32)
            sessions[tok] = {"user": user, "expires": time.time() + SESSION_HOURS * 3600}
        if first:
            FIRST_PW.unlink(missing_ok=True)
            write_issue()                          # the one-time password leaves the console
        audit(user, ip, "Changed the password" + (" (first sign-in)" if first else ""))
        return self.send_json({"ok": True}, headers={"Set-Cookie": f"ss={tok}; Path=/; Secure; HttpOnly; SameSite=Strict"})

    def start_download(self, s, user, ip):
        tag = str(self.body_json().get("tag", ""))
        with lock:
            if tag in jobs and jobs[tag]["state"] not in ("failed",):
                return self.send_json({"error": "Already downloading"}, 409)
        try:
            rel = next((r for r in list_releases({**s["settings"], "channel": "all"}) if r["tag"] == tag), None)
        except (urllib.error.URLError, OSError, ValueError) as e:
            return self.send_json({"error": f"Couldn't reach GitHub: {getattr(e, 'reason', e)}"}, 502)
        if not rel:
            return self.send_json({"error": "That release has no slate.iso with SHA256SUMS"}, 404)
        free = shutil.disk_usage(DATA).free
        if free < rel["size"] * 1.1:
            return self.send_json({"error": f"Not enough disk space: needs {rel['size'] // 2**20} MB, {free // 2**20} MB free"}, 507)
        audit(user, ip, f"Started downloading image {tag}")
        threading.Thread(target=download_release, args=(rel, user, ip), daemon=True).start()
        return self.send_json({"ok": True})

    def upload(self, user, ip):
        """Raw ISO in the request body, for servers with no internet. X-Tag names it; an optional
        X-Sha256 (from the release's SHA256SUMS) is checked if given."""
        tag = self.headers.get("X-Tag", "").strip()
        want = (self.headers.get("X-Sha256") or "").strip().lower()
        n = int(self.headers.get("Content-Length") or 0)
        if not TAG_RE.match(tag):
            return self.send_json({"error": "Name: letters, digits, dots, dashes and underscores only"}, 400)
        if want and not re.fullmatch(r"[0-9a-f]{64}", want):
            return self.send_json({"error": "The SHA-256 should be 64 hex characters"}, 400)
        if n < 1 << 20:
            return self.send_json({"error": "That doesn't look like a Slate ISO"}, 400)
        if shutil.disk_usage(DATA).free < n * 1.1:
            return self.send_json({"error": "Not enough disk space"}, 507)
        IMAGES.mkdir(parents=True, exist_ok=True)
        tmp = IMAGES / f".{tag}.upload"
        h, left = hashlib.sha256(), n
        with lock:
            jobs[tag] = {"state": "uploading", "done": 0, "total": n, "error": None}
        try:
            with tmp.open("wb") as f:
                while left:
                    chunk = self.rfile.read(min(1 << 20, left))
                    if not chunk:
                        raise ValueError("The upload stopped early")
                    f.write(chunk)
                    h.update(chunk)
                    left -= len(chunk)
                    jobs[tag]["done"] = n - left
            with tmp.open("rb") as f:                      # ISO 9660 volume descriptor: "CD001" at 32769
                f.seek(32769)
                if f.read(5) != b"CD001":
                    raise ValueError("That file isn't an ISO image")
            got = h.hexdigest()
            if want and got != want:
                raise ValueError("Checksum mismatch: the file doesn't match the SHA-256 you entered. Nothing was kept.")
            finish_image(tag, tmp, got, n, "Uploaded", bool(want), user, ip)
            with lock:
                jobs.pop(tag, None)
            return self.send_json({"ok": True, "sha256": got, "verified": bool(want)})
        except ValueError as e:
            tmp.unlink(missing_ok=True)
            with lock:
                jobs.pop(tag, None)
            audit(user, ip, f"Upload of {tag} failed: {e}")
            return self.send_json({"error": str(e)}, 400)

    def send_message(self, user, ip):
        b = self.body_json()
        text = re.sub(r"[\x00-\x09\x0b-\x1f\x7f]", "", str(b.get("text") or ""))[:600].strip()   # keeps line breaks
        level = b.get("level")
        minutes = num(b.get("minutes"), 7 * 24 * 60)
        if not text:
            return self.send_json({"error": "Write a message first"}, 400)
        if len(text) > 500:
            return self.send_json({"error": "Keep the message under 500 characters"}, 400)
        if level not in LEVELS:
            return self.send_json({"error": "Unknown level"}, 400)
        now = time.time()
        m = {"id": secrets.token_hex(6), "text": text, "level": level, "created": now,
             "expires": now + minutes * 60 if minutes else None, "by": user, "ended": None}
        with lock:
            s = load_state()
            s["messages"] = (s.get("messages", []) + [m])[-50:]
            save_state(s)
        audit(user, ip, f"Sent {level} message ({f'{minutes} min' if minutes else 'until ended'}): {text[:80]}")
        return self.send_json({"ok": True, "message": m})

    def add_link(self, user, ip):
        b = self.body_json()
        title = clean(b.get("title"), 61)
        url = clean(b.get("url"), 501)
        u = urllib.parse.urlsplit(url)
        if not title or len(title) > 60:
            return self.send_json({"error": "Give the link a name of up to 60 characters"}, 400)
        if u.scheme not in ("http", "https") or not u.netloc or len(url) > 500:
            return self.send_json({"error": "The address must start with https:// (or http://)"}, 400)
        with lock:
            s = load_state()
            links = s.setdefault("links", [])
            if len(links) >= MAX_LINKS:
                return self.send_json({"error": f"Up to {MAX_LINKS} links. Remove one first."}, 400)
            links.append({"id": secrets.token_hex(6), "title": title, "url": url, "created": time.time(), "by": user})
            save_state(s)
        audit(user, ip, f"Added link: {title} ({url})")
        return self.send_json({"ok": True})

    def pc_tunnel(self):
        """A PC's end of a remote session: after the 101, raw RFB bytes from its wayvnc."""
        r = remote_by_token(self.headers.get("X-Remote-Id"), self.headers.get("X-Remote-Token"))
        if not r:
            return self.send_json({"error": "Unknown session"}, 404)
        with lock:
            if r["state"] not in ("asking", "connecting") or r.get("pc_sock"):
                return self.send_json({"error": "This session has ended"}, 410)
            r.update(pc_sock=self.connection, pc_rfile=self.rfile, state="connecting",
                     message="The PC is sharing its screen. Opening the viewer")
        self.close_connection = True
        self.wfile.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: slate-tunnel\r\nConnection: Upgrade\r\n\r\n")
        self.wfile.flush()
        self.connection.settimeout(None)
        r["pc_ready"].set()
        # The viewer's thread does the relaying; this one just holds the connection open.
        if not r["done"].wait(REMOTE_ANSWER + 60) and r["state"] == "connecting":
            remote_finish(r, "failed", "The viewer never connected.")
        r["done"].wait()

    def send_media(self, sha, meta):
        f = SIGN_DIR / f"{sha}.{meta['ext']}"
        try:
            fh = f.open("rb")
        except OSError:
            return self.send_json({"error": "Not found"}, 404)
        with fh:
            self.send_response(200)
            self.send_header("Content-Type", SIGN_TYPES.get(meta["ext"], "application/octet-stream"))
            self.send_header("Content-Length", str(f.stat().st_size))
            self.send_header("Cache-Control", "private, max-age=31536000, immutable")   # named by its hash
            self.end_headers()
            shutil.copyfileobj(fh, self.wfile, 1 << 20)

    def media_upload(self, user, ip):
        """A file for signage, sent as the raw request body; its name comes in X-Name (base64)."""
        try:
            n = int(self.headers.get("Content-Length") or 0)
            name = clean(base64.b64decode(self.headers.get("X-Name") or "").decode("utf-8", "replace"), 120).strip() or "file"
        except ValueError:
            return self.send_json({"error": "Bad upload"}, 400)
        if not 0 < n <= SIGN_MAX_BYTES:
            return self.send_json({"error": "Files can be up to 4 GB"}, 400)
        SIGN_DIR.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(SIGN_DIR).free - n < SIGN_KEEP_FREE:
            return self.send_json({"error": "There isn't enough free disk space on this server for that file"}, 400)
        h = hashlib.sha256()
        tmp = SIGN_DIR / f".up-{secrets.token_hex(6)}"
        head, left = b"", n
        try:
            with tmp.open("wb") as out:
                while left:
                    chunk = self.rfile.read(min(left, 1 << 20))
                    if not chunk:
                        raise OSError("upload cut short")
                    if len(head) < 16:
                        head += chunk[:16]
                    h.update(chunk)
                    out.write(chunk)
                    left -= len(chunk)
            ext = sniff_media(head) or sniff_deck(head, name)
            if not ext:
                raise ValueError("Use a JPEG, PNG, GIF or WebP image, an MP4 or WebM video, or a PowerPoint, OpenDocument or PDF slide deck")
            sha = h.hexdigest()
            tmp.replace(SIGN_DIR / f"{sha}.{ext}")
        except (OSError, ValueError) as e:
            tmp.unlink(missing_ok=True)
            self.close_connection = True
            return self.send_json({"error": str(e) if isinstance(e, ValueError) else "The upload didn't finish"}, 400)
        kind = "slides" if ext in DECK_TYPES else "video" if ext in ("mp4", "webm") else "image"
        meta = {"name": name, "type": kind, "ext": ext, "size": n, "added": time.time(),
                **({"state": "converting", "slides": [], "error": ""} if kind == "slides" else {})}
        with lock:
            s = load_state()
            sg = sign_state(s)
            new = sha not in sg["media"]
            if new:
                sg["media"][sha] = meta
                s["signage"] = sg
                save_state(s)
        if new:
            audit(user, ip, f"Added signage file {name} ({n / 2 ** 20:.1f} MB)")
            if kind == "slides":
                threading.Thread(target=convert_deck, args=(sha,), daemon=True).start()
        return self.send_json({"ok": True, "sha": sha, **sg["media"][sha]})

    def viewer_ws(self, rid):
        """The browser's end: noVNC over a WebSocket, joined to the PC's tunnel."""
        tok, sess = self.session()
        host = self.headers.get("Host") or ""
        if not sess or load_state()["users"].get(sess["user"], {}).get("must_change"):
            return self.send_error(401)
        if self.headers.get("Origin") != f"https://{host}":     # another site can't open this socket
            return self.send_error(403)
        with lock:
            r = remotes.get(rid)
        key = self.headers.get("Sec-WebSocket-Key") or ""
        if not r or r["state"] not in REMOTE_ACTIVE or r.get("ws_sock") or not re.fullmatch(r"[A-Za-z0-9+/=]{16,40}", key):
            return self.send_error(410)
        accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
        proto = (self.headers.get("Sec-WebSocket-Protocol") or "").split(",")[0].strip()
        self.close_connection = True
        self.wfile.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                          f"Sec-WebSocket-Accept: {accept}\r\n"
                          + (f"Sec-WebSocket-Protocol: {proto}\r\n" if re.fullmatch(r"[A-Za-z0-9.-]{1,32}", proto) else "")
                          + "\r\n").encode())
        self.wfile.flush()
        self.connection.settimeout(None)
        r["ws_sock"] = self.connection
        wlock = threading.Lock()

        def send(data, op=0x2):
            with wlock:
                self.connection.sendall(ws_frame(data, op))

        # Wait for the PC to come through (it may still be asking the person)
        while not r["pc_ready"].wait(1):
            if r["state"] not in REMOTE_ACTIVE:
                try:
                    send((1000).to_bytes(2, "big") + r["message"].encode()[:120], 0x8)
                except OSError:
                    pass
                return
        with lock:
            if r["state"] not in REMOTE_ACTIVE:
                return
            r.update(state="live", started=time.time(), message="Connected")
        audit(r["by"], r["admin_ip"], f"Remote {'control' if r['control'] else 'view'} of {r['host']} started")

        def pc_to_browser():
            how, side = "The PC closed the connection.", "PC"
            try:
                while True:
                    side = "PC"
                    data = r["pc_rfile"].read1(65536)
                    if not data:
                        break
                    side = "viewer"
                    send(data)
            except (OSError, ValueError) as e:
                if r["state"] == "live":       # which side failed, and how, for the log
                    how = (f"The connection to the PC failed ({e.__class__.__name__}: {e})." if side == "PC" else
                           f"Sending the screen to the viewer failed ({e.__class__.__name__}: {e}).")
            if r["state"] == "live":
                try:
                    send((1000).to_bytes(2, "big") + b"The PC ended the session", 0x8)
                except OSError:
                    pass
            remote_finish(r, "ended", how)

        threading.Thread(target=pc_to_browser, daemon=True).start()
        try:
            while r["state"] == "live":
                msg = ws_read(self.rfile)
                if msg is None or msg[0] == 0x8:
                    break
                if msg[0] == 0x9:
                    send(msg[1], 0xA)
                elif msg[0] in (0x0, 0x2) and msg[1]:
                    r["pc_sock"].sendall(msg[1])
        except (OSError, ValueError):
            pass
        remote_finish(r, "ended", "The viewer was closed.")

    def save_settings(self, user, ip):
        b = self.body_json()
        with lock:
            s = load_state()
            st = s["settings"]
            if "channel" in b:
                if b["channel"] not in ("stable", "monthly", "all"):
                    return self.send_json({"error": "Unknown channel"}, 400)
                st["channel"] = b["channel"]
            if "keep" in b:
                st["keep"] = max(1, min(10, int(b["keep"])))
            if "repo" in b:
                if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", str(b["repo"])):
                    return self.send_json({"error": "Repository should look like owner/name"}, 400)
                st["repo"] = b["repo"]
            if "sessions" in b:
                p = b["sessions"] if isinstance(b["sessions"], dict) else {}
                idle = p.get("idle")
                idle = None if idle in (None, "", "pc") else int(idle)
                mx = int(p.get("max") or 0)
                if idle not in IDLE_CHOICES or mx not in MAX_CHOICES:
                    return self.send_json({"error": "Pick one of the listed times"}, 400)
                if idle is not None and mx and idle >= mx:
                    return self.send_json({"error": "The idle wipe should be shorter than the longest session"}, 400)
                st["sessions"] = {"idle": idle, "max": mx, "locked": bool(p.get("locked")) and idle is not None}
            save_state(s)
            prune(st)
        if "sessions" in b:
            p = st["sessions"]
            span = lambda v: "off" if not v else f"{v // 3600} h" if v % 3600 == 0 else f"{v // 60} min"
            audit(user, ip, "Session rules for Slate PCs: idle wipe " + ("set on each PC" if p["idle"] is None else span(p["idle"]))
                  + (" (locked)" if p["locked"] else "") + ", longest session " + ("no limit" if not p["max"] else span(p["max"])))
        if any(k in b for k in ("channel", "keep", "repo")):
            audit(user, ip, "Changed settings: " + ", ".join(f"{k}={b[k]}" for k in ("channel", "keep", "repo") if k in b))
        return self.send_json({"ok": True, "settings": st})


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 64

    def handle_error(self, request, client_address):
        # TLS handshakes from port scanners and plain-HTTP visitors aren't worth a traceback
        exc = sys.exc_info()[1]
        if isinstance(exc, (ssl.SSLError, ConnectionError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def main():
    DATA.mkdir(parents=True, exist_ok=True)
    os.chmod(DATA, 0o700)
    IMAGES.mkdir(exist_ok=True)
    UPDATE_DIR.mkdir(exist_ok=True)
    for p in IMAGES.glob(".*.part"):                  # half-finished downloads from before a restart
        p.unlink(missing_ok=True)
    for p in IMAGES.glob(".*.upload"):
        p.unlink(missing_ok=True)
    ensure_cert()
    first_run()
    global nb
    load_pcs()
    threading.Thread(target=pcs_saver, daemon=True).start()
    threading.Thread(target=net_watch, daemon=True).start()
    # decks whose conversion was cut short by a restart
    for k, m in sign_state(load_state())["media"].items():
        if m.get("type") == "slides" and m.get("state") == "converting":
            threading.Thread(target=convert_deck, args=(k,), daemon=True).start()
    nb = Netboot(BOOT, BOOT_HTTP_PORT, audit)
    nb.api_port, nb.pin = PORT, cert_pin()
    refresh_netboot()
    threading.Thread(target=update_checker, daemon=True).start()
    try:
        nb.start_http()
        print(f"Boot files on http://0.0.0.0:{BOOT_HTTP_PORT}/ (from {BOOT})", flush=True)
    except OSError as e:
        print(f"Couldn't start the boot-file web server on port {BOOT_HTTP_PORT}: {e}", flush=True)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(CERT, KEY)
    httpd = Server(("0.0.0.0", PORT), Handler)
    # Handshake in each request's own thread, so one slow client can't stall accept()
    httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True, do_handshake_on_connect=False)
    print(f"Slate Server {VERSION} on https://0.0.0.0:{PORT}/ (data in {DATA})", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
