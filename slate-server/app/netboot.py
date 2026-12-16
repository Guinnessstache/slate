"""Network boot for Slate Server: boot files, boot menus, the boot-file web server and the
dnsmasq (proxy DHCP + TFTP) configuration.

How a PC boots:
  1. Its firmware asks for an address. Your normal DHCP server answers with one; dnsmasq here runs
     in proxy mode and only adds "boot from this server" (it never hands out addresses).
  2. UEFI PCs fetch Debian's signed shim + GRUB over TFTP (works with Secure Boot); legacy BIOS PCs
     fetch pxelinux. Both menus are written by this module.
  3. The boot loader fetches Slate's kernel and initrd (TFTP), and Slate's live-boot downloads the
     system image into RAM over HTTP (fetch=), so the PC keeps working if the server goes away.
"""
import ipaddress
import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import http.server
from pathlib import Path

BOOT_FILES = ("vmlinuz", "initrd.img", "filesystem.squashfs")
# Where Debian's signed network GRUB may look for its menu (its built-in prefix varies by build);
# the same menu is written to each.
GRUB_CFG_PATHS = ("grub/grub.cfg", "debian-installer/amd64/grub/grub.cfg", "boot/grub/grub.cfg", "grub.cfg")
DEFAULT_ARGS = ("boot=live components quiet splash loglevel=3 noroot username=slate hostname=slate "
                "locales=en_US.UTF-8 keyboard-layouts=us timezone=America/New_York")


