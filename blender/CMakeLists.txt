# SPDX-FileCopyrightText: 2026 Bicycles authors
#
# SPDX-License-Identifier: Apache-2.0

# _bicycles: the compiled module of the Blender addon. It is a CPython 3.13
# extension for stock Blender 5.2.0, so it is built against the headers of
# that Python (BICYCLES_PYTHON_INCLUDE_DIRS) and never links libpython: the
# symbols come from Blender at load time. The Cycles libraries are linked in
# statically and kept private (--exclude-libs), so they cannot clash with
# Blender's own Cycles.

if(NOT BICYCLES_PYTHON_INCLUDE_DIRS)
  message(FATAL_ERROR "WITH_BICYCLES_BLENDER_ADDON needs BICYCLES_PYTHON_INCLUDE_DIRS (Python 3.13 headers)")
endif()

set(LIB
  bicycles_alabfile
  cycles_device
  cycles_kernel
  cycles_scene
  cycles_session
  cycles_bvh
  cycles_subd
  cycles_graph
  cycles_util
  extern_sky
)
cycles_external_libraries_append(LIB)

add_library(bicycles_blender_module MODULE src/bicycles_module.cpp)
target_include_directories(bicycles_blender_module PRIVATE ${CMAKE_SOURCE_DIR}/src)
target_include_directories(bicycles_blender_module SYSTEM PRIVATE ${BICYCLES_PYTHON_INCLUDE_DIRS})
target_link_libraries(bicycles_blender_module PRIVATE ${LIB})
set_target_properties(bicycles_blender_module PROPERTIES
  PREFIX ""
  OUTPUT_NAME "_bicycles"
  SUFFIX ".cpython-313-x86_64-linux-gnu.so"
  CXX_VISIBILITY_PRESET hidden
  VISIBILITY_INLINES_HIDDEN ON
  # Next to the addon in the build tree; build.sh copies it into blender/bicycles/lib.
  LIBRARY_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR}/blender
  # No run path: every library it needs from outside the system is one stock
  # Blender 5.2.0 has already loaded (same library names), so Blender's copies
  # are used.
  SKIP_BUILD_RPATH ON
)
target_link_options(bicycles_blender_module PRIVATE
  -Wl,--exclude-libs,ALL -Wl,-Bsymbolic -Wl,--no-undefined -Wl,--unresolved-symbols=ignore-in-object-files)
