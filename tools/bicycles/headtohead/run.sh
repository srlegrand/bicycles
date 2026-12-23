#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0
#
# The head-to-head (plan item 1): the ALab stoat with motion blur through stock
# Cycles 5.2.0 and through Bicycles at its defaults (spill only, no rung that
# changes the picture), on this box, under the same memory limits, set as a
# farm sets them: a cgroup memory limit around the process (systemd-run --user
# --scope -p MemoryMax=..., or a cgroup v2 or v1 directory of our own when
# systemd cannot). Bicycles reads that limit itself; no BICYCLES_MEMORY_CAP_GB.
# Prints a table: exit, peak anonymous RAM, peak cgroup memory, time, and
# whether each capped picture is the same as that side's picture without a
# limit (oiiotool --diff).
#   tools/bicycles/headtohead/run.sh [--limits "5 4 3"] [--strand-step N] [--out DIR]
# --strand-step 2 renders every second strand on both sides (half the fur), for
# boxes where stock Cycles does not fit the whole stoat even without a limit.
# Needs: build/linux/bin/bicycles_alabtest, the stock build
# (tools/bicycles/headtohead/build_stock.sh, STOCK_BIN), the ALab exports
# (tools/bicycles/alab_prepare.sh) and the stoat's baked fur cache
# (tools/bicycles/headtohead/bake_fur.py, ALAB_DIR/stoat_1030_baked.bfrb).
# ALab: Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.
# ASWF Asset License (https://dpel.aswf.io/alab/alab-license).
set -uo pipefail
cd "$(dirname "$0")/../../.."
ROOT=$PWD
ALAB_DIR=${ALAB_DIR:-$HOME/Software/alab}
STOCK_BIN=${STOCK_BIN:-$ROOT/build/cycles-stock/bin/stock_alabtest}
BIC_BIN=${BIC_BIN:-$ROOT/build/linux/bin/bicycles_alabtest}
LIMITS="5 4 3"
STEP=1
OUT=$ROOT/build/headtohead
while [ $# -gt 0 ]; do
  case "$1" in
    --limits) LIMITS=$2; shift 2 ;;
    --strand-step) STEP=$2; shift 2 ;;
    --out) OUT=$2; shift 2 ;;
    \#*) break ;;
    *) echo "unknown option $1"; exit 1 ;;
  esac
done
SCENE=$ALAB_DIR/stoat_1030_from_1024_motion.balb
BAKED=$ALAB_DIR/stoat_1030_baked.bfrb
[ -f "$SCENE" ] || { echo "$SCENE is missing: run tools/bicycles/alab_prepare.sh $ALAB_DIR first."; exit 1; }
[ -x "$BIC_BIN" ] || { echo "$BIC_BIN is missing: build Bicycles first (./build.sh)."; exit 1; }
command -v oiiotool >/dev/null || { echo "oiiotool is missing: install openimageio-tools (Ubuntu) or OpenImageIO-utils (Rocky)."; exit 1; }
# Binaries built by ./build.sh need its container's libraries: then every
# render runs in that container, its memory limited by the container engine
# (podman/docker --memory, a cgroup limit as on a farm).
ENGINE=$(command -v podman || command -v docker || true)
IMAGE=bicycles-dev:ubuntu24.04-blender5.2.0-libs-embree4.4.0-bicycles
CONTAINER=0
if ldd "$BIC_BIN" 2>/dev/null | grep -q 'not found'; then
  [ -n "$ENGINE" ] && "$ENGINE" image inspect "$IMAGE" >/dev/null 2>&1 || {
    echo "$BIC_BIN needs build.sh's container ($IMAGE), which is not there: run ./build.sh first."; exit 1; }
  CONTAINER=1
fi
if [ ! -x "$STOCK_BIN" ]; then
  echo "Building stock Cycles 5.2.0 beside Bicycles (once, into build/cycles-stock)."
  if [ "$CONTAINER" = 1 ]; then
    "$ENGINE" run --rm -v "$ROOT":"$ROOT":Z -w "$ROOT" "$IMAGE" \
      tools/bicycles/headtohead/build_stock.sh "$ROOT/build/cycles-stock-src" "$ROOT/build/cycles-stock" || exit 1
  else
    tools/bicycles/headtohead/build_stock.sh "$ROOT/build/cycles-stock-src" "$ROOT/build/cycles-stock" "${STOCK_PREFIX:-/opt/ocio}" || exit 1
  fi
