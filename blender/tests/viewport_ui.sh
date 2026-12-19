#!/usr/bin/env bash
# Rendered viewport in stock Blender 5.2.0's UI under Xvfb (blender/tests/viewport_ui.py):
#   blender/tests/viewport_ui.sh BLENDER OUT_DIR [sphere|alab ALAB_DIR]
# Exit code 0 when every check passed; screenshots, the log and result.json in OUT_DIR.
# Needs xvfb-run and ImageMagick's import.
set -uo pipefail
BLENDER=${1:?usage: viewport_ui.sh BLENDER OUT_DIR [sphere|alab ALAB_DIR]}
OUT=${2:?usage: viewport_ui.sh BLENDER OUT_DIR [sphere|alab ALAB_DIR]}
SCENE=${3:-sphere}
HERE=$(cd "$(dirname "$0")" && pwd)
for tool in xvfb-run import; do
  command -v "$tool" >/dev/null || { echo "Error: $tool is missing (packages xvfb and imagemagick)."; exit 1; }
done
mkdir -p "$OUT"
export BICYCLES_MEMORY_HEADROOM_GB=${BICYCLES_MEMORY_HEADROOM_GB:-0.5}
export BICYCLES_UI_OUT=$OUT BICYCLES_UI_SCENE=$SCENE
LOG=$OUT/viewport_ui_$SCENE.log
if [ "$SCENE" = alab ]; then
  ALAB_DIR=${4:?usage: viewport_ui.sh BLENDER OUT_DIR alab ALAB_DIR}
  ARGS=(--python "$HERE/../alab_scene.py" --python "$HERE/viewport_ui.py" --
        --alab "$ALAB_DIR" --groom "$ALAB_DIR/stoat_1030_from_1024.balb" --frame 1030 --viewport)
else
  ARGS=(--python "$HERE/viewport_ui.py")
fi
timeout 1800 xvfb-run -a -s "-screen 0 1600x900x24" "$BLENDER" --factory-startup "${ARGS[@]}" >"$LOG" 2>&1
code=$?
grep '^UI check\|^RESULT' "$LOG"
if grep -q 'Segmentation fault\|Aborted\|Writing: .*crash' "$LOG"; then
  echo "Blender crashed (log $LOG)"
  code=98
fi
[ "$code" -eq 0 ] && grep -q '^RESULT .*"ok": true' "$LOG" || { echo "FAILED (exit code $code, log $LOG)"; exit 1; }
echo "ok (log $LOG)"
