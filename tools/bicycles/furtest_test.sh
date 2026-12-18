#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0
#
# Tests bicycles_furtest the right way and the wrong way. Every case must end
# with the expected exit code: a crash (128 + signal), an out-of-memory kill or
# a binary that cannot start (127) fails the test.
#
# Usage: tools/bicycles/furtest_test.sh BIN_DIR OUT_DIR
# RUNNER, when set, is put in front of every bicycles_furtest run: build.sh
# --test sets it to the build container, since the binaries need the
# container's libraries. BIN_DIR and OUT_DIR must then be paths the container
# sees at the same place.
set -uo pipefail

BIN="$(cd "$1" && pwd)/bicycles_furtest"
mkdir -p "$2"
OUT="$(cd "$2" && pwd)"
read -r -a RUN <<< "${RUNNER:-}"
FAILED=0

check() {
  local name="$1" want="$2"
  shift 2
  "${RUN[@]}" "$@" > "$OUT/$name.log" 2>&1
  local got=$?
  if [ "$got" = "$want" ]; then
    echo "ok    $name (exit $got)"
  else
    echo "FAIL  $name: exit $got, expected $want (log in $OUT/$name.log)"
    FAILED=1
  fi
}

# The log of case NAME holds no line matching PATTERN (grep -E).
check_no_log() {
  local name="$1" pattern="$2"
  if grep -Eq "$pattern" "$OUT/$name.log"; then
    echo "FAIL  $name: a line matches \"$pattern\" in $OUT/$name.log"
    FAILED=1
  else
    echo "ok    $name log has no: $pattern"
  fi
}

# The log of case NAME holds a line matching PATTERN (grep -E).
check_log() {
  local name="$1" pattern="$2"
  if grep -Eq "$pattern" "$OUT/$name.log"; then
    echo "ok    $name log has: $pattern"
  else
    echo "FAIL  $name: no line matching \"$pattern\" in $OUT/$name.log"
    FAILED=1
  fi
}

# The log of case NAME holds from MIN to MAX lines matching PATTERN (grep -E).
check_count() {
  local name="$1" pattern="$2" min="$3" max="$4" n
  n=$(grep -Ec "$pattern" "$OUT/$name.log")
  if [ "$n" -ge "$min" ] && [ "$n" -le "$max" ]; then
    echo "ok    $name log has $n lines matching: $pattern"
  else
    echo "FAIL  $name: $n lines match \"$pattern\", expected $min to $max (log in $OUT/$name.log)"
    FAILED=1
  fi
}

# The peak RSS of case NAME (bicycles_furtest's "Peak RSS" line) stayed at or
# under CAP_GB: the render never held more than its memory budget.
check_peak() {
  local name="$1" cap_gb="$2" peak
  peak=$(sed -n 's/^Peak RSS \([0-9.]*\) MiB$/\1/p' "$OUT/$name.log" | tail -1)
  if [ -n "$peak" ] && awk -v p="$peak" -v c="$cap_gb" 'BEGIN { exit !(p <= c * 1024) }'; then
    echo "ok    $name peak RSS $peak MiB under the $cap_gb GB cap"
  else
    echo "FAIL  $name: peak RSS ${peak:-unknown} MiB over the $cap_gb GB cap (log in $OUT/$name.log)"
    FAILED=1
  fi
}

R=(--samples 4 --width 160 --height 120)
check good 0 "$BIN" --strands 5000 --cvs 8 --output "$OUT/good.png" "${R[@]}"
check_log good "^Fur: 5000 strands rendered"

# Arguments.
check missing_value 1 "$BIN" --strands
check unknown_option 1 "$BIN" --frobnicate 1
check negative_strands 1 "$BIN" --strands -5
check text_strands 1 "$BIN" --strands lots
check float_strands 1 "$BIN" --strands 1e6
check overflow_strands 1 "$BIN" --strands 99999999999
check negative_cvs 1 "$BIN" --cvs -1
check zero_samples 1 "$BIN" --samples 0
check zero_width 1 "$BIN" --width 0
check huge_height 1 "$BIN" --height 100000
check zero_chunk 1 "$BIN" --chunk 0
check negative_cancel 1 "$BIN" --cancel-after -1