fi
if [ ! -f "$BAKED" ]; then
  echo "Baking the stoat's fur at the cache frames stock Cycles reads (once, about 1 GB into $ALAB_DIR)."
  python3 -c "import pxr, numpy" 2>/dev/null || { echo "python3 lacks usd-core or numpy: python3 -m pip install --user usd-core numpy scipy"; exit 1; }
  (cd "$ALAB_DIR" && python3 -I "$ROOT/tools/bicycles/headtohead/bake_fur.py" \
    --fur baked_procedurals/clip.usd baked_procedurals/stoat.usd \
    --geo techvar_assets/fragment/geocache/animbase/stoat/render_high/cache/mk020_0281_geocache_animbase_stoat_render_high_cache/cache.usda \
    --frame 1030 --output "$BAKED") || exit 1
fi
mkdir -p "$OUT" "$OUT/scratch"
RARGS=(--width "${WIDTH:-960}" --samples "${SAMPLES:-16}" --aim-skin 2 --strand-step "$STEP")

# Runs "$@" under a cgroup memory limit of $1 GiB ("none": no limit). Sets
# CG_PEAK (bytes, the cgroup's own peak, page cache included) and CG_OOM (OOM
# kills in the cgroup).
CG_PEAK=0 CG_OOM=0
v1_dir() { sed -n 's/^[0-9]*:memory:\(.*\)$/\1/p' /proc/self/cgroup | head -1; }
v2_dir() { sed -n 's/^0::\(.*\)$/\1/p' /proc/self/cgroup | head -1; }
limited() {
  local gb=$1; shift
  CG_PEAK=0 CG_OOM=0
  if [ "$CONTAINER" = 1 ]; then
    local mem=()
    [ "$gb" != none ] && mem=(--memory "${gb}g" --memory-swap "${gb}g")
    "$ENGINE" run --rm "${mem[@]}" -v "$ROOT":"$ROOT":Z -v "$ALAB_DIR":"$ALAB_DIR":ro,Z -w "$ROOT" "$IMAGE" "$@"
    return $?
  fi
  if [ "$gb" = none ]; then "$@"; return $?; fi
  local bytes; bytes=$(awk -v g="$gb" 'BEGIN { printf "%.0f", g * 1073741824 }')
  local base cg rc
  if [ -f /sys/fs/cgroup/cgroup.controllers ] && base=/sys/fs/cgroup$(v2_dir) && [ -w "$base" ]; then
    cg=$base/bicycles-h2h-$$-$RANDOM; mkdir "$cg" || return 125
    echo "$bytes" > "$cg/memory.max"; echo 0 > "$cg/memory.swap.max" 2>/dev/null
    sh -c 'echo $$ > "$1/cgroup.procs" && shift && exec "$@"' sh "$cg" "$@"; rc=$?
    CG_PEAK=$(cat "$cg/memory.peak" 2>/dev/null || echo 0)
    CG_OOM=$(sed -n 's/^oom_kill //p' "$cg/memory.events" 2>/dev/null || echo 0)
    rmdir "$cg" 2>/dev/null; return $rc
  fi
  base=/sys/fs/cgroup/memory$(v1_dir)
  if [ -w "$base" ]; then
    cg=$base/bicycles-h2h-$$-$RANDOM; mkdir "$cg" || return 125
    echo "$bytes" > "$cg/memory.limit_in_bytes"
    sh -c 'echo $$ > "$1/cgroup.procs" && shift && exec "$@"' sh "$cg" "$@"; rc=$?
    CG_PEAK=$(cat "$cg/memory.max_usage_in_bytes" 2>/dev/null || echo 0)
    CG_OOM=$(sed -n 's/^oom_kill //p' "$cg/memory.oom_control" 2>/dev/null || echo 0)
    rmdir "$cg" 2>/dev/null; return $rc
  fi
  if command -v systemd-run >/dev/null && systemd-run --user --scope -q true 2>/dev/null; then
    systemd-run --user --scope -q -p MemoryMax="$bytes" -p MemorySwapMax=0 "$@"; return $?
  fi
  echo "No way to set a cgroup memory limit here (no writable cgroup, no systemd user scope)." >&2
  return 125
}

