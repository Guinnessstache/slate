# Slate Server changes

Newest first. Each section becomes the release notes the dashboard shows before you update.

## 0.15.0
- **Shut down PCs from the PCs page.** **Shut down** on each online PC and **Shut down all online PCs**
  at the top. Like Restart, the person gets a one-minute warning (with **Shut down now**), then the
  session is erased and the PC turns off. Start them again with Wake. Needs Slate v0.14.0 on the PCs;
  older ones are skipped (and told so), never restarted instead.

## 0.14.3
- **Fixed: applying the address the server already has was refused** ("another device already answers"):
  the server was answering its own check. Now you can change just the DNS servers or gateway.
- The last network change's result can be closed with **✕** (it also goes away by itself after 10 minutes).

## 0.14.2
- **Restart the server from the dashboard.** Settings > **Restart the server**. The page waits and
  reloads when the server is back. Slate PCs that are running carry on (their system is in memory);
  PCs can't network-boot during the minute it's down. Refused while an update is installing. Done by
  a small root unit (`slate-server-reboot.path`), the same way updates are.
- **Fixed: switching from DHCP to a fixed address left the old address on too.** The DHCP client
  wasn't stopped, so it kept renewing the old lease. Changes now take the port down using the
  settings it was actually running, and stop any DHCP client left on it.
- **Fixed: DNS could be lost after that switch.** A DHCP client that stops puts back the resolv.conf
  it found, so DNS is now written after the port restarts. A fixed address with no DNS servers given
  uses the gateway.

## 0.14.0
- **Set the server's own address.** Settings > **This server's network address** gives the server a
  fixed address (address, prefix, gateway, DNS) or puts it back on DHCP. Nothing is final until it's
  confirmed: open the dashboard at the new address and click **Keep** within 5 minutes, or the server
  goes back to its old settings by itself, including if it restarts before you confirm. It checks that
  no other device already answers on the address first. Network boot follows the new address once
  kept; running PCs pick it up when they next restart. Works on servers set up with Debian's
  `/etc/network/interfaces` (the Slate Server ISO is). Adds the `ifupdown` and `iputils-ping` packages.

## 0.13.0
- **Sound output per PC.** PCs report their sound outputs with each check-in; **Sound** on the PCs page
  picks one (and, if you like, a volume) for that PC. Slate switches to it when the PC starts, when that
  output appears (a TV or monitor switched on after the PC) and when you change it, and otherwise leaves
  a person's own choice alone. Handy for signs, which nobody can adjust. Needs Slate v0.13.0.

## 0.12.0
- **YouTube in signage.** **+ YouTube** in a playlist takes any normal YouTube link (watch, youtu.be,
  Shorts, live) and plays the video full-screen in YouTube's own embed player, muted or with sound. On
  its own it loops; in a playlist it plays to its end (0 seconds) or for its time. A video YouTube won't
  play (removed, private, embedding turned off) is skipped after 10 seconds. The sign identifies itself
  to YouTube as Slate's website, which YouTube requires of embeds (without it: "Error 153"). Needs Slate
  v0.12.0; older signs skip YouTube items.

## 0.11.1
- A remote session no longer ends when you make that PC a sign; you can watch the sign take over.
- When a PC ends a remote session on its own, the Activity page says why (IT restarted it, the person
  restarted or shut it down, it became a sign, or its Slate session ended) instead of always "Stopped
  from the PC" against the person. Needs Slate v0.11.1.

## 0.11.0
- **Slide decks in signage.** Upload a PowerPoint (.pptx, .ppsx, .ppt), OpenDocument (.odp) or PDF to
  the media library: the server turns each slide into a picture (LibreOffice, then poppler, at 1920
  pixels wide), which takes a few seconds. Add it to a playlist with **+ Slides**, set how long each
  slide stays up, and choose how slides come on: **Fade** or **Cut**. Images get the same choice.
- The server expands a deck into its slides before sending a playlist, so signs on any Slate version
  with signage play decks; Cut needs Slate v0.11.0 (older ones fade).
- Installing or updating Slate Server adds LibreOffice (no GUI), poppler-utils and the Carlito and
  Caladea fonts (metric stand-ins for Calibri and Cambria, so slides keep their layout). The first
  update with them takes a few minutes longer.

## 0.10.2
- When a remote session's connection drops, the Activity page says how: the server logs the socket
  error it saw, and the PC (Slate v0.10.2) reports afterwards what happened on its side, including
  whether its network link went down during the session.
- Slate v0.10.2 fixes the Slate desktop crashing, and the person's session being lost, when F11 was
  pressed in the remote console (to make it full screen): the key reached the PC and the desktop's
  built-in menu made the desktop itself full screen. That menu and its other shortcuts (Ctrl+R reload,
  Ctrl+Q quit, Ctrl+W close, developer tools) are gone, and the desktop can't go full screen.

## 0.10.1
- **Crash reports.** When the Slate desktop on a PC stops unexpectedly (and its restart loop brings it
  back with a new, empty session), the PC now says why at its next check-in: the Activity page logs it
  in plain words (a crash, out of memory, killed, …) and the PCs page shows *Desktop restarted* with the
  exit reason and the desktop's last 40 lines of output (web addresses removed). Needs Slate v0.10.1.
- The PCs page shows memory in use, not just installed (red above 85%).
- Slate v0.10.1 also stops the desktop window from ever closing on request.

