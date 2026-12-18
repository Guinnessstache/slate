#!/usr/bin/env python3
"""Change Slate Server's own network address. Run as root by slate-server-net.service.

The dashboard runs unprivileged and can only ask: it writes DATA/net/request (JSON). This script
checks every value again (the request is not trusted), backs up the current settings, writes the new
settings for that one interface into /etc/network/interfaces (ifupdown, Debian's default), and
restarts the interface. Then it waits for the change to be confirmed: the dashboard writes
DATA/net/confirm after someone signs in at the new address and clicks Keep. Without that within the
time limit (or with "revert"), the old settings are put back. Progress goes to DATA/net/status.json.
"""
import ipaddress
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

DATA = Path(os.environ.get("SLATE_SERVER_DATA", "/var/lib/slate-server"))
NET = DATA / "net"
REQ, STATUS, CONFIRM = NET / "request", NET / "status.json", NET / "confirm"
IFACES = Path(os.environ.get("SLATE_NET_INTERFACES", "/etc/network/interfaces"))
RESOLV = Path(os.environ.get("SLATE_NET_RESOLV", "/etc/resolv.conf"))
WAIT = int(os.environ.get("SLATE_NET_WAIT", "300"))          # seconds to confirm before going back
DRY = os.environ.get("SLATE_NET_DRY") == "1"                    # tests: don't touch the real network
MARK = "# Set from the Slate Server dashboard"
STANZA_START = re.compile(r"^(iface|auto|allow-\S+|mapping|source|source-directory|rename)\b")


def status(**kw):
    tmp = STATUS.with_suffix(".tmp")
    tmp.write_text(json.dumps({**kw, "updated": time.time()}))
    os.chmod(tmp, 0o644)
    tmp.replace(STATUS)


def sh(*cmd, timeout=60):
    if DRY:
        print("would run:", " ".join(cmd))
        return 0
    try:
        return subprocess.run(cmd, capture_output=True, timeout=timeout).returncode
    except (OSError, subprocess.SubprocessError):
        return 1


def check(req):
    """The request, cleaned, or ValueError with a plain reason."""
    iface = str(req.get("iface") or "")
    if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,15}", iface) or iface == "lo" or not (Path("/sys/class/net") / iface).exists() and not DRY:
        raise ValueError(f"there's no network port called {iface}")
    mode = req.get("mode")
    if mode == "dhcp":
        return {"iface": iface, "mode": "dhcp"}
    if mode != "static":
        raise ValueError("choose DHCP or a fixed address")
    try:
        net = ipaddress.ip_interface(f"{req.get('address')}/{int(req.get('prefix'))}")
        gw = ipaddress.ip_address(str(req.get("gateway")))
        dns = [ipaddress.ip_address(str(x)) for x in (req.get("dns") or [])][:3]
    except (ValueError, TypeError):
        raise ValueError("an address, prefix, gateway or DNS server isn't valid")
    if net.version != 4 or gw.version != 4 or any(d.version != 4 for d in dns) or not 8 <= net.network.prefixlen <= 30:
        raise ValueError("use IPv4, with a prefix between /8 and /30")
    if net.ip in (net.network.network_address, net.network.broadcast_address) or net.ip.is_loopback or net.ip.is_multicast:
        raise ValueError(f"{net.ip} can't be a server's address on {net.network}")
    if gw not in net.network or gw == net.ip:
        raise ValueError(f"the gateway {gw} isn't on {net.network}")
    return {"iface": iface, "mode": "static", "address": str(net.ip), "prefix": net.network.prefixlen,
            "gateway": str(gw), "dns": [str(d) for d in dns] or [str(gw)]}


def stanza(n):
    if n["mode"] == "dhcp":
        return f"iface {n['iface']} inet dhcp\n"
    s = f"iface {n['iface']} inet static\n    address {n['address']}/{n['prefix']}\n    gateway {n['gateway']}\n"
    if n["dns"]:
        s += f"    dns-nameservers {' '.join(n['dns'])}\n"
    return s


def rewrite(text, n):
    """The interfaces file with this interface's 'iface' section replaced; everything else kept."""
    out, skip, found = [], False, False
    for line in text.splitlines(keepends=True):
        if line.strip() == MARK:                     # our own note goes with the section it described
            continue
        if line.lstrip().startswith("#"):            # keep every other comment
            out.append(line)
            continue
        if STANZA_START.match(line):
            skip = bool(re.match(rf"^iface\s+{re.escape(n['iface'])}\s+inet\b", line))
            if skip and not found:
                found = True
                out.append(MARK + "\n" + stanza(n))
        if not skip:
            out.append(line)
    if not found:
        if not re.search(rf"^(auto|allow-hotplug)\s+.*\b{re.escape(n['iface'])}\b", text, re.M):
            out.append(f"\nallow-hotplug {n['iface']}\n")
        out.append("\n# Set from the Slate Server dashboard\n" + stanza(n))
    return "".join(out)


def stanza_text(text, iface):
    """The lines of `iface`'s own stanza in an interfaces file."""
    out, on = [], False
    for line in text.splitlines():
        if STANZA_START.match(line):
            on = bool(re.match(rf"iface\s+{re.escape(iface)}\s", line))
        if on:
            out.append(line)
    return "\n".join(out)


def stop_dhcp(iface):
    """Make sure no DHCP client is still looking after this port. Otherwise it keeps renewing the old
    lease and puts that address back next to the new one."""
    if shutil.which("dhcpcd"):
        sh("dhcpcd", "--release", iface, timeout=20)
    if shutil.which("dhclient"):
        sh("dhclient", "-r", "-pf", f"/run/dhclient.{iface}.pid", iface, timeout=20)
    sh("pkill", "-f", rf"(dhclient|dhcpcd)\b.*\b{iface}\b", timeout=10)