# One render: SIDE (stock or bicycles), LIMIT in GiB or none.
ROWS=()
render() {
  local side=$1 gb=$2 img="$OUT/${1}_s${STEP}_${2}.png" log="$OUT/${1}_s${STEP}_${2}.log" rc
  rm -f "$img"
  if [ "$side" = stock ]; then
    limited "$gb" "$STOCK_BIN" --input "$SCENE" --baked-fur "$BAKED" --output "$img" "${RARGS[@]}" >"$log" 2>&1
  else
    limited "$gb" env -u BICYCLES_MEMORY_CAP_GB -u BICYCLES_LADDER_MOTION_KEYS -u BICYCLES_LADDER_LINEAR_CURVES \
      -u BICYCLES_STRAND_LOD_KEEP BICYCLES_SCRATCH="$OUT/scratch" BICYCLES_MEMORY_HEADROOM_GB="${HEADROOM_GB:-0.5}" \
      "$BIC_BIN" --input "$SCENE" --output "$img" "${RARGS[@]}" >"$log" 2>&1
  fi
  rc=$?
  local peak time result same=-
  peak=$(sed -n 's/^Peak anonymous RSS \([0-9.]*\) MiB$/\1/p' "$log" | tail -1)
  time=$(sed -n 's/^Time \([0-9.]*\) s$/\1/p' "$log" | tail -1)
  case $rc in
    0) result=rendered ;;
    2) result="stopped, clean error" ;;
    137) result="OOM-killed" ;;
    *) if [ "$rc" -gt 128 ]; then result="crashed (signal $((rc - 128)))"; else result="exit $rc"; fi ;;
  esac
  [ "${CG_OOM:-0}" != 0 ] && [ "$rc" != 0 ] && result="OOM-killed"
  if [ "$rc" = 0 ] && [ "$gb" != none ] && [ -f "$OUT/${side}_s${STEP}_none.png" ]; then
    if oiiotool "$OUT/${side}_s${STEP}_none.png" "$img" --diff --fail 0 --failpercent 0 >/dev/null 2>&1; then same=yes; else same=NO; fi
  fi
  local cgmb=-
  [ "${CG_PEAK:-0}" != 0 ] && cgmb=$(awk -v b="$CG_PEAK" 'BEGIN { printf "%.0f", b / 1048576 }')
  ROWS+=("$(printf '| %-8s | %-5s | %-22s | %8s | %8s | %7s | %-4s |' "$side" "$gb" "$result" "${peak:--}" "$cgmb" "${time:--}" "$same")")
  echo "${ROWS[-1]}"
}

echo "| Renderer | Limit GiB | Result | Peak anon MiB | Peak cgroup MiB | Time s | Same picture as unlimited |"
echo "| --- | --- | --- | --- | --- | --- | --- |"
for side in stock bicycles; do
  render "$side" none
  for gb in $LIMITS; do render "$side" "$gb"; done
done
# The side-by-side picture: stock without a limit beside Bicycles under the lowest limit it rendered at.
best=none
for gb in $LIMITS; do [ -f "$OUT/bicycles_s${STEP}_$gb.png" ] && best=$gb; done
if [ -f "$OUT/stock_s${STEP}_none.png" ] && [ -f "$OUT/bicycles_s${STEP}_$best.png" ]; then
  oiiotool "$OUT/stock_s${STEP}_none.png" "$OUT/bicycles_s${STEP}_$best.png" --mosaic 2x1 -o "$OUT/side_by_side_s${STEP}.png" >/dev/null 2>&1 &&
    echo "Side by side (stock Cycles without a limit | Bicycles under $best GiB): $OUT/side_by_side_s${STEP}.png"
fi
{ echo "| Renderer | Limit GiB | Result | Peak anon MiB | Peak cgroup MiB | Time s | Same picture as unlimited |"
  echo "| --- | --- | --- | --- | --- | --- | --- |"
  printf '%s\n' "${ROWS[@]}"; } > "$OUT/table_s${STEP}.md"
echo "Table: $OUT/table_s${STEP}.md"