# An empty groom or a missing skin renders without fur and logs a warning.
check empty_groom 0 "$BIN" --strands 0 --output "$OUT/empty_groom.png" "${R[@]}"
check_log empty_groom "WARNING.*the groom has no strands, rendering without fur"
check_log empty_groom "^Fur: 0 strands rendered"
check no_skin 0 "$BIN" --strands 5000 --no-skin 1 --output "$OUT/no_skin.png" "${R[@]}"
check_log no_skin "WARNING.*no skin mesh to bind the groom to, rendering without fur"
check_log no_skin "^Fur: 0 strands rendered"

# A subdivision skin: the fur binds to its cage (Catmull-Clark with OpenSubdiv,
# linear without), with motion blur. A cage corner outside its vertices is a
# host bug: the skin renders without faces and the fur without strands, with a
# warning each, instead of a crash.
check subdiv_skin 0 "$BIN" --strands 5000 --cvs 8 --subdiv 1 --output "$OUT/subdiv_skin.png" "${R[@]}"
check_log subdiv_skin "^Fur: 5000 strands rendered"
check subdiv_broken 0 "$BIN" --strands 5000 --cvs 8 --subdiv 2 --output "$OUT/subdiv_broken.png" "${R[@]}"
check_log subdiv_broken "WARNING.*subdivision skin corner .* is not one of its .* vertices, rendering without fur"
check_log subdiv_broken "WARNING.*Mesh skin: subdivision face corner .* rendering it without faces"
check bad_subdiv 1 "$BIN" --subdiv 3
check subdiv_cancelled 3 "$BIN" --strands 50000 --cvs 8 --subdiv 1 --samples 4096 --width 640 --height 480 \
  --cancel-after 0.05 --output "$OUT/x.png"
check subdiv_tiny_cap 2 env BICYCLES_MEMORY_CAP_GB=0.05 BICYCLES_MEMORY_HEADROOM_GB=0.01 \
  "$BIN" --strands 100000 --cvs 8 --subdiv 1 --output "$OUT/x.png" "${R[@]}"

# Strands with fewer than 2 control points do not validate: the frame stops.
check zero_cv 2 "$BIN" --strands 100 --cvs 0 --output "$OUT/x.png" "${R[@]}"
check one_cv 2 "$BIN" --strands 100 --cvs 1 --output "$OUT/x.png" "${R[@]}"
check two_cv 0 "$BIN" --strands 5000 --cvs 2 --output "$OUT/two_cv.png" "${R[@]}"

# A groom too big for memory stops before it is built, not with an OOM kill.
check huge_groom 2 "$BIN" --strands 2000000000 --cvs 1024 --output "$OUT/x.png" "${R[@]}"
check_log huge_groom "over the memory budget"
check huge_groom_capped 2 env BICYCLES_MEMORY_CAP_GB=0.1 BICYCLES_MEMORY_HEADROOM_GB=0.01 \
  "$BIN" --strands 2000000 --cvs 8 --output "$OUT/x.png" "${R[@]}"
check_log huge_groom_capped "over the memory budget"

# Memory cap far too small for the render, scratch directory missing, cancel.
check tiny_cap 2 env BICYCLES_MEMORY_CAP_GB=0.05 BICYCLES_MEMORY_HEADROOM_GB=0.01 \
  "$BIN" --strands 100000 --cvs 8 --output "$OUT/x.png" "${R[@]}"
check scratch_missing 0 env BICYCLES_SCRATCH="$OUT/no/such/dir" \
  "$BIN" --strands 5000 --cvs 8 --output "$OUT/scratch_missing.png" "${R[@]}"
check cancelled 3 "$BIN" --strands 50000 --cvs 8 --samples 4096 --width 640 --height 480 \
  --cancel-after 0.05 --output "$OUT/x.png"

# Degradation ladder: a skin with 33 motion steps whose fur does not fit the
# cap. Without a scratch directory the fur's keys at 33 steps (708 MB in RAM)
# do not fit a 0.5 GB cap: the fur takes 2 motion keys before its keys are
# made, renders, and never holds more than the cap; the rung is in the log and
# in the image's metadata (bicycles:degradation). With a scratch directory the
# keys go to disk and the BVH build steps down: both rungs are taken. Under
# smaller caps 2 keys are chosen and then the BVH does not fit, or even 2 keys
# do not fit: a clean error either way, under the cap. Without motion blur there
# is no rung to take. A cancel during the step down ends the render.
check bad_motion_steps_even 1 "$BIN" --motion-steps 4
check bad_motion_steps_one 1 "$BIN" --motion-steps 1
check bad_motion_steps_huge 1 "$BIN" --motion-steps 131
L=(--strands 50000 --cvs 16 --motion-steps 33)
check ladder_motion_keys 0 env BICYCLES_SCRATCH= BICYCLES_MEMORY_CAP_GB=0.5 BICYCLES_MEMORY_HEADROOM_GB=0.05 \
  "$BIN" "${L[@]}" --output "$OUT/ladder_motion_keys.png" "${R[@]}"
