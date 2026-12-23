#!/usr/bin/env bash
# Builds Bicycles for local testing on Linux: ./build.sh [--deps] [--blender] [--gaffer] [--test]
#   --deps     install what the build itself needs first: podman, through apt (Ubuntu 26.04) or dnf (Rocky Linux 9)
#   --blender  download stock Blender 5.2.0 into build/ when it is not found (see tools/bicycles/blender_env.sh)
#   --gaffer   also build GafferBicycles for Gaffer 1.7.7.0 (tools/bicycles/gaffer.env): downloads that Gaffer
#              release into build/gaffer, builds Bicycles against its libraries into build/gaffer-bicycles and
#              the GafferBicycles extension from ../gaffer-bicycles into build/gafferBicycles (./gaffer.sh runs it)
#   --test     render the fur tests into build/linux/out and run the spill test, the right-way and wrong-way
#              cases and the Blender addon tests when the build is done; with the ALab data
#              (tools/bicycles/alab_prepare.sh), also render the ALab fur standalone, through Blender and through
#              Gaffer, and open each image as it lands
# The build runs in an Ubuntu 24.04 container (podman, or docker if that is what is installed), so nothing else is
# needed on this machine. The container builds OpenColorIO, Imath, OpenEXR and OpenImageIO from source at the
# versions stock Blender 5.2.0 ships, and takes Python 3.13.13's headers, so the Blender addon's compiled module
# (blender/bicycles/lib) loads in stock Blender 5.2.0 and uses Blender's own copies of those libraries. The
# binaries are tuned to this machine's CPU: they are for local testing, not for the farm.
set -euo pipefail
cd "$(dirname "$0")"

[ "$(uname -s)" = Linux ] || { echo "This is the Linux build."; exit 1; }

DEPS=0 TEST=0 GAFFER=0 GET_BLENDER=0
for a in "$@"; do
  case "$a" in
    --deps) DEPS=1 ;;
    --blender) GET_BLENDER=1 ;;
    --test) TEST=1 ;;
    --gaffer) GAFFER=1 ;;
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

. tools/bicycles/blender_env.sh
if [ "$GET_BLENDER" = 1 ] && ! find_blender "$PWD"; then
  echo "Downloading stock Blender $BLENDER_VERSION into build/"
  mkdir -p build
  curl -fL --retry 3 "$BLENDER_URL" | tar -xJ -C build
  find_blender "$PWD" || { echo "The Blender download did not give a working Blender $BLENDER_VERSION."; exit 1; }
fi

ENGINE=$(command -v podman || command -v docker || true)
[ -n "$ENGINE" ] || { echo "podman or docker is missing (./build.sh --deps installs podman)"; exit 1; }

IMAGE=bicycles-dev:ubuntu24.04-blender5.2.0-libs-embree4.4.0-bicycles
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
  -DCMAKE_BUILD_TYPE=Release -DWITH_LIBS_PRECOMPILED=OFF \
  -DWITH_CYCLES_ALEMBIC=OFF -DWITH_CYCLES_OPENIMAGEDENOISE=OFF -DWITH_CYCLES_OPENSUBDIV=OFF \
  -DWITH_CYCLES_OPENVDB=OFF -DWITH_CYCLES_NANOVDB=OFF -DWITH_CYCLES_OSL=OFF -DWITH_CYCLES_USD=OFF \
  -DWITH_CYCLES_HYDRA_RENDER_DELEGATE=OFF -DWITH_CYCLES_DEVICE_CUDA=OFF -DWITH_CYCLES_DEVICE_OPTIX=OFF \
  -DWITH_CYCLES_DEVICE_HIP=OFF -DWITH_CYCLES_DEVICE_HIPRT=OFF -DWITH_CYCLES_DEVICE_METAL=OFF \
  -DWITH_CYCLES_DEVICE_ONEAPI=OFF -DWITH_CYCLES_NATIVE_ONLY=ON -DWITH_CYCLES_PATH_GUIDING=OFF \
  -DWITH_GTESTS=OFF -DCMAKE_PREFIX_PATH="/opt/blibs;/opt/ocio" -DEMBREE_ROOT_DIR=/opt/embree-bicycles \
  -DWITH_BICYCLES_BLENDER_ADDON=ON -DBICYCLES_PYTHON_INCLUDE_DIRS=/opt/python3.13/include/python3.13
