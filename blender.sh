#!/usr/bin/env bash
# Opens Blender 5.2.0 with Bicycles and the ALab stoat fur scene (frame 1030, fur bound
# at 1024, motion blur), ready to render (F12): the custom Blender build of plan item 4
# (tools/blender/build_blender.sh: Bicycles in place of Blender's Cycles) when it is
# there, else stock Blender 5.2.0 with the Bicycles addon from blender/:
#   ./blender.sh [--render OUT.png] [--zoom Z] [--samples N] [--width N] [--percentage N] [--strand-step N]
#                [--border MIN_X MAX_X MIN_Y MAX_Y [--crop]] [--tile-size N] [--fur-shader principled|hair] [--fur-grade]
#                [--passes] [--cryptomatte] [--lightgroups] [--aovs] [--shadow-catcher] [--fast-gi] [--clay]
#                [--instance [--instance-unseen] [--tint [--fur-tint]]] [--fur-no-shadow]
#                [--motion-steps N] [--chunk N] [--light-paths PRESET] [--viewport]
#   --render OUT.exr writes a multilayer EXR; with --passes it holds every render pass and Bicycles' metadata,
#   with --cryptomatte the Cryptomatte Object, Material and Asset passes and their manifests.
#   --lightgroups puts the key sun and the sky in light groups (passes Combined_key, Combined_sky);
#   --aovs writes the fur's strand colour and Hair Info Intercept into shader AOVs.
#   --shadow-catcher puts a shadow catcher ground under the stoat on a transparent film (with an .exr, also
#   the Shadow Catcher pass).
#   --fast-gi turns on Light Paths > Fast GI Approximation and warms the key sun (Temperature, Exposure).
#   --clay renders the stoat and its fur in a grey clay material (View Layer > Override > Material Override).
#   --chunk N puts N strands in each chunk of the Fur object (default 500,000): chunks under 64 MB of keys go through
#              Blender's allocator (TBB's), larger ones are memory mappings of their own.
#   --instance renders a second stoat beside the first, a collection instance of its meshes and Fur object, which
#              shares the first stoat's meshes and fur (made once, placed twice). --instance-unseen hides the
#              second stoat from camera rays: only its shadows show, and its fur still shares the first's.
#              --tint tints each stoat's fur through an Instancer attribute 'tint' (warm on the first stoat's body,
#              cool on the second stoat's instancer), the two still sharing one fur.
#              --fur-tint with --tint gives the Fur object a tint of its own (pale green), which the first stoat's fur
#              takes instead of its body's; the second stoat's fur keeps its instancer's, the two still sharing one fur.
#   --fur-no-shadow turns the Fur object's own Ray Visibility > Shadow off: the fur casts no shadow, the skin still
#              does. With --instance --instance-unseen the instancers differ as well and the stoats still share
#              one fur, the Fur object's settings given to it per placement.
#   --light-paths PRESET applies one of Render > Light Paths' presets as its menu does: "Direct Light",
#              "Limited Global Illumination", "Fast Global Illumination", "Full Global Illumination" or "Default".
#   --viewport opens with the 3D viewport in Rendered shading through the camera: Bicycles renders the viewport,
#              fur included, keeping its scene while the view moves (no motion blur there, as in Cycles' viewport).
#   ./blender.sh --test [OUT_DIR]     runs the Blender addon tests (blender/tests/run_tests.sh)
#   ./blender.sh --test-viewport [OUT_DIR]   tries the Rendered viewport in Blender's UI under Xvfb
#              (blender/tests/viewport_ui.sh: the test sphere, then the ALab stoat)
# --render renders without the UI and quits; the other options go to blender/alab_scene.py.
# ALab data: ALAB_DIR, default ~/Software/alab, filled by tools/bicycles/alab_prepare.sh.
# Custom Blender: BICYCLES_BLENDER, ~/Software/blender-bicycles/build/bin/blender (build_blender.sh's default)
# or build/blender-bicycles/build/bin/blender; --stock uses stock Blender with the addon even when it is there.
# Stock Blender: BLENDER, build/blender-5.2.0-linux-x64 (./build.sh --blender), ~/Software/blender-5.2.0-linux-x64
# or blender on the PATH. --test and --test-viewport run the addon's tests in stock Blender.
set -uo pipefail
ROOT=$(cd "$(dirname "$0")" && pwd)
. "$ROOT/tools/bicycles/blender_env.sh"
ALAB_DIR=${ALAB_DIR:-$HOME/Software/alab}

CUSTOM=0
if [ "${1:-}" = --stock ]; then
  shift
elif [ "${1:-}" != --test ] && [ "${1:-}" != --test-viewport ] && find_custom_blender "$ROOT"; then
  CUSTOM=1
fi
if [ $CUSTOM = 0 ] && ! find_blender "$ROOT"; then
  echo "Error: $(blender_missing_message)"
  echo "Or build the custom Blender with Bicycles in place of Cycles: tools/blender/build_blender.sh"
  exit 1
fi
if [ $CUSTOM = 0 ] && ! ls "$ROOT"/blender/bicycles/lib/_bicycles.cpython-313*.so >/dev/null 2>&1; then
  echo "Error: the Bicycles module is not built. Run ./build.sh, which builds it into blender/bicycles/lib."
  exit 1
fi
if [ "${1:-}" = --test ]; then
  exec "$ROOT/blender/tests/run_tests.sh" "$BLENDER" "${2:-$ROOT/build/linux/out/blendertest}"
fi
if [ "${1:-}" = --test-viewport ]; then
  OUT=${2:-$ROOT/build/linux/out/viewport_ui}
  "$ROOT/blender/tests/viewport_ui.sh" "$BLENDER" "$OUT/sphere" sphere || exit 1
  if [ -f "$ALAB_DIR/stoat_1030_from_1024.balb" ]; then
    exec "$ROOT/blender/tests/viewport_ui.sh" "$BLENDER" "$OUT/alab" alab "$ALAB_DIR"
  fi
  echo "ALab data not found in $ALAB_DIR: the ALab viewport was not tried (tools/bicycles/alab_prepare.sh gets it)."
  exit 0
fi

GROOM=$ALAB_DIR/stoat_1030_from_1024.balb
NEEDED=(
  "$GROOM"
  "$ALAB_DIR/techvar_assets/fragment/geocache/animbase/stoat/render_high/cache/mk020_0281_geocache_animbase_stoat_render_high_cache/cache.usda"
  "$ALAB_DIR/techvar_assets/fragment/cameracache/animbase/camera01/base/cache/mk020_0281_cameracache_animbase_camera01_base_cache.usd"
)
for f in "${NEEDED[@]}"; do
  if [ ! -f "$f" ]; then
    echo "Error: ALab data missing: $f"
    echo "Get it (about 8 GB, once) with: $ROOT/tools/bicycles/alab_prepare.sh $ALAB_DIR"
    echo "or set ALAB_DIR to the folder alab_prepare.sh filled."
    exit 1
  fi
done

BACKGROUND=()
for a in "$@"; do
  [ "$a" = --render ] && BACKGROUND=(-b)
done
EXTRA=()
if [ $CUSTOM = 1 ]; then
  echo "Custom Blender build (Bicycles in place of Cycles): $BLENDER"
  EXTRA=(--custom-blender)
fi
exec "$BLENDER" "${BACKGROUND[@]}" --factory-startup --python "$ROOT/blender/alab_scene.py" -- \
  --alab "$ALAB_DIR" --groom "$GROOM" --frame 1030 "${EXTRA[@]}" "$@"
