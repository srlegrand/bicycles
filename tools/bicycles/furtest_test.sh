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

# The peak anonymous RSS of case NAME (bicycles_furtest's "Peak anonymous RSS"
# line) stayed at or under CAP_GB: the render never held more than its memory
# budget. Anonymous memory is what the memory governor keeps under the budget
# (BICYCLES.md, "Memory settings"); the kernel's own peak ("Peak RSS") also
# counts file-backed pages, the program's and its libraries' code among them
# (about 65 MB for bicycles_furtest, against Ubuntu 24.04's libraries or
# Gaffer's), which the kernel can drop. Checked against that peak, cases whose
# budget runs out stood a few MB over their cap in about half the runs, and up
# to 7 % in the Gaffer build, while their anonymous memory stayed under it
# (19/12/2026). Both peaks are printed.
check_peak() {
  local name="$1" cap_gb="$2" peak total
  peak=$(sed -n 's/^Peak anonymous RSS \([0-9.]*\) MiB$/\1/p' "$OUT/$name.log" | tail -1)
  total=$(sed -n 's/^Peak RSS \([0-9.]*\) MiB$/\1/p' "$OUT/$name.log" | tail -1)
  if [ -n "$peak" ] && awk -v p="$peak" -v c="$cap_gb" 'BEGIN { exit !(p <= c * 1024) }'; then
    echo "ok    $name peak anonymous RSS $peak MiB under the $cap_gb GB cap (peak RSS with file-backed pages ${total:-unknown} MiB)"
  else
    echo "FAIL  $name: peak anonymous RSS ${peak:-unknown} MiB over the $cap_gb GB cap (peak RSS with file-backed pages ${total:-unknown} MiB; log in $OUT/$name.log)"
    FAILED=1
  fi
}

# The number Embree holds (bicycles_furtest's "Embree after the session ended N
# bytes" line) is 0 once the render's session has ended, whatever the render
# went through: Embree's memory from failed BVH builds is all given back.
check_embree_ended() {
  local name="$1"
  check_log "$name" "^Embree after the session ended 0 bytes$"
}

# Every "Embree holds N bytes once the failed build's BVHs are freed" line of
# case NAME (one per rung taken after a failed BVH build) gives the same N, and
# there are from MIN to MAX of them: the BVHs a step down keeps are all Embree
# holds then, and nothing of one failed build is left for the next.
check_embree_rungs() {
  local name="$1" min="$2" max="$3" n distinct
  n=$(grep -Ec "Embree holds [0-9]+ bytes once the failed build's BVHs are freed" "$OUT/$name.log")
  distinct=$(sed -n "s/.*Embree holds \([0-9]*\) bytes once the failed build's BVHs are freed.*/\1/p" \
    "$OUT/$name.log" | sort -u | wc -l)
  if [ "$n" -ge "$min" ] && [ "$n" -le "$max" ] && [ "$distinct" -le 1 ]; then
    echo "ok    $name Embree held the same after each of its $n failed builds"
  else
    echo "FAIL  $name: $n rungs after a failed build ($min to $max expected), $distinct different amounts held by Embree (log in $OUT/$name.log)"
    FAILED=1
  fi
}

# Embree after the render (the "Embree after render N bytes" line) of cases A
# and B, which end at the same rung of the same scene, differs by at most PCT
# percent: what a failed build took is not still held by the render after it.
check_embree_same() {
  local a="$1" b="$2" pct="$3" na nb
  na=$(sed -n 's/^Embree after render \([0-9]*\) bytes$/\1/p' "$OUT/$a.log")
  nb=$(sed -n 's/^Embree after render \([0-9]*\) bytes$/\1/p' "$OUT/$b.log")
  if [ -n "$na" ] && [ -n "$nb" ] && awk -v a="$na" -v b="$nb" -v p="$pct" \
    'BEGIN { d = a - b; if (d < 0) d = -d; exit !(d * 100 <= p * b) }'; then
    echo "ok    $a Embree after render $na bytes, $b $nb bytes (within $pct %)"
  else
    echo "FAIL  $a: Embree after render ${na:-unknown} bytes, $b ${nb:-unknown} bytes, more than $pct % apart"
    FAILED=1
  fi
}

R=(--samples 4 --width 160 --height 120)

# Plan item 0 (Simon, 22/12/2026): the picture never changes on its own. By
# default running short of memory only moves data to the scratch disk; the
# rungs that change the image (2 motion keys, linear curves, strand LOD) are
# off unless opted in. These cases run at the defaults (no opt-in set).
DEF=(env -u BICYCLES_LADDER_MOTION_KEYS -u BICYCLES_LADDER_LINEAR_CURVES -u BICYCLES_STRAND_LOD_KEEP)
D0=(--strands 50000 --cvs 16 --motion-steps 33)
# The render without a cap (about 3 GB at its peak). A scratch disk, so a
# box short of free memory spills rather than stopping: the picture is the
# same either way.
check default_reference 0 "${DEF[@]}" BICYCLES_SCRATCH="$OUT" BICYCLES_MEMORY_HEADROOM_GB=0.5 "$BIN" "${D0[@]}" \
  --output "$OUT/default_reference.png" "${R[@]}"
check_log default_reference "^Degradation: (none|spill)$"
# Under the cap where the fur used to take 2 motion keys without a scratch
# disk (ladder_motion_keys below), it now stops with a clean error saying why,
# under the cap, and writes no image.
rm -f "$OUT/default_no_scratch.png"
check default_no_scratch 2 "${DEF[@]}" BICYCLES_SCRATCH= BICYCLES_MEMORY_CAP_GB=0.5 BICYCLES_MEMORY_HEADROOM_GB=0.05 \
  "$BIN" "${D0[@]}" --output "$OUT/default_no_scratch.png" "${R[@]}"
check_log default_no_scratch "The picture is kept: Bicycles does not drop motion keys"
check_no_log default_no_scratch "degradation ladder: fur uses 2 motion keys"
check_no_log default_no_scratch "^Degradation: .*(motion_keys|linear_curves|strand_lod)"
check_peak default_no_scratch 0.5
if [ -e "$OUT/default_no_scratch.png" ]; then
  echo "FAIL  default_no_scratch wrote an image after its error"; FAILED=1
else
  echo "ok    default_no_scratch wrote no image"
fi
# With a scratch disk the same cap spills and renders every strand at every
# motion key: the fur's keys go to disk first, then, when the BVH build still
# does not fit, Embree's own blocks (Embree built with Bicycles' patch,
# tools/bicycles/embree). The same pixels as the render without a cap.
for cap in 0.4 0.5 0.6 0.8; do
  n="default_spill_$cap"
  check "$n" 0 "${DEF[@]}" BICYCLES_SCRATCH="$OUT" BICYCLES_SPILL_MIN_MB=8 BICYCLES_MEMORY_CAP_GB="$cap" \
    BICYCLES_MEMORY_HEADROOM_GB=0.05 "$BIN" "${D0[@]}" --output "$OUT/$n.png" "${R[@]}"
  check_log "$n" "^Degradation: (none|spill)$"
  check_log "$n" "^Fur: 50000 strands rendered"
  check_peak "$n" "$cap"
  check_no_log "$n" "The picture is kept"
  if command -v oiiotool >/dev/null; then
    if "${RUN[@]}" oiiotool "$OUT/default_reference.png" "$OUT/$n.png" --diff --fail 0 --failpercent 0 \
      > "$OUT/${n}_diff.log" 2>&1; then
      echo "ok    $n same pixels as default_reference"
    else
      echo "FAIL  $n differs from default_reference (log in $OUT/${n}_diff.log)"; FAILED=1
    fi
  fi
done
# Under 0.4 GB Embree's own memory goes to disk; the log says how much.
check_log default_spill_0.4 "Building the BVH again with Embree's memory that does not fit the budget on the scratch disk"
check_log default_spill_0.4 "embree .* \(on disk .*, at most .*\)"
# A scratch directory on a RAM file system is refused: nothing can move, a
# clean error.
if [ -d /dev/shm ] && [ -w /dev/shm ]; then
  check default_scratch_tmpfs 2 "${DEF[@]}" BICYCLES_SCRATCH=/dev/shm BICYCLES_SPILL_MIN_MB=8 \
    BICYCLES_MEMORY_CAP_GB=0.4 BICYCLES_MEMORY_HEADROOM_GB=0.05 "$BIN" "${D0[@]}" --output "$OUT/x.png" "${R[@]}"
  check_log default_scratch_tmpfs "The picture is kept"
fi
# A setting that is neither 0 nor 1 warns and keeps the picture.
check default_bad_opt_in 2 "${DEF[@]}" BICYCLES_LADDER_MOTION_KEYS=yes BICYCLES_LADDER_LINEAR_CURVES=on \
  BICYCLES_SCRATCH= BICYCLES_MEMORY_CAP_GB=0.5 BICYCLES_MEMORY_HEADROOM_GB=0.05 \
  "$BIN" "${D0[@]}" --output "$OUT/x.png" "${R[@]}"
check_log default_bad_opt_in "BICYCLES_LADDER_MOTION_KEYS=yes is neither 0 nor 1: the rung stays off"
check_no_log default_bad_opt_in "degradation ladder: fur uses 2 motion keys"
# Far too small a cap with a scratch disk: a clean error, never a crash.
check default_tiny_cap 2 "${DEF[@]}" BICYCLES_SCRATCH="$OUT" BICYCLES_SPILL_MIN_MB=8 BICYCLES_MEMORY_CAP_GB=0.05 \
  BICYCLES_MEMORY_HEADROOM_GB=0.01 "$BIN" "${D0[@]}" --output "$OUT/x.png" "${R[@]}"
# A scratch directory that does not exist: nothing can move, a clean error, never a changed picture.
check default_scratch_missing 2 "${DEF[@]}" BICYCLES_SCRATCH="$OUT/no/such/dir" BICYCLES_SPILL_MIN_MB=8 \
  BICYCLES_MEMORY_CAP_GB=0.5 BICYCLES_MEMORY_HEADROOM_GB=0.05 "$BIN" "${D0[@]}" --output "$OUT/x.png" "${R[@]}"
check_no_log default_scratch_missing "^Degradation: .*(motion_keys|linear_curves|strand_lod)"
check default_cancelled 3 "${DEF[@]}" BICYCLES_SCRATCH="$OUT" BICYCLES_SPILL_MIN_MB=8 BICYCLES_MEMORY_CAP_GB=0.5 \
  BICYCLES_MEMORY_HEADROOM_GB=0.05 "$BIN" "${D0[@]}" --samples 4096 --width 640 --height 480 --cancel-after 0.05 \
  --output "$OUT/x.png"

# The cases below were written for the degradation ladder before item 0 and
# expect its rungs: they opt in, as an artist would to trade the picture for
# memory.
export BICYCLES_LADDER_MOTION_KEYS=1 BICYCLES_LADDER_LINEAR_CURVES=1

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
# 1.05 GB since Embree 4.4.0 with Bicycles' patch (23/12/2026): it builds this
# BVH in less memory than Ubuntu's Embree 4.3, so under 1.2 GB the build fitted
# (peak 1157 MiB); under 1.0, 1.05 and 1.1 GB it was refused once, 2 runs of 2.
check ladder_bvh_no_retry 0 env BICYCLES_SCRATCH= BICYCLES_MEMORY_CAP_GB=1.05 BICYCLES_MEMORY_HEADROOM_GB=0.05 \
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

# Embree's memory after a failed BVH build (plan item 4, slice 3, 20/12/2026).
# A rung taken after a failed build frees the failed build's BVHs; what Embree
# still holds then is what the BVHs the step down keeps hold (the skin's own
# BVH, built apart for its motion blur), the same at every rung, and nothing
# once the session ends, after a render, a clean error or a cancel. The fur of
# ladder_bvh_no_retry, whose build failed, ends with what the same fur holds
# when its 2 motion keys are chosen before its keys are made and no build
# fails (ladder_bvh_early, under 0.3 GB: under 0.4 GB the keys at 33 steps fit
# and its build fails too): the same to the byte on a 2-core box.
check ladder_bvh_early 0 env BICYCLES_SCRATCH= BICYCLES_MEMORY_CAP_GB=0.3 BICYCLES_MEMORY_HEADROOM_GB=0.05 \
  "$BIN" --strands 20000 --cvs 16 --motion-steps 33 --output "$OUT/ladder_bvh_early.png" "${R[@]}"
check_log ladder_bvh_early "chosen before its keys were made"
check_no_log ladder_bvh_early "Stepping down the degradation ladder"
check_log ladder_bvh_early "^Degradation: motion_keys$"
check_peak ladder_bvh_early 0.3
check_embree_ended ladder_bvh_early
check_embree_rungs ladder_bvh_no_retry 1 1
check_embree_ended ladder_bvh_no_retry
check_embree_same ladder_bvh_no_retry ladder_bvh_early 5
check_embree_rungs ladder_spill_and_keys 1 1
check_embree_ended ladder_spill_and_keys
check_embree_ended ladder_exhausted
check_embree_ended ladder_cancelled
for c in 0.3 0.4 0.5 0.6 0.7; do
  check_embree_ended "ladder_cancelled_$c"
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
# meets and under a cap where even linear curves do not fit, the render stops
# with a clean error, under the cap. Ribbons (Gaffer's default hair shape) take
# the rung too, their far chunks becoming round linear curves (since
# 19/12/2026; before, ribbons had no linear curves rung and the 1.6 GB case
# stopped with a clean error): the 1.6 GB case renders, its mean within 2 % of
# the ribbons rendered without a cap; with the camera close 7 of 20 chunks go
# linear and the rest stay ribbons; under 0.9 GB even linear curves do not fit.
# Without motion blur linear curves are the first rung after spill. A tolerance
# that is not a number warns and takes 0.5; a cancel at any point ends the
# render.
check bad_hair_shape 1 "$BIN" --hair-shape round
check bad_camera_distance 1 "$BIN" --camera-distance 1.2
check bad_camera_distance_text 1 "$BIN" --camera-distance far
LIN=(--strands 400000 --cvs 16)
LIN20=(--strands 400000 --cvs 16 --chunk 20000)
NOSCRATCH=(env BICYCLES_SCRATCH= BICYCLES_MEMORY_HEADROOM_GB=0.05)
# The linear curves cases below were set when Embree copied Catmull-Rom curves'
# keys: they copy them (BICYCLES_EMBREE_SHARE_KEYS=0), so their caps keep
# testing what they were written for. Since Embree reads Catmull-Rom curves'
# and ribbons' keys from the curve key table (plan item 3, slice 2), the same
# fur fits 1.6 GB at 2 motion keys; the shared cases after these take the
# rungs under 1.45 GB (19/12/2026).
LINCOPY=(env BICYCLES_SCRATCH= BICYCLES_MEMORY_HEADROOM_GB=0.05 BICYCLES_EMBREE_SHARE_KEYS=0)
check ladder_linear 0 "${LINCOPY[@]}" BICYCLES_MEMORY_CAP_GB=1.6 \
  "$BIN" "${LIN[@]}" --output "$OUT/ladder_linear.png" "${R[@]}"
