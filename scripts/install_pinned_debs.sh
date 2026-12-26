#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Lusoris
# SPDX-License-Identifier: EUPL-1.2
# Install the Ubuntu packages of a sha256 list; packages already in the cache need no network.
# usage: install_pinned_debs.sh <sha256 list of pool paths> <cache directory>
set -euo pipefail

pins=$1
cache=$2
# The digest decides what is installed, so a mirror needs no trust of its own.
read -r -a mirrors <<< "${DEB_MIRRORS:-http://azure.archive.ubuntu.com/ubuntu http://archive.ubuntu.com/ubuntu}"

matches() {
  [ -f "$2" ] && echo "$1  $2" | sha256sum --check --status -
}

# fetch <digest> <pool path> <target> <seconds> [more curl limits...]
fetch() {
  local digest=$1 path=$2 target=$3 seconds=$4 mirror
  shift 4
  for mirror in "${mirrors[@]}"; do
    if curl --fail --silent --show-error --connect-timeout 10 --max-time "$seconds" "$@" \
      --output "$target.part" "$mirror/$path" && matches "$digest" "$target.part"; then
      mv "$target.part" "$target"
      echo "downloaded ${path##*/} from $mirror"
      return 0
    fi
    rm -f "$target.part"
    echo "::warning::${path##*/}: $mirror was too slow, failed or sent other content"
  done
  return 1
}

mkdir -p "$cache"
debs=()
while read -r digest path || [ -n "$digest" ]; do
  target="$cache/${path##*/}"
  if matches "$digest" "$target"; then
    echo "cached ${path##*/}"
  # Leave a mirror below 200 kB/s after 10 s; accept a slow one only when all are slow.
  elif ! fetch "$digest" "$path" "$target" 60 --speed-limit 200000 --speed-time 10 \
    && ! fetch "$digest" "$path" "$target" 90; then
    echo "::error::${path##*/}: no mirror delivered the pinned package"
    exit 1
  fi
  debs+=("$target")
done < "$pins"
if [ "${#debs[@]}" -eq 0 ]; then
  echo "::error::$pins lists no package"
  exit 1
fi
sudo dpkg --install "${debs[@]}"
