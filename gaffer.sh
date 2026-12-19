#!/usr/bin/env bash
# Opens Gaffer 1.7.7.0 with GafferBicycles and the ALab fur test script, ready to render.
#   ./gaffer.sh            open the Gaffer UI (the Viewer shows the Catalogue; start InteractiveRender or
#                          execute Render to render the stoat's fur with Bicycles)
#   ./gaffer.sh --start    the same, with the interactive render started
#   ./gaffer.sh --render   render in batch to build/gaffer-out/alab_fur.exr, no UI
#   ./gaffer.sh --test     run the GafferBicycles tests (gaffer test GafferBicyclesTest)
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
for a in "$@"; do
  case "$a" in
    --start) MODE=gui; export BICYCLES_GAFFER_START=1 ;;
    --render) MODE=render ;;
    --test) MODE=test ;;
    --lightgroups) EXTRA+=(--lightgroups) ;;
    --aovs) EXTRA+=(--aovs) ;;
    --cryptomatte) EXTRA+=(--cryptomatte) ;;
    --shadow-catcher) EXTRA+=(--shadow-catcher) ;;
    --instance) EXTRA+=(--instance) ;;
    --instance-unseen) EXTRA+=(--instance-unseen) ;;
    --instance-fur-unseen) EXTRA+=(--instance-fur-unseen) ;;
    --skin-texture) EXTRA+=(--skin-texture) ;;
    --tint) EXTRA+=(--tint) ;;
    --fur-tint) EXTRA+=(--fur-tint) ;;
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

export GAFFER_STARTUP_PATHS="$PWD/tools/bicycles/gaffer_startup${GAFFER_STARTUP_PATHS:+:$GAFFER_STARTUP_PATHS}"
exec "$GAFFER_ROOT/bin/gaffer" gui "$SCRIPT"