def restart(iface, running):
    """Take the port down using the settings it is running now (`running`, the interfaces file's text
    before this change), so ifdown stops what ifup started: for DHCP, that's the DHCP client.
    Then bring it up with the file as it is now."""
    active = NET / "active-interfaces"
    active.write_text(running)
    sh("ifdown", "--force", "-i", str(active), iface, timeout=60)
    active.unlink(missing_ok=True)
    stop_dhcp(iface)
    sh("ip", "addr", "flush", "dev", iface, timeout=10)
    return sh("ifup", "-i", str(IFACES), iface, timeout=120) == 0


def in_use(addr):
    """Something else already answers on this address (asked before it's ours)."""
    if DRY or os.environ.get("SLATE_NET_SKIP_PING") == "1" or not shutil.which("ping"):
        return False                                  # install.sh adds iputils-ping; without it, no check
    try:                                              # already ours (changing DNS or the gateway only):
        mine = subprocess.run(["ip", "-4", "-o", "addr", "show"], capture_output=True, text=True, timeout=10).stdout
        if re.search(rf"\sinet {re.escape(addr)}/", mine):   # it would answer its own ping
            return False
    except (OSError, subprocess.SubprocessError):
        pass
    return sh("ping", "-c", "2", "-W", "1", addr, timeout=10) == 0


def at_boot():
    """Run early at startup (slate-server-net-boot.service), before the network comes up. If the server
    went down while a change was still waiting for Keep, that change was never confirmed: put the old
    settings back so the server comes up where it was."""
    try:
        st = json.loads(STATUS.read_text())
    except (OSError, ValueError):
        return 0
    if st.get("state") not in ("applying", "waiting") or not (NET / "interfaces.bak").is_file():
        return 0
    IFACES.write_text((NET / "interfaces.bak").read_text())
    if (NET / "resolv.bak").is_file() and RESOLV.is_file() and not RESOLV.is_symlink():
        RESOLV.write_text((NET / "resolv.bak").read_text())
    REQ.unlink(missing_ok=True)
    CONFIRM.unlink(missing_ok=True)
    status(id=st.get("id"), state="reverted", new=st.get("new") or {}, at_boot=True,
           message="Went back to the previous network settings: the server restarted before the new address was confirmed.")
    return 0


def main():
    if "--boot" in sys.argv[1:]:
        return at_boot()
    if not REQ.exists():
        return 0
    try:
        req = json.loads(REQ.read_text()[:4096])
    except (OSError, ValueError):
        req = {}
    REQ.unlink(missing_ok=True)
    CONFIRM.unlink(missing_ok=True)
    rid = re.sub(r"[^0-9a-f]", "", str(req.get("id") or ""))[:16]
    try:
        new = check(req)
    except ValueError as e:
        status(id=rid, state="failed", message=f"Nothing changed: {e}.")
        return 0
    if not IFACES.exists() or (not DRY and not shutil.which("ifup")):
        status(id=rid, state="failed", message="Nothing changed: this server's network isn't set up with ifupdown "
               "(/etc/network/interfaces), so it can't be changed from the dashboard.")
        return 0
    if new["mode"] == "static" and in_use(new["address"]):
        status(id=rid, state="failed", message=f"Nothing changed: another device already answers on {new['address']}.")
        return 0

    old_ifaces = IFACES.read_text()
    old_resolv = RESOLV.read_text() if RESOLV.is_file() and not RESOLV.is_symlink() else None
    (NET / "interfaces.bak").write_text(old_ifaces)
    (NET / "resolv.bak").unlink(missing_ok=True)
    if old_resolv is not None:
        (NET / "resolv.bak").write_text(old_resolv)
    status(id=rid, state="applying", new=new, message="Applying the new network settings…")
    IFACES.write_text(rewrite(old_ifaces, new))
    ok = restart(new["iface"], old_ifaces)
    # DNS after the restart: stopping a DHCP client makes it put back the resolv.conf it found, which
    # would undo anything written before. (For DHCP, the client that ifup started writes it.)
    if new["mode"] == "static" and old_resolv is not None:
        RESOLV.write_text("# Set from the Slate Server dashboard\n" + "".join(f"nameserver {d}\n" for d in new["dns"]))

    deadline = time.time() + WAIT
    status(id=rid, state="waiting", new=new, deadline=deadline, applied=ok,
           message="Waiting for someone to sign in at the new address and click Keep.")
    answer = None
    while time.time() < deadline:
        if CONFIRM.exists():
            answer = CONFIRM.read_text().strip()
            if answer.startswith(rid):
                break
            answer = None
        time.sleep(1)
    CONFIRM.unlink(missing_ok=True)
    if answer == f"{rid} keep":
        status(id=rid, state="kept", new=new, message="The new network settings are kept.")
        return 0
    # not confirmed (or "Go back"): the old settings return
    tried = IFACES.read_text()
    IFACES.write_text(old_ifaces)
    restart(new["iface"], tried)
    if old_resolv is not None and "inet dhcp" not in stanza_text(old_ifaces, new["iface"]):
        RESOLV.write_text(old_resolv)          # back to a fixed address: its DNS too
    status(id=rid, state="reverted", new=new,
           message="Went back to the previous network settings" + (" as asked." if answer == f"{rid} revert" else
                                                                  ": nobody confirmed the new address in time."))
    return 0


if __name__ == "__main__":
    sys.exit(main())
