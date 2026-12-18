# Slate Server

The management server for network-booting PCs into Slate during an emergency. It runs on a small
Debian 13 machine or VM on the same network as the PCs, and you manage it from a browser.

**Built so far:** the web UI over HTTPS, sign-in with a forced password change, pulling Slate images
from GitHub with a SHA-256 check, uploading an ISO for servers with no internet, choosing the default
boot image, an activity log, **network boot** for UEFI and legacy BIOS PCs, the **PC list**,
**broadcast messages and incident links**, **remote desktop**, **chat with IT**, **Wake-on-LAN**, and
**updates from the dashboard**.
**Not yet:** backup and restore of the server's settings. The full design is on the project's plan
board.

## Install from the ISO (recommended)

`slate-server.iso` is Debian 13's own network installer with an **Install Slate Server** entry added.
It installs Debian with no questions except which disk to use, then sets Slate Server up on top. Any
PC or VM with 2 CPUs, 2 GB RAM and 20 GB of disk is plenty. It needs a wired network with internet
while it installs (packages come from Debian's mirror).

1. **Build it** on Windows: double-click `Build-SlateServer.cmd` in the repo folder (it uses the same
   WSL Debian as `Build-Slate.cmd`). The first build downloads Debian's installer (about 750 MB) and
   checks its SHA-512; the result is `out\slate-server.iso` with `out\slate-server.SHA256SUMS`.
   On Linux: `sudo bash slate-server/iso/build-iso.sh`.
2. **Write it** to a USB stick with Rufus (ISO or DD mode both work), or attach it to a VM.
3. **Boot it** and press Enter on **Install Slate Server**. If the PC has more than one disk, pick
   one. Then it asks **once** before erasing: check the disk name and answer **Yes**.
4. About 10–15 minutes later it reboots into Slate Server. The screen shows the web address and a
   one-time password, which works for both the web UI (user `admin`) and this screen and SSH (user
   `slateadmin`). Each asks you to choose your own password the first time.

| What the installer sets | Value |
|---|---|
| Host name | `slate-server` |
| Network | DHCP on the first connected port. Give it a reservation on your DHCP server so the address never changes |
| Accounts | No root password; `slateadmin` has `sudo` |
| Disk | The whole disk, one partition |
| Software | Debian base, SSH server, Python 3, OpenSSL, Slate Server. No desktop |
| Time zone | America/New_York (edit `slate-server/iso/preseed.cfg` before building to change it) |

## Install on an existing Debian 13

On a fresh **Debian 13** machine or VM:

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

**For network boot**, the server must be directly on the PCs' network: a physical machine, or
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
| **Network boot** | Turn network boot on, pick the network port to serve, set how long the boot menu waits. Shows PCs downloading Slate right now, recent boots, and the boot service log |
| **PCs** | Every Slate PC that has booted from this server (remembered across restarts): name, model, address, MAC, Slate version, memory, uptime, online or offline. **View** and **Control** open its screen in the dashboard; **Chat** starts a chat; **Wake** switches an offline one on |
| **Chat** | Chats with people on Slate PCs, with an unread count on the tab |
| **Messages** | Send a message to every Slate PC (Info, Warning or Urgent, ending after a set time or when you end it), see how many PCs have seen it. Manage the **incident links** in every PC's Start menu |
| **Settings** | **Slate Server software**: the installed version, whether a newer one is out, what's in it, and **Update**. Also the release channel, how many images to keep (the default is never deleted), the GitHub repository, and your password |
| **Activity** | Every sign-in, failed sign-in and change, with time and IP address |

## Network boot

1. On **Images**, make sure the image you want PCs to boot is the **default**. The server unpacks the
   kernel and system file from it (a minute or so).
2. On **Network boot**, choose **On**, pick the port that's on the PCs' network, and **Save**.
3. On a PC: turn on **Network boot / PXE** in its firmware settings, then pick the network entry from
   its boot menu (F12 on most PCs). It shows a short Slate menu, then boots Slate.

How it works, briefly: the server answers only PCs that ask for a network boot (**proxy DHCP**), so
your existing DHCP server keeps handing out every address and nothing else on the network changes.
UEFI PCs get Debian's signed shim and GRUB over TFTP, so Secure Boot can stay on; GRUB then loads the
kernel and initial RAM disk over HTTP (TFTP if it has to). Legacy BIOS PCs get PXELINUX over TFTP.
Slate's live system then downloads the whole system image (about 1.2 GB) over HTTP into memory, so
each PC needs **4 GB of RAM** and keeps running even if the server goes down afterwards.

Requirements:
- The PC and the server are on the **same network segment (VLAN)**, with cables. Wi-Fi can't
  network-boot.
- If PCs never see the server (some switches or networks block proxy DHCP, or the PCs are on another
  VLAN with a DHCP relay), set these on your DHCP server instead: option **66** = the server's address,
  option **67** = `bootx64.efi` (UEFI) or `pxelinux.0` (BIOS).
- Ports used on the server: UDP 67 and 4011 (proxy DHCP), UDP 69 (TFTP), TCP 80 (boot files), TCP 443
  (web UI).

If a PC doesn't boot, **Boot service log** on the Network boot page shows whether it asked, what it was
told, and which files it fetched.

## PCs, messages and incident links

Slate PCs that booted from this server (Slate v0.5.0 or newer) check in every 15 seconds. The network
boot passes them two things on the kernel command line: `slate.server=https://<server>` and
`slate.pin=<SHA-256 of the server's certificate>`. A PC only talks to a server showing exactly that
certificate, so another machine on the network can't pretend to be the server and push fake messages
or links. PCs started from a USB stick don't know a server and don't check in.

What the PCs show:
| Level | On the PC |
|---|---|
| Info | A notice for 12 seconds and a message button in the taskbar |
| Warning | Slate comes to the front with the message, even over the browser |
| Urgent | Same, plus a red banner at the top of the desktop and a red, pulsing taskbar button, until the message ends |

Incident links appear in every PC's Start menu under **From IT** (up to 12; `https://` or `http://`
only) and open in the browser. A PC that loses the server keeps showing what it already had.