cmake --build /src/build/linux
mkdir -p /src/blender/bicycles/lib
cp /src/build/linux/blender/_bicycles.cpython-313-x86_64-linux-gnu.so /src/blender/bicycles/lib/
'

if [ "$GAFFER" = 1 ]; then
  . tools/bicycles/gaffer.env
  GAFFER_BICYCLES_SOURCE=${GAFFER_BICYCLES_SOURCE:-$(cd .. && pwd)/gaffer-bicycles}
  if [ ! -f "$GAFFER_BICYCLES_SOURCE/src/GafferBicycles/CMakeLists.txt" ]; then
    echo "GafferBicycles source not found in $GAFFER_BICYCLES_SOURCE. Clone it next to this repository:"
    echo "  git clone -b $GAFFER_BICYCLES_BRANCH https://github.com/srlegrand/gaffer-bicycles.git $GAFFER_BICYCLES_SOURCE"
    echo "or set GAFFER_BICYCLES_SOURCE to your clone (branch $GAFFER_BICYCLES_BRANCH)."
    exit 1
  fi
  GAFFER_ROOT=$(tools/bicycles/gaffer_fetch.sh build/gaffer | tail -n 1)
  # Gaffer's CMake files hold absolute paths, so the container sees the
  # repository, Gaffer and the GafferBicycles source at their own paths.
  "$ENGINE" run --rm "${USER_ARGS[@]}" -v "$PWD":"$PWD":Z -v "$GAFFER_BICYCLES_SOURCE":"$GAFFER_BICYCLES_SOURCE":Z \
    -e GAFFER_ROOT="$GAFFER_ROOT" -e GAFFER_BICYCLES_SOURCE="$GAFFER_BICYCLES_SOURCE" \
    -w "$PWD" "$IMAGE" bash -euo pipefail -c '
# Bicycles against the OpenImageIO, OpenColorIO, Embree, oneTBB, OpenSubdiv, OSL and OpenVDB of the
# Gaffer release, in namespace bcl and position independent, so it links into a Gaffer
# extension next to the Cycles that Gaffer ships. Gaffer's oslc compiles the OSL shaders,
# so it runs with Gaffer's libraries (Cycles' CMake puts its LD_LIBRARY_PATH variable in
# the environment of the tools it runs at build time).
cmake -G Ninja -S "$PWD" -B "$PWD/build/gaffer-bicycles" -DLD_LIBRARY_PATH="$GAFFER_ROOT/lib" \
  -DCMAKE_BUILD_TYPE=Release -DWITH_LIBS_PRECOMPILED=OFF -DCMAKE_PREFIX_PATH="$GAFFER_ROOT" \
  -DEMBREE_ROOT_DIR="$GAFFER_ROOT" -DTBB_ROOT_DIR="$GAFFER_ROOT" \
  -DCYCLES_NAMESPACE=bcl -DCMAKE_POSITION_INDEPENDENT_CODE=ON -DOPENSUBDIV_ROOT_DIR="$GAFFER_ROOT" \
  -DOSL_ROOT_DIR="$GAFFER_ROOT" -DOSL_SHADER_DIR="$GAFFER_ROOT/shaders" \
  -DOPENVDB_ROOT_DIR="$GAFFER_ROOT" -DNANOVDB_ROOT_DIR="$GAFFER_ROOT" \
  -DWITH_CYCLES_ALEMBIC=OFF -DWITH_CYCLES_OPENIMAGEDENOISE=OFF -DWITH_CYCLES_OPENSUBDIV=ON \
  -DWITH_CYCLES_OPENVDB=ON -DWITH_CYCLES_NANOVDB=ON -DWITH_CYCLES_OSL=ON -DWITH_CYCLES_USD=OFF \
  -DWITH_CYCLES_HYDRA_RENDER_DELEGATE=OFF -DWITH_CYCLES_DEVICE_CUDA=OFF -DWITH_CYCLES_DEVICE_OPTIX=OFF \
  -DWITH_CYCLES_DEVICE_HIP=OFF -DWITH_CYCLES_DEVICE_HIPRT=OFF -DWITH_CYCLES_DEVICE_METAL=OFF \
  -DWITH_CYCLES_DEVICE_ONEAPI=OFF -DWITH_CYCLES_NATIVE_ONLY=ON -DWITH_CYCLES_PATH_GUIDING=OFF \
  -DWITH_GTESTS=OFF
