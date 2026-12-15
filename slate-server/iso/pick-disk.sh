#!/bin/sh
# Runs inside the Debian installer before partitioning. If the PC has exactly one disk besides the
# installer stick, pre-select it; otherwise leave the choice to the person installing.
# The installer always shows a final "write the changes to disk?" confirmation either way.
src=$(grep ' /cdrom ' /proc/mounts | cut -d' ' -f1)
case "$src" in
  /dev/nvme*|/dev/mmcblk*) stick=$(echo "$src" | sed 's/p[0-9]*$//') ;;
  /dev/sd*|/dev/vd*)       stick=$(echo "$src" | sed 's/[0-9]*$//') ;;
  *)                       stick="" ;;      # booted from a (virtual) CD drive
esac
disks=""
for d in $(list-devices disk); do
  [ -n "$stick" ] && [ "$d" = "$stick" ] && continue
  disks="$disks $d"
done
set -- $disks
if [ "$#" -eq 1 ]; then
  debconf-set partman-auto/disk "$1"
  logger -t slate "only one disk ($1): selected it"
else
  logger -t slate "$# disks found:$disks; asking which to use"
fi
exit 0
