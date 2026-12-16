#!/usr/bin/env bash
# Builds Bicycles for local testing on Linux: ./build.sh [--deps] [--test]
#   --deps  install what the build itself needs first: podman, through apt (Ubuntu 26.04) or dnf (Rocky Linux 9)
#   --test  render the fur tests into build/linux/out and run the spill test when the build is done
# The build runs in an Ubuntu 24.04 container (podman, or docker if that is what is installed), so nothing else is
# needed on this machine. The container builds OpenColorIO 2.5.0 from source, the version Blender 5.2.0 uses. The
# binaries are tuned to this machine's CPU: they are for local testing, not for the farm.
set -euo pipefail
cd "$(dirname "$0")"

[ "$(uname -s)" = Linux ] || { echo "This is the Linux build."; exit 1; }

DEPS=0 TEST=0
for a in "$@"; do
  case "$a" in
    --deps) DEPS=1 ;;
    --test) TEST=1 ;;
    \#*) break ;; # the rest of a line pasted with its comment: zsh passes "# ..." on as arguments
    *) echo "unknown option $a"; exit 1 ;;
  esac
done

if [ "$DEPS" = 1 ]; then
  if command -v apt >/dev/null; then
    sudo apt install -y podman
  elif command -v dnf >/dev/null; then
    sudo dnf install -y podman
  else
    echo "--deps covers Ubuntu 26.04 and Rocky Linux 9. Install podman or docker by hand."
  fi
fi

ENGINE=$(command -v podman || command -v docker || true)
[ -n "$ENGINE" ] || { echo "podman or docker is missing (./build.sh --deps installs podman)"; exit 1; }

IMAGE=bicycles-dev:ubuntu24.04-ocio2.5.0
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
  -DCMAKE_BUILD_TYPE=Release -DWITH_LIBS_PRECOMPILED=OFF -DCMAKE_PREFIX_PATH=/opt/ocio \
  -DWITH_CYCLES_ALEMBIC=OFF -DWITH_CYCLES_OPENIMAGEDENOISE=OFF -DWITH_CYCLES_OPENSUBDIV=OFF \
  -DWITH_CYCLES_OPENVDB=OFF -DWITH_CYCLES_NANOVDB=OFF -DWITH_CYCLES_OSL=OFF -DWITH_CYCLES_USD=OFF \
  -DWITH_CYCLES_HYDRA_RENDER_DELEGATE=OFF -DWITH_CYCLES_DEVICE_CUDA=OFF -DWITH_CYCLES_DEVICE_OPTIX=OFF \
  -DWITH_CYCLES_DEVICE_HIP=OFF -DWITH_CYCLES_DEVICE_HIPRT=OFF -DWITH_CYCLES_DEVICE_METAL=OFF \
  -DWITH_CYCLES_DEVICE_ONEAPI=OFF -DWITH_CYCLES_NATIVE_ONLY=ON -DWITH_CYCLES_PATH_GUIDING=OFF \
  -DWITH_GTESTS=OFF
cmake --build /src/build/linux
'

if [ "$TEST" = 1 ]; then
  "$ENGINE" run --rm "${USER_ARGS[@]}" -v "$PWD":/src:Z -w /src/build/linux "$IMAGE" bash -uo pipefail -c '
mkdir -p out
./bin/bicycles_furtest --strands 20000 --cvs 8 --samples 8 --width 480 --height 360 --motion 1 --output out/fur_20k.png
./bin/bicycles_furtest --strands 400000 --cvs 16 --samples 16 --width 640 --height 480 --motion 1 --chunk 100000 --output out/fur_400k.png
BICYCLES_MEMORY_CAP_GB=0.2 BICYCLES_MEMORY_HEADROOM_GB=0.05 BICYCLES_SPILL_MIN_MB=8 BICYCLES_SCRATCH=out \
  ./bin/bicycles_furtest --strands 200000 --cvs 16 --samples 8 --motion 1 --output out/fur_capped.png
echo "Capped run exit code $? (2 means it stopped cleanly at the cap)."
BICYCLES_MEMORY_CAP_GB=1.9 BICYCLES_MEMORY_HEADROOM_GB=0.05 BICYCLES_SPILL_MIN_MB=8 BICYCLES_SCRATCH=out \
  ./bin/bicycles_furtest --strands 400000 --cvs 16 --samples 4 --width 320 --height 240 --motion 1 --chunk 100000 --output out/fur_retry.png
echo "Retry run exit code $? (0 means the BVH fitted after moving buffers to disk, 2 means it stopped cleanly at the cap)."
./bin/bicycles_spilltest out/spilltest
echo "Spill test exit code $? (0 means every check passed)."
'
  echo "Renders in build/linux/out"
  # bicycles_furtest the right way and the wrong way, in the build container.
  if RUNNER="$ENGINE run --rm ${USER_ARGS[*]} -v $PWD:$PWD:Z -w $PWD $IMAGE" \
    tools/bicycles/furtest_test.sh build/linux/bin build/linux/out/furtest; then
    FURTEST=0
  else
    FURTEST=$?
  fi
  echo "Furtest cases exit code $FURTEST (0 means every case passed)."
  # bicycles_alabtest the right way and the wrong way. The test files come from
  # this machine's python3; the binary runs in the build container, mounted at
  # the same path so the test's paths work on both sides.
  if command -v python3 >/dev/null; then
    if RUNNER="$ENGINE run --rm ${USER_ARGS[*]} -v $PWD:$PWD:Z -w $PWD $IMAGE" \
      tools/bicycles/alab_test.sh build/linux/bin build/linux/out/alabtest; then
      ALAB=0
    else
      ALAB=$?
    fi
    echo "ALab test exit code $ALAB (0 means every case passed)."
  else
    echo "python3 is missing on this machine: skipped tools/bicycles/alab_test.sh."
  fi
fi
