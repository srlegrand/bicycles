#!/usr/bin/env bash
# Opens Gaffer 1.7.7.0 with GafferBicycles and the ALab fur test script, ready to render.
#   ./gaffer.sh            open the Gaffer UI (the Viewer shows the Catalogue; start InteractiveRender or
#                          execute Render to render the stoat's fur with Bicycles)
#   ./gaffer.sh --start    the same, with the interactive render started
#   ./gaffer.sh --render   render in batch to build/gaffer-out/alab_fur.exr, no UI
#   ./gaffer.sh --test     run the GafferBicycles tests (gaffer test GafferBicyclesTest)
#   ./gaffer.sh --test-move  no UI: render the stoat interactively, move it (MOVE_BY skin widths, 0.3 unless
#                          set) and time the moved stoat showing, its fur moved in place, against the same move
#                          with the fur made again; pictures in build/gaffer-out/move. Under a memory cap
#                          that gives the fur linear curves (BICYCLES_MEMORY_CAP_GB) each move makes the fur
#                          again, its chunks chosen again where the stoat went, and the test expects that
#   ./gaffer.sh --test-shader  no UI: render the stoat interactively, grade the fur's colour and change the
#                          skin's, and time each edit showing with the fur kept (its chunks take the new shader
#                          in place) against the fur grade with the fur made again; pictures in
#                          build/gaffer-out/shader
#   ./gaffer.sh --test-ui  drive Gaffer's UI on the stoat (under Xvfb when xvfb-run is installed, else on this
#                          display): start, pause, move and stop the interactive render while the fur is being
#                          made, render to the fur, point the fur at another mesh and back, and check the UI
#                          never stops answering and Bicycles' warning shows in the InteractiveRender's
#                          messages; screenshots and a log in build/gaffer-out/ui
#   --lightgroups          also put the key light and the sky in light groups key and sky, and with
#                          --render write their light group passes (alab_fur_key.exr, alab_fur_sky.exr)
#   --cryptomatte          also render Cryptomatte Object, Material and Asset, with --render into
#                          alab_fur_cryptomatte_object.exr and so on; in the UI they reach the Catalogue
#                          with their manifests, and a Cryptomatte node after it picks the fur (/fur)
#   --aovs                 also have the fur write shader AOVs strand_color and intercept (Hair Info),
#                          with --render into alab_fur_strand_color.exr and alab_fur_intercept.exr; sets
#                          the shading system to SVM (Cycles 5.2 renders AOVs in SVM only)
#   --shadow-catcher       also put a shadow catcher ground under the stoat on a transparent film: the image
#                          holds the stoat and the shadows its fur and skin cast, in colour and alpha
#   --herd                 plan item 5: five stoats side by side, each reading the stoat's animation HERD_STEP
#                          frames (7 unless set) after the one before it through a TimeWarp, so each deforms
#                          differently and has fur keys of its own, all from the one groom Bicycles reads and
#                          binds once (HERD=N for 1 to 8 stoats; HERD_STEP=0 puts them at the same frame, where
#                          they share one fur)
#   --instance             also render a second stoat beside the first: the stoat's meshes and its fur
#                          copied by a Duplicate node, the fur's skin given relative to the fur ("../GEO/
#                          body_M_geo"), so the copy's fur binds to the copy's skin; the two share one fur
#   --instance-unseen      with --instance: the copy hidden from camera rays (CyclesAttributes on the copy's
#                          parts), so only its light and shadows show; its fur, inheriting that from the copy
#                          as its skin does, still shares the first stoat's fur
#   --instance-fur-unseen  with --instance: the copy's fur alone hidden from camera rays (CyclesAttributes
#                          on the copy's fur location), so the copy shows bald while its fur casts shadows;
#                          the two still share one fur, each placement taking its own fur's visibility
#   --tint                 with --instance: each stoat tinted through a custom attribute user:tint on its
#                          body (warm on the first, cool on the copy), which the fur's shader multiplies the
#                          groom's strand_color by (an Attribute shader reading user:tint); the copies still
#                          share one fur, each fur taking its own stoat's tint
#   --fur-tint             with --instance: each stoat's fur location tinted through a custom attribute
#                          user:tint of its own (golden on the first, silver blue on the copy), the skins
#                          untouched; the copies still share one fur, each placement taking its own fur's tint
#   --skin-texture         shade the skin with its ALab surface colour textures (tiled, MIP-mapped OpenEXR
#                          UDIMs, which Cycles reads tile by tile through its texture cache) on the
#                          modelling mesh's UVs, instead of mid grey
#   --move                 also put a Transform node MoveStoat on the stoat's meshes (world space, the camera
#                          aimed where the stoat was): move the stoat with it while the interactive render
#                          runs and the fur follows its skin in place, its keys and BVHs kept, without being
#                          made again (the Catalogue image's bicycles:fur:/fur:made stays 1; edits to the fur's or the
#                          skin's shader leave it too); MOVE_BY=F moves
#                          it F times the skin's width to the right from the start
# Needs: ./build.sh --gaffer (Gaffer and GafferBicycles), tools/bicycles/alab_prepare.sh (ALab data).
# Overrides: GAFFER_ROOT (Gaffer install), GAFFER_BICYCLES (built extension), ALAB_DIR (ALab data),
# SAMPLES, WIDTH, FRAME, SKIN_POLYGONS=1 (render the skin as its polygon cage instead of subdivided),
# SHADING_SYSTEM=OSL or SVM (Gaffer's default, OSL, when unset), STRAND_STEP=N (every Nth strand of the fur),
# STRANDS_PER_CHUNK=N (the fur's strandsPerChunk, 1000 or more; Bicycles' default is 1,000,000).
set -euo pipefail
cd "$(dirname "$0")"
. tools/bicycles/gaffer.env

