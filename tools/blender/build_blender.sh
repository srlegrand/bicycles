#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0
#
# Builds Blender 5.2.0 with Bicycles in place of intern/cycles (plan item 4):
#   tools/blender/build_blender.sh [--lite] [--configure-only] [WORK_DIR]
# (WORK_DIR defaults to ~/Software/blender-bicycles; about 25 GB.)
# Fetches Blender's v5.2.0 tag and its precompiled Linux libraries from
# projects.blender.org, applies Bicycles' changes to Cycles (the difference
# between Cycles' v5.2.0 tag, the fork's base, and src/ here) to intern/cycles,
# keeping Blender's own intern/cycles/blender, applies blender-5.2.0-bicycles.patch
# (the fur hook in Blender's Cycles sync and Bicycles' CMake namespace), and
# builds a CPU-only Blender into WORK_DIR/build/bin. Runs again after a failure:
# what is there is kept.
# --lite builds the Cycles kernel for this CPU only and leaves out Blender
# modules a fur render does not use (fluids, Freestyle, video, audio and the
# like), for a small test box; the full build is the default.
#
# This script and the patch are Apache 2.0, as Bicycles. The Blender they build
# is GPL: it is for in-house use, and whoever is given a binary of it is given
# its source too (this script, the patch and the Bicycles commit).
set -euo pipefail
LITE=0
CONFIGURE_ONLY=0
while [ $# -gt 0 ]; do
  case "$1" in
    --lite) LITE=1; shift ;;
    --configure-only) CONFIGURE_ONLY=1; shift ;;
    -*) echo "Unknown option $1. Usage: tools/blender/build_blender.sh [--lite] [--configure-only] [WORK_DIR]"; exit 1 ;;
    *) break ;;
  esac
done
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../.." && pwd)
WORK=${1:-$HOME/Software/blender-bicycles}
mkdir -p "$WORK"
WORK=$(cd "$WORK" && pwd)
SRC=$WORK/blender
BUILD=$WORK/build
BASE=3b97e190c5ff1a2ed2160d879ad5bf95bea7b8ba

for tool in git git-lfs cmake ninja; do
  command -v $tool >/dev/null || { echo "$tool is missing: install it (Ubuntu: apt install git git-lfs cmake ninja-build; Rocky: dnf install git git-lfs cmake ninja-build) and run again."; exit 1; }
done
CC=${CC:-}
CXX=${CXX:-}
if [ -z "$CXX" ]; then
  for v in 15 14; do
    if command -v g++-$v >/dev/null; then CC=gcc-$v; CXX=g++-$v; break; fi
  done
  if [ -z "$CXX" ] && command -v g++ >/dev/null && [ "$(g++ -dumpversion | cut -d. -f1)" -ge 14 ]; then CC=gcc; CXX=g++; fi
fi
[ -n "$CXX" ] || { echo "Blender 5.2.0 needs GCC 14 or newer: install g++-14 (Ubuntu 24.04: apt install g++-14; Rocky 9: dnf install gcc-toolset-14 and source /opt/rh/gcc-toolset-14/enable) and run again."; exit 1; }
FREE_GB=$(df -Pk "$WORK" | awk 'NR == 2 { print int($4 / 1048576) }')
[ -d "$BUILD" ] || [ "$FREE_GB" -ge 25 ] || { echo "$WORK has $FREE_GB GB free; the sources, libraries and build need about 25 GB."; exit 1; }

if [ ! -d "$SRC/.git" ]; then
  git clone --depth 1 --branch v5.2.0 https://projects.blender.org/blender/blender.git "$SRC" ||
    { echo "Could not fetch Blender's v5.2.0 tag from projects.blender.org."; exit 1; }
fi
# Blender's startup file and assets are in Git LFS: without them CMake stops.
git -C "$SRC" lfs pull
if [ ! -d "$SRC/lib/linux_x64/.git" ]; then
  GIT_LFS_SKIP_SMUDGE=1 git clone --depth 1 --branch v5.2.0 https://projects.blender.org/blender/lib-linux_x64.git "$SRC/lib/linux_x64" ||
    { echo "Could not fetch Blender's precompiled libraries (lib-linux_x64, tag v5.2.0) from projects.blender.org."; exit 1; }
fi
# The GPU compilers and runtimes are not needed: CPU only.
git -C "$SRC/lib/linux_x64" lfs pull --exclude='dpcpp/**,level-zero/**,hiprt/**'
# Blender's Embree is built with SYCL and links the SYCL runtime: those few
# libraries are needed, not the rest of the DPC++ compiler.
git -C "$SRC/lib/linux_x64" lfs pull --include='dpcpp/lib/libsycl.so*,dpcpp/lib/libur_*,dpcpp/lib/libpi_*'

