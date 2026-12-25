#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0
#
# Tests the custom Blender build of plan item 4 (tools/blender/build_blender.sh)
# on the ALab stoat with motion blur, the right way and the wrong way:
#   tools/blender/test_custom_blender.sh [OUT_DIR]
# Each case renders through Blender's own Cycles, which is Bicycles there, and
# must write an image and exit cleanly; the cases that cannot bind the groom
# (no skin, a skin the groom does not fit, no groom, a missing or empty groom
# file) must say why and render without fur, as default Cycles does with
# missing data. A render under a memory cap that spills to a scratch disk must
# give the same pixels as without the cap (oiiotool --diff). An interrupted
# render must stop without a crash.
# Custom Blender: BICYCLES_BLENDER or the places ./blender.sh looks. ALab data:
# ALAB_DIR (default ~/Software/alab), from tools/bicycles/alab_prepare.sh.
# SIZE (default 320), SAMPLES (default 4) and STRAND_STEP (default 8) set the
# wrong-way renders; the full render is at FULL_SIZE (default 640) and
# FULL_SAMPLES (default 16) with every strand, then under FULL_CAPS (GB,
# default 2.5); CAPS (default 1 1.5 2.5) are the caps of the quick render.
set -uo pipefail
ROOT=$(cd "$(dirname "$0")/../.." && pwd)
. "$ROOT/tools/bicycles/blender_env.sh"
OUT=${1:-$ROOT/build/linux/out/custom_blender}
ALAB_DIR=${ALAB_DIR:-$HOME/Software/alab}
SIZE=${SIZE:-320}
SAMPLES=${SAMPLES:-4}
STRAND_STEP=${STRAND_STEP:-8}
FULL_SIZE=${FULL_SIZE:-640}
FULL_SAMPLES=${FULL_SAMPLES:-16}
if ! find_custom_blender "$ROOT"; then
  echo "Error: the custom Blender build was not found. Build it with tools/blender/build_blender.sh, or point"
  echo "BICYCLES_BLENDER at its blender binary."
  exit 1
fi
GROOM=$ALAB_DIR/stoat_1030_from_1024.balb
if [ ! -f "$GROOM" ]; then
  echo "Error: ALab data missing: $GROOM. Get it with: $ROOT/tools/bicycles/alab_prepare.sh $ALAB_DIR"
  exit 1
fi
command -v oiiotool >/dev/null || { echo "Error: oiiotool is missing (openimageio-tools)."; exit 1; }
mkdir -p "$OUT"
FAILED=0

# render NAME CASE WIDTH SAMPLES STRAND_STEP [ENV=VALUE...]: renders one case into $OUT/NAME.png.
render() {
  local name=$1 case=$2 width=$3 samples=$4 step=$5
  shift 5
  rm -f "$OUT/$name.png"
  env "$@" FURTEST_CASE=$case FURTEST_OUT="$OUT/$name.png" "$BLENDER" -b --factory-startup \
    --python "$ROOT/blender/alab_scene.py" --python "$ROOT/tools/blender/fur_hook_case.py" -- \
    --alab "$ALAB_DIR" --groom "$GROOM" --frame 1030 --custom-blender --width "$width" --samples "$samples" \
    --strand-step "$step" > "$OUT/$name.log" 2>&1
  local code=$?
  echo "$code" > "$OUT/$name.code"
  return $code
}
check() {
  local name=$1 want_warning=$2 code
  code=$(cat "$OUT/$name.code")
  if [ "$code" != 0 ] || [ ! -f "$OUT/$name.png" ]; then
    echo "FAIL $name: exit $code, $( [ -f "$OUT/$name.png" ] && echo image || echo no image) (log: $OUT/$name.log)"
    FAILED=1
    return
  fi
  if [ -n "$want_warning" ] && ! grep -q "$want_warning" "$OUT/$name.log"; then
    echo "FAIL $name: no '$want_warning' in $OUT/$name.log"
    FAILED=1
    return
  fi
  if [ -z "$want_warning" ] && grep -q "rendering without fur" "$OUT/$name.log"; then
    echo "FAIL $name: $(grep -m1 'rendering without fur' "$OUT/$name.log")"
    FAILED=1
    return
  fi
  echo "ok   $name: mean $(oiiotool "$OUT/$name.png" --printstats 2>/dev/null | awk '/Stats Avg/ { printf "%.2f %.2f %.2f", $3, $4, $5 }')"
}

render bald disabled "$SIZE" "$SAMPLES" "$STRAND_STEP"; check bald ""
render quick full "$SIZE" "$SAMPLES" "$STRAND_STEP"; check quick ""
if [ -f "$OUT/quick.png" ] && [ -f "$OUT/bald.png" ] && oiiotool "$OUT/quick.png" "$OUT/bald.png" --diff >/dev/null 2>&1; then
  echo "FAIL quick: the same pixels as without fur"
  FAILED=1