MODE=gui
EXTRA=()
MOVE=0
for a in "$@"; do
  case "$a" in
    --start) MODE=gui; export BICYCLES_GAFFER_START=1 ;;
    --render) MODE=render ;;
    --test) MODE=test ;;
    --test-move) MODE=testmove ;;
    --test-shader) MODE=testshader ;;
    --test-ui) MODE=testui ;;
    --lightgroups) EXTRA+=(--lightgroups) ;;
    --aovs) EXTRA+=(--aovs) ;;
    --cryptomatte) EXTRA+=(--cryptomatte) ;;
    --shadow-catcher) EXTRA+=(--shadow-catcher) ;;
    --herd) EXTRA+=(--herd "${HERD:-5}" --herd-step "${HERD_STEP:-7}") ;;
    --instance) EXTRA+=(--instance) ;;
    --instance-unseen) EXTRA+=(--instance-unseen) ;;
    --instance-fur-unseen) EXTRA+=(--instance-fur-unseen) ;;
    --skin-texture) EXTRA+=(--skin-texture) ;;
    --tint) EXTRA+=(--tint) ;;
    --fur-tint) EXTRA+=(--fur-tint) ;;
    --move) MOVE=1 ;;
    \#*) break ;;
    *) echo "unknown option $a (see the top of gaffer.sh)"; exit 1 ;;
  esac
done

GAFFER_ROOT=${GAFFER_ROOT:-$PWD/build/gaffer/gaffer-$GAFFER_VERSION-linux}
GAFFER_BICYCLES=${GAFFER_BICYCLES:-$PWD/build/gafferBicycles}
ALAB_DIR=${ALAB_DIR:-$HOME/Software/alab}

if [ ! -x "$GAFFER_ROOT/bin/gaffer" ]; then
  echo "Gaffer $GAFFER_VERSION is missing (looked in $GAFFER_ROOT)."
  echo "Run ./build.sh --gaffer, which downloads it and builds GafferBicycles, or set GAFFER_ROOT."
  exit 1
fi
if [ ! -f "$GAFFER_BICYCLES/lib/libGafferBicycles.so" ]; then
  echo "GafferBicycles is not built (looked in $GAFFER_BICYCLES). Run ./build.sh --gaffer."
  exit 1
fi