check_log ladder_linear "degradation ladder: fur far enough from the camera renders as linear curves"
check_log ladder_linear "renders 1 of 1 chunks \(400000 of 400000 strands\) as linear curves"
check_log ladder_linear "^Linear curves: 1 of 1 chunks, 400000 strands$"
check_log ladder_linear "^Degradation: motion_keys,linear_curves$"
check_log ladder_linear "^Fur: 400000 strands rendered"
check_peak ladder_linear 1.6
check_embree_rungs ladder_linear 2 2
check_embree_ended ladder_linear
if command -v oiiotool >/dev/null && "${RUN[@]}" oiiotool --info -v "$OUT/ladder_linear.png" > "$OUT/ladder_linear_meta.log" 2>&1; then
  check_log ladder_linear_meta 'bicycles:degradation: "motion_keys,linear_curves"'
fi
check ladder_linear_near 2 "${LINCOPY[@]}" BICYCLES_MEMORY_CAP_GB=1.0 \
  "$BIN" "${LIN20[@]}" --camera-distance 1.6 --output "$OUT/x.png" "${R[@]}"
check_log ladder_linear_near "renders 7 of 20 chunks \(140000 of 400000 strands\) as linear curves"
check_log ladder_linear_near "^Linear curves: 7 of 20 chunks, 140000 strands$"
check_log ladder_linear_near "^Error: Embree BVH build failed"
check_peak ladder_linear_near 1.0
check_embree_ended ladder_linear_near
check ladder_linear_off 2 "${LINCOPY[@]}" BICYCLES_MEMORY_CAP_GB=1.6 BICYCLES_LINEAR_CURVE_PIXELS=0 \
  "$BIN" "${LIN[@]}" --output "$OUT/x.png" "${R[@]}"
check_log ladder_linear_off "^Error: Embree BVH build failed"
check_no_log ladder_linear_off "as linear curves"
check_log ladder_linear_off "^Degradation: motion_keys$"
check_peak ladder_linear_off 1.6
check_embree_ended ladder_linear_off
check ladder_linear_strict 2 "${LINCOPY[@]}" BICYCLES_MEMORY_CAP_GB=1.6 BICYCLES_LINEAR_CURVE_PIXELS=0.0001 \
  "$BIN" "${LIN[@]}" --output "$OUT/x.png" "${R[@]}"
check_log ladder_linear_strict "^Error: Embree BVH build failed"
check_no_log ladder_linear_strict "as linear curves"
check_log ladder_linear_strict "^Linear curves: 0 of 1 chunks, 0 strands$"
check_peak ladder_linear_strict 1.6
check ladder_linear_ribbon 0 "${LINCOPY[@]}" BICYCLES_MEMORY_CAP_GB=1.6 \
  "$BIN" "${LIN[@]}" --hair-shape ribbon --output "$OUT/ladder_linear_ribbon.png" "${R[@]}"
check_log ladder_linear_ribbon "renders 1 of 1 chunks \(400000 of 400000 strands\) as linear curves.*ribbons become round linear curves"
check_log ladder_linear_ribbon "^Linear curves: 1 of 1 chunks, 400000 strands$"
check_log ladder_linear_ribbon "^Degradation: motion_keys,linear_curves$"
check_log ladder_linear_ribbon "^Fur: 400000 strands rendered"
check_peak ladder_linear_ribbon 1.6
if command -v oiiotool >/dev/null && "${RUN[@]}" oiiotool --info -v "$OUT/ladder_linear_ribbon.png" > "$OUT/ladder_linear_ribbon_meta.log" 2>&1; then
  check_log ladder_linear_ribbon_meta 'bicycles:degradation: "motion_keys,linear_curves"'
fi
check ribbon_uncapped 0 "$BIN" "${LIN[@]}" --hair-shape ribbon --output "$OUT/ribbon_uncapped.png" "${R[@]}"
check_log ribbon_uncapped "^Degradation: none$"
check ladder_linear_ribbon_near 2 "${LINCOPY[@]}" BICYCLES_MEMORY_CAP_GB=1.0 \
  "$BIN" "${LIN20[@]}" --hair-shape ribbon --camera-distance 1.6 --output "$OUT/x.png" "${R[@]}"
check_log ladder_linear_ribbon_near "renders 7 of 20 chunks \(140000 of 400000 strands\) as linear curves"
check_log ladder_linear_ribbon_near "^Error: Embree BVH build failed"
check_peak ladder_linear_ribbon_near 1.0
check ladder_linear_ribbon_exhausted 2 "${LINCOPY[@]}" BICYCLES_MEMORY_CAP_GB=0.9 \
  "$BIN" "${LIN20[@]}" --hair-shape ribbon --output "$OUT/x.png" "${R[@]}"
check_log ladder_linear_ribbon_exhausted "^Error: Embree BVH build failed"
check_log ladder_linear_ribbon_exhausted "^Linear curves: 20 of 20 chunks, 400000 strands$"
check_log ladder_linear_ribbon_exhausted "^Degradation: motion_keys,linear_curves$"
check_peak ladder_linear_ribbon_exhausted 0.9
check ladder_linear_ribbon_off 2 "${LINCOPY[@]}" BICYCLES_MEMORY_CAP_GB=1.6 BICYCLES_LINEAR_CURVE_PIXELS=0 \
  "$BIN" "${LIN[@]}" --hair-shape ribbon --output "$OUT/x.png" "${R[@]}"
check_no_log ladder_linear_ribbon_off "as linear curves"
check_log ladder_linear_ribbon_off "^Degradation: motion_keys$"
check_peak ladder_linear_ribbon_off 1.6
for c in 1 5 10 17 18 19 20; do
  check "ladder_linear_ribbon_cancelled_$c" 3 "${LINCOPY[@]}" BICYCLES_MEMORY_CAP_GB=1.6 \
    "$BIN" "${LIN[@]}" --hair-shape ribbon --samples 100000 --width 160 --height 120 --cancel-after "$c" --output "$OUT/x.png"
done
check ladder_linear_exhausted 2 "${LINCOPY[@]}" BICYCLES_MEMORY_CAP_GB=0.9 \
  "$BIN" "${LIN20[@]}" --output "$OUT/x.png" "${R[@]}"
check_log ladder_linear_exhausted "^Error: Embree BVH build failed"
check_log ladder_linear_exhausted "^Degradation: motion_keys,linear_curves$"
check_peak ladder_linear_exhausted 0.9
check ladder_linear_no_motion 0 "${LINCOPY[@]}" BICYCLES_MEMORY_CAP_GB=0.8 \
  "$BIN" "${LIN[@]}" --motion 0 --output "$OUT/ladder_linear_no_motion.png" "${R[@]}"
check_log ladder_linear_no_motion "^Degradation: linear_curves$"
check_log ladder_linear_no_motion "^Linear curves: 1 of 1 chunks, 400000 strands$"
check_peak ladder_linear_no_motion 0.8
check ladder_linear_bad_env 0 "${LINCOPY[@]}" BICYCLES_MEMORY_CAP_GB=1.6 BICYCLES_LINEAR_CURVE_PIXELS=lots \
  "$BIN" "${LIN[@]}" --output "$OUT/x.png" "${R[@]}"
check_log ladder_linear_bad_env "BICYCLES_LINEAR_CURVE_PIXELS=lots is not a number of pixels from 0 to 1000, using 0.5"
check_log ladder_linear_bad_env "^Linear curves: 1 of 1 chunks, 400000 strands$"
for c in 1 5 10 17 18 19 20; do
  check "ladder_linear_cancelled_$c" 3 "${LINCOPY[@]}" BICYCLES_MEMORY_CAP_GB=1.6 \
    "$BIN" "${LIN[@]}" --samples 100000 --width 160 --height 120 --cancel-after "$c" --output "$OUT/x.png"
done

# The same ladder with the keys shared (the default): 400,000 strands of 16
# points with 3 motion steps fit 1.6 GB at 2 motion keys; under 1.2 GB they
# take 2 motion keys, then linear curves, the hair changing from the padded
# Catmull-Rom layout to the linear one (its tables filled again, its BVH built
# again), in both shapes, the same picture as the copied render's under 1.6 GB;
# under 1.0 GB linear curves are not enough (clean error), and strand LOD
# allowed renders 1 in 2 strands; cancels during the change of layout. These
# caps were 1.45 and 1.2 GB until the fur's keys were freed before the BVH
# build (plan item 4, slice 2, 19/12/2026): under 1.45 GB the fur now renders
# at 2 motion keys, and under 1.2 GB with linear curves.
check ladder_shared_keys_fit 0 "${NOSCRATCH[@]}" BICYCLES_MEMORY_CAP_GB=1.6 \
  "$BIN" "${LIN[@]}" --output "$OUT/x.png" "${R[@]}"
check_log ladder_shared_keys_fit "^Degradation: motion_keys$"
check_peak ladder_shared_keys_fit 1.6
for shape in thick ribbon; do
  check "ladder_shared_linear_$shape" 0 "${NOSCRATCH[@]}" BICYCLES_MEMORY_CAP_GB=1.2 \
    "$BIN" "${LIN[@]}" --hair-shape "$shape" --output "$OUT/ladder_shared_linear_$shape.png" "${R[@]}"
  check_log "ladder_shared_linear_$shape" "Embree reads the keys of 1 curve geometries"
  check_log "ladder_shared_linear_$shape" "^Linear curves: 1 of 1 chunks, 400000 strands$"
  check_log "ladder_shared_linear_$shape" "^Degradation: motion_keys,linear_curves$"
  check_log "ladder_shared_linear_$shape" "^Fur: 400000 strands rendered"
  check_peak "ladder_shared_linear_$shape" 1.2
  for c in 2 4 8; do
    check "ladder_shared_linear_${shape}_cancelled_$c" 3 "${NOSCRATCH[@]}" BICYCLES_MEMORY_CAP_GB=1.2 \
      "$BIN" "${LIN[@]}" --hair-shape "$shape" --samples 100000 --width 160 --height 120 --cancel-after "$c" --output "$OUT/x.png"
  done
done
if command -v oiiotool >/dev/null || [ -n "${RUNNER:-}" ]; then
  check ladder_shared_linear_mean 0 "${RUN[@]}" oiiotool "$OUT/ladder_shared_linear_thick.png" \
    "$OUT/ladder_linear.png" --fail 0 --diff
fi
check ladder_shared_exhausted 2 "${NOSCRATCH[@]}" BICYCLES_MEMORY_CAP_GB=1.0 \
  "$BIN" "${LIN[@]}" --output "$OUT/x.png" "${R[@]}"
check_log ladder_shared_exhausted "^Error: Embree BVH build failed"
check_log ladder_shared_exhausted "^Degradation: motion_keys,linear_curves$"
check_peak ladder_shared_exhausted 1.0
check ladder_shared_lod 0 "${NOSCRATCH[@]}" BICYCLES_MEMORY_CAP_GB=1.0 BICYCLES_STRAND_LOD_KEEP=0.25 \
  "$BIN" "${LIN[@]}" --output "$OUT/x.png" "${R[@]}"
check_log ladder_shared_lod "^Degradation: motion_keys,linear_curves,strand_lod$"
check_log ladder_shared_lod "^Fur: 200000 strands rendered"
check_peak ladder_shared_lod 1.0

# Embree reads curves' keys from Cycles' curve key table instead of copying
# them into vertex buffers of its own (plan item 3;
# BICYCLES_EMBREE_SHARE_KEYS=0 turns it off). Linear curves, as the scene's
# hair shape or the degradation ladder's rung, render the same picture shared
# or copied: with and without motion blur (9 steps), in 10 chunks, as 3
# instances sharing one fur (a BVH of its own), and in a render made again.
# Catmull-Rom curves and ribbons (slice 2) are shared from a table laid out
# with Embree's extra control points: the same cases give the same picture to
# the pixel as copied, and the wrong way the same as linear. With a scratch directory the
# keys, no longer Embree's, can move to disk: 400,000 ribbon strands in chunks
# of 20,000 render under a 0.75 GB cap after spill, 2 motion keys and linear
# curves, the same picture as the keys copied render under 0.9 GB; copied,
# 0.75 GB stops with a clean error (as 0.7 and 0.8 GB did, 19/12/2026). Under
# 0.7 GB, the cap until slice 2, the shared render stopped with a clean error
# in 1 of 12 runs since the ribbons' keys are shared before the rung too.
# Since the fur's keys are freed before the BVH build (plan item 4, slice 2,
# 19/12/2026) the shared render fits 0.75 GB at spill and 2 motion keys, and
# under 0.5 GB rendered once in 2 runs: the shared case takes the linear
# curves rung under 0.6 GB, and the tiny cap is 0.4 GB (was 0.5).
# A ladder making 7 of 20 chunks linear shares all 20 (the 13 Catmull-Rom
# chunks in the padded layout since slice 2). The wrong
# way: a tiny cap, an empty groom, no skin, 1 and 2 control points, strand LOD,
# a subdivision skin and cancels.
SHL=(--strands 100000 --cvs 16 --hair-shape linear)
for m in 0 1; do
  for v in 1 0; do
    check "share_m${m}_$v" 0 env BICYCLES_EMBREE_SHARE_KEYS=$v \
      "$BIN" "${SHL[@]}" --motion $m --motion-steps 9 --output "$OUT/share_m${m}_$v.png" "${R[@]}"
  done
  check_log "share_m${m}_1" "Embree reads the keys of 1 curve geometries from the curve key table instead of copying them"
  check_no_log "share_m${m}_0" "Embree reads the keys"
  check_log "share_m${m}_1" "^Degradation: none$"
  if command -v oiiotool >/dev/null; then
    check "share_m${m}_same_picture" 0 "${RUN[@]}" oiiotool "$OUT/share_m${m}_1.png" "$OUT/share_m${m}_0.png" --fail 0 --diff
  fi
