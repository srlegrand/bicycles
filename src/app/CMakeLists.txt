# SPDX-FileCopyrightText: 2011-2022 Blender Foundation
#
# SPDX-License-Identifier: Apache-2.0

#####################################################################
# Cycles standalone executable
#####################################################################

set(INC
  ..
)
set(INC_SYS
)

set(LIB
  cycles_device
  cycles_kernel
  cycles_scene
  cycles_session
  cycles_bvh
  cycles_subd
  cycles_graph
  cycles_util
)

if(WITH_CYCLES_OSL)
  list(APPEND LIB cycles_kernel_osl)
endif()

if(CYCLES_STANDALONE_REPOSITORY)
  list(APPEND LIB extern_sky)
else()
  list(APPEND LIB bf_intern_sky)
endif()

if(WITH_CYCLES_STANDALONE AND WITH_CYCLES_STANDALONE_GUI)
  list(APPEND LIB
    bf::dependencies::epoxy
    bf::dependencies::optional::sdl
  )
endif()

if(WITH_USD)
  # Silence warning from USD headers using deprecated TBB header.
  add_definitions(
    -D__TBB_show_deprecation_message_atomic_H
    -D__TBB_show_deprecation_message_task_H
  )
  list(APPEND LIB
    cycles_hydra
    bf::dependencies::optional::usd
  )
endif()

cycles_external_libraries_append(LIB)

# Common configuration.

include_directories(${INC})
include_directories(SYSTEM ${INC_SYS})

if(APPLE AND NOT CYCLES_STANDALONE_REPOSITORY)
  set(app_output_dir Blender.app/Contents/MacOS)
  set(app_install_dir Blender.app/Contents/MacOS)
else()
  set(app_install_dir ${CMAKE_INSTALL_PREFIX})
endif()

# Bicycles: reader of the test files alab_export.py writes and the test-only
# closest-point binding, for bicycles_alabtest and the Blender addon.
add_library(bicycles_alabfile STATIC alab_file.cpp alab_file.h)
target_link_libraries(bicycles_alabfile PRIVATE cycles_scene cycles_util)

# Application build targets

if(WITH_CYCLES_STANDALONE)
  set(SRC
    cycles_standalone.cpp
    cycles_xml.cpp
    cycles_xml.h
    oiio_output_driver.cpp
    oiio_output_driver.h
  )

  if(WITH_CYCLES_STANDALONE_GUI)
    list(APPEND SRC
      opengl/display_driver.cpp
      opengl/display_driver.h
      opengl/shader.cpp
      opengl/shader.h
      opengl/window.cpp
      opengl/window.h
    )
  endif()

  add_executable(cycles ${SRC} ${INC} ${INC_SYS})
  unset(SRC)

  target_link_libraries(cycles PRIVATE ${LIB})

  # Bicycles: fur procedural test renderer.
  add_executable(bicycles_furtest bicycles_furtest.cpp oiio_output_driver.cpp oiio_output_driver.h)
  target_link_libraries(bicycles_furtest PRIVATE ${LIB})

  # Bicycles: one frame of the ALab stoat through FurProcedural (test only).
  add_executable(bicycles_alabtest bicycles_alabtest.cpp oiio_output_driver.cpp oiio_output_driver.h)
  target_link_libraries(bicycles_alabtest PRIVATE bicycles_alabfile ${LIB})

  if(APPLE)
    if(WITH_CYCLES_STANDALONE_GUI)
      # Frameworks used by SDL.
      string(CONCAT _cycles_sdl_frameworks
        " -framework AudioToolbox"
        " -framework AudioUnit"
        " -framework Cocoa"
        " -framework CoreAudio"
        " -framework CoreHaptics"
        " -framework CoreVideo"
        " -framework ForceFeedback"
        " -framework GameController"
      )
      set_property(
        TARGET cycles
        APPEND PROPERTY LINK_FLAGS
        "${_cycles_sdl_frameworks}"
      )
    endif()
  endif()

  if(CYCLES_STANDALONE_REPOSITORY)
    cycles_install_libraries(cycles)

    if(WITH_USD AND USD_LIBRARY_DIR)
      install(DIRECTORY
        ${USD_LIBRARY_DIR}/usd
        DESTINATION ${CMAKE_INSTALL_PREFIX}
      )

      install(DIRECTORY
        ${USD_LIBRARY_DIR}/../plugin/usd
        DESTINATION ${CMAKE_INSTALL_PREFIX}
      )
    endif()
  endif()

  install(
    TARGETS cycles
    DESTINATION ${app_install_dir})

  if(DEFINED app_output_dir)
    set_target_properties(cycles
      PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${app_output_dir}")
  endif()

  add_test(
    NAME cycles_version
    COMMAND ${app_install_dir}/$<TARGET_FILE_NAME:cycles> --version)
endif()

if(WITH_CYCLES_PRECOMPUTE)
  set(SRC
    cycles_precompute.cpp
  )

  add_executable(cycles_precompute ${SRC} ${INC} ${INC_SYS})
  unset(SRC)

  target_link_libraries(cycles_precompute
    PRIVATE cycles_util
    PRIVATE bf::dependencies::openimageio
    PRIVATE bf::dependencies::optional::tbb
    PRIVATE bf::dependencies::optional::osl)

  if(NOT CYCLES_STANDALONE_REPOSITORY)
    target_link_libraries(cycles_precompute
      PRIVATE bf::intern::guardedalloc)
  endif()

  if(DEFINED app_output_dir)
    set_target_properties(cycles_precompute
      PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${app_output_dir}")
  endif()

  install(
    TARGETS cycles_precompute
    DESTINATION ${app_install_dir})
endif()
