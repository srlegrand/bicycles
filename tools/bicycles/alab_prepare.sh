#!/usr/bin/env bash
# Downloads the ALab members the fur tests need and exports them:
#   tools/bicycles/alab_prepare.sh [ALAB_DIR]     (default ~/Software/alab)
# Writes ALAB_DIR/stoat_1030_from_1024.balb (bicycles_alabtest: frame 1030, fur bound at 1024) and
# ALAB_DIR/stoat_1024.bfur (the groom alone, for ./gaffer.sh). About 8 GB of ALab members, 1.5 GB of
# exports. Needs python3 with usd-core, numpy, scipy and opencv-python, and oiiotool.
# ALab: Netflix Animation Studios ALab Copyright 2025 Netflix, Inc. All rights reserved.
# ASWF Asset License (https://dpel.aswf.io/alab/alab-license). The data stays outside this repository.
set -euo pipefail
TOOLS=$(cd "$(dirname "$0")" && pwd)
ALAB_DIR=${1:-${ALAB_DIR:-$HOME/Software/alab}}
mkdir -p "$ALAB_DIR"
ALAB_DIR=$(cd "$ALAB_DIR" && pwd)

command -v python3 >/dev/null || { echo "python3 is missing: install it and run again."; exit 1; }
command -v oiiotool >/dev/null || { echo "oiiotool is missing: install openimageio-tools (Ubuntu) or OpenImageIO-utils (Rocky) and run again."; exit 1; }
if ! python3 -c "import pxr, numpy, scipy, cv2" 2>/dev/null; then
  echo "python3 lacks usd-core, numpy, scipy or opencv-python. Install them with:"
  echo "  python3 -m pip install --user usd-core numpy scipy opencv-python"
  exit 1
fi
FREE_GB=$(df -Pk "$ALAB_DIR" | awk 'NR == 2 { print int($4 / 1048576) }')
if [ "$FREE_GB" -lt 11 ]; then
  echo "$ALAB_DIR has $FREE_GB GB free; the ALab members and exports need about 11 GB."
  exit 1
fi

P=https://dpel-assets.aswf.io/usd-alab/alab-procedurals.v2.2.0.zip
T=https://dpel-assets.aswf.io/usd-alab/alab-techvars.v2.2.0.zip
X=https://dpel-assets.aswf.io/usd-alab/alab-textures.v2.2.0.zip
TEX_DIR=texture_pack/fragment/look/surfacing/stoat_body01/render_high/texture/look_surfacing_stoat_body01_render_high_texture
GEO=techvar_assets/fragment/geocache/animbase/stoat/render_high/cache/mk020_0281_geocache_animbase_stoat_render_high_cache/cache.usda
CAM=techvar_assets/fragment/cameracache/animbase/camera01/base/cache/mk020_0281_cameracache_animbase_camera01_base_cache.usd
UVS=techvar_assets/fragment/geo/modelling/stoat_body01/render_high/mesh/geo_modelling_stoat_body01_render_high_mesh.usd

# Members already there with the right size are skipped, so this can run again after a failure.
python3 -I "$TOOLS/alab_zip.py" get "$T" "$ALAB_DIR" \
  'techvar_assets/fragment/geocache/animbase/stoat/render_high/*' \
  'techvar_assets/fragment/cameracache/animbase/camera01/base/cache/*' \
  'techvar_assets/fragment/geo/modelling/stoat_body01/render_high/mesh/*'
python3 -I "$TOOLS/alab_zip.py" get "$P" "$ALAB_DIR" baked_procedurals/clip.usd baked_procedurals/clip.manifest.usd \
  baked_procedurals/clip.topology.usd baked_procedurals/stoat.usd baked_procedurals/stoat_body.usda \
  baked_procedurals/payload/stoat_body_main.1024.usd
python3 -I "$TOOLS/alab_zip.py" get "$X" "$ALAB_DIR" "$TEX_DIR/stoat_body01_surfaceColor.*.exr"

cd "$ALAB_DIR"
if [ ! -f stoat_1024.bfur ] || [ ! -f stoat_1030_from_1024.balb ]; then
  python3 -I "$TOOLS/alab_export.py" --frame 1030 --bind-frame 1024 \
    --fur baked_procedurals/clip.usd baked_procedurals/stoat.usd \
    --geo "$GEO" --camera "$CAM" --uvs "$UVS" --texture "$ALAB_DIR/$TEX_DIR/stoat_body01_surfaceColor.<UDIM>.exr" \
    --output stoat_1030_from_1024.balb.part --groom-output stoat_1024.bfur.part
  mv stoat_1030_from_1024.balb.part stoat_1030_from_1024.balb
  mv stoat_1024.bfur.part stoat_1024.bfur
fi
echo "ALab test data ready in $ALAB_DIR"