done
for v in 1 0; do
  check "share_chunks_$v" 0 env BICYCLES_EMBREE_SHARE_KEYS=$v \
    "$BIN" "${SHL[@]}" --motion 1 --chunk 10000 --output "$OUT/share_chunks_$v.png" "${R[@]}"
  check "share_instances_$v" 0 env BICYCLES_EMBREE_SHARE_KEYS=$v \
    "$BIN" --strands 20000 --cvs 16 --hair-shape linear --motion 1 --instances 3 --output "$OUT/share_instances_$v.png" "${R[@]}"
  check "share_rerender_$v" 0 env BICYCLES_EMBREE_SHARE_KEYS=$v \
    "$BIN" "${SHL[@]}" --motion 1 --rerender 1 --output "$OUT/share_rerender_$v.png" "${R[@]}"
done
check_log share_chunks_1 "Embree reads the keys of 10 curve geometries"
check_log share_instances_1 "Embree reads the keys of 1 curve geometries"
check_log share_instances_1 "^Fur placements: 3, fur Hair nodes: 1$"
check_count share_rerender_1 "Embree reads the keys of 1 curve geometries" 2 2
check_no_log share_instances_0 "Embree reads the keys"
if command -v oiiotool >/dev/null; then
  for name in chunks instances rerender; do
    check "share_${name}_same_picture" 0 "${RUN[@]}" oiiotool "$OUT/share_${name}_1.png" "$OUT/share_${name}_0.png" --fail 0 --diff
  done
  check share_rerender_same_twice 0 "${RUN[@]}" oiiotool "$OUT/share_rerender_1.png" "$OUT/share_rerender_1_rerender.png" --fail 0 --diff
  check share_rerender_same_copied 0 "${RUN[@]}" oiiotool "$OUT/share_rerender_1_rerender.png" "$OUT/share_rerender_0_rerender.png" --fail 0 --diff
fi
# Catmull-Rom curves and ribbons, shared and copied: the same picture.
for shape in thick ribbon; do
  SHC=(--strands 100000 --cvs 16 --hair-shape "$shape")
  for v in 1 0; do
    for m in 0 1; do
      check "share_${shape}_m${m}_$v" 0 env BICYCLES_EMBREE_SHARE_KEYS=$v \
        "$BIN" "${SHC[@]}" --motion $m --motion-steps 9 --output "$OUT/share_${shape}_m${m}_$v.png" "${R[@]}"
    done
    check "share_${shape}_chunks_$v" 0 env BICYCLES_EMBREE_SHARE_KEYS=$v \
      "$BIN" "${SHC[@]}" --motion 1 --chunk 10000 --output "$OUT/share_${shape}_chunks_$v.png" "${R[@]}"
    check "share_${shape}_instances_$v" 0 env BICYCLES_EMBREE_SHARE_KEYS=$v \
      "$BIN" --strands 20000 --cvs 16 --hair-shape "$shape" --motion 1 --instances 3 \
      --output "$OUT/share_${shape}_instances_$v.png" "${R[@]}"
    check "share_${shape}_rerender_$v" 0 env BICYCLES_EMBREE_SHARE_KEYS=$v \
      "$BIN" "${SHC[@]}" --motion 1 --rerender 1 --output "$OUT/share_${shape}_rerender_$v.png" "${R[@]}"
    check "share_${shape}_two_cv_$v" 0 env BICYCLES_EMBREE_SHARE_KEYS=$v \
      "$BIN" --strands 5000 --cvs 2 --hair-shape "$shape" --motion 1 --output "$OUT/share_${shape}_two_cv_$v.png" "${R[@]}"
    check "share_${shape}_lod_$v" 0 env BICYCLES_EMBREE_SHARE_KEYS=$v \
      "$BIN" --strands 20000 --cvs 8 --hair-shape "$shape" --strand-lod 2 --motion 1 \
      --output "$OUT/share_${shape}_lod_$v.png" "${R[@]}"
    # Without motion: a subdivision skin with deformation blur renders a little
    # differently from run to run in this build, with or without fur, keys kept
    # or freed (2 runs of the same command differed on 156 pixels, 19/12/2026).
    check "share_${shape}_subdiv_$v" 0 env BICYCLES_EMBREE_SHARE_KEYS=$v \
      "$BIN" --strands 20000 --cvs 8 --hair-shape "$shape" --subdiv 1 --motion 0 \
      --output "$OUT/share_${shape}_subdiv_$v.png" "${R[@]}"
  done
  for name in m0 m1 rerender two_cv lod subdiv; do
    check_log "share_${shape}_${name}_1" "Embree reads the keys of 1 curve geometries from the curve key table instead of copying them"
    check_no_log "share_${shape}_${name}_0" "Embree reads the keys"
  done
  check_log "share_${shape}_chunks_1" "Embree reads the keys of 10 curve geometries"
  check_log "share_${shape}_instances_1" "Embree reads the keys of 1 curve geometries"
  check_log "share_${shape}_instances_1" "^Fur placements: 3, fur Hair nodes: 1$"
  check_count "share_${shape}_rerender_1" "Embree reads the keys of 1 curve geometries" 2 2
  check_log "share_${shape}_lod_1" "^Fur: 5000 strands rendered"
  if command -v oiiotool >/dev/null; then
    for name in m0 m1 chunks instances rerender two_cv lod subdiv; do
      check "share_${shape}_${name}_same_picture" 0 "${RUN[@]}" oiiotool "$OUT/share_${shape}_${name}_1.png" \
        "$OUT/share_${shape}_${name}_0.png" --fail 0 --diff
    done
    check "share_${shape}_rerender_same_twice" 0 "${RUN[@]}" oiiotool "$OUT/share_${shape}_rerender_1.png" \
      "$OUT/share_${shape}_rerender_1_rerender.png" --fail 0 --diff
    check "share_${shape}_rerender_same_copied" 0 "${RUN[@]}" oiiotool "$OUT/share_${shape}_rerender_1_rerender.png" \
      "$OUT/share_${shape}_rerender_0_rerender.png" --fail 0 --diff
  fi
  check "share_${shape}_tiny_cap" 2 env BICYCLES_MEMORY_CAP_GB=0.05 BICYCLES_MEMORY_HEADROOM_GB=0.01 \
    "$BIN" "${SHC[@]}" --motion 1 --output "$OUT/x.png" "${R[@]}"
  check "share_${shape}_empty_groom" 0 "$BIN" --strands 0 --hair-shape "$shape" --output "$OUT/x.png" "${R[@]}"
  check_log "share_${shape}_empty_groom" "^Fur: 0 strands rendered"
  check "share_${shape}_no_skin" 0 "$BIN" --strands 5000 --hair-shape "$shape" --no-skin 1 --output "$OUT/x.png" "${R[@]}"
  check_log "share_${shape}_no_skin" "^Fur: 0 strands rendered"
  check "share_${shape}_one_cv" 2 "$BIN" --strands 100 --cvs 1 --hair-shape "$shape" --output "$OUT/x.png" "${R[@]}"
  for c in 0.3 1; do
    check "share_${shape}_cancelled_$c" 3 "$BIN" "${SHC[@]}" --motion 1 --samples 100000 --width 160 --height 120 \
      --cancel-after "$c" --output "$OUT/x.png"
  done
done
SCRATCHED=(env BICYCLES_SCRATCH="$OUT" BICYCLES_MEMORY_HEADROOM_GB=0.05)
check share_ladder_spill 0 "${SCRATCHED[@]}" BICYCLES_MEMORY_CAP_GB=0.6 \
  "$BIN" "${LIN20[@]}" --hair-shape ribbon --output "$OUT/share_ladder_spill.png" "${R[@]}"
check_log share_ladder_spill "Embree reads the keys of 20 curve geometries"
check_log share_ladder_spill "^Degradation: spill,motion_keys,linear_curves$"
check_peak share_ladder_spill 0.6
# Copied keys under 0.75 GB: every rung the case allows is taken and the BVH
# still does not fit. Before plan item 0 it stopped with an error; now Embree's
# own memory goes to the scratch disk and it renders.
check share_ladder_spill_copied 0 "${SCRATCHED[@]}" BICYCLES_MEMORY_CAP_GB=0.75 BICYCLES_EMBREE_SHARE_KEYS=0 \
  "$BIN" "${LIN20[@]}" --hair-shape ribbon --output "$OUT/x.png" "${R[@]}"
check_log share_ladder_spill_copied "Building the BVH again with Embree's memory that does not fit the budget on the scratch disk"
check_peak share_ladder_spill_copied 0.75
check share_ladder_spill_copied_roomier 0 "${SCRATCHED[@]}" BICYCLES_MEMORY_CAP_GB=0.9 BICYCLES_EMBREE_SHARE_KEYS=0 \
  "$BIN" "${LIN20[@]}" --hair-shape ribbon --output "$OUT/share_ladder_spill_copied_roomier.png" "${R[@]}"
check_log share_ladder_spill_copied_roomier "^Degradation: spill,motion_keys,linear_curves$"
if command -v oiiotool >/dev/null; then
  check share_ladder_spill_same_picture 0 "${RUN[@]}" oiiotool "$OUT/share_ladder_spill.png" \
    "$OUT/share_ladder_spill_copied_roomier.png" --fail 0 --diff
fi
# 0.35 GB: at 0.4 GB whether the linear curves rung still fits after 2 motion
# keys depended on timing on a 2-core box (it rendered in 4 of 6 runs with the
# build before 24/12/2026 and in 1 of 3 after); at 0.35 GB it stops after 2
# motion keys in every run (6 of 6, 24/12/2026).
check share_ladder_spill_tiny 2 "${SCRATCHED[@]}" BICYCLES_MEMORY_CAP_GB=0.35 \
  "$BIN" "${LIN20[@]}" --hair-shape ribbon --output "$OUT/x.png" "${R[@]}"
check_log share_ladder_spill_tiny "^Error: "
check_peak share_ladder_spill_tiny 0.35
# 0.85 GB: since the keys are freed before the BVH build (plan item 4 slice 2)
# the fur fits 0.9 GB with 7 of 20 chunks linear (3 of 3 runs, 19/12/2026).
check share_ladder_few_linear 2 "${NOSCRATCH[@]}" BICYCLES_MEMORY_CAP_GB=0.85 \
  "$BIN" "${LIN20[@]}" --camera-distance 1.6 --output "$OUT/x.png" "${R[@]}"
check_log share_ladder_few_linear "^Linear curves: 7 of 20 chunks, 140000 strands$"
check_log share_ladder_few_linear "Embree reads the keys of 20 curve geometries"
check share_tiny_cap 2 env BICYCLES_MEMORY_CAP_GB=0.05 BICYCLES_MEMORY_HEADROOM_GB=0.01 \
  "$BIN" "${SHL[@]}" --motion 1 --output "$OUT/x.png" "${R[@]}"
check share_empty_groom 0 "$BIN" --strands 0 --hair-shape linear --output "$OUT/x.png" "${R[@]}"
check_log share_empty_groom "^Fur: 0 strands rendered"
check share_no_skin 0 "$BIN" --strands 5000 --hair-shape linear --no-skin 1 --output "$OUT/x.png" "${R[@]}"
check_log share_no_skin "^Fur: 0 strands rendered"
check share_one_cv 2 "$BIN" --strands 100 --cvs 1 --hair-shape linear --output "$OUT/x.png" "${R[@]}"
check share_two_cv 0 "$BIN" --strands 5000 --cvs 2 --hair-shape linear --motion 1 --output "$OUT/x.png" "${R[@]}"
check_log share_two_cv "Embree reads the keys of 1 curve geometries"
check share_lod 0 "$BIN" --strands 20000 --cvs 8 --hair-shape linear --strand-lod 2 --motion 1 --output "$OUT/x.png" "${R[@]}"
check_log share_lod "^Fur: 5000 strands rendered"
check_log share_lod "Embree reads the keys of 1 curve geometries"
check share_subdiv 0 "$BIN" --strands 20000 --cvs 8 --hair-shape linear --subdiv 1 --motion 1 --output "$OUT/x.png" "${R[@]}"
check_log share_subdiv "Embree reads the keys of 1 curve geometries"
for c in 0.3 0.6 1 2; do
  check "share_cancelled_$c" 3 "$BIN" "${SHL[@]}" --motion 1 --samples 100000 --width 160 --height 120 \
    --cancel-after "$c" --output "$OUT/x.png"
done
check share_rerender_cancelled 3 "$BIN" "${SHL[@]}" --motion 1 --rerender 1 --rerender-cancel-after 0.5 \
  --rerender-samples 100000 --output "$OUT/x.png" "${R[@]}"

# Degradation ladder, last rung: strand LOD, off unless BICYCLES_STRAND_LOD_KEEP
# allows it (the smallest fraction of a fur's strands it may keep). Each step
# keeps every second strand of those rendered, twice as wide. Off by default:
# the linear curves case above that runs out of rungs stops with a clean error
# and leaves every strand. Allowed down to a quarter, the same fur renders 1 in
# 2 strands under 0.75 GB, the rung in the log and the PNG's metadata (under
# 0.65 GB it is chosen before the keys are made); with ribbons it steps down
# after 2 motion keys and linear curves (under 0.65 GB). A fraction
# that does not leave enough (a half, under 0.45 GB) stops with a clean error; a
# quarter renders there, 1 in 4 strands. These caps were 0.9 and 0.55 GB until
# the fur's keys were freed before the BVH build (plan item 4, slice 2,
# 19/12/2026), which lets the fur fit there with fewer rungs. The rung is also taken before the
# fur's keys are made when even 2 motion keys do not fit (200,000 strands at 9
# motion steps under 0.35 GB). A fraction that is not above 0 and at most 1
# warns and leaves the rung off; a cancel at any point ends the render.
check_log ladder_linear_exhausted "^Strand LOD: level 0, 0 strands left out$"
check_no_log ladder_linear_exhausted "strand LOD"
check ladder_lod 0 "${NOSCRATCH[@]}" BICYCLES_MEMORY_CAP_GB=0.75 BICYCLES_STRAND_LOD_KEEP=0.25 \
  "$BIN" "${LIN20[@]}" --output "$OUT/ladder_lod.png" "${R[@]}"