export GAFFER_EXTENSION_PATHS="$GAFFER_BICYCLES${GAFFER_EXTENSION_PATHS:+:$GAFFER_EXTENSION_PATHS}"
# Plan item 0: Embree 4.4.0 with Bicycles' patch (./build.sh --gaffer builds it against Gaffer's oneTBB into
# build/gafferBicycles/embree) stands in for the Embree 4.4.0 Gaffer ships, so Embree's own memory can go to
# the scratch disk when RAM runs short. Gaffer's launcher leaves a library path that already names its lib
# folder as it is, so this one comes first; Gaffer's own Cycles runs on it unchanged.
if [ -f "$GAFFER_BICYCLES/embree/lib/libembree4.so.4" ]; then
  export LD_LIBRARY_PATH="$GAFFER_BICYCLES/embree/lib:$GAFFER_ROOT/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
fi
# The ALab groom is a test-only .bfur file (alab_export.py --groom-output).
export BICYCLES_TEST_GROOMS=1

if [ "$MODE" = test ]; then
  exec "$GAFFER_ROOT/bin/gaffer" test GafferBicyclesTest
fi

GROOM="$ALAB_DIR/stoat_1024.bfur"
if [ ! -f "$GROOM" ] || [ ! -d "$ALAB_DIR/techvar_assets" ]; then
  echo "The ALab data is missing (looked in $ALAB_DIR)."
  echo "Run tools/bicycles/alab_prepare.sh, which downloads the ALab members the test needs (about 8 GB)"
  echo "into $ALAB_DIR and exports the groom, or set ALAB_DIR to where you have it."
  exit 1
fi

# STRAND_STEP=N renders every Nth strand, from a thinned copy of the groom kept next to it in ALAB_DIR
# (tools/bicycles/bfur_thin.py): for quick looks on a small machine.
STEP=${STRAND_STEP:-1}
case "$STEP" in
  ''|*[!0-9]*) echo "STRAND_STEP must be a whole number from 1 to 1000, not $STEP."; exit 1 ;;
esac
if [ "$STEP" -lt 1 ] || [ "$STEP" -gt 1000 ]; then
  echo "STRAND_STEP must be a whole number from 1 to 1000, not $STEP."
  exit 1
fi
if [ "$STEP" -gt 1 ]; then
  THIN="$ALAB_DIR/stoat_1024_step$STEP.bfur"
  if [ ! -f "$THIN" ] || [ "$GROOM" -nt "$THIN" ]; then
    python3 -I tools/bicycles/bfur_thin.py "$GROOM" "$THIN" "$STEP" || exit 1
  fi
  GROOM=$THIN
fi

CHUNK=${STRANDS_PER_CHUNK:-}
case "$CHUNK" in
  '') ;;
  *[!0-9]*) echo "STRANDS_PER_CHUNK must be a whole number from 1000 to 100000000, not $CHUNK."; exit 1 ;;
  *) if [ "${#CHUNK}" -gt 9 ] || [ "$CHUNK" -lt 1000 ] || [ "$CHUNK" -gt 100000000 ]; then
       echo "STRANDS_PER_CHUNK must be a whole number from 1000 to 100000000, not $CHUNK."; exit 1
     fi ;;
esac

MOVE_BY=${MOVE_BY:-}
if [ -n "$MOVE_BY" ]; then
  MOVE=1
  if ! python3 -c 'import sys; v = float(sys.argv[1]); sys.exit(0 if -10 <= v <= 10 else 1)' "$MOVE_BY" 2>/dev/null; then
    echo "MOVE_BY must be a number from -10 to 10 (skin widths), not $MOVE_BY."; exit 1
  fi
fi
if [ "$MODE" = testmove ] || [ "$MODE" = testui ]; then
  # The script's stoat where it was; gaffer_move_test.py moves it MOVE_BY.
  EXTRA+=(--move 0)
elif [ "$MOVE" = 1 ]; then
  EXTRA+=(--move "${MOVE_BY:-0}")
fi