## 0.10.0
- **Other subnets (VLANs)** on the Network boot page. List the subnets of a segmented network and
  PCs there can network-boot through a DHCP relay (`ip helper-address` pointing at this server), still
  in proxy mode, so this server never hands out addresses. Wake-on-LAN reaches PCs last seen on a
  listed subnet through its broadcast address (directed broadcast), and the page shows how many Slate
  PCs have checked in from each subnet. The page also lists what to set on the router and firewall.

## 0.9.0
- **Digital signage** (new Signage page). Make groups of Slate PCs that show web pages, images and
  videos full-screen. Each group has playlists (a time per item; videos can play to their end), a
  schedule (a different playlist at set times and days) and screens-on hours (displays switch off
  outside them). Upload images and videos to the server's media library. Add a PC to a group and it
  becomes a sign within 15 seconds, and stays one after restarts until you take it out. Needs Slate
  v0.10.0 or newer on the PCs.
- **Remote console in its own window.** The remote dialog has *Open in its own window* (on by
  default, remembered), so the dashboard stays usable during a session. Closing that window ends it.
- Builds fall back to Amazon's or Google's mirror of the Debian image when Docker Hub is down.

## 0.8.1
- When a PC's session keeps switching between two (two copies of Slate running on one PC, which closed
  its chat with IT each time), the Activity page says so. Slate v0.9.1 prevents the second copy.

## 0.8.0
- **Session rules for Slate PCs** (Settings). Set the idle wipe for every PC (5 minutes to an hour,
  or off) and the longest a session may last (30 minutes to 8 hours), and choose whether people can
  change the idle wipe on the PC. PCs pick up changes within 15 seconds. Needs Slate v0.9.0 or newer.
- **Restart** on the PCs page, and **Restart all online PCs**. The person at the PC gets a one-minute
  warning (with **Restart now**), then the session is erased and the PC restarts. Needs Slate v0.9.0 or
  newer.

## 0.7.0
- **Backup and restore** (Settings). **Download a backup** saves one file, encrypted with a passphrase
  you choose (AES-256, PBKDF2): settings, sign-in accounts, messages, incident links, the PC list, the
  activity log, and the server's HTTPS certificate. Restore it on a fresh install and the server comes
  back as it was, and PCs and browsers keep trusting it because the certificate comes back too. Slate
  images aren't in the backup; download them again on the Images page.
- A wrong passphrase, a damaged file or a file from something else is refused before anything changes.
- After a restore, sign in with the passwords of the backed-up server. The server restarts by itself.

## 0.6.0
- **Chat.** People on Slate PCs can open **Chat with IT** from the Start menu (with their name and
  where they are, if they like); IT answers on the new Chat page, or starts a chat from the PCs page.
  Replies show up within a second. A chat belongs to one Slate session: when the person ends their
  session, it closes. Chats are kept in memory only. Needs Slate v0.7.0 or newer.
- **Wake-on-LAN.** **Wake** on the PCs page, and **Wake all offline PCs**, for PCs with Wake-on-LAN on
  in their firmware.
- **The server remembers PCs** across restarts (name, MAC, last address), so it knows who to wake.
- **When a PC network-boots: Start Slate / Start the PC's own system.** PCs can be set to network-boot
  first all the time: on normal days they go on to their own disk, and on an incident day one switch
  makes every PC that restarts or is woken come up in Slate.

## 0.5.0
- **Remote desktop.** View or control any Slate PC from the PCs page, in the dashboard (noVNC).
  Choose **Ask the person first** (they click Allow; cancelled after a minute without an answer) or
  **Connect now** (for PCs nobody is using). Either way the PC shows a red *IT is viewing / controlling
  this screen · Stop* button for the whole session, and every session is on the Activity page.
- The PC opens the connection to the server, over the same pinned HTTPS as its check-in, so nothing
  listens on the PC. View-only sessions turn input off on the PC itself.
- Needs Slate v0.6.0 or newer on the PC; older ones show "No remote" on the PCs page.

## 0.4.0
- **PCs page.** Every Slate PC that booted from this server checks in every 15 seconds: name, model,
  address, MAC, Slate version, memory and how long it's been up. Needs Slate v0.5.0 or newer.
- **Messages page.** Send a message to every Slate PC: Info shows in the taskbar, Warning pops up,
  Urgent pops up and stays on screen until it ends. See how many PCs have seen it, and end it early.
- **Incident links.** Up to 12 links in every Slate PC's Start menu, under From IT.
- PCs trust only this server: the network boot gives them its certificate's SHA-256, so another
  machine on the network can't pretend to be the server and push messages or links.

## 0.3.0
- **Updates from the dashboard.** Settings > Slate Server software shows when a new version is out,
  what's in it, and installs it with one click. The download is checked against its SHA-256 first,
  and if the new version doesn't start, the server puts the previous one back by itself.
- The server checks for updates every 6 hours; the Overview page says when one is ready.

## 0.2.0
- **Network boot.** PCs on the same network can boot Slate from this server: UEFI PCs through
  Debian's signed loaders (Secure Boot can stay on), legacy BIOS PCs through PXELINUX. Your existing
  DHCP server keeps handing out addresses.
- Network boot page: turn it on, pick the network port, see PCs downloading Slate and recent boots,
  and read the boot service log.

## 0.1.0
- First version: web UI over HTTPS with a forced password change, Slate images from GitHub with a
  SHA-256 check, ISO upload, default image, activity log, and the installer ISO.