check_log ladder_lod "fur renders every second strand of those it rendered, each twice as wide"
check_log ladder_lod "renders 200000 of 400000 strands \(strand LOD level 1: 1 in 2, 2 times as wide\)"
check_log ladder_lod "^Strand LOD: level 1, 200000 strands left out$"
check_log ladder_lod "^Fur: 200000 strands rendered"
check_log ladder_lod "^Degradation: motion_keys,linear_curves,strand_lod$"
check_peak ladder_lod 0.75
if command -v oiiotool >/dev/null && "${RUN[@]}" oiiotool --info -v "$OUT/ladder_lod.png" > "$OUT/ladder_lod_meta.log" 2>&1; then
  check_log ladder_lod_meta 'bicycles:degradation: "motion_keys,linear_curves,strand_lod"'
fi
check ladder_lod_ribbon 0 "${NOSCRATCH[@]}" BICYCLES_MEMORY_CAP_GB=0.65 BICYCLES_STRAND_LOD_KEEP=0.25 \
  "$BIN" "${LIN20[@]}" --hair-shape ribbon --output "$OUT/ladder_lod_ribbon.png" "${R[@]}"
check_log ladder_lod_ribbon "^Strand LOD: level [12], (200000|300000) strands left out$"
check_log ladder_lod_ribbon "^Degradation: motion_keys,linear_curves,strand_lod$"
check_log ladder_lod_ribbon "ribbons become round linear curves"
check_peak ladder_lod_ribbon 0.65
check ladder_lod_short 2 "${NOSCRATCH[@]}" BICYCLES_MEMORY_CAP_GB=0.45 BICYCLES_STRAND_LOD_KEEP=0.5 \
  "$BIN" "${LIN20[@]}" --output "$OUT/x.png" "${R[@]}"
check_log ladder_lod_short "^Error: "
check_log ladder_lod_short "^Strand LOD: level 1, "
check_peak ladder_lod_short 0.45
check ladder_lod_deeper 0 "${NOSCRATCH[@]}" BICYCLES_MEMORY_CAP_GB=0.45 BICYCLES_STRAND_LOD_KEEP=0.25 \
  "$BIN" "${LIN20[@]}" --output "$OUT/x.png" "${R[@]}"
check_log ladder_lod_deeper "^Strand LOD: level 2, 300000 strands left out$"
check_log ladder_lod_deeper "^Fur: 100000 strands rendered"
check_peak ladder_lod_deeper 0.45
LE=(--strands 200000 --cvs 16 --motion-steps 9)
check ladder_lod_early 0 env BICYCLES_SCRATCH= BICYCLES_MEMORY_CAP_GB=0.35 BICYCLES_MEMORY_HEADROOM_GB=0.05 \
  BICYCLES_STRAND_LOD_KEEP=0.25 "$BIN" "${LE[@]}" --output "$OUT/ladder_lod_early.png" "${R[@]}"
check_log ladder_lod_early "renders 1 in 2 strands \(strand LOD level 1\) at 2 motion key\(s\), chosen before its keys were made"
check_log ladder_lod_early "^Strand LOD: level [12], "
check_log ladder_lod_early "^Degradation: motion_keys,.*strand_lod$"
check_peak ladder_lod_early 0.35
check ladder_lod_early_off 2 env BICYCLES_SCRATCH= BICYCLES_MEMORY_CAP_GB=0.35 BICYCLES_MEMORY_HEADROOM_GB=0.05 \
  "$BIN" "${LE[@]}" --output "$OUT/x.png" "${R[@]}"
check_log ladder_lod_early_off "^Error: Fur fur: its strands need .* at 2 motion key\(s\), more than the memory budget leaves"
check_log ladder_lod_early_off "^Strand LOD: level 0, 0 strands left out$"
check_peak ladder_lod_early_off 0.35

# A refused Embree vertex buffer. 30,000 strands of 96 points at 33 motion
# steps under a 0.45 GB cap without a scratch directory: 2 motion keys before
# the keys are made, then the BVH build fails, the fur goes linear, and the
# budget refuses Embree the linear curves' vertex buffer at the second motion
# key. The attempt must fail before the geometry is committed. Before
# 19/12/2026 the geometry was committed without that motion key's vertices
# (Embree warned "stride of vertex buffers have to be identical for each time
# step", 5 of 5 runs; Blender could crash there). Since Embree shares linear
# curves' keys (plan item 3) they have no vertex buffer of Embree's to refuse,
# so these cases copy them (BICYCLES_EMBREE_SHARE_KEYS=0); shared, the same
# renders end the same way (since slice 2 Catmull-Rom curves have no vertex
# buffer of Embree's to refuse either).
VB=(--strands 30000 --cvs 96 --motion-steps 33)
VBCAP=(BICYCLES_SCRATCH= BICYCLES_MEMORY_CAP_GB=0.45 BICYCLES_MEMORY_HEADROOM_GB=0.05 BICYCLES_EMBREE_SHARE_KEYS=0)
VBSHARED=(BICYCLES_SCRATCH= BICYCLES_MEMORY_CAP_GB=0.45 BICYCLES_MEMORY_HEADROOM_GB=0.05)
check vertex_buffer_shared 2 env "${VBSHARED[@]}" "$BIN" "${VB[@]}" --output "$OUT/x.png" "${R[@]}"
check_log vertex_buffer_shared "Embree reads the keys of 1 curve geometries"
check_no_log vertex_buffer_shared "stride of vertex buffers"
check_log vertex_buffer_shared "^Error: Embree BVH build failed"
check_log vertex_buffer_shared "^Degradation: motion_keys,linear_curves$"
check_peak vertex_buffer_shared 0.45
check vertex_buffer_shared_lod 0 env "${VBSHARED[@]}" BICYCLES_STRAND_LOD_KEEP=0.25 "$BIN" "${VB[@]}" \
  --output "$OUT/vertex_buffer_shared_lod.png" "${R[@]}"
check_log vertex_buffer_shared_lod "Embree reads the keys of 1 curve geometries"
check_log vertex_buffer_shared_lod "^Degradation: motion_keys,linear_curves,strand_lod$"
# Shared, the Catmull-Rom keys before the rung need no buffer of Embree's:
# 1 in 2 strands can be enough (1 of 2 runs, 19/12/2026), or 1 in 4.
check_log vertex_buffer_shared_lod "^Fur: (15000|7500) strands rendered"
check_peak vertex_buffer_shared_lod 0.45
# Whether the budget runs out on the vertex buffer of motion step 2 or later,
# in the BVH build, depends on timing and on the box: under one cap the
# refusal landed on the vertex buffer in some runs and on the BVH build in
# others (0.45 GB, the cap until 20/12/2026, on a 2-core, 6 GB box). So the
# case runs under every cap from 0.40 to 0.50 GB in steps of 0.01: every run
# must end the same way (a clean error, or with strand LOD allowed a render),
# under its cap and without Embree's stride warning, and at least one must
# have had the vertex buffer refused (5 of 11 caps without strand LOD and 6
# of 11 with it on that box, 20/12/2026).
VB_HITS=0
VB_LOD_HITS=0
for c in 40 41 42 43 44 45 46 47 48 49 50; do
  cap="0.$c"
  n="vertex_buffer_refused_$c"
  check "$n" 2 env "${VBCAP[@]}" BICYCLES_MEMORY_CAP_GB="$cap" "$BIN" "${VB[@]}" --output "$OUT/x.png" "${R[@]}"
  check_no_log "$n" "stride of vertex buffers"
  check_log "$n" "^Error: Embree BVH build failed"
  check_log "$n" "^Degradation: motion_keys,linear_curves$"
  check_peak "$n" "$cap"
  grep -Eq "the memory budget refused Embree a curve vertex buffer of .* \(motion step [2-9][0-9]* of [0-9]+\); this BVH build attempt fails before its geometry is committed" \
    "$OUT/$n.log" && VB_HITS=$((VB_HITS + 1))
  # Strand LOD allowed: the ladder steps down past the refusal and renders.
  n="vertex_buffer_refused_lod_$c"
  check "$n" 0 env "${VBCAP[@]}" BICYCLES_MEMORY_CAP_GB="$cap" BICYCLES_STRAND_LOD_KEEP=0.25 "$BIN" "${VB[@]}" \
    --output "$OUT/$n.png" "${R[@]}"
  check_no_log "$n" "stride of vertex buffers"
  check_log "$n" "^Degradation: motion_keys,linear_curves,strand_lod$"
  check_log "$n" "^Fur: (15000|7500) strands rendered"
  check_log "$n" "^Strand LOD: level [12], (15000|22500) strands left out$"
  check_peak "$n" "$cap"
  grep -Eq "the memory budget refused Embree a curve vertex buffer of .* \(motion step [2-9][0-9]* of [0-9]+\)" \
    "$OUT/$n.log" && VB_LOD_HITS=$((VB_LOD_HITS + 1))
done
if [ "$VB_HITS" -ge 1 ]; then
  echo "ok    vertex_buffer_refused: a vertex buffer refused under $VB_HITS of 11 caps"
else
  echo "FAIL  vertex_buffer_refused: no vertex buffer refused under any cap from 0.40 to 0.50 GB (logs in $OUT/vertex_buffer_refused_*.log)"
  FAILED=1
fi
if [ "$VB_LOD_HITS" -ge 1 ]; then
  echo "ok    vertex_buffer_refused_lod: a vertex buffer refused under $VB_LOD_HITS of 11 caps"
else
  echo "FAIL  vertex_buffer_refused_lod: no vertex buffer refused under any cap from 0.40 to 0.50 GB (logs in $OUT/vertex_buffer_refused_lod_*.log)"
  FAILED=1
fi
# Cancelled before, at and after the refusal.
for t in 0.5 1 1.5; do
  check "vertex_buffer_refused_cancelled_$t" 3 env "${VBCAP[@]}" BICYCLES_STRAND_LOD_KEEP=0.25 "$BIN" "${VB[@]}" \
    --cancel-after "$t" --output "$OUT/x.png" --samples 100000 --width 160 --height 120
  check_no_log "vertex_buffer_refused_cancelled_$t" "stride of vertex buffers"
done
check ladder_lod_keep_one 2 env BICYCLES_SCRATCH= BICYCLES_MEMORY_CAP_GB=0.15 BICYCLES_MEMORY_HEADROOM_GB=0.05 \
  BICYCLES_STRAND_LOD_KEEP=1 "$BIN" "${L[@]}" --output "$OUT/x.png" "${R[@]}"
check_no_log ladder_lod_keep_one "BICYCLES_STRAND_LOD_KEEP="
check_log ladder_lod_keep_one "^Strand LOD: level 0, 0 strands left out$"
for v in 0 -0.5 1.5 lots 0.5x; do
  check "ladder_lod_bad_env_$v" 2 env BICYCLES_SCRATCH= BICYCLES_MEMORY_CAP_GB=0.15 BICYCLES_MEMORY_HEADROOM_GB=0.05 \
    BICYCLES_STRAND_LOD_KEEP="$v" "$BIN" "${L[@]}" --output "$OUT/x.png" "${R[@]}"
  check_log "ladder_lod_bad_env_$v" "BICYCLES_STRAND_LOD_KEEP=$v is not a fraction of strands above 0 and at most 1, strand LOD stays off"
  check_log "ladder_lod_bad_env_$v" "^Strand LOD: level 0, 0 strands left out$"
done
for c in 2 5 7 8 9; do
  check "ladder_lod_cancelled_$c" 3 "${NOSCRATCH[@]}" BICYCLES_MEMORY_CAP_GB=0.9 BICYCLES_STRAND_LOD_KEEP=0.25 \
    "$BIN" "${LIN20[@]}" --samples 100000 --width 160 --height 120 --cancel-after "$c" --output "$OUT/x.png"
done

# Strand LOD from the start (--strand-lod, a test hook), whatever the budget:
# the fur keeps 1 in 2 and 1 in 4 strands, widened as much, and covers about
# the same area, so the image's mean stays within 2 % of the full fur's. The
# strands a level keeps do not depend on the chunks (2003 strands in chunks of
# 1001: 251 + 250 + 0, the last chunk keeping none); 1 in 256 of 100 strands
# is one. Shared instances, a subdivision skin, a render made again after the
# host data is released (the same picture), no skin, an empty groom and bad
# values.
check_mean_close() {
  local name="$1" a="$2" b="$3" tol="$4" ma mb
  ma=$("${RUN[@]}" oiiotool --stats "$a" 2>/dev/null | sed -n 's/^ *Stats Avg: \([0-9.]*\) .*/\1/p' | head -1)
  mb=$("${RUN[@]}" oiiotool --stats "$b" 2>/dev/null | sed -n 's/^ *Stats Avg: \([0-9.]*\) .*/\1/p' | head -1)
  if [ -n "$ma" ] && [ -n "$mb" ] && awk -v a="$ma" -v b="$mb" -v t="$tol" 'BEGIN { d = a - b; if (d < 0) d = -d; exit !(d <= t * b) }'; then
    echo "ok    $name mean $ma against $mb"
  else
    echo "FAIL  $name: mean ${ma:-unknown} against ${mb:-unknown}, more than $tol apart"
    FAILED=1
  fi
}
LODP=(--strands 50000 --cvs 8 --samples 16 --width 320 --height 240)
for l in 0 1 2; do
  check "lod_level_$l" 0 "$BIN" "${LODP[@]}" --strand-lod "$l" --output "$OUT/lod_level_$l.png"
done
check_log lod_level_0 "^Strand LOD: level 0, 0 strands left out$"
check_log lod_level_0 "^Degradation: none$"
check_log lod_level_1 "^Fur: 25000 strands rendered"
check_log lod_level_1 "^Strand LOD: level 1, 25000 strands left out$"
check_log lod_level_1 "^Degradation: strand_lod$"
check_log lod_level_2 "^Fur: 12500 strands rendered"
check_log lod_level_2 "^Strand LOD: level 2, 37500 strands left out$"
if command -v oiiotool >/dev/null; then
  check_mean_close lod_level_1_coverage "$OUT/lod_level_1.png" "$OUT/lod_level_0.png" 0.02
  check_mean_close lod_level_2_coverage "$OUT/lod_level_2.png" "$OUT/lod_level_0.png" 0.02
fi
if command -v oiiotool >/dev/null; then
  # The ribbons' linear curves rung above, against the ribbons without a cap.
  check_mean_close ladder_linear_ribbon_picture "$OUT/ladder_linear_ribbon.png" "$OUT/ribbon_uncapped.png" 0.02
