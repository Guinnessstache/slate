#!/usr/bin/env bash
# Compiles slate-toplevels. Needs: gcc libwayland-dev libwayland-bin (wayland-scanner).
# Usage: build-helper.sh <output-binary>
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
out="${1:?output path}"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
xml="$here/protocol/wlr-foreign-toplevel-management-unstable-v1.xml"
wayland-scanner client-header "$xml" "$tmp/wlr-foreign-toplevel-management-unstable-v1-client-protocol.h"
wayland-scanner private-code  "$xml" "$tmp/protocol.c"
gcc -O2 -Wall -Wextra -Wno-unused-parameter -I"$tmp" \
  "$here/slate-toplevels.c" "$tmp/protocol.c" -lwayland-client -o "$out"
strip "$out"
echo "built $out"
