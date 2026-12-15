#!/bin/bash
# Build Bicycles for local testing in an Ubuntu 24.04 container.
#
#   ./build.sh          configure and build into build/linux
#   ./build.sh test     build, then render the fur tests into build/linux/out
#
# Needs podman or docker. The binaries are tuned to this machine's CPU and
# built without OpenColorIO: they are for local testing, not for the farm.
set -euo pipefail
cd "$(dirname "$0")"

ENGINE=$(command -v podman || command -v docker || true)
if [ -z "$ENGINE" ]; then
  echo "build.sh needs podman or docker." >&2
  exit 1
fi

IMAGE=bicycles-dev:ubuntu24.04
if ! "$ENGINE" image inspect "$IMAGE" >/dev/null 2>&1; then
  "$ENGINE" build -t "$IMAGE" -f tools/bicycles/Containerfile tools/bicycles
fi

# Files created in build/ belong to you, not root.
if [ "$(basename "$ENGINE")" = podman ]; then
  USER_ARGS=(--userns=keep-id)
else
  USER_ARGS=(--user "$(id -u):$(id -g)")
fi

"$ENGINE" run --rm "${USER_ARGS[@]}" -v "$PWD":/src:Z -w /src "$IMAGE" bash -euo pipefail -c '
cmake -G Ninja -S /src -B /src/build/linux \
  -DCMAKE_BUILD_TYPE=Release -DWITH_LIBS_PRECOMPILED=OFF -DBICYCLES_NO_OCIO=ON \
  -DWITH_CYCLES_ALEMBIC=OFF -DWITH_CYCLES_OPENIMAGEDENOISE=OFF -DWITH_CYCLES_OPENSUBDIV=OFF \
  -DWITH_CYCLES_OPENVDB=OFF -DWITH_CYCLES_NANOVDB=OFF -DWITH_CYCLES_OSL=OFF -DWITH_CYCLES_USD=OFF \
  -DWITH_CYCLES_HYDRA_RENDER_DELEGATE=OFF -DWITH_CYCLES_DEVICE_CUDA=OFF -DWITH_CYCLES_DEVICE_OPTIX=OFF \
  -DWITH_CYCLES_DEVICE_HIP=OFF -DWITH_CYCLES_DEVICE_HIPRT=OFF -DWITH_CYCLES_DEVICE_METAL=OFF \
  -DWITH_CYCLES_DEVICE_ONEAPI=OFF -DWITH_CYCLES_NATIVE_ONLY=ON -DWITH_CYCLES_PATH_GUIDING=OFF \
  -DWITH_GTESTS=OFF -DOpenColorIO_DIR=/usr/share/cmake
cmake --build /src/build/linux
'

if [ "${1:-}" = test ]; then
  "$ENGINE" run --rm "${USER_ARGS[@]}" -v "$PWD":/src:Z -w /src/build/linux "$IMAGE" bash -uo pipefail -c '
mkdir -p out
./bin/bicycles_furtest --strands 20000 --cvs 8 --samples 8 --width 480 --height 360 --motion 1 --output out/fur_20k.png
./bin/bicycles_furtest --strands 400000 --cvs 16 --samples 16 --width 640 --height 480 --motion 1 --chunk 100000 --output out/fur_400k.png
BICYCLES_MEMORY_CAP_GB=0.2 BICYCLES_MEMORY_HEADROOM_GB=0.05 BICYCLES_SPILL_MIN_MB=8 BICYCLES_SCRATCH=out \
  ./bin/bicycles_furtest --strands 200000 --cvs 16 --samples 8 --motion 1 --output out/fur_capped.png
echo "Capped run exit code $? (2 means it stopped cleanly at the cap)."
'
  echo "Renders in build/linux/out"
fi
