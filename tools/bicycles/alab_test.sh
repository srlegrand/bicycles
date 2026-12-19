#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0
#
# Tests bicycles_alabtest the right way and the wrong way on synthetic files.
# Every case must end with the expected exit code: a crash (128 + signal), an
# out-of-memory kill or a binary that cannot start (127) fails the test.
#
# Usage: tools/bicycles/alab_test.sh BIN_DIR OUT_DIR
# The test files are written with the host's python3. RUNNER, when set, is put
# in front of every bicycles_alabtest run: build.sh --test sets it to the build
# container, since the binaries need the container's libraries. BIN_DIR and
# OUT_DIR must then be paths the container sees at the same place.
set -uo pipefail

BIN="$(cd "$1" && pwd)/bicycles_alabtest"
mkdir -p "$2"
OUT="$(cd "$2" && pwd)"
HERE="$(cd "$(dirname "$0")" && pwd)"
read -r -a RUN <<< "${RUNNER:-}"
command -v python3 >/dev/null || { echo "alab_test.sh needs python3 on this machine"; exit 1; }
FAILED=0

synth() {
  python3 -I "$HERE/alab_synth.py" --output "$OUT/$1.balb" "${@:2}"
}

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

synth good
synth empty --strands 0
synth one_cv --cvs 1
synth zero_cv --cvs 0
synth no_skin_flag --no-skin-flag
synth bad_triangle --bad-triangle
synth big --strands 60000 --cvs 8
synth moved --moved
synth moved_big --moved --strands 60000 --cvs 8
synth moved_offset --moved --reference-offset 0.05
synth moved_rest_mismatch --moved --rest-verts 10
head -c "$(($(stat -c %s "$OUT/moved.balb") - 4))" "$OUT/moved.balb" > "$OUT/moved_short_tail.balb"
head -c 1000 "$OUT/good.balb" > "$OUT/truncated.balb"
head -c "$(($(stat -c %s "$OUT/good.balb") - 4))" "$OUT/good.balb" > "$OUT/short_tail.balb"
{ cat "$OUT/good.balb"; printf 'xxxx'; } > "$OUT/long_tail.balb"
printf 'not a bicycles file at all' > "$OUT/garbage.balb"
: > "$OUT/empty_file.balb"

R=(--samples 4 --width 160)
check good 0 "$BIN" --input "$OUT/good.balb" --output "$OUT/good.png" "${R[@]}"
check bad_args 1 "$BIN" --input "$OUT/good.balb" --samples
check unknown_option 1 "$BIN" --input "$OUT/good.balb" --frobnicate 1
check missing_file 2 "$BIN" --input "$OUT/does_not_exist.balb" --output "$OUT/x.png" "${R[@]}"
check empty_file 2 "$BIN" --input "$OUT/empty_file.balb" --output "$OUT/x.png" "${R[@]}"
check garbage 2 "$BIN" --input "$OUT/garbage.balb" --output "$OUT/x.png" "${R[@]}"
check truncated 2 "$BIN" --input "$OUT/truncated.balb" --output "$OUT/x.png" "${R[@]}"
check short_tail 2 "$BIN" --input "$OUT/short_tail.balb" --output "$OUT/x.png" "${R[@]}"
check long_tail 2 "$BIN" --input "$OUT/long_tail.balb" --output "$OUT/x.png" "${R[@]}"
# A groom that does not validate stops the frame (exit 2).
check one_cv 2 "$BIN" --input "$OUT/one_cv.balb" --output "$OUT/x.png" "${R[@]}"
check zero_cv 2 "$BIN" --input "$OUT/zero_cv.balb" --output "$OUT/x.png" "${R[@]}"
# An empty groom or a missing skin renders without fur and logs a warning.
check empty_groom 0 "$BIN" --input "$OUT/empty.balb" --output "$OUT/empty_groom.png" "${R[@]}"
check_log empty_groom "WARNING.*the groom has no strands, rendering without fur"
check_log empty_groom "^Fur: 0 strands rendered"
check no_skin_mesh 0 "$BIN" --input "$OUT/no_skin_flag.balb" --output "$OUT/no_skin_mesh.png" "${R[@]}"
check_log no_skin_mesh "WARNING.*no skin mesh to bind the groom to, rendering without fur"
check_log no_skin_mesh "^Fur: 0 strands rendered"
check no_skin_option 0 "$BIN" --input "$OUT/good.balb" --no-skin 1 --output "$OUT/no_skin_option.png" "${R[@]}"
check_log no_skin_option "WARNING.*no skin mesh to bind the groom to, rendering without fur"
check_log no_skin_option "^Fur: 0 strands rendered"
check aim_without_skin 2 "$BIN" --input "$OUT/no_skin_flag.balb" --aim-skin 2 --output "$OUT/x.png" "${R[@]}"
# A strand bound outside the skin is dropped with a warning, the rest renders.
check bad_triangle 0 "$BIN" --input "$OUT/bad_triangle.balb" --output "$OUT/bad_triangle.png" "${R[@]}"
check no_fur 0 "$BIN" --input "$OUT/good.balb" --no-fur 1 --output "$OUT/no_fur.png" "${R[@]}"
check big 0 "$BIN" --input "$OUT/big.balb" --output "$OUT/big.png" --chunk 10000 "${R[@]}"
check cancelled 3 "$BIN" --input "$OUT/big.balb" --output "$OUT/x.png" --cancel-after 0.05 --samples 4096 --width 640
check tiny_cap 2 env BICYCLES_MEMORY_CAP_GB=0.05 BICYCLES_MEMORY_HEADROOM_GB=0.01 \
  "$BIN" --input "$OUT/big.balb" --output "$OUT/x.png" "${R[@]}"
