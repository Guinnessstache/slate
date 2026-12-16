#!/usr/bin/env bash
# Installs a Slate Server release from GitHub. Run as root by slate-server-update.service when the
# dashboard asks for an update. The dashboard runs unprivileged and can only ask: it writes a release
# tag to /var/lib/slate-server/update/request. Everything else happens here:
#   download the release's package and SHA256SUMS -> check the SHA-256 -> check it's a newer version
#   -> run its install.sh -> check the new version answers -> if anything fails, put the old one back.
# Which repository updates come from is set in /etc/slate-server/update.conf (root-owned), not in the
# dashboard, so the dashboard can't point the server at someone else's code.
set -uo pipefail

main() {
  CONF=${SLATE_UPDATE_CONF:-/etc/slate-server/update.conf}
  DATA=${SLATE_SERVER_DATA:-/var/lib/slate-server}
  APP=${SLATE_SERVER_APP:-/opt/slate-server}
  U=$DATA/update
  REQ=$U/request STATUS=$U/status.json LOG=$U/log.txt

  repo=Guinnessstache/slate download=https://github.com port=443
  if [ -f "$CONF" ]; then
    while IFS='=' read -r k v; do
      v=${v%%#*}; v=${v//[[:space:]]/}
      case "$k" in
        repo)     [[ "$v" =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ ]] && repo=$v ;;
        download) [[ "$v" =~ ^https?://[A-Za-z0-9.:-]+$ ]] && download=$v ;;
        port)     [[ "$v" =~ ^[0-9]{1,5}$ ]] && port=$v ;;
      esac
    done < "$CONF"
  fi

  [ -f "$REQ" ] || exit 0
  tag=$(head -c 64 "$REQ" | head -n1 | tr -d '\r\n')
  rm -f "$REQ"
  exec 9>"$U/.lock"; flock -n 9 || exit 0

  current=$(sed -n 's/^VERSION = "\(.*\)"$/\1/p' "$APP/app/server.py" 2>/dev/null)
  if [[ ! "$tag" =~ ^server-v([0-9]+)\.([0-9]+)\.([0-9]+)$ ]]; then
    status failed "" "That isn't a Slate Server release name."; exit 1
  fi
  ver="${BASH_REMATCH[1]}.${BASH_REMATCH[2]}.${BASH_REMATCH[3]}"
  # Asked twice for what's already installed (e.g. a double click): nothing to do, keep the status.
  [ "$ver" = "$current" ] && exit 0
  if ! newer "$ver" "$current"; then
    status failed "$ver" "$ver isn't newer than the installed $current."; exit 1
  fi

  : > "$LOG"; chmod 644 "$LOG"
  exec >>"$LOG" 2>&1
  echo "Updating Slate Server $current -> $ver from $download/$repo ($(date -Is))"
  TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
  pkg="slate-server-$ver.tar.gz"
  base="$download/$repo/releases/download/$tag"

  status running "$ver" "Downloading $ver"
  if ! curl -fsSL --retry 3 --max-time 600 -o "$TMP/SHA256SUMS" "$base/SHA256SUMS" ||
     ! curl -fsSL --retry 3 --max-time 600 -o "$TMP/$pkg" "$base/$pkg"; then
    status failed "$ver" "Couldn't download the release from GitHub. Nothing was changed."; exit 1
  fi

  status running "$ver" "Checking the download"
  want=$(awk -v f="$pkg" '$2==f || $2=="*"f {print $1; exit}' "$TMP/SHA256SUMS")
  got=$(sha256sum "$TMP/$pkg" | cut -d' ' -f1)
  echo "SHA-256 expected $want"; echo "SHA-256 got      $got"
  if [ -z "$want" ] || [ "$want" != "$got" ]; then
    status failed "$ver" "The download didn't match its SHA-256, so it wasn't installed. Nothing was changed."; exit 1
  fi
  mkdir "$TMP/x"
  if ! tar -xzf "$TMP/$pkg" -C "$TMP/x" --no-same-owner --no-same-permissions ||
     [ ! -f "$TMP/x/slate-server/install.sh" ] ||
     [ "$(sed -n 's/^VERSION = "\(.*\)"$/\1/p' "$TMP/x/slate-server/app/server.py")" != "$ver" ]; then
    status failed "$ver" "The package isn't a complete Slate Server $ver. Nothing was changed."; exit 1
  fi

  # Our own copies to roll back to: the app, its systemd units, and the settings file
  cp -a "$APP" "$TMP/app.bak"
  ( cd /etc/systemd/system && tar -czf "$TMP/units.tgz" slate-*.service slate-*.path 2>/dev/null )
  cp -a "$DATA/state.json" "$TMP/state.bak" 2>/dev/null

  status running "$ver" "Installing $ver"
  echo "==> Running install.sh from the release"
  if bash "$TMP/x/slate-server/install.sh" 9>&- && healthy "$ver"; then
    echo "==> Slate Server $ver is running"
    status done "$ver" "Updated to $ver."
    exit 0
  fi

  echo "==> The new version didn't come up; putting $current back"
  rm -rf "$APP" && cp -a "$TMP/app.bak" "$APP"
  ( cd /etc/systemd/system && tar -xzf "$TMP/units.tgz" )
  [ -f "$TMP/state.bak" ] && cp -a "$TMP/state.bak" "$DATA/state.json"
  # 9>&-: whatever these start must not inherit the update lock
  systemctl daemon-reload 9>&-
  systemctl restart slate-server.service 9>&-
  systemctl restart slate-dnsmasq.path slate-dnsmasq.service 9>&- 2>/dev/null
  if healthy "$current"; then
    status rolled_back "$ver" "$ver didn't start, so $current was put back and is running. See the log."
  else
    status failed "$ver" "$ver didn't start, and $current didn't come back either. Check 'journalctl -u slate-server' on the server."
  fi
  exit 1
}

# newer A B: is version A newer than B?
newer() {
  [ -z "$2" ] && return 0
  [ "$1" != "$2" ] && [ "$(printf '%s\n%s\n' "$1" "$2" | sort -V | tail -n1)" = "$1" ]
}

# healthy VER: the web UI answers within a minute and the installed code is that version
healthy() {
  for _ in $(seq 1 30); do
    code=$(curl -sk -o /dev/null -w '%{http_code}' --max-time 3 "https://127.0.0.1:$port/api/me" || true)
    case "$code" in 200|401|403)
      [ "$(sed -n 's/^VERSION = "\(.*\)"$/\1/p' "$APP/app/server.py")" = "$1" ] && return 0 ;;
    esac
    sleep 2
  done
  return 1
}

# status STATE VERSION MESSAGE -> status.json for the dashboard (state: running|done|failed|rolled_back)
status() {
  printf '{"state": "%s", "version": "%s", "message": "%s", "time": %s}\n' \
    "$1" "$2" "${3//\"/\'}" "$(date +%s)" > "$STATUS.tmp"
  chmod 644 "$STATUS.tmp"; mv "$STATUS.tmp" "$STATUS"
  echo "[$1] $3"
}

main "$@"; exit
