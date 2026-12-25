# Sourced by build.sh and blender/alab.sh: finds stock Blender 5.2.0.
# find_blender sets BLENDER to its binary and returns 0, or returns 1. It looks
# at $BLENDER, then build/blender-5.2.0-linux-x64 (where ./build.sh --blender
# puts it), ~/Software/blender-5.2.0-linux-x64 and blender on the PATH.
BLENDER_VERSION=5.2.0
BLENDER_VERSION_SHORT=5.2
BLENDER_URL=https://download.blender.org/release/Blender5.2/blender-5.2.0-linux-x64.tar.xz

blender_is_520() {
  [ -x "$1" ] && "$1" -b --factory-startup --version 2>/dev/null | head -1 | grep -q "^Blender $BLENDER_VERSION\b"
}

find_blender() {
  local root=$1 c
  for c in "${BLENDER:-}" "$root/build/blender-$BLENDER_VERSION-linux-x64/blender" \
           "$HOME/Software/blender-$BLENDER_VERSION-linux-x64/blender" "$(command -v blender || true)"; do
    if [ -n "$c" ] && blender_is_520 "$c"; then
      BLENDER=$c
      return 0
    fi
  done
  return 1
}

# find_custom_blender sets BLENDER to the custom Blender build of plan item 4
# (Blender 5.2.0 with Bicycles in place of intern/cycles, from
# tools/blender/build_blender.sh) and returns 0, or returns 1. It looks at
# $BICYCLES_BLENDER, then ~/Software/blender-bicycles/build/bin/blender (the
# script's default) and build/blender-bicycles/build/bin/blender.
find_custom_blender() {
  local root=$1 c
  for c in "${BICYCLES_BLENDER:-}" "$HOME/Software/blender-bicycles/build/bin/blender" \
           "$root/build/blender-bicycles/build/bin/blender"; do
    if [ -n "$c" ] && [ -f "$(dirname "$c")/$BLENDER_VERSION_SHORT/scripts/addons_core/cycles/fur.py" ] && blender_is_520 "$c"; then
      BLENDER=$c
      return 0
    fi
  done
  return 1
}

blender_missing_message() {
  echo "Stock Blender $BLENDER_VERSION was not found. Get it with ./build.sh --blender (downloads the official"
  echo "build from download.blender.org into build/), or point BLENDER at its blender binary."
}