check_log ladder_motion_keys "degradation ladder: fur uses 2 motion keys .* chosen before its keys were made"
check_no_log ladder_motion_keys "Stepping down the degradation ladder"
check_peak ladder_motion_keys 0.5
check_log ladder_motion_keys "^Degradation: motion_keys$"
check_log ladder_motion_keys "^Fur: 50000 strands rendered"
if command -v oiiotool >/dev/null && "${RUN[@]}" oiiotool --info -v "$OUT/ladder_motion_keys.png" > "$OUT/ladder_motion_keys_meta.log" 2>&1; then
  check_log ladder_motion_keys_meta 'bicycles:degradation: "motion_keys"'
fi
check ladder_spill_and_keys 0 env BICYCLES_SCRATCH="$OUT" BICYCLES_SPILL_MIN_MB=8 BICYCLES_MEMORY_CAP_GB=0.6 \
  BICYCLES_MEMORY_HEADROOM_GB=0.05 "$BIN" "${L[@]}" --output "$OUT/ladder_spill_and_keys.png" "${R[@]}"
check_log ladder_spill_and_keys "^Degradation: spill,motion_keys$"
check_log ladder_spill_and_keys "Stepping down the degradation ladder"
check_no_log ladder_spill_and_keys "chosen before its keys were made"
check ladder_subdiv 0 env BICYCLES_SCRATCH= BICYCLES_MEMORY_CAP_GB=1.0 BICYCLES_MEMORY_HEADROOM_GB=0.05 \
  "$BIN" "${L[@]}" --subdiv 1 --output "$OUT/ladder_subdiv.png" "${R[@]}"
check_log ladder_subdiv "^Degradation: motion_keys$"
check_peak ladder_subdiv 1.0
# The skin is tessellated again after the step down, so its BVH is built again
# instead of refitted over freed vertex buffers (a crash in about half of the
# runs before, in builds without OpenSubdiv): run it a few more times.
for r in 2 3 4 5; do
  check "ladder_subdiv_$r" 0 env BICYCLES_SCRATCH= BICYCLES_MEMORY_CAP_GB=1.0 BICYCLES_MEMORY_HEADROOM_GB=0.05 \
    "$BIN" "${L[@]}" --subdiv 1 --output "$OUT/x.png" "${R[@]}"
  check_log "ladder_subdiv_$r" "^Degradation: motion_keys$"
done
check ladder_early 0 env BICYCLES_SCRATCH= BICYCLES_MEMORY_CAP_GB=0.4 BICYCLES_MEMORY_HEADROOM_GB=0.05 \
  "$BIN" "${L[@]}" --output "$OUT/ladder_early.png" "${R[@]}"
check_log ladder_early "chosen before its keys were made"
check_log ladder_early "^Degradation: motion_keys$"
check_log ladder_early "^Fur: 50000 strands rendered"
check_peak ladder_early 0.4
check ladder_exhausted 2 env BICYCLES_SCRATCH= BICYCLES_MEMORY_CAP_GB=0.2 BICYCLES_MEMORY_HEADROOM_GB=0.05 \
  "$BIN" "${L[@]}" --output "$OUT/x.png" "${R[@]}"
check_log ladder_exhausted "chosen before its keys were made"
check_log ladder_exhausted "^Error: Embree BVH build failed"
check_peak ladder_exhausted 0.2
check ladder_exhausted_early 2 env BICYCLES_SCRATCH= BICYCLES_MEMORY_CAP_GB=0.12 BICYCLES_MEMORY_HEADROOM_GB=0.05 \
  "$BIN" "${L[@]}" --output "$OUT/x.png" "${R[@]}"
check_log ladder_exhausted_early "^Error: Fur fur: its strands need .* at 2 motion key\(s\), more than the memory budget leaves"
check_no_log ladder_exhausted_early "fur uses 2 motion keys"
check_peak ladder_exhausted_early 0.12
check ladder_no_motion 2 env BICYCLES_SCRATCH= BICYCLES_MEMORY_CAP_GB=0.3 BICYCLES_MEMORY_HEADROOM_GB=0.05 \
  "$BIN" --strands 400000 --cvs 16 --motion 0 --output "$OUT/x.png" "${R[@]}"
