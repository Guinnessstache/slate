#!/bin/sh
# First boot of a Slate Server installed from the ISO (run once, as root, before slate-server starts).
# One random one-time password works for both the web UI (user "admin") and the server's console
# and SSH (user "slateadmin"). Each must be changed the first time it's used.
set -eu
DATA=/var/lib/slate-server
DONE=$DATA/.firstboot-done
[ -e "$DONE" ] && exit 0

pw=$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n' | sed 's/\(....\)\(....\)\(....\)\(....\)/\1-\2-\3-\4/')

if id slateadmin >/dev/null 2>&1; then
  echo "slateadmin:$pw" | chpasswd
  chage -d 0 slateadmin                 # must choose a new password at first console/SSH login
fi

# The web server picks this up for its "admin" account on first start (and deletes it once changed).
# Written even if something earlier went wrong, so the console password is always shown.
install -d -m 700 "$DATA"
umask 077
printf '%s\n' "$pw" > "$DATA/first-password"
if id slate-server >/dev/null 2>&1; then
  chown slate-server:slate-server "$DATA" "$DATA/first-password"
fi
# Show it above the login prompt straight away (the prompt fills in \4 with the IP address itself)
if [ -d /etc/issue.d ] || mkdir -p /etc/issue.d; then
  {
    printf '\nSlate Server\n  Manage it from a browser: https://\\4/\n'
    printf '  One-time password: %s\n' "$pw"
    printf '    Web UI:              user  admin\n'
    printf '    This screen and SSH: user  slateadmin\n'
    printf '  Each account uses it once, then asks for its own new password.\n'
    printf "  Changing one doesn't change the other.\n\n"
  } > /etc/issue.d/slate-server.issue
  if id slate-server >/dev/null 2>&1; then chown slate-server:slate-server /etc/issue.d/slate-server.issue; fi
fi
touch "$DONE"
