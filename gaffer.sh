#!/usr/bin/env bash
# Opens Gaffer 1.7.7.0 with GafferBicycles and the ALab fur test script, ready to render.
#   ./gaffer.sh            open the Gaffer UI (the Viewer shows the Catalogue; start InteractiveRender or
#                          execute Render to render the stoat's fur with Bicycles)
#   ./gaffer.sh --start    the same, with the interactive render started
#   ./gaffer.sh --render   render in batch to build/gaffer-out/alab_fur.exr, no UI
#   ./gaffer.sh --test     run the GafferBicycles tests (gaffer test GafferBicyclesTest)
# Needs: ./build.sh --gaffer (Gaffer and GafferBicycles), tools/bicycles/alab_prepare.sh (ALab data).
# Overrides: GAFFER_ROOT (Gaffer install), GAFFER_BICYCLES (built extension), ALAB_DIR (ALab data),
# SAMPLES, WIDTH, FRAME, SKIN_POLYGONS=1 (render the skin as its polygon cage instead of subdivided),
# SHADING_SYSTEM=OSL or SVM (Gaffer's default, OSL, when unset).
set -euo pipefail
cd "$(dirname "$0")"
. tools/bicycles/gaffer.env

MODE=gui
for a in "$@"; do
  case "$a" in
    --start) MODE=gui; export BICYCLES_GAFFER_START=1 ;;
    --render) MODE=render ;;
    --test) MODE=test ;;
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

OUT=$PWD/build/gaffer-out
mkdir -p "$OUT"
SCRIPT="$OUT/alab_fur.gfr"
"$GAFFER_ROOT/bin/gaffer" env python "$PWD/tools/bicycles/gaffer_alab.py" --alab "$ALAB_DIR" --groom "$GROOM" \
  --output "$SCRIPT" --image "$OUT/alab_fur.exr" --frame "${FRAME:-1030}" --width "${WIDTH:-1280}" \
  --samples "${SAMPLES:-32}" ${SKIN_POLYGONS:+--skin-polygons} ${SHADING_SYSTEM:+--shading-system "$SHADING_SYSTEM"}

if [ "$MODE" = render ]; then
  "$GAFFER_ROOT/bin/gaffer" execute -script "$SCRIPT" -nodes Render
  echo "Rendered $OUT/alab_fur.exr"
  # What the render took to fit its memory budget, and the fur it rendered.
  "$GAFFER_ROOT/bin/gaffer" env oiiotool --info -v "$OUT/alab_fur.exr" 2>/dev/null | grep -E '^ *bicycles:' || true
  exit 0
fi

export GAFFER_STARTUP_PATHS="$PWD/tools/bicycles/gaffer_startup${GAFFER_STARTUP_PATHS:+:$GAFFER_STARTUP_PATHS}"
exec "$GAFFER_ROOT/bin/gaffer" gui "$SCRIPT"
