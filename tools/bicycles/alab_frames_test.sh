#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0
#
# Tests the ALab stoat bound at frame 1024 and rendered at other frames, on the
# real ALab data: 10 frames before the bind frame (1014) and the clip's last
# baked frame (1057), the right way and the wrong way.
#
# Usage: tools/bicycles/alab_frames_test.sh ALAB_DIR BIN_DIR OUT_DIR
# ALAB_DIR is what tools/bicycles/alab_prepare.sh made. Every case must end with
# the expected exit code: a crash (128 + signal), an out-of-memory kill or a
# Python traceback fails the test. RUNNER, when set, is put in front of every
# bicycles_alabtest run, as in alab_test.sh (ALAB_DIR must then be seen at the
# same path); the exporter runs on this machine's python3 with usd-core.
# ALab: Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.
set -uo pipefail

if [ $# -ne 3 ]; then
  echo "Usage: $0 ALAB_DIR BIN_DIR OUT_DIR"
  exit 1
fi
ALAB="$(cd "$1" 2>/dev/null && pwd)" || { echo "No ALab data in $1: run tools/bicycles/alab_prepare.sh first."; exit 1; }
BIN="$(cd "$2" && pwd)/bicycles_alabtest"
mkdir -p "$3"
OUT="$(cd "$3" && pwd)"
HERE="$(cd "$(dirname "$0")" && pwd)"
read -r -a RUN <<< "${RUNNER:-}"
FAILED=0

for f in stoat_1014_from_1024_motion.balb stoat_1057_from_1024_motion.balb baked_procedurals/clip.usd; do
  if [ ! -f "$ALAB/$f" ]; then
    echo "$ALAB lacks $f: run tools/bicycles/alab_prepare.sh again."
    exit 1
  fi
done

check() {
  local name="$1" want="$2"
  shift 2
  "$@" > "$OUT/$name.log" 2>&1
  local got=$?
  if grep -q '^Traceback' "$OUT/$name.log"; then
    echo "FAIL  $name: a Python traceback (log in $OUT/$name.log)"
    FAILED=1
  elif [ "$got" = "$want" ]; then
    echo "ok    $name (exit $got)"
  else
    echo "FAIL  $name: exit $got, expected $want (log in $OUT/$name.log)"
    FAILED=1
  fi
}

check_log() {
  local name="$1" pattern="$2"
  if grep -Eq "$pattern" "$OUT/$name.log"; then
    echo "ok    $name log has: $pattern"
  else
    echo "FAIL  $name: no line matching \"$pattern\" in $OUT/$name.log"
    FAILED=1
  fi
}

# The exporter the wrong way: each stops before the slow work with a message.
GEO=techvar_assets/fragment/geocache/animbase/stoat/render_high/cache/mk020_0281_geocache_animbase_stoat_render_high_cache/cache.usda
CAM=techvar_assets/fragment/cameracache/animbase/camera01/base/cache/mk020_0281_cameracache_animbase_camera01_base_cache.usd
export_case() {
  local name="$1" want="$2" fur="$3"
  shift 3
  check "$name" "$want" python3 -I "$HERE/alab_export.py" --fur "$fur" "$ALAB/baked_procedurals/stoat.usd" \
    --geo "$ALAB/$GEO" --camera "$ALAB/$CAM" --output "$OUT/$name.balb" "$@"
  if [ -e "$OUT/$name.balb" ]; then
    echo "FAIL  $name: wrote $OUT/$name.balb"
    FAILED=1
  fi
}
CLIP="$ALAB/baked_procedurals/clip.usd"
export_case export_after_clip 1 "$CLIP" --frame 1058 --bind-frame 1024
check_log export_after_clip "time 1058 is outside the frames it is baked at \(1004 to 1057\)"
export_case export_before_clip 1 "$CLIP" --frame 1003 --bind-frame 1024
check_log export_before_clip "time 1003 is outside the frames it is baked at"
export_case export_bind_after_clip 1 "$CLIP" --frame 1030 --bind-frame 2000
check_log export_bind_after_clip "time 2000 is outside the frames it is baked at"
export_case export_shutter_past_skin 1 "$CLIP" --frame 1057 --bind-frame 1024 --motion-steps 3 --shutter 10
check_log export_shutter_past_skin "skin .*: time 1062 is outside the frames it is baked at"
export_case export_frame_nan 2 "$CLIP" --frame nan
export_case export_frame_negative 2 "$CLIP" --frame -1
export_case export_bind_fraction 2 "$CLIP" --frame 1030 --bind-frame 1024.5
# A payload file missing: USD only warns and gives fur of other frames, so the
# exporter must stop. The clip files are linked into a folder whose payload
# folder holds 1024 alone.
CL="$OUT/clip_missing_payload"
rm -rf "$CL"
mkdir -p "$CL/payload"
for f in clip.usd clip.manifest.usd clip.topology.usd; do
  ln -s "$ALAB/baked_procedurals/$f" "$CL/$f"
done
ln -s "$ALAB/baked_procedurals/payload/stoat_body_main.1024.usd" "$CL/payload/"
export_case export_missing_payload 1 "$CL/clip.usd" --frame 1014 --bind-frame 1024
check_log export_missing_payload "the file holding time 1014 \(payload/stoat_body_main.1014.usd, a value clip of .*\) is missing"
export_case export_missing_bind_payload 1 "$CL/clip.usd" --frame 1024 --bind-frame 1044
check_log export_missing_bind_payload "the file holding time 1044 .* is missing"

# The renders, every fourth strand to keep them short: the deformed fur must stay
# within 15 cm of ALab's baked fur at the worst point (the tail tuft, which ALab
# moves with secondary motion of its own) and within 0.01 cm at the median.
R0=(--samples 4 --width 320 --strand-step 4)
R=("${R0[@]}" --aim-skin 2)
for F in 1014 1057; do
  IN="$ALAB/stoat_${F}_from_1024_motion.balb"
  check "frame_$F" 0 "${RUN[@]}" "$BIN" --input "$IN" --compare 1 --max-error 15 --output "$OUT/frame_$F.png" "${R[@]}"
  check_log "frame_$F" "^Motion blur: 3 motion steps over a shutter of 0.5 frames"
  check_log "frame_$F" "^Fur against reference, all .*median 0\.00[0-9]"
  check "frame_${F}_tight" 4 "${RUN[@]}" "$BIN" --input "$IN" --compare 1 --max-error 0.5 --output "$OUT/x.png" "${R[@]}"
  check "frame_${F}_tiny_cap" 2 "${RUN[@]}" env BICYCLES_MEMORY_CAP_GB=0.05 BICYCLES_MEMORY_HEADROOM_GB=0.01 \
    "$BIN" --input "$IN" --output "$OUT/x.png" "${R[@]}"
  check "frame_${F}_scratch_missing" 0 "${RUN[@]}" env BICYCLES_SCRATCH="$OUT/no/such/dir" \
    "$BIN" --input "$IN" --output "$OUT/x.png" "${R[@]}"
  check "frame_${F}_cancelled" 3 "${RUN[@]}" "$BIN" --input "$IN" --output "$OUT/x.png" \
    --cancel-after 0.05 --samples 4096 --width 640 --strand-step 4
  check "frame_${F}_no_skin" 0 "${RUN[@]}" "$BIN" --input "$IN" --no-skin 1 --output "$OUT/frame_${F}_no_skin.png" "${R0[@]}"
  check_log "frame_${F}_no_skin" "WARNING.*no skin mesh to bind the groom to, rendering without fur"
done

if [ "$FAILED" = 0 ]; then
  echo "All ALab frame cases passed."
fi
exit "$FAILED"