cmake --build "$PWD/build/gaffer-bicycles"
cmake -G Ninja -S "$GAFFER_BICYCLES_SOURCE/src/GafferBicycles" -B "$PWD/build/gafferBicycles-build" \
  -DGAFFER_ROOT="$GAFFER_ROOT" -DBICYCLES_SOURCE="$PWD" -DBICYCLES_BUILD="$PWD/build/gaffer-bicycles"
cmake --build "$PWD/build/gafferBicycles-build"
rm -rf "$PWD/build/gafferBicycles"
cmake --install "$PWD/build/gafferBicycles-build" --prefix "$PWD/build/gafferBicycles"
# Embree 4.4.0 with Bicycles patch, against Gaffer oneTBB and with its geometry types, to stand in for
# the Embree Gaffer ships (gaffer.sh puts it first on the library path).
EMBREE_CMAKE_ARGS="-DEMBREE_GEOMETRY_USER=ON -DEMBREE_GEOMETRY_INSTANCE_ARRAY=ON -DCMAKE_PREFIX_PATH=$GAFFER_ROOT -DTBB_ROOT=$GAFFER_ROOT" \
  bash tools/bicycles/embree/build_embree.sh "$PWD/build/gafferBicycles/embree" "$PWD/build/embree-gaffer-src"
'
  echo "GafferBicycles for Gaffer $GAFFER_VERSION in build/gafferBicycles. ./gaffer.sh opens it."
fi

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
  # The Blender addon, in stock Blender 5.2.0 on this machine.
  if find_blender "$PWD"; then
    if blender/tests/run_tests.sh "$BLENDER" build/linux/out/blendertest; then
      BLENDERTEST=0
    else
      BLENDERTEST=$?
    fi
    echo "Blender addon tests exit code $BLENDERTEST (0 means every case passed)."
  else
    echo "Skipped the Blender addon tests: $(blender_missing_message)"
  fi
fi