check_no_log ladder_no_motion "Stepping down"
check_log ladder_no_motion "^Error: Fur fur: its strands need .* at 1 motion key\(s\)"
check_peak ladder_no_motion 0.3
check_log ladder_no_motion "^Degradation: none$"
# The BVH at 33 motion steps does not fit and the keys do: the build is refused
# once, the governor works out that building the same BVH again needs more room
# than giving freed memory back made, and the ladder steps down at once. Before,
# the same build was tried 3 more times, each refused at the same point. The
# first attempt may be retried once when the process held freed memory as it
# started (Embree reuses it without the RSS growing); never more.
check ladder_bvh_no_retry 0 env BICYCLES_SCRATCH= BICYCLES_MEMORY_CAP_GB=1.2 BICYCLES_MEMORY_HEADROOM_GB=0.05 \
  "$BIN" --strands 20000 --cvs 16 --motion-steps 33 --output "$OUT/ladder_bvh_no_retry.png" "${R[@]}"
check_log ladder_bvh_no_retry "the failed BVH build grew this process by .* before it was refused; building it again needs .* more room"
check_log ladder_bvh_no_retry "Stepping down the degradation ladder"
check_no_log ladder_bvh_no_retry "chosen before its keys were made"
check_count ladder_bvh_no_retry "refused Embree allocation" 1 2
check_log ladder_bvh_no_retry "^Degradation: motion_keys$"
check_log ladder_bvh_no_retry "^Fur: 20000 strands rendered"
check ladder_cancelled 3 env BICYCLES_SCRATCH= BICYCLES_MEMORY_CAP_GB=0.5 BICYCLES_MEMORY_HEADROOM_GB=0.05 \
  "$BIN" "${L[@]}" --samples 100000 --width 160 --height 120 --cancel-after 1.0 --output "$OUT/x.png"
for c in 0.3 0.4 0.5 0.6 0.7; do
  check "ladder_cancelled_$c" 3 env BICYCLES_SCRATCH= BICYCLES_MEMORY_CAP_GB=0.5 BICYCLES_MEMORY_HEADROOM_GB=0.05 \
    "$BIN" "${L[@]}" --samples 100000 --width 160 --height 120 --cancel-after "$c" --output "$OUT/x.png"
done

# Degradation ladder, linear curves beyond a camera distance: 400,000 strands of
# 16 points with 3 motion steps under a 1.6 GB cap without a scratch directory.
# The fur takes 2 motion keys, the BVH still does not fit, and the chunks far
# enough from the camera that linear curves stay within half a pixel of the
# Catmull-Rom curves (BICYCLES_LINEAR_CURVE_PIXELS) render as linear curves,
# and it renders; the rung is in the log and the image's metadata. In 20 chunks
# of 20,000 with the camera at 1.6, only the 7 chunks on the far side of the
# sphere are far enough, which a 1.0 GB cap does not leave room for: clean
# error. Turned off (BICYCLES_LINEAR_CURVE_PIXELS=0), with a tolerance no chunk
# meets, with ribbons (which keep their shape) and under a cap where even linear
# curves do not fit, the render stops with a clean error, under the cap.
# Without motion blur linear curves are the first rung after spill. A tolerance
# that is not a number warns and takes 0.5; a cancel at any point ends the
# render.
check bad_hair_shape 1 "$BIN" --hair-shape round
check bad_camera_distance 1 "$BIN" --camera-distance 1.2
check bad_camera_distance_text 1 "$BIN" --camera-distance far
LIN=(--strands 400000 --cvs 16)
LIN20=(--strands 400000 --cvs 16 --chunk 20000)
NOSCRATCH=(env BICYCLES_SCRATCH= BICYCLES_MEMORY_HEADROOM_GB=0.05)
check ladder_linear 0 "${NOSCRATCH[@]}" BICYCLES_MEMORY_CAP_GB=1.6 \
  "$BIN" "${LIN[@]}" --output "$OUT/ladder_linear.png" "${R[@]}"
check_log ladder_linear "degradation ladder: fur far enough from the camera renders as linear curves"
check_log ladder_linear "renders 1 of 1 chunks \(400000 of 400000 strands\) as linear curves"
check_log ladder_linear "^Linear curves: 1 of 1 chunks, 400000 strands$"
check_log ladder_linear "^Degradation: motion_keys,linear_curves$"
check_log ladder_linear "^Fur: 400000 strands rendered"
check_peak ladder_linear 1.6
if command -v oiiotool >/dev/null && "${RUN[@]}" oiiotool --info -v "$OUT/ladder_linear.png" > "$OUT/ladder_linear_meta.log" 2>&1; then
  check_log ladder_linear_meta 'bicycles:degradation: "motion_keys,linear_curves"'
