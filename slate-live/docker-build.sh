#!/usr/bin/env bash
# Builds slate.iso inside a throwaway Debian trixie container.
# Run from WSL (or any Linux) with Docker available. --privileged is needed for the chroot mounts.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)      # the folder holding slate-shell and slate-live
bash "$ROOT/slate-live/get-debian.sh"       # from Docker Hub, or a mirror when Docker Hub is down

docker run --rm --privileged \
  -v "$ROOT":/work -w /work/slate-live \
  -e SLATE_VERSION -e SLATE_COMMIT \
  debian:trixie \
  bash -c 'apt-get update && apt-get install -y --no-install-recommends live-build wget unzip ca-certificates gcc libc6-dev libwayland-dev libwayland-bin && bash ./build.sh'