The check-in needs no sign-in, so the server treats it as untrusted: it accepts only a MAC address
as the ID, caps every field's length, rate-limits each address, and keeps at most 5,000 PCs. The PC
list is kept in memory and starts over when the server restarts; messages and links are saved.

## Wake-on-LAN and "When a PC network-boots"

**Wake** on the PCs page (or **Wake all offline PCs**) sends a Wake-on-LAN packet to the PC's MAC
address: to the broadcast address of the subnet it was last on, of the network-boot interface's
subnet, and to 255.255.255.255, on UDP ports 9 and 7. The server remembers every PC that has checked
in (`/var/lib/slate-server/pcs.json`: name, model, MAC, last address and Slate version), so this works
after a restart too. For it to work, Wake-on-LAN must be on in the PC's firmware (on MSI boards: Wake
Up Event Setup → Resume By PCI-E/Networking Device, with ErP Ready off), and the PC needs power and a
cable. A woken PC starts whatever its boot order says.

Slate itself has to leave the network card listening, too: Linux drivers often switch Wake-on-LAN off
at shutdown. Slate v0.7.1 and newer turn it on for every wired card at startup and again at shutdown
(`slate-wol.service`). A PC shut down from an older Slate won't wake; one shut down from Windows
needs Wake-on-LAN on in Windows as well (the network adapter's power settings, with Fast Startup off).

That's where the **When a PC network-boots** setting on the Network boot page comes in:
- **Start Slate** (the default): PCs that network-boot start Slate after the menu wait.
- **Start the PC's own system**: the Slate menu shows for the wait time, then the PC goes on to its own
  disk (GRUB's `exit`, so the firmware moves to its next boot entry; PXELINUX's `LOCALBOOT 0`).

So PCs can be set to network-boot first permanently and still start Windows normally; on an incident
day, switch to **Start Slate** and every PC that restarts, or that you wake, comes up in Slate.

## Segmented networks (VLANs)

Out of the box, network boot answers PCs on this server's own subnet. On a segmented network, list
the other subnets under Network boot > **Other subnets (VLANs)**, then on each one's gateway add this
server as an extra DHCP relay target, alongside your real DHCP server (Cisco and HPE/Aruba:
`ip helper-address <server IP>` on the VLAN interface; Juniper: the `dhcp-relay` server group). The
boot service (dnsmasq) gets one `dhcp-range=<subnet>,proxy` line per subnet and answers the relayed
requests just as it does locally: boot offers only, never addresses. A subnet that isn't listed gets
no answer. Between the subnets, PCs need to reach the server on UDP 67 and 4011, UDP 69 (TFTP),
TCP 80 (the system image) and TCP 443 (check-ins and everything else).

**Wake-on-LAN** across subnets goes to the subnet's broadcast address (directed broadcast). Routers
drop those unless they're allowed on that VLAN (Cisco: `ip directed-broadcast`, ideally limited by an
ACL to this server); untick Wake-on-LAN for a subnet to skip it. Where relayed boot offers are blocked,
DHCP options 66 and 67 work across subnets too.