fi
check lod_chunks 0 "$BIN" --strands 2003 --cvs 8 --chunk 1001 --strand-lod 2 --output "$OUT/x.png" "${R[@]}"
check_log lod_chunks "^Fur: 501 strands rendered"
check_log lod_chunks "^Strand LOD: level 2, 1502 strands left out$"
check lod_one_strand 0 "$BIN" --strands 100 --cvs 8 --strand-lod 8 --output "$OUT/x.png" "${R[@]}"
check_log lod_one_strand "^Fur: 1 strands rendered"
check lod_instances 0 "$BIN" --strands 20000 --cvs 8 --instances 3 --camera-distance 9 --strand-lod 1 \
  --output "$OUT/x.png" "${R[@]}"
check_log lod_instances "^Fur: 30000 strands rendered"
check_log lod_instances "^Fur placements: 3, fur Hair nodes: 1$"
check lod_subdiv 0 "$BIN" --strands 20000 --cvs 8 --subdiv 1 --strand-lod 1 --output "$OUT/x.png" "${R[@]}"
check_log lod_subdiv "^Fur: 10000 strands rendered"
check lod_rerender 0 "$BIN" --strands 20000 --cvs 8 --strand-lod 1 --rerender 1 --output "$OUT/lod_rerender.png" "${R[@]}"
check_log lod_rerender "^Fur: 10000 strands rendered"
if command -v oiiotool >/dev/null; then
  check lod_rerender_same_picture 0 "${RUN[@]}" oiiotool "$OUT/lod_rerender.png" "$OUT/lod_rerender_rerender.png" --fail 0 --diff
fi
check lod_no_skin 0 "$BIN" --strands 5000 --no-skin 1 --strand-lod 1 --output "$OUT/x.png" "${R[@]}"
check_log lod_no_skin "^Fur: 0 strands rendered"
check lod_empty_groom 0 "$BIN" --strands 0 --strand-lod 3 --output "$OUT/x.png" "${R[@]}"
check_log lod_empty_groom "^Fur: 0 strands rendered"
check lod_bad_high 1 "$BIN" --strand-lod 9
check lod_bad_negative 1 "$BIN" --strand-lod -1
check lod_bad_text 1 "$BIN" --strand-lod half

# Instances: several objects placing one skin mesh share one fur, made once
# (one set of Hair nodes, its keys and BVH once), each placement with its own
# transform and object motion. The same picture as one fur per instance.
I=(--strands 20000 --cvs 8 --instances 3 --camera-distance 9 --samples 4 --width 240 --height 120)
check instances_shared 0 "$BIN" "${I[@]}" --output "$OUT/instances_shared.png"
check_log instances_shared "^Fur: 60000 strands rendered, 0 dropped$"
check_log instances_shared "^Fur placements: 3, fur Hair nodes: 1$"
# The skins keep their object motion (3 steps) after the fur takes it: before
# 18/12/2026 the fur took it away and the skin rendered without transform blur.
check_log instances_shared "^Skin object motion: 3 transforms$"
check instances_own 0 "$BIN" "${I[@]}" --share-fur 0 --output "$OUT/instances_own.png"
check_log instances_own "^Fur: 60000 strands rendered, 0 dropped$"
check_log instances_own "^Fur placements: 3, fur Hair nodes: 3$"
if command -v oiiotool >/dev/null; then
  check instances_same_picture 0 "${RUN[@]}" oiiotool "$OUT/instances_shared.png" "$OUT/instances_own.png" \
    --fail 0.02 --failpercent 0.5 --diff
fi
# The fur's own settings per instance (instance_visibility, instance_holdout),
# as GafferBicycles gives copies whose fur locations set their own: an
# instance whose fur no ray sees is no placement, the rest still share one fur.
# The wrong way: a list longer than the instances, values out of range (below
# 0 takes the object's, extra bits are left out), bad lists refused.
check instances_fur_hidden 0 "$BIN" "${I[@]}" --instance-fur-visibility 0 --output "$OUT/instances_fur_hidden.png"
check_log instances_fur_hidden "^Fur placements: 2, fur Hair nodes: 1$"
check_log instances_fur_hidden "^Fur: 40000 strands rendered, 0 dropped$"
check instances_fur_holdout 0 "$BIN" "${I[@]}" --instance-fur-holdout 1,1 --output "$OUT/instances_fur_holdout.png"
check_log instances_fur_holdout "^Fur placements: 3, fur Hair nodes: 1$"
check instances_fur_wrong_lists 0 "$BIN" "${I[@]}" --instance-fur-visibility -5,0,7,2147483647,-1 \
  --instance-fur-holdout 9,-3,0,1 --output "$OUT/instances_fur_wrong_lists.png"
check_log instances_fur_wrong_lists "^Fur placements: 2, fur Hair nodes: 1$"
check instances_fur_bad_empty 1 "$BIN" --instance-fur-visibility ""
check instances_fur_bad_comma 1 "$BIN" --instance-fur-visibility 1,,2
check instances_fur_bad_text 1 "$BIN" --instance-fur-holdout on
check instances_fur_bad_long 1 "$BIN" --instance-fur-holdout "$(seq -s, 1 65)"
# Not shared, the lists place nothing: a fur per instance, as before.
check instances_fur_own_unshared 0 "$BIN" "${I[@]}" --share-fur 0 --instance-fur-visibility 0 \
  --output "$OUT/instances_fur_own_unshared.png"
check_log instances_fur_own_unshared "^Fur placements: 3, fur Hair nodes: 3$"
# The fur's own object colour and object attributes per instance
# (instance_colors, set_instance_attributes), as GafferBicycles gives copies
# whose fur locations set their own: the instances still share one fur, each
# fur object taking its own (or its skin's where a triple is negative), and the
# picture is the one a fur per instance gives. Each skin has a grey of its own
# (0.20, 0.50, 0.80 left to right) as colour and tint.
FC=(--fur-colors 0.8,0.1,0.1,-1,-1,-1,0.1,0.2,0.9)
FT=(--fur-tints -1,0,0,0.1,0.7,0.2,0.9,0.6,0.1)
for src in 1 2; do
  if [ "$src" = 1 ]; then FL=("${FC[@]}"); else FL=("${FT[@]}"); fi
  check "instances_fur_colors_$src" 0 "$BIN" "${I[@]}" --fur-color-source "$src" "${FL[@]}" \
    --output "$OUT/instances_fur_colors_$src.png"
  check_log "instances_fur_colors_$src" "^Fur placements: 3, fur Hair nodes: 1$"
  check "instances_fur_colors_${src}_own" 0 "$BIN" "${I[@]}" --share-fur 0 --fur-color-source "$src" "${FL[@]}" \
    --output "$OUT/instances_fur_colors_${src}_own.png"
  check_log "instances_fur_colors_${src}_own" "^Fur placements: 3, fur Hair nodes: 3$"
done
check_log instances_fur_colors_1 "^Fur object x -2.60: colour 0.80 0.10 0.10, tint 0.20 0.20 0.20$"
check_log instances_fur_colors_1 "^Fur object x 0.00: colour 0.50 0.50 0.50, tint 0.50 0.50 0.50$"
check_log instances_fur_colors_1 "^Fur object x 2.60: colour 0.10 0.20 0.90, tint 0.80 0.80 0.80$"
check_log instances_fur_colors_2 "^Fur object x -2.60: colour 0.20 0.20 0.20, tint 0.20 0.20 0.20$"
check_log instances_fur_colors_2 "^Fur object x 0.00: colour 0.50 0.50 0.50, tint 0.10 0.70 0.20$"
check_log instances_fur_colors_2 "^Fur object x 2.60: colour 0.80 0.80 0.80, tint 0.90 0.60 0.10$"
if command -v oiiotool >/dev/null; then
  for src in 1 2; do
    check "instances_fur_colors_${src}_same_picture" 0 "${RUN[@]}" oiiotool "$OUT/instances_fur_colors_$src.png" \
      "$OUT/instances_fur_colors_${src}_own.png" --fail 0.02 --failpercent 0.5 --diff
  done
  # The colours show: without them the fur takes the skins' greys.
  check instances_fur_colors_grey 0 "$BIN" "${I[@]}" --fur-color-source 1 --output "$OUT/instances_fur_colors_grey.png"
  check instances_fur_colors_differ 1 "${RUN[@]}" oiiotool "$OUT/instances_fur_colors_1.png" \
    "$OUT/instances_fur_colors_grey.png" --fail 0.02 --failpercent 0.5 --diff
fi
# The wrong way: lists longer than the instances (the rest left out), a NaN
# or negative component (the skin's taken), bad lists refused.
check instances_fur_colors_long 0 "$BIN" "${I[@]}" --fur-color-source 1 \
  --fur-colors "$(yes 0.5 | head -n 60 | paste -sd,)" --fur-tints "$(yes 0.3 | head -n 192 | paste -sd,)" \
  --output "$OUT/instances_fur_colors_long.png"
check_log instances_fur_colors_long "^Fur placements: 3, fur Hair nodes: 1$"
check_log instances_fur_colors_long "^Fur object x 2.60: colour 0.50 0.50 0.50, tint 0.30 0.30 0.30$"
check instances_fur_colors_negative 0 "$BIN" "${I[@]}" --fur-color-source 1 --fur-colors 0.5,-0.1,0.5,-1e6,0,0 \
  --output "$OUT/instances_fur_colors_negative.png"
check_log instances_fur_colors_negative "^Fur object x 0.00: colour 0.50 0.50 0.50, tint 0.50 0.50 0.50$"
check_log instances_fur_colors_negative "^Fur object x -2.60: colour 0.20 0.20 0.20, tint 0.20 0.20 0.20$"
check instances_fur_colors_bad_two 1 "$BIN" --fur-colors 0.5,0.5
check instances_fur_colors_bad_nan 1 "$BIN" --fur-colors nan,0,0
check instances_fur_colors_bad_inf 1 "$BIN" --fur-tints 0,inf,0
check instances_fur_colors_bad_text 1 "$BIN" --fur-tints red
check instances_fur_colors_bad_empty 1 "$BIN" --fur-colors ""
check instances_fur_colors_bad_long 1 "$BIN" --fur-colors "$(seq -s, 1 195)"
check instances_fur_colors_bad_source 1 "$BIN" --fur-color-source 3
# No skin: rendered bald with a warning, the lists unused.
check instances_fur_colors_no_skin 0 "$BIN" "${I[@]}" --no-skin 1 --fur-color-source 2 "${FT[@]}" \
  --output "$OUT/instances_fur_colors_no_skin.png"
check_log instances_fur_colors_no_skin "^Fur placements: 0"
# Memory: 3 instances of 100,000 strands of 16 points at 9 motion steps under
# a 3 GB cap without a scratch disk. Shared, the fur's keys and BVH are made
# once and it renders with no rung taken; one fur per instance needs about 3
# times that and steps down to 2 motion keys.
MI=(--strands 100000 --cvs 16 --motion-steps 9 --instances 3 --camera-distance 9 --samples 2 --width 240 --height 120)
check instances_memory 0 "${NOSCRATCH[@]}" BICYCLES_MEMORY_CAP_GB=3.0 "$BIN" "${MI[@]}" \
  --output "$OUT/instances_memory.png"
check_log instances_memory "^Degradation: none$"
check_log instances_memory "^Fur: 300000 strands rendered"
check_peak instances_memory 3.0
check instances_memory_own 0 "${NOSCRATCH[@]}" BICYCLES_MEMORY_CAP_GB=3.0 "$BIN" "${MI[@]}" --share-fur 0 \
  --output "$OUT/x.png"
check_log instances_memory_own "^Degradation: motion_keys$"
check_peak instances_memory_own 3.0
# Linear curves on a shared fur: a chunk goes linear only when it is far
# enough at every placement. On the 2-core test box this case stops with a
# clean error (exit 2) in about 1 of 6 runs, the code before 19/12/2026 alike,
# under 1.2 and 1.25 GB caps: whether a build refused near the cap is retried
# depends on timing (plan item 2, open).
check instances_linear 0 "${LINCOPY[@]}" BICYCLES_MEMORY_CAP_GB=1.2 "$BIN" "${LIN20[@]}" --instances 2 \
  --camera-distance 4 --output "$OUT/x.png" "${R[@]}"
check_log instances_linear "^Linear curves: 20 of 20 chunks, 400000 strands$"
check_log instances_linear "^Degradation: motion_keys,linear_curves$"
check_peak instances_linear 1.2
check instances_linear_close 2 "${LINCOPY[@]}" BICYCLES_MEMORY_CAP_GB=1.2 "$BIN" "${LIN20[@]}" --instances 2 \
  --camera-distance 1.6 --output "$OUT/x.png" "${R[@]}"
check_log instances_linear_close "^Linear curves: [0-7] of 20 chunks"
check_log instances_linear_close "^Error: Embree BVH build failed"
check_peak instances_linear_close 1.2
check instances_chunks 0 "$BIN" "${I[@]}" --chunk 7000 --output "$OUT/x.png"
check_log instances_chunks "^Fur placements: 3, fur Hair nodes: 3$"
check instances_no_motion 0 "$BIN" "${I[@]}" --motion 0 --output "$OUT/x.png"
check_log instances_no_motion "^Fur: 60000 strands rendered"
check instances_subdiv 0 "$BIN" "${I[@]}" --subdiv 1 --output "$OUT/x.png"
check_log instances_subdiv "^Fur: 60000 strands rendered"
# Instances whose meshes are their own, each with the skin's cage (the same
# faces, the same vertices at every motion step), as Gaffer gives copies of a
# subdivision skin: one fur placed on all of them, the same picture as one
# fur each on the same meshes.
check instances_cage 0 "$BIN" "${I[@]}" --instance-meshes 1 --output "$OUT/instances_cage.png"
check_log instances_cage "^Fur: 60000 strands rendered, 0 dropped$"
check_log instances_cage "^Fur placements: 3, fur Hair nodes: 1$"
check instances_cage_own 0 "$BIN" "${I[@]}" --instance-meshes 1 --share-fur 0 --output "$OUT/instances_cage_own.png"
check_log instances_cage_own "^Fur placements: 3, fur Hair nodes: 3$"
if command -v oiiotool >/dev/null; then
  check instances_cage_same_picture 0 "${RUN[@]}" oiiotool "$OUT/instances_cage.png" "$OUT/instances_cage_own.png" \
    --fail 0.02 --failpercent 0.5 --diff