check scratch_missing 0 env BICYCLES_SCRATCH="$OUT/no/such/dir" \
  "$BIN" --input "$OUT/big.balb" --output "$OUT/x.png" "${R[@]}"

# Bound at one frame, rendered at another (version 2 files). The skin and the
# reference fur move rigidly, so the deformed fur must match the reference.
check moved_compare 0 "$BIN" --input "$OUT/moved.balb" --output "$OUT/moved.png" --max-error 1e-4 "${R[@]}"
check moved_reference 0 "$BIN" --input "$OUT/moved.balb" --render-reference 1 --max-error 1e-5 \
  --output "$OUT/moved_reference.png" "${R[@]}"
check moved_big_compare 0 "$BIN" --input "$OUT/moved_big.balb" --chunk 7000 --strand-step 3 --max-error 1e-4 \
  --output "$OUT/moved_big.png" "${R[@]}"
# The same with the skin as a subdivision mesh: the fur binds to its cage, so
# it matches the reference just as closely.
check moved_compare_subdiv 0 "$BIN" --input "$OUT/moved.balb" --subdiv 1 --output "$OUT/moved_subdiv.png" \
  --max-error 1e-4 "${R[@]}"
check moved_big_compare_subdiv 0 "$BIN" --input "$OUT/moved_big.balb" --subdiv 1 --chunk 7000 --max-error 1e-4 \
  --output "$OUT/moved_big_subdiv.png" "${R[@]}"
check moved_rest_mismatch_subdiv 2 "$BIN" --input "$OUT/moved_rest_mismatch.balb" --subdiv 1 --output "$OUT/x.png" "${R[@]}"
check moved_offset 4 "$BIN" --input "$OUT/moved_offset.balb" --max-error 1e-3 --output "$OUT/x.png" "${R[@]}"
check moved_rest_mismatch 2 "$BIN" --input "$OUT/moved_rest_mismatch.balb" --output "$OUT/x.png" "${R[@]}"
check moved_short_tail 2 "$BIN" --input "$OUT/moved_short_tail.balb" --output "$OUT/x.png" "${R[@]}"
check compare_without_reference 2 "$BIN" --input "$OUT/good.balb" --compare 1 --output "$OUT/x.png" "${R[@]}"
check reference_without_reference 2 "$BIN" --input "$OUT/good.balb" --render-reference 1 --output "$OUT/x.png" "${R[@]}"
check compare_without_fur 2 "$BIN" --input "$OUT/moved.balb" --compare 1 --no-fur 1 --output "$OUT/x.png" "${R[@]}"
check compare_without_skin 2 "$BIN" --input "$OUT/moved.balb" --compare 1 --no-skin 1 --output "$OUT/x.png" "${R[@]}"
check_log compare_without_skin "Error: --compare needs the skin"
check negative_max_error 1 "$BIN" --input "$OUT/moved.balb" --max-error -1
check compare_cancelled 3 "$BIN" --input "$OUT/moved_big.balb" --compare 1 --output "$OUT/x.png" \
  --cancel-after 0.05 --samples 4096 --width 640
check compare_tiny_cap 2 env BICYCLES_MEMORY_CAP_GB=0.05 BICYCLES_MEMORY_HEADROOM_GB=0.01 \
  "$BIN" --input "$OUT/moved_big.balb" --compare 1 --output "$OUT/x.png" "${R[@]}"

# Final renders release the fur's host data after the scene update (plan item
# 4); --compare keeps it to read the fur back; the same picture either way.
check release 0 "$BIN" --input "$OUT/big.balb" --chunk 7000 --output "$OUT/release.png" "${R[@]}"
check_log release "^Fur host data released: yes, [1-9][0-9.]* MiB$"
check release_kept 0 "$BIN" --input "$OUT/big.balb" --chunk 7000 --keep-host-data 1 --output "$OUT/release_kept.png" "${R[@]}"
check_log release_kept "^Fur host data released: no, 0.0 MiB$"
check release_compare 0 "$BIN" --input "$OUT/moved_big.balb" --chunk 7000 --max-error 1e-4 --output "$OUT/x.png" "${R[@]}"
check_log release_compare "^Fur host data released: no, 0.0 MiB$"
if command -v oiiotool >/dev/null; then
  check release_same_picture 0 "${RUN[@]}" oiiotool "$OUT/release.png" "$OUT/release_kept.png" --fail 0 --diff
fi
check release_empty 0 "$BIN" --input "$OUT/empty.balb" --output "$OUT/x.png" "${R[@]}"
check_log release_empty "^Fur host data released: no, 0.0 MiB$"

if [ "$FAILED" = 0 ]; then
  echo "All alabtest cases passed."
fi
exit "$FAILED"
