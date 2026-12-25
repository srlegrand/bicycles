#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0
#
# Builds Embree 4.4.0 (Apache 2.0, the version Blender 5.2.0 and Gaffer 1.7.7.0
# ship) with Bicycles' patch, into PREFIX:
#   tools/bicycles/embree/build_embree.sh PREFIX [SOURCE_DIR]
# EMBREE_VERSION picks another 4.4 release (the custom Blender build takes
# 4.4.1, the one Blender 5.2.0's precompiled libraries carry; the patch applies
# to both). EMBREE_CMAKE_ARGS adds CMake arguments (GafferBicycles builds it against
# Gaffer's oneTBB with -DCMAKE_PREFIX_PATH=$GAFFER_ROOT and Gaffer's geometry
# types, so it can stand in for the Embree 4.4.0 Gaffer ships).
# The patch (embree-4.4.0-bicycles.patch, Apache 2.0 like Embree) adds
# rtcBicyclesSetHostAllocator: a host may hand Embree file-backed memory on a
# scratch disk when RAM runs short (plan item 0), instead of refusing the
# allocation. Unset, Embree behaves as stock. Bicycles finds the function at run
# time, so it still runs against a stock Embree, without moving Embree's memory
# to disk.
set -euo pipefail
P=$1; S=${2:-/tmp/embree-bicycles-src}
HERE=$(cd "$(dirname "$0")" && pwd)
J=${JOBS:-$(nproc)}
if [ ! -d "$S/.git" ]; then
  git clone -q --depth 1 --branch v${EMBREE_VERSION:-4.4.0} https://github.com/RenderKit/embree.git "$S"
fi
if ! git -C "$S" apply --reverse --check "$HERE/embree-4.4.0-bicycles.patch" 2>/dev/null; then
  git -C "$S" apply "$HERE/embree-4.4.0-bicycles.patch"
fi
# Cycles' needs (ray masks, filter functions, no backface culling, oneTBB
# tasking), the CPU kinds of the farm (SSE2, SSE4.2, AVX, AVX2, AVX-512; Embree needs AVX for its 8-wide BVH), no ISPC,
# no tutorials or tests.
cmake -G Ninja -S "$S" -B "$S/b" -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX="$P" \
  -DEMBREE_ISPC_SUPPORT=OFF -DEMBREE_TUTORIALS=OFF -DEMBREE_TESTING_INSTALL_TESTS=OFF \
  -DEMBREE_RAY_MASK=ON -DEMBREE_FILTER_FUNCTION=ON -DEMBREE_BACKFACE_CULLING=OFF \
  -DEMBREE_TASKING_SYSTEM=TBB -DEMBREE_MAX_ISA=NONE -DEMBREE_ISA_SSE2=ON -DEMBREE_ISA_SSE42=ON \
  -DEMBREE_ISA_AVX=ON -DEMBREE_ISA_AVX2=ON -DEMBREE_ISA_AVX512=${EMBREE_ISA_AVX512:-ON} \
  -DEMBREE_GEOMETRY_USER=OFF -DEMBREE_GEOMETRY_INSTANCE_ARRAY=OFF -DEMBREE_SYCL_SUPPORT=OFF \
  ${EMBREE_CMAKE_ARGS:-} >/dev/null
cmake --build "$S/b" -j"$J"
cmake --install "$S/b" >/dev/null
nm -D "$P"/lib*/libembree4.so | grep rtcBicyclesSetHostAllocator > /dev/null
echo "Embree ${EMBREE_VERSION:-4.4.0} with Bicycles' patch in $P"