STAMP=$SRC/.bicycles_applied
WANT=$(git -C "$REPO" rev-parse HEAD 2>/dev/null || echo unknown)-$(sha1sum "$HERE/blender-5.2.0-bicycles.patch" | cut -c1-12)
if [ "$(cat "$STAMP" 2>/dev/null)" != "$WANT" ]; then
  if [ ! -d "$WORK/cycles-5.2.0/.git" ]; then
    git clone -q --depth 1 --branch v5.2.0 https://github.com/blender/cycles.git "$WORK/cycles-5.2.0"
  fi
  [ "$(git -C "$WORK/cycles-5.2.0" rev-parse HEAD)" = $BASE ] || { echo "$WORK/cycles-5.2.0 is not Cycles' v5.2.0 tag ($BASE)."; exit 1; }
  # Start again from Blender's own intern/cycles.
  git -C "$SRC" checkout -q -- intern/cycles
  git -C "$SRC" clean -qfd -- intern/cycles
  (cd "$WORK/cycles-5.2.0" && diff -ruN src "$REPO/src" | sed -e 's|^--- src/|--- a/|' -e "s|^+++ $REPO/src/|+++ b/|" > "$WORK/bicycles_src.patch") || true
  (cd "$SRC/intern/cycles" && git apply -p1 "$WORK/bicycles_src.patch") ||
    { echo "Bicycles' changes to Cycles do not apply to Blender's intern/cycles."; exit 1; }
  (cd "$SRC" && git apply -p1 "$HERE/blender-5.2.0-bicycles.patch") ||
    { echo "tools/blender/blender-5.2.0-bicycles.patch does not apply to Blender 5.2.0."; exit 1; }
  echo "$WANT" > "$STAMP"
fi

OPTS=(
  -DCMAKE_BUILD_TYPE=Release -DCMAKE_C_COMPILER=$CC -DCMAKE_CXX_COMPILER=$CXX
  -DWITH_CYCLES=ON -DWITH_CYCLES_EMBREE=ON -DWITH_CYCLES_OSL=ON
  -DWITH_CYCLES_DEVICE_CUDA=OFF -DWITH_CYCLES_DEVICE_OPTIX=OFF -DWITH_CYCLES_DEVICE_HIP=OFF
  -DWITH_CYCLES_DEVICE_HIPRT=OFF -DWITH_CYCLES_DEVICE_ONEAPI=OFF -DWITH_CYCLES_DEVICE_METAL=OFF
  -DWITH_CYCLES_CUDA_BINARIES=OFF -DWITH_CYCLES_HIP_BINARIES=OFF -DWITH_CYCLES_ONEAPI_BINARIES=OFF
  -DWITH_CYCLES_HYDRA_RENDER_DELEGATE=OFF
  # No denoising of the output image, ever (Bicycles' fixed decision).
  -DWITH_OPENIMAGEDENOISE=OFF
  -DWITH_USD=ON -DWITH_TESTS=OFF -DWITH_INSTALL_PORTABLE=ON
)
if [ $LITE = 1 ]; then
  OPTS+=(
    -DWITH_CYCLES_NATIVE_ONLY=ON -DWITH_MOD_FLUID=OFF -DWITH_FREESTYLE=OFF -DWITH_FFMPEG=OFF
    -DWITH_AUDASPACE=OFF -DWITH_OPENAL=OFF -DWITH_SDL=OFF -DWITH_JACK=OFF -DWITH_PULSEAUDIO=OFF
    -DWITH_CODEC_SNDFILE=OFF -DWITH_ALEMBIC=OFF -DWITH_BULLET=OFF -DWITH_LIBMV=OFF
    -DWITH_HYDRA=OFF -DWITH_MATERIALX=OFF -DWITH_XR_OPENXR=OFF -DWITH_INPUT_NDOF=OFF
    -DWITH_QUADRIFLOW=OFF -DWITH_DRACO=OFF -DWITH_POTRACE=OFF -DWITH_HARU=OFF
    -DWITH_GHOST_WAYLAND=OFF -DWITH_VULKAN_BACKEND=OFF -DWITH_IO_FBX=OFF
  )
fi
cmake -S "$SRC" -B "$BUILD" -G Ninja "${OPTS[@]}"
[ $CONFIGURE_ONLY = 0 ] || { echo "Configured: $BUILD (build it with: ninja -C $BUILD install)"; exit 0; }
JOBS=${JOBS:-$(nproc)}
ninja -C "$BUILD" -j "$JOBS" install
# Embree 4.4.1 (Blender's) with Bicycles' patch (plan item 0), built against
# Blender's oneTBB without SYCL, in place of Blender's own libembree4: Embree's
# blocks can then move to the scratch disk when RAM runs short. Blender's
# precompiled SYCL part is left unused (CPU only).
if ! nm -D "$BUILD/bin/lib/libembree4.so.4" 2>/dev/null | grep -q rtcBicyclesSetHostAllocator; then
  TBB=$SRC/lib/linux_x64/tbb
  JOBS=$JOBS EMBREE_VERSION=4.4.1 EMBREE_CMAKE_ARGS="-DEMBREE_GEOMETRY_INSTANCE_ARRAY=ON -DCMAKE_PREFIX_PATH=$TBB -DTBB_ROOT=$TBB" \
    "$REPO/tools/bicycles/embree/build_embree.sh" "$WORK/embree" "$WORK/embree-4.4.1"
  cp -P "$WORK"/embree/lib*/libembree4.so* "$BUILD/bin/lib/"
fi
echo "Built: $BUILD/bin/blender"