Tested with dnsmasq in its own network namespace behind a routed link and a stand-in router relaying
a UEFI PXE client's request from 10.20.0.0/24: a listed subnet got a proxy boot offer back through
the relay (no address handed out); an unlisted one got nothing ("no address range available"). The
generated configuration passes `dnsmasq --test`, and names can't add lines to it.

## Digital signage

The **Signage** page turns Slate PCs into signs. A **group** is a set of PCs that show the same thing:

- **Playlists** of web pages, images and videos. Each item has a time on screen; a video set to 0
  seconds plays to its end. One item stays up for good (a lone video loops). Images and videos can
  *Fit* (letterboxed) or *Fill* (cropped); videos can play with sound.
- **Schedule**: the playlist it normally plays, plus *play a different playlist at certain times*
  (for example a breakfast menu 6:00–11:00 on weekdays). Windows can run past midnight.
- **Screens-on hours**: outside them the display is switched off (DPMS, via `wlopm`) and comes back
  on at the start of the next window.

**YouTube**: **+ YouTube** takes a normal YouTube link; the server keeps its video ID, and the sign
plays it in YouTube's embed player (`youtube-nocookie.com/embed/…`), full-screen with no controls,
muted unless *Sound* is ticked. YouTube refuses embeds that don't say which site they're on (an HTTP
`Referer`; otherwise "Error 153"), so the sign sends `https://guinnessstache.github.io/` on those
requests. A lone video loops; in a playlist, 0 seconds plays it to its end (the sign watches the
player's video element), and a video that shows YouTube's error is skipped after 10 seconds. YouTube
may show ads, as it does to any viewer; for your own videos, uploading the MP4 avoids that and keeps
playing without internet. Check YouTube's terms for public display.

**Slide decks**: upload a PowerPoint (.pptx, .ppsx, .ppt), OpenDocument (.odp) or PDF and the server
converts it in the background: LibreOffice (headless, its own throwaway profile, macros never run)
makes a PDF, and `pdftoppm` draws each page at 1920 pixels wide, up to 300 slides. In a playlist,
**+ Slides** plays the deck with a time per slide and a transition (Fade or Cut). Animations and
slide transitions inside the deck aren't kept: each slide is shown as it looks when finished. Fonts
the server doesn't have are substituted; Carlito and Caladea match Calibri and Cambria exactly in
size, so text wraps as in PowerPoint.

Times are in the time zone of the browser that last saved signage. The **media library** takes JPEG,
PNG, GIF and WebP images, MP4 and WebM videos, and slide decks, up to 4 GB each; the type is checked from the file's
contents, and files are stored in `/var/lib/slate-server/signage` by their SHA-256. Add a PC under
*Signs in this group*: within 15 seconds its session is erased and the playlist plays full-screen. It
stays a sign after restarts (this server remembers the group) until you take it out. The PC downloads
the files its current playlist uses over its pinned HTTPS connection, checks each one's SHA-256, and
keeps them in memory; if the server goes down it carries on with what it has. Web pages are shown in a
separate in-memory browser profile with downloads and pop-ups blocked. Backups include the groups but
not the media files: after a restore, upload them again. Signage needs Slate v0.10.0 or newer.

## Session rules, restarting and shutting down PCs

Settings > **Sessions on Slate PCs** sets, for every Slate PC that checks in:

- **Idle wipe**: erase a session after 5, 10, 15 or 30 minutes or an hour without use, or never.
  *Let each PC choose* leaves it to the PC (off unless someone sets it in Slate's Settings > Session).
- **Longest session**: end any session after 30 minutes to 8 hours, in use or not, with warnings at
  5 minutes and 1 minute. Handy for shared PCs with a queue.
- **People can't change the idle wipe on the PC**: Slate's Settings > Session shows IT's setting
  greyed out. Unlocked, IT's setting is the starting point and people can change it for their session.

**Restart** (on each online PC in the PCs page) and **Restart all online PCs** send a restart with the
next check-in (within 15 seconds). The PC shows *IT is restarting this PC in 1:00*, with **Restart now**,
so the person can copy files to USB first; then the session is erased and the PC restarts. The PC
confirms it got the request, so it isn't restarted again when it comes back. Both need Slate v0.9.0
or newer on the PC; every change and restart is on the Activity page.

**Shut down** and **Shut down all online PCs** work the same way: a one-minute warning (*IT is shutting
down this PC*, with **Shut down now**), then the session is erased and the PC turns off. Start PCs again
with **Wake** / **Wake all offline PCs** (Wake-on-LAN) or their power buttons. Shutting down needs Slate
v0.14.0 or newer on the PC. Older PCs are skipped and never receive it, so they can't restart by
mistake: the request goes under its own name, which older Slate versions ignore.

## Sound output per PC

Each check-in includes the PC's sound outputs (PipeWire sinks: their stable names and descriptions)
and which one is in use. **Sound** on the PCs page sets an output and optionally a volume for that PC;
the choice is kept with the PC (and in backups) and sent back with its check-ins. Slate applies it at
startup, when that output appears (HDMI audio only exists while the TV or monitor is on), and when
you change it, but not in between, so the person at the PC can still change the sound. An output
that isn't connected now stays chosen and is used as soon as it appears. *Let the PC choose* removes
the setting.

## Chat with IT

On Slate PCs that booted from this server (Slate v0.7.0 or newer), **Chat with IT** is in the Start
menu and on the desktop. The person writes a message, optionally with their name and where they are;
it shows on the **Chat** page with an unread count on the tab (and in the browser tab's title). IT can
also start a chat from the PCs page; it reaches the PC with its next check-in (within 15 seconds).

While a chat is open, the PC keeps one request waiting at the server (up to 25 seconds) over the
pinned HTTPS connection, so replies show up within a fraction of a second. When the chat window is
closed, a new reply shows a notice and a **Message from IT** button in the taskbar.

A chat belongs to one Slate session: the PC makes a new random key at the start of every session and
sends it with its check-ins. Ending the session closes the chat on the server ("The Slate session on
this PC ended"), so the next person at that PC never sees it. Chats are kept in the server's memory
only and are gone when it restarts; the Activity page records who started and ended each chat, not
what was said. Messages are capped at 1,000 characters, and each PC at 30 messages a minute.

## Remote desktop

On the **PCs** page, **View** shows a PC's screen; **Control** also lets you use its mouse and
keyboard. Then choose:
- **Ask the person first** (the default): Slate comes to the front with *IT wants to see this screen*
  and **Allow** / **Don't allow**. Nothing is shared unless they allow it; after a minute without an
  answer the request is cancelled.
- **Connect now**: for a PC nobody is using. The screen is shared right away.

Either way the PC's taskbar shows a red **IT is viewing (or controlling) this screen · Stop** button
the whole time, and the person can stop it with one click. Ending the Slate session (or restarting)
stops it too. Every request, answer, start and end is on the Activity page, with who and for how long.

How it connects:
1. The PC learns about the request on its next check-in (within 15 seconds), with a one-time token.
2. Once allowed, it starts `wayvnc` on a Unix socket in its private session folder, so nothing listens
   on the network, and opens a tunnel out to the server over the same pinned HTTPS as the check-in.
3. The dashboard's viewer (noVNC, bundled in `app/static/novnc`) connects to the server over a
   WebSocket; the server joins it to the PC's tunnel. Your browser never connects to the PC directly.

A **View** session runs `wayvnc -d`, which turns input off on the PC itself, so a view-only session
can't click or type even if the server were tampered with. The WebSocket needs a signed-in session
and must come from the dashboard's own page (the `Origin` is checked), and the PC's tunnel needs the
one-time token. One session per PC at a time. Needs Slate v0.6.0 or newer on the PC; older ones show
"No remote".

## This server's network address

Settings > **This server's network address** shows the address each network port has now (and
whether it came from DHCP), and changes it: a fixed address with prefix, gateway and up to three DNS
servers, or back to DHCP. The dashboard can't change the network itself (it runs as an unprivileged
user); it hands the request to `netapply.py`, which runs as root through `slate-server-net.path` and
checks every value again.

Because a wrong address would lock you out, a change has to be confirmed from the new address:

1. **Apply.** The server checks that nothing else answers on the new address, backs up
   `/etc/network/interfaces`, rewrites only that port's settings (comments and other ports are left
   alone) and restarts the port.
2. **Open the dashboard at the new address** (the page links to it), accept the certificate warning
   as you did at first, and sign in. The dashboard opens on the confirmation.
3. **Keep**, within 5 minutes. **Keep** only works from the new address, so it proves the address
   works. If nobody confirms in time, if you click **Go back now**, or if the server restarts or loses
   power before you confirm (`slate-server-net-boot.service` checks at startup, before the network
   comes up), the old settings come back. A fixed address with no DNS servers given uses the gateway for DNS.

Once kept, network boot follows the new address straight away. PCs already running keep looking for
the old address until they restart, because they were started with it. Pick an address outside your
DHCP server's pool, or reserve it there. Every change and how it ended is on the Activity page.

This works on servers set up with Debian's `/etc/network/interfaces` (ifupdown), which is what the
Slate Server ISO and a standard Debian install use. On a server managed by NetworkManager or
systemd-networkd, the card says so and changes nothing.

## Restarting the server

Settings > **Restart the server** restarts the computer. The dashboard asks the root unit
`slate-server-reboot.path` (it can't restart the computer itself), then waits and reloads when the
server answers again; everyone signs in again. Slate PCs already running keep working, because they
loaded their system into memory at startup, and check in again when it's back. It's refused while an
update is installing, and a network change still waiting for **Keep** is undone by the restart. Every
restart is on the Activity page.

## Backup and restore

Settings > **Backup and restore**. **Download a backup** asks for a passphrase (8 characters or more)
and saves `slate-server-backup-<name>-<date>.slatebak`. It holds everything needed to bring the server
back on a fresh install: settings, sign-in accounts (their password hashes), messages, incident links,
the PC list, the activity log (the newest 50,000 entries) and the HTTPS certificate and key. Slate
images aren't included; they're downloaded again from GitHub. Keep the file and the passphrase apart,
and away from the server: anyone with both has the server's private key.

The file is compressed JSON with a SHA-256 checksum, encrypted by `openssl enc -aes-256-cbc -pbkdf2
-iter 600000`; the passphrase reaches openssl through a pipe, never a command line. To restore, install
Slate Server, sign in with the first-run password, and choose the file and its passphrase under
**Restore**. The server checks the whole file first (passphrase, checksum, accounts, that the key
matches the certificate) and changes nothing if any of that fails. Then it writes the files and
restarts itself (systemd starts it again), and you sign in with the old server's password. If the
backed-up server used a network port this one doesn't have, network boot switches to the first port
it finds; if the default image isn't downloaded yet, network boot stays off until it is. Every backup
and restore is on the Activity page.

## Updating Slate Server

The server checks GitHub every 6 hours (and when you open Settings). When there's a newer version,
Overview says so and **Settings > Slate Server software** shows the release notes and an **Update**
button. Updating takes about a minute. The server restarts at the end, which signs you out; sign in
again to see the result. Settings, images and network boot are kept. PCs downloading Slate from the
server at that moment would have to boot again, so the page warns you if any are.

What happens when you click Update:
1. The web UI (which runs unprivileged) only writes the release name to
   `/var/lib/slate-server/update/request`.
2. That starts `slate-server-update.service` (root), which runs `update.sh`: it downloads the release's
   package and `SHA256SUMS`, refuses it unless the SHA-256 matches, the version inside is the one
   asked for, and it's newer than what's installed.
3. It keeps copies of the app, the systemd units and the settings, then runs the release's own
   `install.sh`.
4. If the new version doesn't answer within a minute, it puts the old one back and restarts it. The
   page then says the update was rolled back; **Show the update log** has the details.

Updates only come from the repository in `/etc/slate-server/update.conf`. Only root can change that
file, so even someone signed in to the web UI can't point the server at other code. To get updates
from your own fork, edit `repo=` there.

The first time, on a server running 0.2.0 or older (no Update button yet), update by hand:
`cd slate && git pull && cd slate-server && sudo bash install.sh`.

### Publishing an update

1. Change `VERSION` in `app/server.py` (for example `0.3.1`) and add a `## 0.3.1` section at the top
   of `CHANGELOG.md`. Those lines become the release notes shown on the dashboard.
2. Commit, then tag and push:
   ```
   git tag server-v0.3.1
   git push origin server-v0.3.1
   ```
3. GitHub Actions (`.github/workflows/server-release.yml`) checks the tag matches `VERSION`, then
   publishes a release with `slate-server-0.3.1.tar.gz`, a fresh `slate-server.iso` for new installs,
   and `SHA256SUMS`. It's never marked "latest", so it doesn't get in the way of Slate image releases.
   Servers see it within 6 hours, or right away with **Check for updates**.

## How it's built

| ISO piece | Where |
|---|---|
| Build script | `iso/build-iso.sh`: downloads Debian's netinst image, checks it, adds the boot entry and `/slate` folder with xorriso, keeping Debian's BIOS, UEFI and USB boot setup as it was |
| Installer answers | `iso/preseed.cfg` (unattended install), `iso/pick-disk.sh` (pre-selects the disk when there's only one) |
| First boot | `firstboot.sh` + `systemd/slate-server-firstboot.service`: makes the shared one-time password, before the login prompt and the web server start |

| Piece | Where |
|---|---|
| Web server and API | `app/server.py`: Python standard library only, so the appliance needs nothing but Debian's `python3` and `openssl` |
| Network boot | `app/netboot.py`: unpacks the kernel, initrd and system file from the default ISO, writes the GRUB and PXELINUX menus and the dnsmasq settings, and serves boot files over HTTP on port 80 (with download progress for the UI) |
| Boot service | `systemd/slate-dnsmasq.service`: dnsmasq as proxy DHCP + TFTP, as the unprivileged `dnsmasq` user, read-only. `slate-dnsmasq.path` restarts it when the settings change |
| Boot loaders | `get-bootloaders.sh`: takes Debian's signed `shim` and `grubnetx64`, and PXELINUX, from Debian's packages (bundled in the ISO) |
| Web page | `app/static/index.html`: one page, no external files |
| Service | `systemd/slate-server.service`: runs as the unprivileged `slate-server` user, may bind ports 443 and 80 and write only `/var/lib/slate-server`, `/var/lib/slate-boot` and its console message |
| Installer | `install.sh` |
| Updater | `update.sh` + `systemd/slate-server-update.path` and `.service`: installs a release when the dashboard asks (see above). `/etc/slate-server/update.conf` sets the repository |
| Boot files | `/var/lib/slate-boot`: loaders, menus, `images/<tag>/` (vmlinuz, initrd.img, filesystem.squashfs) |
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

The ISO build, against a mock Debian installer image with the same layout: the BIOS and UEFI boot
records and the USB (hybrid MBR + GPT) layout came out identical; the new entry is first and default in
both boot menus; the installer's checksum list matches the changed files; the answer file parses.
`install.sh --installer` and first boot, run as the real service user: one one-time password for the
web admin and the console account, both forced to change, and shown on the console.

On real hardware: installed from the ISO on a spare PC, signed in, and downloaded v0.4.0 from GitHub.

## Tested (step 2)

On a virtual network with a stand-in home router handing out addresses and Slate Server alongside it
answering only boot requests, using the real Slate v0.4.0 image:
- A **legacy BIOS** PC: PXELINUX, kernel and initrd over TFTP, then the 1.2 GB system over HTTP, to
  the Slate desktop.
- A **UEFI** PC: shim and GRUB over TFTP, kernel and initrd over HTTP, then the system over HTTP, to
  the Slate desktop.
- The router kept handing out the addresses; Slate Server only added the boot information.
- The UI showed each download and listed the boot in **Recent boots**.
- The downloaded system file was byte-for-byte identical, and partial (range) requests worked.

## Tested (chat, Wake-on-LAN)

- **Chat**, with the real Slate shell and the dashboard in Chromium: a chat started on the PC (with a
  name and room) showed on the Chat page with an unread badge; IT's reply reached the PC in 0.15 s,
  also with the chat window closed (taskbar button and notice); the person's answer showed in the
  dashboard in 1.5 s; **End session** on the PC closed the chat on the server within 3 s; a chat IT
  started from the PCs page reached the PC in 15 s.
- **Wake-on-LAN**: two PCs checked in, the server restarted and still listed both; **Wake** sent
  correct 102-byte magic packets to ports 9 and 7, the PC showed "Waking…", and the Activity page
  logged it. Waking an unknown PC was refused.
- **When a PC network-boots**: both choices wrote the expected GRUB (`set default=0` / `1`) and
  PXELINUX (`DEFAULT slate` / `local`) menus, which GRUB's own checker accepts.

On real hardware: the MSI MPG B650I EDGE WIFI PC, shut down from Slate v0.7.1, woke from the dashboard's
**Wake** button (ErP Ready off, Resume By PCI-E Device on). With Slate v0.7.0 it didn't: its Linux
driver had switched Wake-on-LAN off at shutdown, which v0.7.1 fixes. On the same PC, chat with IT
worked both ways, and with **Start the PC's own system** the PC showed the Slate menu, then went on to
Windows.

Not tested yet: other PCs' firmware with **Start the PC's own system** (most UEFI firmware moves on to
the next boot entry; it depends on the PC).

## Tested (step 4)

The real Slate shell on a headless labwc desktop with real `wayvnc`, a real server, and the dashboard
in Chromium:
- **Control, ask first:** the Allow box appeared on the PC; after Allow the screen showed in the
  dashboard within 3 seconds, and a click in the viewer on the PC's Start button opened its Start
  menu. **Stop** in the PC's taskbar ended it, and the dashboard and Activity page said "Stopped from
  the PC", attributed to the person at the PC.
- **View only, connect now:** no box on the PC, the red *viewing* button appeared, and a click in the
  viewer did nothing on the PC. **End session** in the dashboard removed the PC's button.
- **Don't allow:** the dashboard said "The person at the PC said no."
- Refused: the viewer's WebSocket without signing in (401) or from another site (403), the tunnel and
  the PC's report with a wrong token, a second session for the same PC, a PC that's offline, a PC
  whose Slate can't share its screen, and `..` in `/novnc/` paths.

On real hardware: remote desktop, broadcast messages and incident links with the MSI MPG B650I EDGE
WIFI PC network-booted from the server on a home network (Slate v0.6.0, server 0.5.0).

Not tested yet: many PCs at once, and how it feels over a slow or busy network.

## Tested (step 3)

- The real Slate shell (Electron) against a running server: the right certificate pin connected; a
  wrong pin was refused before anything was sent; a missing pin or a plain `http://` address meant
  no check-in at all.
- An urgent and an info message arrived together in one dialog; the urgent one stayed as a red banner
  and a red taskbar button. When the server ended it, the banner went away within one check-in, and a
  new warning popped up on its own.
- Links appeared under **From IT** in the Start menu. Links already there at startup weren't
  announced; one added while the PC was running was.
- Line breaks in messages came through; `javascript:` and `file:` links, empty messages and unknown
  levels were refused. **Seen on** counted the PCs that had shown the message.

Not tested yet: real PCs (needs a Slate v0.5.0 image), and many PCs at once.

## Tested (signage, pop-out console)

A real Slate Server, the dashboard in Chromium (time zone America/New_York) and the Slate desktop as
the PC. Uploads: two PNGs and an MP4 were accepted and an HTML file was refused. A group with an
image (4 s), a web page (5 s) and a video (to its end), plus a second playlist: adding the PC made it a
sign within 4 seconds, its session was erased underneath, and it went image, page, video, image…
on time. A timed rule for the current hour switched it to the second playlist within one check-in;
screens-on hours that excluded now turned the display off (`wlopm` reported off) and back on when
removed; taking the PC out closed the player and gave the desktop back. Every change is on the
Activity page. Remote console: with *Open in its own window* the session ran in a second window while
the dashboard showed other pages, closing the window ended the session on the PC, and unticked it
opened in the tab as before (and remembered that).

## Tested (session rules, restart)

A real Slate Server and the Slate desktop connected to it over pinned HTTPS. Idle wipe 5 minutes,
locked: the PC showed 5 min greyed out with "Set by your IT team" and ignored a click on Off. Unlocked
at 15 minutes: the PC switched to 15 min within one check-in and let the person pick 30 min, which
stayed when IT then changed its setting to 10 minutes; locking 10 minutes overrode it. Longest
session 30 minutes, with the PC's clock moved to 62 seconds before the end: the "Time's up soon"
warning counted down, then the session ended with a notice. Restart from the PCs page: the dashboard
asked first and showed *Restarting…*; the PC showed the warning within one check-in, **Restart now**
erased the session and restarted, and it wasn't asked to restart again afterwards. Both actions are on
the Activity page.

## Tested (backup and restore)

Two servers side by side, A and B, each with its own first-run setup, certificate and password. A got
a message, an incident link and a PC check-in; a backup was downloaded through A's dashboard. On B, a
wrong passphrase, a file with its end overwritten and a random file were all refused with a clear
message and nothing changed. The real restore said where the backup came from, B restarted on its own
(exit code 75, started again as systemd would), B's old password stopped working and A's worked, A's
message, link and PC were on B, the restore was on B's Activity page, and B now serves A's
certificate (same fingerprint, so pinned PCs keep trusting it). A PC that checked in to B a moment
before the restore didn't overwrite the restored PC list.

## Tested (updates)

With the real `install.sh` at the real paths and a stand-in GitHub, clicked through in a browser:
- 0.3.0 saw 0.3.1 with its release notes, updated in about 8 seconds, showed the sign-in page with
  the reason, and then showed version 0.3.1 and "Updated to 0.3.1".
- A double click while updating was refused.
- A broken 0.3.2 (doesn't start) was installed, failed its check, and 0.3.1 was put back and running
  in about 70 seconds, reported as rolled back.
- A 0.3.3 whose download didn't match its SHA-256 was refused and nothing changed.
- Requests for a made-up release, an older one, or text that isn't a release name were refused by
  both the web UI and the root updater.

The test environment has no systemd, so `systemctl` and the `.path` trigger were stood in for by small
scripts; on a real server systemd does those parts.

On real hardware: an MSI MPG B650I EDGE WIFI PC (Ryzen 5 7600X) with **Secure Boot on** (Standard
mode) booted Slate v0.4.0 from the server through Debian's signed shim and GRUB, on a home network with
the router handing out addresses. On MSI boards, turn on **Network Stack** and **IPv4 PXE Support**
first (search for "Network Stack" in the BIOS), then pick **UEFI: PXE IPv4** from the F11 boot menu.
