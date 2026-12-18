#!/usr/bin/env bash
# Downloads the Gaffer release named in tools/bicycles/gaffer.env, checks its
# SHA-256 and unpacks it into DEST (default build/gaffer), ready for
# build.sh --gaffer to build against: tools/bicycles/gaffer_fetch.sh [DEST]
# Prints the Gaffer root on its last line.
set -euo pipefail
cd "$(dirname "$0")/../.."
. tools/bicycles/gaffer.env
DEST=${1:-build/gaffer}
ROOT="$DEST/gaffer-$GAFFER_VERSION-linux"
TARBALL="$DEST/gaffer-$GAFFER_VERSION-linux.tar.gz"
mkdir -p "$DEST"
command -v python3 >/dev/null || { echo "python3 is missing: install it and run again." >&2; exit 1; }

if [ ! -f "$ROOT/bin/gaffer" ]; then
  for tool in curl sha256sum tar; do
    command -v "$tool" >/dev/null || { echo "$tool is missing: install it and run again." >&2; exit 1; }
  done
  if [ ! -f "$TARBALL" ] || ! echo "$GAFFER_SHA256  $TARBALL" | sha256sum -c --status; then
    echo "Downloading Gaffer $GAFFER_VERSION (about 540 MB) from $GAFFER_URL" >&2
    if ! curl -fL --retry 3 -o "$TARBALL.part" "$GAFFER_URL"; then
      echo "Could not download Gaffer $GAFFER_VERSION. Download $GAFFER_URL by hand and put it at $TARBALL." >&2
      exit 1
    fi
    mv "$TARBALL.part" "$TARBALL"
  fi
  if ! echo "$GAFFER_SHA256  $TARBALL" | sha256sum -c --status; then
    echo "$TARBALL does not have the SHA-256 in tools/bicycles/gaffer.env: delete it and run again." >&2
    exit 1
  fi
  echo "Unpacking Gaffer $GAFFER_VERSION into $DEST" >&2
  rm -rf "$ROOT.part" && mkdir -p "$ROOT.part"
  tar xzf "$TARBALL" -C "$ROOT.part" --strip-components=1
  rm -rf "$ROOT" && mv "$ROOT.part" "$ROOT"
fi
# After unpacking: the fix writes absolute paths, so builds must see Gaffer at
# this same path (build.sh mounts the repository at its own path).
FIXED="$ROOT/.bicycles-cmake-fixed"
if [ "$(cat "$FIXED" 2>/dev/null)" != "$(cd "$ROOT" && pwd)" ]; then
  python3 -I tools/bicycles/gaffer_cmake_fix.py "$ROOT" >&2
  (cd "$ROOT" && pwd) > "$FIXED"
fi
echo "$(cd "$ROOT" && pwd)"
