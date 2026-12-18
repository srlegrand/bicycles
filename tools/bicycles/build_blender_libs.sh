#!/usr/bin/env bash
# Builds Imath 3.2.2, OpenEXR 3.4.10 and OpenImageIO 3.1.13.1, the versions stock
# Blender 5.2.0 ships, with the same library names (libImath.so.30,
# libOpenEXR.so.33, libOpenImageIO.so.3.1), into PREFIX:
#   build_blender_libs.sh PREFIX [SOURCE_DIR]
# Bicycles builds against them, so the Blender addon's module uses Blender's own
# copies at run time. OpenImageIO is built without the image formats Cycles does
# not need, against the system's libtiff, libjpeg, libpng and zlib (OpenImageIO's
# own build of libtiff leaves libdeflate out of the link); it fetches fmt and
# robin-map itself. Needs OpenColorIO in /opt/ocio.
set -euo pipefail
P=$1; S=${2:-/tmp/blibs-src}; mkdir -p "$S"
J=${JOBS:-2}
clone() { [ -d "$S/$1" ] || git clone -q --depth 1 --branch "$2" "https://github.com/AcademySoftwareFoundation/$3.git" "$S/$1"; }
clone imath v3.2.2 Imath
cmake -G Ninja -S $S/imath -B $S/imath/b -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=$P -DBUILD_TESTING=OFF -DPYTHON=OFF -DIMATH_LIB_SUFFIX= >/dev/null
cmake --build $S/imath/b -j$J && cmake --install $S/imath/b >/dev/null
clone openexr v3.4.10 openexr
cmake -G Ninja -S $S/openexr -B $S/openexr/b -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=$P -DCMAKE_PREFIX_PATH=$P -DBUILD_TESTING=OFF -DOPENEXR_BUILD_TOOLS=OFF -DOPENEXR_BUILD_EXAMPLES=OFF -DOPENEXR_INSTALL_TOOLS=OFF -DOPENEXR_INSTALL_EXAMPLES=OFF -DOPENEXR_LIB_SUFFIX= -DOPENEXR_FORCE_INTERNAL_DEFLATE=ON >/dev/null
cmake --build $S/openexr/b -j$J && cmake --install $S/openexr/b >/dev/null
clone oiio v3.1.13.1 OpenImageIO
cmake -G Ninja -S $S/oiio -B $S/oiio/b -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=$P -DCMAKE_PREFIX_PATH="$P;/opt/ocio" \
  "-DOpenImageIO_BUILD_MISSING_DEPS=fmt;Robinmap" -DOIIO_BUILD_TESTS=OFF -DBUILD_TESTING=OFF -DOIIO_BUILD_TOOLS=OFF -DUSE_PYTHON=OFF \
  -DUSE_OPENCV=OFF -DUSE_FFMPEG=OFF -DUSE_QT=OFF -DUSE_FREETYPE=OFF -DUSE_LIBRAW=OFF -DUSE_OPENVDB=OFF -DUSE_PTEX=OFF \
  -DUSE_DCMTK=OFF -DUSE_WEBP=OFF -DUSE_LIBHEIF=OFF -DUSE_HEIF=OFF -DUSE_GIF=OFF -DUSE_JXL=OFF -DUSE_OPENJPEG=OFF -DUSE_OPENJPH=OFF \
  -DUSE_LIBUHDR=OFF -DUSE_R3DSDK=OFF -DUSE_NUKE=OFF -DINSTALL_DOCS=OFF -DOIIO_INSTALL_DOCS=OFF >/dev/null
cmake --build $S/oiio/b -j$J && cmake --install $S/oiio/b >/dev/null
echo BLIBS_DONE
