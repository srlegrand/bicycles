#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0
#
# Builds unmodified Cycles 5.2.0 (blender/cycles at tag v5.2.0, commit
# 3b97e190c5, the commit Bicycles forked from) beside Bicycles, with the same
# CMake flags as build.sh's build/linux and the same Embree, plus one test
# program of Bicycles' own, stock_alabtest, added as an app of that tree
# (plan item 1, the head-to-head). Nothing in Cycles itself is changed.
#   tools/bicycles/headtohead/build_stock.sh SOURCE_DIR BUILD_DIR [CMAKE_PREFIX_PATH]
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
S=${1:?source dir}; B=${2:?build dir}; PREFIX=${3:-/opt/blibs;/opt/ocio}
EMBREE=${EMBREE_ROOT_DIR:-/opt/embree-bicycles}
if [ ! -d "$S/.git" ]; then
  git clone -q --depth 1 --branch v5.2.0 https://github.com/blender/cycles.git "$S"
fi
[ "$(git -C "$S" rev-parse HEAD)" = 3b97e190c5ff1a2ed2160d879ad5bf95bea7b8ba ] || {
  echo "$S is not Cycles 5.2.0 (3b97e190c5)"; exit 1; }
# The test program, outside Cycles' own sources: its own folder, added to the
# build by a CMake file of its own.
mkdir -p "$S/bicycles_headtohead"
cp "$HERE/stock_alabtest.cpp" "$S/bicycles_headtohead/"
cat > "$S/bicycles_headtohead/CMakeLists.txt" <<'CM'
# Bicycles' head-to-head test program (plan item 1), not part of Cycles.
# Cycles' own definitions and include paths, as its apps get them.
get_directory_property(_defs DIRECTORY ${CMAKE_SOURCE_DIR}/src/app COMPILE_DEFINITIONS)
get_directory_property(_incs DIRECTORY ${CMAKE_SOURCE_DIR}/src/app INCLUDE_DIRECTORIES)
set_directory_properties(PROPERTIES COMPILE_DEFINITIONS "${_defs}")
set_directory_properties(PROPERTIES INCLUDE_DIRECTORIES "${_incs}")
set(INC ../src)
set(LIB cycles_device cycles_kernel cycles_scene cycles_session cycles_bvh cycles_subd cycles_graph
  cycles_util)
cycles_external_libraries_append(LIB)
include_directories(${INC})
add_executable(stock_alabtest stock_alabtest.cpp ../src/app/oiio_output_driver.cpp)
target_link_libraries(stock_alabtest PRIVATE ${LIB})
# As Cycles builds itself with WITH_CYCLES_NATIVE_ONLY (src/CMakeLists.txt).
if(WITH_CYCLES_NATIVE_ONLY)
  target_compile_options(stock_alabtest PRIVATE -march=native)
endif()
CM
if ! grep -q bicycles_headtohead "$S/CMakeLists.txt"; then
  printf '\n# Bicycles head-to-head test program (not part of Cycles).\nadd_subdirectory(bicycles_headtohead)\n' >> "$S/CMakeLists.txt"
fi
cmake -G Ninja -S "$S" -B "$B" \
  -DCMAKE_BUILD_TYPE=Release -DWITH_LIBS_PRECOMPILED=OFF \
  -DWITH_CYCLES_ALEMBIC=OFF -DWITH_CYCLES_OPENIMAGEDENOISE=OFF -DWITH_CYCLES_OPENSUBDIV=OFF \
  -DWITH_CYCLES_OPENVDB=OFF -DWITH_CYCLES_NANOVDB=OFF -DWITH_CYCLES_OSL=OFF -DWITH_CYCLES_USD=OFF \
  -DWITH_CYCLES_HYDRA_RENDER_DELEGATE=OFF -DWITH_CYCLES_DEVICE_CUDA=OFF -DWITH_CYCLES_DEVICE_OPTIX=OFF \
  -DWITH_CYCLES_DEVICE_HIP=OFF -DWITH_CYCLES_DEVICE_HIPRT=OFF -DWITH_CYCLES_DEVICE_METAL=OFF \
  -DWITH_CYCLES_DEVICE_ONEAPI=OFF -DWITH_CYCLES_NATIVE_ONLY=ON -DWITH_CYCLES_PATH_GUIDING=OFF \
  -DWITH_GTESTS=OFF -DCMAKE_PREFIX_PATH="$PREFIX" -DEMBREE_ROOT_DIR="$EMBREE" \
  -DEMBREE_INCLUDE_DIR="$EMBREE/include" -DEMBREE_EMBREE4_LIBRARY="$EMBREE/lib/libembree4.so" >/dev/null
cmake --build "$B" --target stock_alabtest
echo "Stock Cycles 5.2.0 test program: $B/bin/stock_alabtest"