OUT=$PWD/build/gaffer-out
mkdir -p "$OUT"
SCRIPT="$OUT/alab_fur.gfr"
"$GAFFER_ROOT/bin/gaffer" env python "$PWD/tools/bicycles/gaffer_alab.py" --alab "$ALAB_DIR" --groom "$GROOM" \
  --output "$SCRIPT" --image "$OUT/alab_fur.exr" --frame "${FRAME:-1030}" --width "${WIDTH:-1280}" \
  --samples "${SAMPLES:-32}" ${SKIN_POLYGONS:+--skin-polygons} ${SHADING_SYSTEM:+--shading-system "$SHADING_SYSTEM"} ${CHUNK:+--strands-per-chunk "$CHUNK"} \
  ${EXTRA[@]+"${EXTRA[@]}"}

if [ "$MODE" = render ]; then
  "$GAFFER_ROOT/bin/gaffer" execute -script "$SCRIPT" -nodes Render
  echo "Rendered $OUT/alab_fur.exr"
  for f in "$OUT"/alab_fur_key.exr "$OUT"/alab_fur_sky.exr "$OUT"/alab_fur_strand_color.exr "$OUT"/alab_fur_intercept.exr \
    "$OUT"/alab_fur_cryptomatte_object.exr "$OUT"/alab_fur_cryptomatte_material.exr "$OUT"/alab_fur_cryptomatte_asset.exr; do
    if [ -f "$f" ] && [ "$f" -nt "$SCRIPT" ]; then echo "Rendered $f"; fi
  done
  # What the render took to fit its memory budget, and the fur it rendered.
  "$GAFFER_ROOT/bin/gaffer" env oiiotool --info -v "$OUT/alab_fur.exr" 2>/dev/null | grep -E '^ *bicycles:' || true
  exit 0
fi

if [ "$MODE" = testshader ]; then
  exec "$GAFFER_ROOT/bin/gaffer" env python "$PWD/tools/bicycles/gaffer_shader_test.py" "$SCRIPT" "$OUT/shader"
fi

if [ "$MODE" = testmove ]; then
  exec "$GAFFER_ROOT/bin/gaffer" env python "$PWD/tools/bicycles/gaffer_move_test.py" "$SCRIPT" "$OUT/move" "${MOVE_BY:-0.3}"
fi

export GAFFER_STARTUP_PATHS="$PWD/tools/bicycles/gaffer_startup${GAFFER_STARTUP_PATHS:+:$GAFFER_STARTUP_PATHS}"

if [ "$MODE" = testui ]; then
  export GAFFER_STARTUP_PATHS="$PWD/tools/bicycles/gaffer_ui_test:$GAFFER_STARTUP_PATHS"
  export BICYCLES_UI_TEST_OUT="$OUT/ui"
  rm -rf "$BICYCLES_UI_TEST_OUT" && mkdir -p "$BICYCLES_UI_TEST_OUT"
  command -v import >/dev/null || { echo "The UI test takes its screenshots with ImageMagick's import: install imagemagick and run again."; exit 1; }
  if command -v xvfb-run >/dev/null; then
    RUN=(xvfb-run -a -s "-screen 0 1920x1080x24")
  elif [ -n "${DISPLAY:-}" ]; then
    echo "xvfb-run is not installed: the UI test runs on this display ($DISPLAY); leave it alone until it is done."
    RUN=()
  else
    echo "The UI test needs a display: install xvfb (it then runs headless) or run it from a desktop session."
    exit 1
  fi
  set +e
  timeout 3600 ${RUN[@]+"${RUN[@]}"} "$GAFFER_ROOT/bin/gaffer" gui "$SCRIPT"
  CODE=$?
  set -e
  if [ "$CODE" = 124 ]; then
    echo "The UI test did not finish within an hour (Gaffer hung?): see $BICYCLES_UI_TEST_OUT/ui_test.log"
    exit 1
  fi
  echo "UI test log and screenshots in $BICYCLES_UI_TEST_OUT"
  tail -n 1 "$BICYCLES_UI_TEST_OUT/ui_test.log" 2>/dev/null || true
  exit "$CODE"
fi

exec "$GAFFER_ROOT/bin/gaffer" gui "$SCRIPT"
