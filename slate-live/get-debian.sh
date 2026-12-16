#!/usr/bin/env bash
# Makes sure the debian:trixie image is on this machine, so "docker run debian:trixie" doesn't need
# Docker Hub. Docker Hub has outages where every pull fails with "authentication required"; the same
# official image is also published on Amazon's and Google's public mirrors, so try those in turn and
# tag the result as debian:trixie. Used by docker-build.sh and the Slate Server release workflow.
set -uo pipefail
want=debian:trixie
if docker image inspect "$want" >/dev/null 2>&1; then exit 0; fi
for src in docker.io/library/debian:trixie public.ecr.aws/docker/library/debian:trixie mirror.gcr.io/library/debian:trixie; do
  for try in 1 2; do
    if docker pull -q "$src"; then
      [ "$src" = docker.io/library/debian:trixie ] || docker tag "$src" "$want"
      echo "Using Debian 13 from $src"
      exit 0
    fi
    sleep 5
  done
  echo "Couldn't download Debian 13 from $src; trying the next source" >&2
done
echo "Couldn't download Debian 13 from Docker Hub or its mirrors. Try again later." >&2
exit 1