fi
check instances_cage_subdiv 0 "$BIN" "${I[@]}" --instance-meshes 1 --subdiv 1 --output "$OUT/x.png"
check_log instances_cage_subdiv "^Fur placements: 3, fur Hair nodes: 1$"
check instances_cage_no_motion 0 "$BIN" "${I[@]}" --instance-meshes 1 --motion 0 --output "$OUT/x.png"
check_log instances_cage_no_motion "^Fur placements: 3, fur Hair nodes: 1$"
# Wrong way: one copy with a vertex moved gets no fur, with a warning.
check instances_cage_moved 0 "$BIN" "${I[@]}" --instance-meshes 2 --output "$OUT/x.png"
check_log instances_cage_moved "WARNING.*instance object skin2 does not hold the skin object's mesh or a mesh with the same cage, no fur there"
check_log instances_cage_moved "^Fur: 40000 strands rendered"
check_log instances_cage_moved "^Fur placements: 2, fur Hair nodes: 1$"
check instances_cage_tiny_cap 2 env BICYCLES_MEMORY_CAP_GB=0.02 BICYCLES_SCRATCH= "$BIN" "${I[@]}" --instance-meshes 1 --output "$OUT/x.png"
check instance_meshes_bad 1 "$BIN" --instance-meshes 3
# Wrong way: an instance object holding another mesh gets no fur, with a
# warning; no skin, an empty groom, bad options, a cancel, a tiny cap.
check instances_mismatch 0 "$BIN" "${I[@]}" --instance-mismatch 1 --output "$OUT/x.png"
check_log instances_mismatch "WARNING.*instance object other does not hold the skin object's mesh or a mesh with the same cage, no fur there"
check_log instances_mismatch "^Fur placements: 3, fur Hair nodes: 1$"
check instances_no_skin 0 "$BIN" "${I[@]}" --no-skin 1 --output "$OUT/x.png"
check_log instances_no_skin "no skin mesh to bind the groom to, rendering without fur"
check_log instances_no_skin "^Fur: 0 strands rendered"
check instances_empty 0 "$BIN" "${I[@]}" --strands 0 --output "$OUT/x.png"
check_log instances_empty "^Fur: 0 strands rendered"
check instances_zero 1 "$BIN" --instances 0
check instances_too_many 1 "$BIN" --instances 65
check instances_text 1 "$BIN" --instances two
check share_fur_bad 1 "$BIN" --share-fur 2
check mismatch_bad 1 "$BIN" --instance-mismatch yes
check instances_one_cvs 2 "$BIN" "${I[@]}" --cvs 1 --output "$OUT/x.png"
check instances_cancelled 3 "$BIN" --strands 20000 --cvs 8 --instances 8 --camera-distance 20 --samples 100000 \
  --width 160 --height 120 --cancel-after 3 --output "$OUT/x.png"
check instances_tiny_cap 2 env BICYCLES_MEMORY_CAP_GB=0.02 BICYCLES_SCRATCH= "$BIN" "${I[@]}" --output "$OUT/x.png"
check instances_many 0 "$BIN" --strands 2000 --cvs 8 --instances 64 --camera-distance 120 --samples 2 \
  --width 320 --height 80 --output "$OUT/x.png"
check_log instances_many "^Fur: 128000 strands rendered"
check_log instances_many "^Fur placements: 64, fur Hair nodes: 1$"

# Final renders release the fur's host copy of its keys once the device scene
# and the BVH hold theirs (plan item 4): the same picture as keeping it, less
# memory held while rendering, and a scene edited after the render makes the
# fur again (the same picture again).
REL=(--strands 200000 --cvs 16 --motion-steps 5 --samples 4 --width 160 --height 120)
check release 0 "$BIN" "${REL[@]}" --output "$OUT/release.png"
check_log release "^Fur host data released: yes, [1-9][0-9.]* MiB$"
check keep_host_data 0 "$BIN" "${REL[@]}" --keep-host-data 1 --output "$OUT/keep_host_data.png"
check_log keep_host_data "^Fur host data released: no, 0.0 MiB$"
check keep_host_data_env 0 env BICYCLES_KEEP_FUR_HOST_DATA=1 "$BIN" --strands 5000 --output "$OUT/x.png" "${R[@]}"
check_log keep_host_data_env "^Fur host data released: no, 0.0 MiB$"
check keep_host_data_env_0 0 env BICYCLES_KEEP_FUR_HOST_DATA=0 "$BIN" --strands 5000 --output "$OUT/x.png" "${R[@]}"
check_log keep_host_data_env_0 "^Fur host data released: yes"
if command -v oiiotool >/dev/null; then
  check release_same_picture 0 "${RUN[@]}" oiiotool "$OUT/release.png" "$OUT/keep_host_data.png" --fail 0 --diff
fi
# The anonymous memory held after the render drops by at least 3/4 of what
# was released (the allocator keeps some of it).
rel_mib=$(sed -n 's/^Fur host data released: yes, \([0-9.]*\) MiB$/\1/p' "$OUT/release.log")
rss_rel=$(sed -n 's/^Anonymous RSS after render \([0-9.]*\) MiB$/\1/p' "$OUT/release.log")
rss_keep=$(sed -n 's/^Anonymous RSS after render \([0-9.]*\) MiB$/\1/p' "$OUT/keep_host_data.log")
if [ -n "$rel_mib" ] && [ -n "$rss_rel" ] && [ -n "$rss_keep" ] &&
  awk -v r="$rel_mib" -v a="$rss_rel" -v k="$rss_keep" 'BEGIN { exit !(k - a >= 0.75 * r) }'; then
  echo "ok    release holds $rss_rel MiB after the render, keep_host_data $rss_keep MiB ($rel_mib MiB released)"
else
  echo "FAIL  release holds ${rss_rel:-unknown} MiB after the render, keep_host_data ${rss_keep:-unknown} MiB, ${rel_mib:-unknown} MiB released"
  FAILED=1
fi
# On TBB's scalable allocator, stock Blender 5.2.0's malloc (Blender links TBB's
# malloc proxy), freed blocks stay in TBB's own caches, large ones too, which
# glibc's malloc_trim (all a release did before 19/12/2026) does not empty:
# with chunks of 20,000 strands every buffer is under BICYCLES_SPILL_MIN_MB and
# goes through TBB, and the release held as much as keeping the data. Now the
# release cleans TBB's caches. TBB's proxy is preloaded as Blender loads it;
# TBB_PROXY names it (Ubuntu's libtbbmalloc2 by default; skipped when missing).
TBB_PROXY=${TBB_PROXY:-/usr/lib/x86_64-linux-gnu/libtbbmalloc_proxy.so.2}
if "${RUN[@]}" test -f "$TBB_PROXY"; then
  check release_tbb 0 env LD_PRELOAD="$TBB_PROXY" "$BIN" "${REL[@]}" --chunk 20000 --output "$OUT/release_tbb.png"
  check_log release_tbb "^Heap allocator: TBB's scalable allocator$"
  check_log release_tbb "^Fur host data released: yes, [1-9][0-9.]* MiB$"
  check keep_host_data_tbb 0 env LD_PRELOAD="$TBB_PROXY" "$BIN" "${REL[@]}" --chunk 20000 --keep-host-data 1 \
    --output "$OUT/keep_host_data_tbb.png"
  if command -v oiiotool >/dev/null; then
    check release_tbb_same_picture 0 "${RUN[@]}" oiiotool "$OUT/release_tbb.png" "$OUT/keep_host_data_tbb.png" \
      --fail 0 --diff
  fi
  rel_mib=$(sed -n 's/^Fur host data released: yes, \([0-9.]*\) MiB$/\1/p' "$OUT/release_tbb.log")
  rss_rel=$(sed -n 's/^Anonymous RSS after render \([0-9.]*\) MiB$/\1/p' "$OUT/release_tbb.log")
  rss_keep=$(sed -n 's/^Anonymous RSS after render \([0-9.]*\) MiB$/\1/p' "$OUT/keep_host_data_tbb.log")
  if [ -n "$rel_mib" ] && [ -n "$rss_rel" ] && [ -n "$rss_keep" ] &&
    awk -v r="$rel_mib" -v a="$rss_rel" -v k="$rss_keep" 'BEGIN { exit !(k - a >= 0.75 * r) }'; then
    echo "ok    release_tbb holds $rss_rel MiB after the render, keep_host_data_tbb $rss_keep MiB ($rel_mib MiB released)"
  else
    echo "FAIL  release_tbb holds ${rss_rel:-unknown} MiB after the render, keep_host_data_tbb ${rss_keep:-unknown} MiB, ${rel_mib:-unknown} MiB released"
    FAILED=1
  fi
  # The degradation ladder on TBB: the heap in use is unknown there (TBB counts
  # nothing it hands out), so a refused BVH build's estimate takes the RSS and
  # Embree's count, and the log says so.
  check ladder_spill_and_keys_tbb 0 env LD_PRELOAD="$TBB_PROXY" BICYCLES_SCRATCH="$OUT" BICYCLES_SPILL_MIN_MB=8 \
    BICYCLES_MEMORY_CAP_GB=0.6 BICYCLES_MEMORY_HEADROOM_GB=0.05 "$BIN" "${L[@]}" \
    --output "$OUT/ladder_spill_and_keys_tbb.png" "${R[@]}"
  check_log ladder_spill_and_keys_tbb "^Heap allocator: TBB's scalable allocator$"
  check_log ladder_spill_and_keys_tbb "^Degradation: (spill,)?motion_keys$"
  check_log ladder_spill_and_keys_tbb "^Fur: 50000 strands rendered"
  check_no_log ladder_spill_and_keys_tbb "heap in use [0-9]"
  check_peak ladder_spill_and_keys_tbb 0.6
  # Wrong way on TBB: a cap far too small, a cancel.
  check release_tbb_tiny_cap 2 env LD_PRELOAD="$TBB_PROXY" BICYCLES_MEMORY_CAP_GB=0.02 BICYCLES_SCRATCH= \
    "$BIN" --strands 20000 --rerender 1 --output "$OUT/x.png" "${R[@]}"
  check_log release_tbb_tiny_cap "over the memory budget"
  check release_tbb_cancelled 3 env LD_PRELOAD="$TBB_PROXY" "$BIN" --strands 20000 --cvs 8 --samples 100000 \
    --width 160 --height 120 --chunk 4000 --rerender 1 --cancel-after 3 --output "$OUT/x.png"
  # The spill test's heap checks on TBB: the heap in use reads 0 (unknown) and
  # freed blocks, 32 MiB ones too, leave the RSS once released.
  check spilltest_tbb 0 env LD_PRELOAD="$TBB_PROXY" "$(dirname "$BIN")/bicycles_spilltest" "$OUT/spilltest_tbb"
  check_log spilltest_tbb "^heap allocator: TBB's scalable allocator$"
  check_log spilltest_tbb "^20 blocks of 32768 KiB: "
else
  echo "skip  release_tbb and the other TBB cases: $TBB_PROXY not found (set TBB_PROXY)"
fi
# Edited after the render: the skin is tagged modified and the scene renders
# again. The fur, released, is made again first; without that its chunks would
# be packed empty and the second picture would lose its fur. A skin off the
# origin without motion has its transform applied to the keys (static BVH):
# the fur made again must have it applied again. The subdivision case has no
# motion: a subdivision skin with deformation blur renders a little
# differently from run to run in this build, with or without fur (19/12/2026).
for c in "rerender:" "rerender_static:--motion 0 --skin-offset 0.4" \
  "rerender_subdiv:--subdiv 1 --motion 0" "rerender_instances:--instances 3 --camera-distance 9" \
  "rerender_own:--instances 2 --share-fur 0 --camera-distance 7"; do
  name=${c%%:*}
  read -r -a extra <<< "${c#*:}"
  check "$name" 0 "$BIN" --strands 20000 --cvs 8 "${extra[@]}" --rerender 1 --output "$OUT/$name.png" "${R[@]}"
  check_log "$name" "^Rerender: "
  check_log "$name" "^Fur host data released: yes"
  if command -v oiiotool >/dev/null; then
    check "${name}_same_picture" 0 "${RUN[@]}" oiiotool "$OUT/$name.png" "$OUT/${name}_rerender.png" --fail 0 --diff
  fi
done
# The degradation ladder's rungs (cases above), then the release.
check_log ladder_motion_keys "^Fur host data released: yes"
check_log ladder_spill_and_keys "^Fur host data released: yes"
check_log instances_linear "^Fur host data released: yes"
# Wrong way: nothing to release, a render stopped or cancelled, bad options.
check release_empty 0 "$BIN" --strands 0 --rerender 1 --output "$OUT/x.png" "${R[@]}"
check_log release_empty "^Fur host data released: no, 0.0 MiB$"
check release_no_skin 0 "$BIN" --strands 5000 --no-skin 1 --rerender 1 --output "$OUT/x.png" "${R[@]}"
check_log release_no_skin "^Fur host data released: no, 0.0 MiB$"
check release_tiny_cap 2 env BICYCLES_MEMORY_CAP_GB=0.02 BICYCLES_SCRATCH= "$BIN" --strands 20000 --rerender 1 \
  --output "$OUT/x.png" "${R[@]}"
check_log release_tiny_cap "over the memory budget"
check release_tiny_cap_render 2 env BICYCLES_MEMORY_CAP_GB=0.2 BICYCLES_MEMORY_HEADROOM_GB=0.05 BICYCLES_SCRATCH= \
  "$BIN" "${L[@]}" --rerender 1 --output "$OUT/x.png" "${R[@]}"
check_log release_tiny_cap_render "^Error: "
# The keys were freed before the BVH build; the rest is never released after
# an error (0.0 MiB released after the scene update).
check_log release_tiny_cap_render "^Fur host data released: (no|yes), 0\.0 MiB$"
check release_cancelled 3 "$BIN" --strands 20000 --cvs 8 --samples 100000 --width 160 --height 120 \
  --rerender 1 --cancel-after 3 --output "$OUT/x.png"