fi
check ladder_linear_near 2 "${NOSCRATCH[@]}" BICYCLES_MEMORY_CAP_GB=1.0 \
  "$BIN" "${LIN20[@]}" --camera-distance 1.6 --output "$OUT/x.png" "${R[@]}"
check_log ladder_linear_near "renders 7 of 20 chunks \(140000 of 400000 strands\) as linear curves"
check_log ladder_linear_near "^Linear curves: 7 of 20 chunks, 140000 strands$"
check_log ladder_linear_near "^Error: Embree BVH build failed"
check_peak ladder_linear_near 1.0
check ladder_linear_off 2 "${NOSCRATCH[@]}" BICYCLES_MEMORY_CAP_GB=1.6 BICYCLES_LINEAR_CURVE_PIXELS=0 \
  "$BIN" "${LIN[@]}" --output "$OUT/x.png" "${R[@]}"
check_log ladder_linear_off "^Error: Embree BVH build failed"
check_no_log ladder_linear_off "as linear curves"
check_log ladder_linear_off "^Degradation: motion_keys$"
check_peak ladder_linear_off 1.6
check ladder_linear_strict 2 "${NOSCRATCH[@]}" BICYCLES_MEMORY_CAP_GB=1.6 BICYCLES_LINEAR_CURVE_PIXELS=0.0001 \
  "$BIN" "${LIN[@]}" --output "$OUT/x.png" "${R[@]}"
check_log ladder_linear_strict "^Error: Embree BVH build failed"
check_no_log ladder_linear_strict "as linear curves"
check_log ladder_linear_strict "^Linear curves: 0 of 1 chunks, 0 strands$"
check_peak ladder_linear_strict 1.6
check ladder_linear_ribbon 2 "${NOSCRATCH[@]}" BICYCLES_MEMORY_CAP_GB=0.9 \
  "$BIN" "${LIN20[@]}" --hair-shape ribbon --output "$OUT/x.png" "${R[@]}"
check_log ladder_linear_ribbon "^Error: Embree BVH build failed"
check_no_log ladder_linear_ribbon "as linear curves"
check_peak ladder_linear_ribbon 0.9
check ladder_linear_exhausted 2 "${NOSCRATCH[@]}" BICYCLES_MEMORY_CAP_GB=0.9 \
  "$BIN" "${LIN20[@]}" --output "$OUT/x.png" "${R[@]}"
check_log ladder_linear_exhausted "^Error: Embree BVH build failed"
check_log ladder_linear_exhausted "^Degradation: motion_keys,linear_curves$"
check_peak ladder_linear_exhausted 0.9
check ladder_linear_no_motion 0 "${NOSCRATCH[@]}" BICYCLES_MEMORY_CAP_GB=0.8 \
  "$BIN" "${LIN[@]}" --motion 0 --output "$OUT/ladder_linear_no_motion.png" "${R[@]}"
check_log ladder_linear_no_motion "^Degradation: linear_curves$"
check_log ladder_linear_no_motion "^Linear curves: 1 of 1 chunks, 400000 strands$"
check_peak ladder_linear_no_motion 0.8
check ladder_linear_bad_env 0 "${NOSCRATCH[@]}" BICYCLES_MEMORY_CAP_GB=1.6 BICYCLES_LINEAR_CURVE_PIXELS=lots \
  "$BIN" "${LIN[@]}" --output "$OUT/x.png" "${R[@]}"
check_log ladder_linear_bad_env "BICYCLES_LINEAR_CURVE_PIXELS=lots is not a number of pixels from 0 to 1000, using 0.5"
check_log ladder_linear_bad_env "^Linear curves: 1 of 1 chunks, 400000 strands$"
for c in 1 5 10 17 18 19 20; do
  check "ladder_linear_cancelled_$c" 3 "${NOSCRATCH[@]}" BICYCLES_MEMORY_CAP_GB=1.6 \
    "$BIN" "${LIN[@]}" --samples 100000 --width 160 --height 120 --cancel-after "$c" --output "$OUT/x.png"
done

if [ "$FAILED" = 0 ]; then
  echo "All furtest cases passed."
fi
exit "$FAILED"