fi
render no_material no_material "$SIZE" "$SAMPLES" "$STRAND_STEP"; check no_material ""
render no_skin no_skin "$SIZE" "$SAMPLES" "$STRAND_STEP"; check no_skin "no skin mesh"
render cube_skin cube_skin "$SIZE" "$SAMPLES" "$STRAND_STEP"; check cube_skin "rendering without fur"
render no_groom no_groom "$SIZE" "$SAMPLES" "$STRAND_STEP"; check no_groom "rendering without fur"
render missing_groom missing_groom "$SIZE" "$SAMPLES" "$STRAND_STEP"; check missing_groom "rendering without fur"
render empty_groom empty_groom "$SIZE" "$SAMPLES" "$STRAND_STEP"; check empty_groom "rendering without fur"

# Spilling under a memory cap keeps the picture: the same pixels as without it.
mkdir -p "$OUT/scratch"
for cap in ${CAPS:-1 1.5 2.5}; do
  render "cap_$cap" full "$SIZE" "$SAMPLES" "$STRAND_STEP" BICYCLES_MEMORY_CAP_GB=$cap BICYCLES_SCRATCH="$OUT/scratch" \
    BICYCLES_MEMORY_HEADROOM_GB=${BICYCLES_MEMORY_HEADROOM_GB:-0.5}
  code=$(cat "$OUT/cap_$cap.code")
  if [ "$code" = 0 ] && [ -f "$OUT/cap_$cap.png" ]; then
    if oiiotool "$OUT/quick.png" "$OUT/cap_$cap.png" --diff >/dev/null 2>&1; then
      echo "ok   cap_$cap: same pixels as without the cap"
    else
      echo "FAIL cap_$cap: pixels differ from the render without the cap"
      FAILED=1
    fi
  elif grep -q "The picture is kept" "$OUT/cap_$cap.log"; then
    echo "ok   cap_$cap: stopped with the memory report, no picture changed"
  else
    echo "FAIL cap_$cap: exit $code without the memory report (log: $OUT/cap_$cap.log)"
    FAILED=1
  fi
done

# An interrupted render stops without a crash.
FURTEST_CASE=full FURTEST_OUT="$OUT/interrupted.png" "$BLENDER" -b --factory-startup \
  --python "$ROOT/blender/alab_scene.py" --python "$ROOT/tools/blender/fur_hook_case.py" -- \
  --alab "$ALAB_DIR" --groom "$GROOM" --frame 1030 --custom-blender --width "$SIZE" --samples 64 \
  > "$OUT/interrupted.log" 2>&1 &
PID=$!
sleep ${INTERRUPT_AFTER:-60}
kill -INT $PID 2>/dev/null
wait $PID
code=$?
if [ $code -ge 128 ] && [ $code != 130 ]; then
  echo "FAIL interrupted: exit $code (signal $((code - 128)))"
  FAILED=1
else
  echo "ok   interrupted: exit $code"
fi

# The full stoat, every strand, with motion blur: the picture.
render full full "$FULL_SIZE" "$FULL_SAMPLES" 1; check full ""
# Every strand under memory caps: the same pixels as without one, or the memory report.
for cap in ${FULL_CAPS:-2.5}; do
  render "full_cap_$cap" full "$FULL_SIZE" "$FULL_SAMPLES" 1 BICYCLES_MEMORY_CAP_GB=$cap BICYCLES_SCRATCH="$OUT/scratch" \
    BICYCLES_MEMORY_HEADROOM_GB=${BICYCLES_MEMORY_HEADROOM_GB:-0.5}
  code=$(cat "$OUT/full_cap_$cap.code")
  if [ "$code" = 0 ] && [ -f "$OUT/full_cap_$cap.png" ]; then
    if oiiotool "$OUT/full.png" "$OUT/full_cap_$cap.png" --diff >/dev/null 2>&1; then
      echo "ok   full_cap_$cap: every strand, same pixels as without the cap"
    else
      echo "FAIL full_cap_$cap: pixels differ from the render without the cap"
      FAILED=1
    fi
  elif grep -q "The picture is kept" "$OUT/full_cap_$cap.log"; then
    echo "ok   full_cap_$cap: stopped with the memory report, no picture changed"
  else
    echo "FAIL full_cap_$cap: exit $code without the memory report (log: $OUT/full_cap_$cap.log)"
    FAILED=1
  fi
done
[ $FAILED = 0 ] && echo "All custom Blender tests passed: $OUT" || echo "Some custom Blender tests failed: $OUT"
exit $FAILED