# Final renders also free the fur's keys before the BVH build when Embree
# reads them from the curve key table (plan item 4, slice 2): linear curves,
# Catmull-Rom curves and ribbons give the same picture to the pixel as keeping
# the keys (`--keep-host-data 1`) and as Embree copying them
# (BICYCLES_EMBREE_SHARE_KEYS=0, which frees nothing early), and the render's
# memory peak, during the BVH build, drops by at least half of what was freed.
# Instances sharing one fur (a BVH of its own, whose bounds are kept from
# before the keys were freed), a subdivision skin and a render made again after
# an edit give the same picture as keeping the keys. The degradation ladder's
# linear curves rung, which the BVH build asks for after the keys are freed,
# reads what was measured of each chunk before: the same 7 of 20 chunks go
# linear as when the keys are kept. And the wrong way: cancels while the BVHs
# build, a tiny cap, an empty groom, no skin and 1 control point strands.
EB=(--strands 200000 --cvs 16 --motion-steps 5 --samples 4 --width 160 --height 120)
for shape in linear thick ribbon; do
  check "early_$shape" 0 "$BIN" "${EB[@]}" --hair-shape "$shape" --output "$OUT/early_$shape.png"
  check_log "early_$shape" "^Fur keys freed before the BVH build: [1-9][0-9.]* MiB$"
  check_log "early_$shape" "^Fur host data released: yes"
  check "early_${shape}_keep" 0 "$BIN" "${EB[@]}" --hair-shape "$shape" --keep-host-data 1 \
    --output "$OUT/early_${shape}_keep.png"
  check_log "early_${shape}_keep" "^Fur keys freed before the BVH build: 0.0 MiB$"
  check "early_${shape}_copied" 0 env BICYCLES_EMBREE_SHARE_KEYS=0 "$BIN" "${EB[@]}" --hair-shape "$shape" \
    --output "$OUT/early_${shape}_copied.png"
  check_log "early_${shape}_copied" "^Fur keys freed before the BVH build: 0.0 MiB$"
  check_log "early_${shape}_copied" "^Fur host data released: yes"
  if command -v oiiotool >/dev/null || [ -n "${RUNNER:-}" ]; then
    check "early_${shape}_same_as_kept" 0 "${RUN[@]}" oiiotool "$OUT/early_$shape.png" \
      "$OUT/early_${shape}_keep.png" --fail 0 --diff
    check "early_${shape}_same_as_copied" 0 "${RUN[@]}" oiiotool "$OUT/early_$shape.png" \
      "$OUT/early_${shape}_copied.png" --fail 0 --diff
  fi
  freed=$(sed -n 's/^Fur keys freed before the BVH build: \([0-9.]*\) MiB$/\1/p' "$OUT/early_$shape.log")
  peak=$(sed -n 's/^Peak anonymous RSS \([0-9.]*\) MiB$/\1/p' "$OUT/early_$shape.log" | tail -1)
  peak_keep=$(sed -n 's/^Peak anonymous RSS \([0-9.]*\) MiB$/\1/p' "$OUT/early_${shape}_keep.log" | tail -1)
  if [ -n "$freed" ] && [ -n "$peak" ] && [ -n "$peak_keep" ] &&
    awk -v f="$freed" -v p="$peak" -v k="$peak_keep" 'BEGIN { exit !(k - p >= 0.5 * f) }'; then
    echo "ok    early_$shape peak anonymous RSS $peak MiB, kept $peak_keep MiB ($freed MiB freed before the BVH build)"
  else
    echo "FAIL  early_$shape peak anonymous RSS ${peak:-unknown} MiB, kept ${peak_keep:-unknown} MiB, ${freed:-unknown} MiB freed before the BVH build"
    FAILED=1
  fi
done
for c in "instances:--instances 3 --camera-distance 9" "subdiv:--subdiv 1 --motion 0" \
  "chunks:--chunk 7000" "static:--motion 0 --skin-offset 0.4"; do
  name=${c%%:*}
  read -r -a extra <<< "${c#*:}"
  check "early_$name" 0 "$BIN" --strands 20000 --cvs 8 "${extra[@]}" --output "$OUT/early_$name.png" "${R[@]}"
  check_log "early_$name" "^Fur keys freed before the BVH build: [1-9][0-9.]* MiB$"
  check "early_${name}_keep" 0 "$BIN" --strands 20000 --cvs 8 "${extra[@]}" --keep-host-data 1 \
    --output "$OUT/early_${name}_keep.png" "${R[@]}"
  if command -v oiiotool >/dev/null || [ -n "${RUNNER:-}" ]; then
    check "early_${name}_same_as_kept" 0 "${RUN[@]}" oiiotool "$OUT/early_$name.png" \
      "$OUT/early_${name}_keep.png" --fail 0 --diff
  fi
done
check_log early_instances "^Fur placements: 3, fur Hair nodes: 1$"
check early_rerender 0 "$BIN" --strands 20000 --cvs 8 --hair-shape ribbon --rerender 1 \
  --output "$OUT/early_rerender.png" "${R[@]}"
check_log early_rerender "^Fur keys freed before the BVH build: [1-9][0-9.]* MiB$"
if command -v oiiotool >/dev/null || [ -n "${RUNNER:-}" ]; then
  check early_rerender_same_picture 0 "${RUN[@]}" oiiotool "$OUT/early_rerender.png" \
    "$OUT/early_rerender_rerender.png" --fail 0 --diff
fi
# The cap sits in the middle of the window where both end this way, measured on
# a 2-core, 6 GB box (20/12/2026): from 0.7 GB (under 0.65 GB 2 motion keys do
# not fit and the linear curves rung is never reached) to 0.85 GB; with the
# keys freed the fur renders under 0.9 GB there (3 of 3 runs), the cap until
# then. More threads make Embree's build larger, which only widens the window.
for keep in 0 1; do
  check "early_few_linear_keep$keep" 2 env BICYCLES_SCRATCH= BICYCLES_MEMORY_HEADROOM_GB=0.05 \
    BICYCLES_MEMORY_CAP_GB=0.78 BICYCLES_KEEP_FUR_HOST_DATA=$keep \
    "$BIN" --strands 400000 --cvs 16 --chunk 20000 --camera-distance 1.6 --output "$OUT/x.png" "${R[@]}"
  check_log "early_few_linear_keep$keep" "renders 7 of 20 chunks \(140000 of 400000 strands\) as linear curves"
  check_log "early_few_linear_keep$keep" "^Error: Embree BVH build failed"
  check_peak "early_few_linear_keep$keep" 0.78