class Netboot:
    def __init__(self, boot_dir, http_port=80, audit=None):
        self.boot = Path(boot_dir)
        self.http_port = http_port
        self.api_port = 443       # the HTTPS port Slate PCs check in on (slate.server=)
        self.pin = None           # SHA-256 of the server's certificate (slate.pin=), so PCs only trust this server
        self.audit = audit or (lambda *a: None)
        self.lock = threading.RLock()
        self.prep = {}            # tag -> {"state", "error"} while extracting boot files
        self.active = {}          # transfer id -> {"ip", "file", "sent", "total", "started"}
        self.recent = []          # [{"ip", "tag", "t", "done"}] newest last, capped
        self._next = 0
        self.boot.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------ boot files from an ISO
    def image_dir(self, tag):
        return self.boot / "images" / tag

    def ready(self, tag):
        d = self.image_dir(tag)
        return all((d / f).exists() for f in BOOT_FILES) and (d / "boot.json").exists()

    def prepare(self, tag, iso, on_done=None):
        """Copy kernel, initrd and system image out of the ISO (background, ~1.3 GB)."""
        with self.lock:
            if self.ready(tag) or self.prep.get(tag, {}).get("state") == "working":
                return
            self.prep[tag] = {"state": "working", "error": None}

        def work():
            d = self.image_dir(tag)
            tmp = d.with_name(f".{tag}.tmp")
            try:
                shutil.rmtree(tmp, ignore_errors=True)
                tmp.mkdir(parents=True)
                args = ["xorriso", "-osirrox", "on", "-indev", str(iso)]
                for f in BOOT_FILES:
                    args += ["-extract", f"/live/{f}", str(tmp / f)]
                r = subprocess.run(args, capture_output=True, text=True, timeout=1800)
                if r.returncode != 0 or not all((tmp / f).exists() for f in BOOT_FILES):
                    raise RuntimeError("This ISO doesn't have Slate's /live boot files"
                                       + (f" ({r.stderr.strip().splitlines()[-1]})" if r.stderr.strip() else ""))
                cmd = self._iso_boot_args(iso)
                (tmp / "boot.json").write_text(json.dumps({"tag": tag, "args": cmd}, indent=2))
                for f in tmp.iterdir():
                    f.chmod(0o644)
                tmp.chmod(0o755)
                shutil.rmtree(d, ignore_errors=True)
                tmp.rename(d)
                with self.lock:
                    self.prep.pop(tag, None)
                if on_done:
                    on_done(tag)
            except Exception as e:  # noqa: BLE001
                shutil.rmtree(tmp, ignore_errors=True)
                with self.lock:
                    self.prep[tag] = {"state": "failed", "error": str(e)}
                self.audit("system", "-", f"Preparing {tag} for network boot failed: {e}")
        threading.Thread(target=work, daemon=True).start()

    @staticmethod
    def _iso_boot_args(iso):
        """Slate's own kernel options from the ISO's BIOS menu (first 'append'), else defaults."""
        import tempfile
        try:
            with tempfile.TemporaryDirectory() as td:
                out = Path(td) / "live.cfg"
                subprocess.run(["xorriso", "-osirrox", "on", "-indev", str(iso), "-extract",
                                "/isolinux/live.cfg", str(out)], capture_output=True, text=True, timeout=60)
                text = out.read_text(errors="replace") if out.exists() else ""
            for line in text.splitlines():
                line = line.strip()
                if line.startswith("append ") and "boot=live" in line and "memtest" not in line:
                    return re.sub(r"\s+", " ", line[len("append "):]).strip()
        except (OSError, subprocess.SubprocessError):
            pass
        return DEFAULT_ARGS

    def remove(self, tag):
        shutil.rmtree(self.image_dir(tag), ignore_errors=True)

    # ------------------------------------------------------------ network
    @staticmethod
    def interfaces():
        """IPv4 interfaces that could serve PCs: [{"name", "ip", "prefix", "network", "netmask"}]."""
        out = []
        try:
            r = subprocess.run(["ip", "-j", "-4", "addr"], capture_output=True, text=True, timeout=5)
            for i in json.loads(r.stdout or "[]"):
                if i.get("ifname") == "lo" or "LOOPBACK" in i.get("flags", []):
                    continue
                for a in i.get("addr_info", []):
                    net = ipaddress.ip_interface(f"{a['local']}/{a['prefixlen']}").network
                    out.append({"name": i["ifname"], "ip": a["local"], "prefix": a["prefixlen"],
                                "network": str(net.network_address), "netmask": str(net.netmask)})
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            pass
        return out

    def pick_interface(self, wanted):
        ifs = self.interfaces()
        for i in ifs:
            if i["name"] == wanted:
                return i
        return ifs[0] if ifs else None

    # ------------------------------------------------------------ menus + dnsmasq
    def write_config(self, settings, default_tag):
        """Write the boot menus and dnsmasq.conf from the current settings. dnsmasq is restarted by
        a systemd path unit when dnsmasq.conf changes, so only rewrite it when it differs."""
        nb = settings.get("netboot", {})
        iface = self.pick_interface(nb.get("iface"))
        on = bool(nb.get("enabled")) and iface is not None and default_tag and self.ready(default_tag)
        ip = iface["ip"] if iface else "0.0.0.0"
        timeout = max(0, min(60, int(nb.get("timeout", 5))))
        local_first = nb.get("default") == "local"     # "normal day": PCs go on to their own disk

        if default_tag and self.ready(default_tag):
            args = json.loads((self.image_dir(default_tag) / "boot.json").read_text())["args"]
            base = f"/images/{default_tag}"
            # fetch= makes live-boot download the system image into RAM over HTTP
            kargs = f"{args} fetch=http://{ip}{':' + str(self.http_port) if self.http_port != 80 else ''}{base}/filesystem.squashfs slate.server=https://{ip}{':' + str(self.api_port) if self.api_port != 443 else ''}" + (f" slate.pin={self.pin}" if self.pin else "")
            grub = (f"# Written by Slate Server. Changes here are overwritten.\nset default={1 if local_first else 0}\nset timeout={timeout}\n"
                    f"menuentry \"Slate {default_tag}\" {{\n"
                    f"    echo 'Loading Slate {default_tag} from {ip}...'\n"
                    # HTTP is far faster than TFTP for the ~120 MB initrd; fall back to
                    # TFTP if this GRUB build can't do HTTP.
                    f"    insmod http\n"
                    f"    set h=(http,{ip}{':' + str(self.http_port) if self.http_port != 80 else ''})\n"
                    f"    if linux $h{base}/vmlinuz {kargs}; then\n"
                    f"        echo 'Loading the initial RAM disk (about 120 MB)...'\n"
                    f"        initrd $h{base}/initrd.img\n"
                    f"    else\n"
                    f"        echo 'Loading over TFTP (slower)...'\n"
                    f"        linux {base}/vmlinuz {kargs}\n"
                    f"        initrd {base}/initrd.img\n"
                    f"    fi\n}}\n"
                    f"menuentry \"Boot from this PC's own disk\" {{\n    exit 1\n}}\n")
            pxe = (f"# Written by Slate Server. Changes here are overwritten.\nDEFAULT {'local' if local_first else 'slate'}\nPROMPT 0\n"
                   f"TIMEOUT {timeout * 10}\nLABEL slate\n  KERNEL {base.lstrip('/')}/vmlinuz\n"
                   f"  INITRD {base.lstrip('/')}/initrd.img\n  APPEND {kargs}\nLABEL local\n  LOCALBOOT 0\n")
        else:
            grub = "# Slate Server: no image is ready for network boot yet\necho 'No Slate image is ready on the server yet.'\nsleep 10\nexit 1\n"
            pxe = "DEFAULT local\nLABEL local\n  LOCALBOOT 0\n"
        for rel in GRUB_CFG_PATHS:
            self._write(self.boot / rel, grub)
        self._write(self.boot / "pxelinux.cfg" / "default", pxe)
        self._write(self.boot / "config.json", json.dumps({"server": f"http://{ip}"}, indent=2) + "\n")

        if on:
            conf = (f"# Written by Slate Server. Changes here are overwritten.\n"
                    f"# Proxy DHCP: the network's own DHCP server keeps handing out addresses;\n"
                    f"# this only tells PCs that ask for a network boot where to boot from.\n"
                    f"port=0\nlog-dhcp\nleasefile-ro\ninterface={iface['name']}\nbind-dynamic\n"
                    f"dhcp-range={iface['network']},proxy,{iface['netmask']}\n"
                    # Other subnets (VLANs) whose routers relay DHCP to this server (ip helper-address):
                    # dnsmasq answers the relayed requests the same way.
                    + "".join(f"# {re.sub(r'[^ -~]', '', str(sub.get('name') or 'subnet'))[:40]}\ndhcp-range={net.network_address},proxy,{net.netmask}\n"
                              for sub in nb.get("subnets") or [] for net in [ipaddress.ip_network(sub["cidr"])])
                    + f"pxe-prompt=\"Slate Server\",0\n"
                    f"pxe-service=x86PC,\"Slate (BIOS)\",pxelinux\n"
                    f"pxe-service=BC_EFI,\"Slate (UEFI)\",bootx64.efi\n"
                    f"pxe-service=X86-64_EFI,\"Slate (UEFI)\",bootx64.efi\n"
                    f"enable-tftp\ntftp-root={self.boot}\ntftp-max=500\ntftp-no-fail\n")
        else:
            conf = "# Written by Slate Server: network boot is off.\nport=0\n"
        changed = self._write(self.boot / "dnsmasq.conf", conf, atomic=False)
        return {"on": on, "ip": ip, "changed": changed}

    @staticmethod
    def _write(path, text, atomic=True):
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            if path.read_text() == text:
                return False
        except FileNotFoundError:
            pass
        if atomic:
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(text)
            tmp.chmod(0o644)
            tmp.replace(path)
        else:
            with open(path, "w") as f:        # in place, so the systemd path unit sees the change
                f.write(text)
            path.chmod(0o644)
        return True

    @staticmethod
    def dnsmasq_state():
        try:
            r = subprocess.run(["systemctl", "is-active", "slate-dnsmasq.service"],
                               capture_output=True, text=True, timeout=5)
            return r.stdout.strip() or "unknown"
        except (OSError, subprocess.SubprocessError):
            return "unknown"

    @staticmethod
    def dnsmasq_log(lines=60):
        try:
            r = subprocess.run(["journalctl", "-u", "slate-dnsmasq.service", "-n", str(lines), "--no-pager",
                                "-o", "short-iso"], capture_output=True, text=True, timeout=10)
            return r.stdout.strip().splitlines() or ["(nothing logged yet)"]
        except (OSError, subprocess.SubprocessError):
            return ["(the log isn't available)"]

    # ------------------------------------------------------------ status
    def status(self):
        with self.lock:
            active = [dict(v) for v in self.active.values()]
            recent = list(self.recent[-50:])[::-1]
        return {"prep": dict(self.prep), "active": active, "recent": recent,
                "dnsmasq": self.dnsmasq_state(), "interfaces": self.interfaces(), "http_port": self.http_port}

    # ------------------------------------------------------------ boot-file web server
    def start_http(self):
        nb = self

        class H(http.server.BaseHTTPRequestHandler):
            server_version = "SlateServer"
            sys_version = ""
            timeout = 120

            def log_message(self, *a):
                pass

            def do_HEAD(self):
                self.serve(head=True)

            def do_GET(self):
                self.serve(head=False)

            def serve(self, head):
                path = self.path.split("?", 1)[0]
                if path in ("/", ""):
                    host = (self.headers.get("Host") or "").split(":")[0] or "this-server"
                    self.send_response(302)
                    self.send_header("Location", f"https://{host}/")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                m = re.fullmatch(r"/images/([A-Za-z0-9._-]{1,64})/(vmlinuz|initrd\.img|filesystem\.squashfs)", path)
                if m:
                    f = nb.image_dir(m.group(1)) / m.group(2)
                elif path == "/config.json":
                    f = nb.boot / "config.json"
                else:
                    return self.send_error(404)
                if not f.is_file():
                    return self.send_error(404)
                size = f.stat().st_size
                start, end = 0, size - 1
                rng = self.headers.get("Range")
                if rng:
                    mm = re.fullmatch(r"bytes=(\d*)-(\d*)", rng.strip())
                    if not mm or (not mm.group(1) and not mm.group(2)):
                        return self.send_error(416)
                    if mm.group(1):
                        start = int(mm.group(1))
                        end = int(mm.group(2)) if mm.group(2) else size - 1
                    else:
                        start = max(0, size - int(mm.group(2)))
                    if start > end or start >= size:
                        return self.send_error(416)
                    end = min(end, size - 1)
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                else:
                    self.send_response(200)
                length = end - start + 1
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(length))
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                if head:
                    return
                big = m and m.group(2) == "filesystem.squashfs"
                tid = nb._track_start(self.client_address[0], m.group(1) if m else "", f.name, length) if big else None
                sent = 0
                try:
                    with open(f, "rb") as fh:
                        # socket.sendfile (not os.sendfile): the handler's timeout makes the
                        # socket non-blocking, and socket.sendfile waits out a full send
                        # buffer instead of failing with EAGAIN partway through.
                        while sent < length:
                            n = self.connection.sendfile(fh, start + sent, min(8 << 20, length - sent))
                            if not n:
                                break
                            sent += n
                            if tid is not None:
                                nb._track(tid, sent)
                except (OSError, ValueError):
                    pass
                finally:
                    if tid is not None:
                        nb._track_end(tid, sent >= length)

        class S(http.server.ThreadingHTTPServer):
            daemon_threads = True
            request_queue_size = 256
            allow_reuse_address = True

            def handle_error(self, request, client_address):
                pass

        srv = S(("0.0.0.0", self.http_port), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv

    def _track_start(self, ip, tag, name, total):
        with self.lock:
            self._next += 1
            self.active[self._next] = {"ip": ip, "tag": tag, "file": name, "sent": 0, "total": total,
                                       "started": int(time.time())}
            return self._next

    def _track(self, tid, sent):
        with self.lock:
            if tid in self.active:
                self.active[tid]["sent"] = sent

    def _track_end(self, tid, ok):
        with self.lock:
            a = self.active.pop(tid, None)
            if a:
                self.recent.append({"ip": a["ip"], "tag": a["tag"], "t": int(time.time()), "done": ok,
                                    "seconds": int(time.time()) - a["started"]})
                del self.recent[:-200]
