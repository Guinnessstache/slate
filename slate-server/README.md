# Slate Server (step 1 of 5)

The management server for network-booting PCs into Slate during an emergency. It runs on a small
Debian 13 machine or VM on the same network as the PCs, and you manage it from a browser.

**Built so far (step 1):** the web UI over HTTPS, sign-in with a forced password change, pulling
Slate images from GitHub with a SHA-256 check, uploading an ISO for servers with no internet,
choosing the default boot image, and an activity log.
**Not yet:** network boot itself (step 2), the client list, broadcast messages and incident links
(step 3), remote assist (step 4), Wake-on-LAN, backup and self-update (step 5). The full design is on
the project's plan board.

## Install

On a fresh **Debian 13** machine or VM (2 CPUs, 2 GB RAM and 20 GB of disk are plenty):

```
sudo apt install git
git clone https://github.com/Guinnessstache/slate.git
cd slate/slate-server
sudo bash install.sh
```

The installer prints, and shows on the server's own screen above the login prompt:

```
Slate Server 0.1.0
  Manage it from a browser: https://10.1.2.40/
  First sign-in: user  admin   password  3fa1-09bc-77d2-e410
  (you'll be asked to choose a new password right away)
```

Open that address, accept the certificate warning (the server makes its own certificate on first
boot), sign in, and choose your own password. The one-time password then stops working and
disappears from the screen. Running `install.sh` again updates the app and keeps settings and images.

**For network boot later**, the server must be directly on the PCs' network: a physical machine, or
a VM with a bridged (external) network adapter in Hyper-V, VMware, VirtualBox or Proxmox. WSL,
Docker Desktop and VMs behind NAT can't do PXE.

### Just trying the UI

No install needed. **From Windows PowerShell**, using WSL Debian (adjust the path to where your copy
of the repo is):

```powershell
wsl -d Debian -u root -- bash -c "apt-get install -y -qq python3 openssl >/dev/null; cd /mnt/c/Users/$env:USERNAME/Documents/GitHub/slate/slate-server/app && SLATE_SERVER_DATA=/root/ssdata SLATE_SERVER_PORT=8443 SLATE_SERVER_ISSUE=/tmp/ss-issue python3 server.py"
```

**From a Linux shell** (any Python 3.10+):

```
cd slate-server/app
SLATE_SERVER_DATA=~/slate-server-data SLATE_SERVER_PORT=8443 SLATE_SERVER_ISSUE=/tmp/slate-issue python3 server.py
```

Then open `https://localhost:8443/` and click past the certificate warning. The one-time password is
printed in the terminal. Ctrl+C stops it; settings and images are kept for next time.

## Using it

| Page | What it does |
|---|---|
| **Overview** | Address, version, disk space, and which image PCs will boot |
| **Images** | Slate releases from GitHub (Stable, Monthly or both). **Download** fetches `SHA256SUMS` first, then the ISO, and keeps it only if the SHA-256 matches. **Upload an ISO** for a server with no internet; paste the SHA-256 to have it checked. **Make default** picks what PCs boot |
| **Settings** | Release channel, how many images to keep (the default is never deleted), the GitHub repository, and your password |
| **Activity** | Every sign-in, failed sign-in and change, with time and IP address |

## How it's built

| Piece | Where |
|---|---|
| Web server and API | `app/server.py`: Python standard library only, so the appliance needs nothing but Debian's `python3` and `openssl` |
| Web page | `app/static/index.html`: one page, no external files |
| Service | `systemd/slate-server.service`: runs as the unprivileged `slate-server` user, may bind port 443 and write only `/var/lib/slate-server` and its console message |
| Installer | `install.sh` |
| Data | `/var/lib/slate-server`: `state.json` (settings, password hash), `images/<tag>/slate.iso` + `meta.json`, `audit.jsonl`, `tls/` |

**Security details**
- Passwords are hashed with scrypt. Sessions last 8 hours of inactivity, in secure, HttpOnly,
  SameSite=Strict cookies.
- Every change needs an `X-Slate` request header, which another website can't add, so a page you
  visit can't make changes on the server behind your back.
- Five failed sign-ins from one address lock that address out for five minutes.
- Changing a password signs out every other session for that account.
- Until the first password change, the API does nothing but let you change it.
- GitHub's `/releases/latest` isn't used: it never returns pre-releases, which is what the monthly
  rebuilds are.

## Tested (step 1)

Against a stand-in GitHub serving three releases, in a real browser: the one-time password worked once
and then never again; a short password was refused; the API stayed locked until the password was
changed; the stable and monthly channels listed the right releases; a good release downloaded and was
verified; a release with a wrong checksum was rejected and nothing was kept, and could be retried;
uploading a real ISO with its SHA-256 was verified, and uploading a non-ISO was refused; the default
image couldn't be deleted; a request without the `X-Slate` header was refused; five failed sign-ins
locked the address out; and after a restart before the first password change, the same one-time
password was still on the console.

Not tested yet: `install.sh` and the service on a real Debian 13 machine.