done
check_log early_few_linear_keep0 "^Fur keys freed before the BVH build: [1-9][0-9.]* MiB$"
check_log early_few_linear_keep1 "^Fur keys freed before the BVH build: 0.0 MiB$"
# The degradation ladder after the keys were freed: each rung frees the
# chunks' BVHs from the failed build and, the keys being made again from
# nothing, the curve key table, so the room is there. Without a scratch
# directory the same fur renders under caps where keeping the keys stops with
# a clean error: in 20 chunks with the camera close under 1.0 GB (2 motion
# keys), in one chunk under 1.2 GB (2 motion keys and linear curves).
for c in "near:1.0:--chunk 20000 --camera-distance 1.6" "far:1.2:"; do
  name=${c%%:*}
  rest=${c#*:}
  cap=${rest%%:*}
  read -r -a extra <<< "${rest#*:}"
  check "early_ladder_$name" 0 env BICYCLES_SCRATCH= BICYCLES_MEMORY_HEADROOM_GB=0.05 BICYCLES_MEMORY_CAP_GB="$cap" \
    "$BIN" --strands 400000 --cvs 16 "${extra[@]}" --output "$OUT/early_ladder_$name.png" "${R[@]}"
  check_log "early_ladder_$name" "^Degradation: motion_keys"
  check_log "early_ladder_$name" "^Fur: 400000 strands rendered"
  check_peak "early_ladder_$name" "$cap"
  check "early_ladder_${name}_keep" 2 env BICYCLES_SCRATCH= BICYCLES_MEMORY_HEADROOM_GB=0.05 \
    BICYCLES_MEMORY_CAP_GB="$cap" BICYCLES_KEEP_FUR_HOST_DATA=1 \
    "$BIN" --strands 400000 --cvs 16 "${extra[@]}" --output "$OUT/x.png" "${R[@]}"
  check_log "early_ladder_${name}_keep" "^Error: Embree BVH build failed"
  check_peak "early_ladder_${name}_keep" "$cap"
done
for c in 0.5 1 2; do
  check "early_cancelled_$c" 3 "$BIN" --strands 400000 --cvs 16 --hair-shape ribbon --samples 100000 \
    --width 160 --height 120 --cancel-after "$c" --output "$OUT/x.png"
done
check early_tiny_cap 2 env BICYCLES_MEMORY_CAP_GB=0.05 BICYCLES_MEMORY_HEADROOM_GB=0.01 BICYCLES_SCRATCH= \
  "$BIN" "${EB[@]}" --hair-shape ribbon --output "$OUT/x.png"
check_log early_tiny_cap "over the memory budget"
check early_empty 0 "$BIN" --strands 0 --hair-shape ribbon --output "$OUT/x.png" "${R[@]}"
check_log early_empty "^Fur keys freed before the BVH build: 0.0 MiB$"
check early_no_skin 0 "$BIN" --strands 5000 --hair-shape ribbon --no-skin 1 --output "$OUT/x.png" "${R[@]}"
check_log early_no_skin "^Fur keys freed before the BVH build: 0.0 MiB$"
check early_one_cv 2 "$BIN" --strands 100 --cvs 1 --hair-shape ribbon --output "$OUT/x.png" "${R[@]}"
# Device buffers (image textures, the scene's tables) are movable: a BVH build
# refused for want of room moves an idle texture to the scratch disk before the
# degradation ladder takes a rung (plan item 1). The second render after an
# edit builds its BVH with the first render's 512 MiB texture in RAM; under a
# 1.1 GB cap it fits only once the texture moves. The cap sits in the middle of
# the window where both rungs hold, measured on a 2-core, 6 GB box (20/12/2026):
# uncapped, the second render peaks at 1200 to 1250 MiB of anonymous memory, so
# the texture has to move under caps up to about 1.2 GB; without a scratch disk
# 2 motion keys fit from 1.05 GB up (1.0 GB stops with a clean error). Under
# 1.15 GB, the cap until then, the texture's move depended on timing on such a
# box (it fitted without moving in 3 of 4 runs on 19/12/2026). Before 19/12/2026 textures
# could not move and the fur stepped down to 2 motion keys (`spill,motion_keys`
# with a scratch disk, `motion_keys` without).
check texture_movable 0 "$BIN" --strands 5000 --texture-mb 64 --output "$OUT/texture_movable.png" "${R[@]}"
check_log texture_movable "^Movable RAM after render (6[4-9]|[7-9][0-9]|[1-9][0-9]{2,})\.[0-9] MiB"
TEX=(--strands 100000 --cvs 16 --texture-mb 512 --rerender 1)
check texture_rerender 0 "$BIN" "${TEX[@]}" --output "$OUT/texture_rerender.png" "${R[@]}"
check_log texture_rerender "^Degradation: none$"
TEXCAP=(BICYCLES_MEMORY_CAP_GB=1.1 BICYCLES_MEMORY_HEADROOM_GB=0.05 BICYCLES_SPILL_MIN_MB=8)
check texture_spill 0 env "${TEXCAP[@]}" BICYCLES_SCRATCH="$OUT" "$BIN" "${TEX[@]}" \
  --output "$OUT/texture_spill.png" "${R[@]}"
check_log texture_spill "BVH build fitted after moving (5[0-9][0-9]\.[0-9]+M|[0-9.]+G) to disk"
check_log texture_spill "^Degradation: spill$"
check_peak texture_spill 1.1
if command -v oiiotool >/dev/null || [ -n "${RUNNER:-}" ]; then
  check texture_spill_same_picture 0 "${RUN[@]}" oiiotool "$OUT/texture_rerender_rerender.png" \
    "$OUT/texture_spill_rerender.png" --fail 0 --diff
fi
# Wrong way: no scratch disk, or one that does not exist. The texture cannot
# move, so the ladder takes 2 motion keys, as before.
check texture_no_scratch 0 env "${TEXCAP[@]}" BICYCLES_SCRATCH= "$BIN" "${TEX[@]}" \
  --output "$OUT/texture_no_scratch.png" "${R[@]}"
check_log texture_no_scratch "^Degradation: motion_keys$"
check_peak texture_no_scratch 1.1
check texture_missing_scratch 0 env "${TEXCAP[@]}" BICYCLES_SCRATCH="$OUT/no_such_dir" "$BIN" "${TEX[@]}" \
  --output "$OUT/texture_missing_scratch.png" "${R[@]}"
check_log texture_missing_scratch "^Degradation: motion_keys$"
check_peak texture_missing_scratch 1.1
# A cap the BVH does not fit even with the texture moved and the rungs taken:
# a clean error before plan item 0; now Embree's own memory goes to disk and it
# renders. Far too small a cap is still a clean error. A texture larger than
# the budget is file-backed from the start.
check texture_tiny_cap 0 env BICYCLES_MEMORY_CAP_GB=0.25 BICYCLES_MEMORY_HEADROOM_GB=0.05 BICYCLES_SPILL_MIN_MB=8 \
  BICYCLES_SCRATCH="$OUT" "$BIN" "${TEX[@]}" --output "$OUT/x.png" "${R[@]}"
check_log texture_tiny_cap "Building the BVH again with Embree's memory that does not fit the budget on the scratch disk"
check texture_far_too_small_cap 2 env BICYCLES_MEMORY_CAP_GB=0.05 BICYCLES_MEMORY_HEADROOM_GB=0.01 BICYCLES_SPILL_MIN_MB=8 \
  BICYCLES_SCRATCH="$OUT" "$BIN" "${TEX[@]}" --output "$OUT/x.png" "${R[@]}"
check_log texture_far_too_small_cap "^Error: "
check texture_over_budget 0 env BICYCLES_MEMORY_CAP_GB=0.4 BICYCLES_MEMORY_HEADROOM_GB=0.05 BICYCLES_SPILL_MIN_MB=8 \
  BICYCLES_SCRATCH="$OUT" "$BIN" --strands 5000 --texture-mb 512 --output "$OUT/texture_over_budget.png" "${R[@]}"
check_log texture_over_budget "^Movable RAM after render 0\.0 MiB, on disk 51[0-9]\.[0-9] MiB$"
check_peak texture_over_budget 0.4
# Cancelled while the first render loads the texture, and while the second
# moves it and builds, at several points.
check texture_cancelled 3 env "${TEXCAP[@]}" BICYCLES_SCRATCH="$OUT" "$BIN" "${TEX[@]}" --cancel-after 2 \
  --output "$OUT/x.png" --samples 100000 --width 160 --height 120
for t in 0.5 1.5 3 5; do
  check "texture_rerender_cancelled_$t" 3 env "${TEXCAP[@]}" BICYCLES_SCRATCH="$OUT" "$BIN" "${TEX[@]}" \
    --rerender-cancel-after "$t" --rerender-samples 100000 --output "$OUT/x.png" "${R[@]}"
  check_log "texture_rerender_cancelled_$t" "^Status: Cancelled by --rerender-cancel-after"
done
check rerender_cancel_bad 1 "$BIN" --rerender-cancel-after soon
check rerender_samples_bad 1 "$BIN" --rerender-samples 0
check texture_mb_negative 1 "$BIN" --texture-mb -1
check texture_mb_text 1 "$BIN" --texture-mb big
check texture_mb_huge 1 "$BIN" --texture-mb 70000

# Tiled, MIP-mapped textures go through Cycles' texture cache: their tiles
# are read while rendering into tile pools, one image of 64 tiles each, that
# are device buffers like any other, so they move to the scratch disk too
# (plan item 1, slice 3). bicycles_furtest writes the textures itself
# (--make-texture), so no tool is needed. A tile of 512 pixels makes 260 MiB
# pools.
TXF="$OUT/checker_512.exr"
check tx_make 0 "$BIN" --make-texture 4096,512 --texture-file "$TXF"
check tx_make_tiff 0 "$BIN" --make-texture 1024,64 --texture-file "$OUT/checker_64.tx"
check_log tx_make "^Wrote .*checker_512.exr: 4096 x 4096, tiles of 512$"
check tx_make_small 0 "$BIN" --make-texture 1024,64 --texture-file "$OUT/checker_64.exr"
# The right way: the texture is read tile by tile, and only the tiles the
# render needs (a few of the 4096 x 4096 pixels); with the cache off it is read
# whole, and both give the same picture within a few 8-bit levels on average
# (the cache filters across MIP levels, the whole image does not).
TXS=(--strands 2000 --cvs 8 --samples 16 --width 320 --height 240 --motion 1)
check tx_cache 0 "$BIN" "${TXS[@]}" --texture-file "$TXF" --output "$OUT/tx_cache.png"
check_log tx_cache "^Texture cache after render: 1 tiled image\(s\), [1-9][0-9]* tile\(s\) loaded, 260\.0 MiB of tiles at the peak, 0 image\(s\) loaded whole$"
check_log tx_cache "^Movable RAM after render 260\.0 MiB"
check tx_whole 0 "$BIN" "${TXS[@]}" --texture-file "$TXF" --texture-cache 0 --output "$OUT/tx_whole.png"
check_log tx_whole "^Texture cache after render: 0 tiled image\(s\), 0 tile\(s\) loaded, 0\.0 MiB of tiles at the peak, 1 image\(s\) loaded whole$"
check_log tx_whole "^Movable RAM after render 256\.0 MiB"
if command -v oiiotool >/dev/null || [ -n "${RUNNER:-}" ]; then
  "${RUN[@]}" oiiotool "$OUT/tx_cache.png" "$OUT/tx_whole.png" --diff > "$OUT/tx_cache_same_picture.log" 2>&1
  check_log tx_cache_same_picture "Mean error = 0\.00[0-9]"
fi
# A render made again after an edit, its camera closer so it reads tiles the
# first render did not: under a 0.75 GB cap its BVH fits only once buffers move
# to disk, the 260 MiB tile pool among them, and the new tiles are read into
# the moved pool. The picture is the same as without a cap. The pool holds a
# single 4 MiB tile when it moves, and counts as the RAM it holds: before
# 19/12/2026 it counted as 260 MiB, so the build was tried again after moving
# it alone, in vain, and 260 MiB were written to disk to free 4 MiB.
TXR=(--strands 100000 --cvs 16 --texture-file "$TXF" --rerender 1 --rerender-camera-distance 1.6
  --width 320 --height 240 --samples 4 --motion 1)
check tx_rerender 0 "$BIN" "${TXR[@]}" --output "$OUT/tx_rerender.png"
check_log tx_rerender "^Degradation: none$"
check_log tx_rerender "^Texture cache after rerender: 1 tiled image\(s\), ([2-9]|[1-9][0-9]+) tile\(s\) loaded"
# Set when Embree copied Catmull-Rom curves' keys: they copy them, so the
# texture is what must move (plan item 3, slice 2).
TXCAP=(BICYCLES_MEMORY_CAP_GB=0.75 BICYCLES_MEMORY_HEADROOM_GB=0.05 BICYCLES_EMBREE_SHARE_KEYS=0)
check tx_spill 0 env "${TXCAP[@]}" BICYCLES_SCRATCH="$OUT" "$BIN" "${TXR[@]}" --output "$OUT/tx_spill.png"
check_log tx_spill "^Movable RAM after render 260\.0 MiB"
check_log tx_spill "BVH build ran out of memory budget, moved [0-9.]+M to disk, retrying"
check_no_log tx_spill "moved 2[5-6][0-9]\.[0-9]+M to disk"
check_log tx_spill "^Movable RAM after rerender 0\.0 MiB, on disk 333\.[0-9] MiB$"
check_log tx_spill "^Texture cache after rerender: 1 tiled image\(s\), ([2-9]|[1-9][0-9]+) tile\(s\) loaded"
check_log tx_spill "^Degradation: spill$"
check_peak tx_spill 0.75
if command -v oiiotool >/dev/null || [ -n "${RUNNER:-}" ]; then
  check tx_spill_same_picture 0 "${RUN[@]}" oiiotool "$OUT/tx_rerender_rerender.png" \
    "$OUT/tx_spill_rerender.png" --fail 0 --diff
fi
# Wrong way: no scratch disk, or one that does not exist. The pool cannot
# move, so the ladder takes 2 motion keys.
check tx_no_scratch 0 env "${TXCAP[@]}" BICYCLES_SCRATCH= "$BIN" "${TXR[@]}" --output "$OUT/tx_no_scratch.png"
check_log tx_no_scratch "^Degradation: motion_keys$"
check_peak tx_no_scratch 0.75
check tx_missing_scratch 0 env "${TXCAP[@]}" BICYCLES_SCRATCH="$OUT/no_such_dir" "$BIN" "${TXR[@]}" \
  --output "$OUT/tx_missing_scratch.png"
check_log tx_missing_scratch "^Degradation: motion_keys$"
# A pool that does not fit the budget when a tile needs it, while rendering,
# is file-backed from the start. Under 0.5 GB: under 0.55 GB, the pool's
# 260 MiB fit beside the 248 MiB the process holds once the fur's host data is
# released, and since 19/12/2026 the governor reads the process's memory again
# after that release (before, it read it from before, 31 MiB more, and the pool
# went to disk).
check tx_pool_over_budget 0 env BICYCLES_MEMORY_CAP_GB=0.5 BICYCLES_MEMORY_HEADROOM_GB=0.05 BICYCLES_EMBREE_SHARE_KEYS=0 BICYCLES_SCRATCH="$OUT" \
  "$BIN" --strands 50000 --cvs 16 --texture-file "$TXF" --width 320 --height 240 --samples 4 --motion 1 \
  --output "$OUT/tx_pool_over_budget.png"
check_log tx_pool_over_budget "^Movable RAM after render 0\.0 MiB, on disk 260\.0 MiB$"
check_peak tx_pool_over_budget 0.5
# A cap too small for the fur even with the pool on disk: a clean error.
check tx_tiny_cap 2 env BICYCLES_MEMORY_CAP_GB=0.2 BICYCLES_MEMORY_HEADROOM_GB=0.05 BICYCLES_SCRATCH="$OUT" \
  "$BIN" "${TXR[@]}" --output "$OUT/x.png"
check_log tx_tiny_cap "^Error: "
# The texture cache's statistics read after that error: the scene update
# stopped before images were loaded. Before 19/12/2026 Cycles' own
# ImageManager::collect_statistics read past the end of the device's image
# table there and crashed (exit 245 here, a segfault under gdb).
check_log tx_tiny_cap "^Texture cache after render: 0 tiled image\(s\)"
# Cancelled while tiles are read, in the first render and in the one made
# again, before and after the pool moves.
check tx_cancelled 3 "$BIN" "${TXS[@]}" --texture-file "$TXF" --samples 100000 --cancel-after 1 --output "$OUT/x.png"
check tx_cancelled_at_once 3 "$BIN" --strands 100000 --cvs 16 --texture-file "$TXF" --cancel-after 0.01 --output "$OUT/x.png"
check_log tx_cancelled_at_once "^Texture cache after render: "
for t in 1 4 8; do
  check "tx_rerender_cancelled_$t" 3 env "${TXCAP[@]}" BICYCLES_SCRATCH="$OUT" "$BIN" "${TXR[@]}" \
    --rerender-cancel-after "$t" --rerender-samples 100000 --output "$OUT/x.png"
done
# Damaged textures render as missing images, warn, and never stop the render:
# a missing file, a file whose header reads but is cut short (its pixels and
# MIP levels past the end: before 19/12/2026 this rendered as a missing image
# without a word), random bytes, and a tiled file damaged in its middle (the
# texture cache warns for each tile it cannot read and renders the rest).
check tx_missing_file 0 "$BIN" "${TXS[@]}" --texture-file "$OUT/no_such_texture.exr" --output "$OUT/x.png"
check_log tx_missing_file "WARNING.*no_such_texture.exr does not exist"
check_log tx_missing_file "^Fur: 2000 strands rendered"
if command -v python3 >/dev/null; then
  python3 - "$TXF" "$OUT" <<'PY'
import random, sys
src, out = sys.argv[1], sys.argv[2]
d = open(src, "rb").read()
open(out + "/cut_short.exr", "wb").write(d[:len(d) // 2])
d = open(out + "/checker_64.tx", "rb").read()
open(out + "/cut_short_tiff.tx", "wb").write(d[:len(d) // 2])
open(out + "/header_only.exr", "wb").write(d[:4000])
random.seed(1)
open(out + "/random.exr", "wb").write(bytes(random.randrange(256) for _ in range(100000)))
d = bytearray(open(out + "/checker_64.exr", "rb").read())
for i in range(len(d) * 2 // 10, len(d) * 5 // 10):
    d[i] = random.randrange(256)
open(out + "/damaged_tiles.exr", "wb").write(d)
PY
  for f in cut_short header_only random; do
    check "tx_$f" 0 "$BIN" "${TXS[@]}" --texture-file "$OUT/$f.exr" --rerender 1 --output "$OUT/x.png"
    check_log "tx_$f" "WARNING.*$f.exr"
    check_log "tx_$f" "^Fur: 2000 strands rendered"
  done
  # An OpenEXR file keeps its tile offsets at its start: the tiles past the
  # end fail one by one. A TIFF .tx keeps each MIP level's directory after
  # the level, so cut short it reads as an image without MIP levels whose
  # pixels cannot be read.
  check_log tx_cut_short "WARNING: Failed to load image tile: cut_short.exr"
  check tx_cut_short_tiff 0 "$BIN" "${TXS[@]}" --texture-file "$OUT/cut_short_tiff.tx" --rerender 1 --output "$OUT/x.png"
  check_log tx_cut_short_tiff "WARNING: Image cut_short_tiff.tx: its pixels could not be read"
  check_log tx_cut_short_tiff "^Fur: 2000 strands rendered"
  check tx_damaged_tiles 0 "$BIN" "${TXS[@]}" --texture-file "$OUT/damaged_tiles.exr" --camera-distance 1.6 \
    --output "$OUT/tx_damaged_tiles.png"
  check_count tx_damaged_tiles "WARNING: Failed to load image tile: damaged_tiles.exr" 1 1000
  check_log tx_damaged_tiles "^Texture cache after render: 1 tiled image"
fi
check make_texture_bad_tile 1 "$BIN" --make-texture 1024,100 --texture-file "$OUT/x.exr"
check make_texture_no_file 1 "$BIN" --make-texture 1024,64
check make_texture_bad 1 "$BIN" --make-texture big --texture-file "$OUT/x.exr"
check make_texture_unwritable 2 "$BIN" --make-texture 64,16 --texture-file "$OUT/no_such_dir/x.exr"
check texture_cache_bad 1 "$BIN" --texture-cache 2
check texture_file_and_mb 1 "$BIN" --texture-mb 8 --texture-file "$TXF"
check rerender_camera_bad 1 "$BIN" --rerender-camera-distance 0.1

check keep_host_data_bad 1 "$BIN" --keep-host-data 2
check rerender_bad 1 "$BIN" --rerender yes
check skin_offset_bad 1 "$BIN" --skin-offset far
check skin_offset_huge 1 "$BIN" --skin-offset 1e9

# Render buffers move to the scratch disk (plan item 0): at 2560 x 1440 they
# take 126.56 MiB (nine floats a pixel) and are in RAM when a second render's
# BVH build is refused. The same picture as without a cap, both times.
RBM=(--strands 100000 --cvs 16 --rerender 1 --width 2560 --height 1440 --samples 1 --motion 1)
NORUNGS=(env -u BICYCLES_LADDER_MOTION_KEYS -u BICYCLES_LADDER_LINEAR_CURVES)
check render_buffers_uncapped 0 "${NORUNGS[@]}" BICYCLES_SCRATCH="$OUT" "$BIN" "${RBM[@]}" --output "$OUT/render_buffers_uncapped.png"
check render_buffers_move 0 "${NORUNGS[@]}" BICYCLES_SCRATCH="$OUT" BICYCLES_MEMORY_HEADROOM_GB=0.05 BICYCLES_MEMORY_CAP_GB=0.45 \
  "$BIN" "${RBM[@]}" --output "$OUT/render_buffers_move.png"
check_log render_buffers_move "BVH build fitted after moving 126\.56M to disk"
check_log render_buffers_move "^Degradation: spill$"
if command -v oiiotool >/dev/null || [ -n "${RUNNER:-}" ]; then
  check render_buffers_move_same 0 "${RUN[@]}" oiiotool "$OUT/render_buffers_move.png" \
    "$OUT/render_buffers_uncapped.png" --fail 0 --diff
  check render_buffers_move_same_again 0 "${RUN[@]}" oiiotool "$OUT/render_buffers_move_rerender.png" \
    "$OUT/render_buffers_uncapped_rerender.png" --fail 0 --diff
fi

if [ "$FAILED" = 0 ]; then
  echo "All furtest cases passed."
fi
exit "$FAILED"