if [ "$TEST" = 1 ]; then
  # ALab fur, the gold standard: the stoat at frame 1030 with its fur bound at
  # 1024. Each image opens in the image viewer as soon as it is written.
  ALAB_DIR=${ALAB_DIR:-$HOME/Software/alab}
  open_image() {
    if [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ] && command -v xdg-open >/dev/null; then
      xdg-open "$1" >/dev/null 2>&1 &
    fi
    echo "Image: $1"
  }
  if [ -f "$ALAB_DIR/stoat_1030_from_1024.balb" ]; then
    mkdir -p build/linux/out/alab
    # Standalone with motion blur, bound at 1024: frame 1030, frame 1044 (a 20
    # frame gap in another payload file) and frame 1014 (10 frames before the
    # bind frame). Each compares the fur with ALab's baked fur of that frame (the
    # numbers go to the log next to the image). Frame 1057, the clip's last, is
    # tried by alab_frames_test.sh below: the stoat's animation cycles every 27
    # frames, so it renders the same pixels as frame 1030.
    for F in 1044 1014 1057; do
      if [ ! -f "$ALAB_DIR/stoat_${F}_from_1024_motion.balb" ]; then
        echo "No motion blur export of frame $F in $ALAB_DIR yet: run tools/bicycles/alab_prepare.sh again (5.3 GB more for the payloads of frames 1014 and 1057)."
      fi
    done
    for F in 1030 1044 1014; do
      in=stoat_${F}_from_1024_motion.balb
      [ "$F" = 1030 ] && [ ! -f "$ALAB_DIR/$in" ] && in=stoat_1030_from_1024.balb
      [ -f "$ALAB_DIR/$in" ] || continue
      out=build/linux/out/alab/stoat_${F}_standalone.png
      if "$ENGINE" run --rm "${USER_ARGS[@]}" -v "$PWD":/src:Z -v "$ALAB_DIR":/alab:ro,Z -w /src "$IMAGE" \
        ./build/linux/bin/bicycles_alabtest --input "/alab/$in" --compare 1 --aim-skin 2 \
          --width 1280 --samples 32 --output "$out" >"${out%.png}.log" 2>&1; then
        grep -E '^(Motion blur|Baked fur moved|Fur against reference, all)' "${out%.png}.log" || true
        open_image "$out"
      else
        echo "bicycles_alabtest on the ALab stoat at frame $F failed (exit code $?), see ${out%.png}.log."
      fi
    done
    # Bound at 1024 and rendered before it and at the clip's end, the right way and
    # the wrong way (the exporter on this machine's python3, the renders in the container).
    if [ -f "$ALAB_DIR/stoat_1057_from_1024_motion.balb" ] && python3 -c "import pxr" 2>/dev/null; then
      if RUNNER="$ENGINE run --rm ${USER_ARGS[*]} -v $PWD:$PWD:Z -v $ALAB_DIR:$ALAB_DIR:ro,Z -w $PWD $IMAGE" \
        tools/bicycles/alab_frames_test.sh "$ALAB_DIR" build/linux/bin build/linux/out/alab_frames; then
        echo "ALab frame cases exit code 0 (every case passed)."
      else
        echo "ALab frame cases exit code $? (0 means every case passed), see build/linux/out/alab_frames."
      fi
    fi
    # Through stock Blender 5.2.0 and the addon, with motion blur: the shot and a close look.
    if find_blender "$PWD"; then
      for view in shot closeup; do
        zoom=0
        [ "$view" = closeup ] && zoom=2
        out=build/linux/out/alab/stoat_1030_blender_$view.png
        if ALAB_DIR="$ALAB_DIR" ./blender.sh --render "$out" --zoom "$zoom" >"${out%.png}.log" 2>&1; then
          open_image "$out"
        else
          echo "The Blender ALab render ($view) failed (exit code $?), see ${out%.png}.log."
        fi
      done
    else
      echo "Skipped the ALab render through Blender: $(blender_missing_message)"
    fi
    if [ -f build/gafferBicycles/lib/libGafferBicycles.so ]; then
      # Through Gaffer 1.7.7.0 and GafferBicycles, with motion blur.
      if ALAB_DIR="$ALAB_DIR" ./gaffer.sh --render; then
        if command -v oiiotool >/dev/null; then
          oiiotool build/gaffer-out/alab_fur.exr --ch R,G,B --powc 0.4545 -d uint8 -o build/gaffer-out/alab_fur.png
          open_image build/gaffer-out/alab_fur.png
        else
          open_image build/gaffer-out/alab_fur.exr
        fi
      else
        echo "The Gaffer ALab render failed (exit code $?)."
      fi
    else
      echo "GafferBicycles is not built: ./build.sh --gaffer --test also renders the ALab fur through Gaffer."
    fi
  else
    echo "No ALab data in $ALAB_DIR: tools/bicycles/alab_prepare.sh downloads it (about 12 GB), then"
    echo "./build.sh --test renders the ALab fur as well."
  fi
fi
