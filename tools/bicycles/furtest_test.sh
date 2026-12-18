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

# Degradation ladder: a skin with 33 motion steps whose fur's BVH does not fit
# the cap. The fur drops to 2 motion keys and renders, the rung in the log and
# in the image's metadata (bicycles:degradation). Without a scratch directory
# the spill rung cannot help; with one, both rungs are taken. Under a smaller cap
# even 2 keys do not fit: a clean error after the step down. Without motion
# blur there is no rung to take. A cancel during the step down ends the render.
check bad_motion_steps_even 1 "$BIN" --motion-steps 4
check bad_motion_steps_one 1 "$BIN" --motion-steps 1
check bad_motion_steps_huge 1 "$BIN" --motion-steps 131
L=(--strands 50000 --cvs 16 --motion-steps 33)
check ladder_motion_keys 0 env BICYCLES_SCRATCH= BICYCLES_MEMORY_CAP_GB=0.5 BICYCLES_MEMORY_HEADROOM_GB=0.05 \
  "$BIN" "${L[@]}" --output "$OUT/ladder_motion_keys.png" "${R[@]}"
check_log ladder_motion_keys "Stepping down the degradation ladder"
check_log ladder_motion_keys "degradation ladder: fur uses 2 motion keys"
check_log ladder_motion_keys "^Degradation: motion_keys$"
check_log ladder_motion_keys "^Fur: 50000 strands rendered"
if command -v oiiotool >/dev/null && "${RUN[@]}" oiiotool --info -v "$OUT/ladder_motion_keys.png" > "$OUT/ladder_motion_keys_meta.log" 2>&1; then
  check_log ladder_motion_keys_meta 'bicycles:degradation: "motion_keys"'
fi
check ladder_spill_and_keys 0 env BICYCLES_SCRATCH="$OUT" BICYCLES_SPILL_MIN_MB=8 BICYCLES_MEMORY_CAP_GB=0.6 \
  BICYCLES_MEMORY_HEADROOM_GB=0.05 "$BIN" "${L[@]}" --output "$OUT/ladder_spill_and_keys.png" "${R[@]}"
check_log ladder_spill_and_keys "^Degradation: spill,motion_keys$"
check ladder_subdiv 0 env BICYCLES_SCRATCH= BICYCLES_MEMORY_CAP_GB=1.0 BICYCLES_MEMORY_HEADROOM_GB=0.05 \
  "$BIN" "${L[@]}" --subdiv 1 --output "$OUT/ladder_subdiv.png" "${R[@]}"
check_log ladder_subdiv "^Degradation: motion_keys$"
check ladder_exhausted 2 env BICYCLES_SCRATCH= BICYCLES_MEMORY_CAP_GB=0.3 BICYCLES_MEMORY_HEADROOM_GB=0.05 \
  "$BIN" "${L[@]}" --output "$OUT/x.png" "${R[@]}"
check_log ladder_exhausted "Stepping down the degradation ladder"
check_log ladder_exhausted "^Error: Embree BVH build failed"
check ladder_no_motion 2 env BICYCLES_SCRATCH= BICYCLES_MEMORY_CAP_GB=0.3 BICYCLES_MEMORY_HEADROOM_GB=0.05 \
  "$BIN" --strands 400000 --cvs 16 --motion 0 --output "$OUT/x.png" "${R[@]}"
check_no_log ladder_no_motion "Stepping down"
check_log ladder_no_motion "^Error: Embree BVH build failed"
check_log ladder_no_motion "^Degradation: none$"
check ladder_cancelled 3 env BICYCLES_SCRATCH= BICYCLES_MEMORY_CAP_GB=0.5 BICYCLES_MEMORY_HEADROOM_GB=0.05 \
  "$BIN" "${L[@]}" --samples 100000 --width 160 --height 120 --cancel-after 1.0 --output "$OUT/x.png"
for c in 0.3 0.4 0.5 0.6 0.7; do
  check "ladder_cancelled_$c" 3 env BICYCLES_SCRATCH= BICYCLES_MEMORY_CAP_GB=0.5 BICYCLES_MEMORY_HEADROOM_GB=0.05 \
    "$BIN" "${L[@]}" --samples 100000 --width 160 --height 120 --cancel-after "$c" --output "$OUT/x.png"
done

if [ "$FAILED" = 0 ]; then
  echo "All furtest cases passed."
fi
exit "$FAILED"
