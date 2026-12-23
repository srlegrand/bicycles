#!/usr/bin/env bash
# Runs the Blender addon tests, each case in its own stock Blender 5.2.0
# process, the right way and the wrong way: blender/tests/run_tests.sh BLENDER OUT_DIR
# Exit code 0 when every case behaved as expected. A Blender that crashes,
# hangs (10 minutes) or is killed, or a case without a passing RESULT line
# (a Python exception in the test), counts as a failure.
set -uo pipefail
BLENDER=${1:?usage: run_tests.sh BLENDER OUT_DIR}
OUT=${2:?usage: run_tests.sh BLENDER OUT_DIR}
HERE=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$OUT"
export BICYCLES_MEMORY_HEADROOM_GB=${BICYCLES_MEMORY_HEADROOM_GB:-0.5}

FAILED=0
run() { # name, then env assignments
  local name=$1; shift
  local log="$OUT/$name.log"
  env "$@" timeout 600 "$BLENDER" -b --factory-startup --python "$HERE/test_addon.py" -- "$name" "$OUT" >"$log" 2>&1
  local code=$?
  local line
  line=$(grep '^RESULT ' "$log" | tail -1)
  # Blender exits 0 after a Python exception in the test script: a case
  # passes only with its own RESULT line saying so.
  if [ "$code" -eq 0 ] && ! printf '%s' "$line" | grep -q '"ok": true'; then
    code=99
  fi
  if [ "$code" -eq 0 ]; then
    echo "ok    $name  ${line#RESULT }"
  else
    FAILED=$((FAILED + 1))
    echo "FAIL  $name (exit code $code, log $log)  ${line#RESULT }"
  fi
}

run basic
run motion_blur
run fur
run fur_deforming
run fur_deforming_kept BICYCLES_KEEP_FUR_HOST_DATA=1
run fur_no_skin
run fur_skin_hidden
run fur_empty
run fur_zero_cv
run fur_one_cv
run fur_missing_file
run fur_truncated
run fur_corrupt
run fur_wrong_skin
run fur_moved_skin
run no_camera
run cancel
run progressive
run tiles
run tiles_cancel
run tiles_temp_missing
run border
run border_crop
run border_empty
run viewport_same_as_final
run viewport_move
run viewport_resolution_divider
run viewport_state
run viewport_stop_early
run viewport_bad_input
run viewport_bald
run viewport_tiny_cap
run viewport_rest
run viewport_rest_topology
run viewport_updates
run viewport_update_kind
run viewport_inplace
run viewport_inplace_wrong
run viewport_lights
run viewport_move_objects
run viewport_move_instances
run viewport_move_wrong
run viewport_object_settings
run viewport_object_settings_instances
run viewport_camera
run shading_all_nodes
run shading_textures
run shading_udim
run shading_material_slots
run shading_normal_map
run shading_world
run shading_color_attribute
run shading_groups
run shading_fur_material
run shading_image_missing
run shading_image_corrupt
run shading_curves
run shading_image_packed
run shading_image_generated
run shading_image_packed_corrupt
run shading_image_temp_missing
run shading_image_temp_cancel
run shading_generated_no_ram
run shading_generated_memory_cap BICYCLES_MEMORY_CAP_GB=0.05
run shading_unsupported
run shading_bad_graph
run shading_memory_cap BICYCLES_MEMORY_CAP_GB=0.05
run passes_cycles
run passes_fur
run passes_fur_vector
run passes_tiles
run passes_border
run passes_cancel
run passes_shadow
run passes_bad
run passes_memory_cap BICYCLES_MEMORY_CAP_GB=0.05
run crypto_cycles
run crypto_levels
run crypto_fur
run crypto_fur_tiles
run crypto_fur_border
run crypto_cancel
run crypto_bad
run crypto_memory_cap BICYCLES_MEMORY_CAP_GB=0.05
run aov_cycles
run lightgroups_cycles
run aov_fur
run aov_hair_info
run aov_tiles
run aov_border
run aov_cancel
run aov_bad
run aov_memory_cap BICYCLES_MEMORY_CAP_GB=0.05
run vis_cycles
run vis_cycles_pass
run vis_film
run vis_collections
run vis_fur
run vis_fur_pass
run vis_cancel
run vis_bad
run vis_memory_cap BICYCLES_MEMORY_CAP_GB=0.05
run paths_bounces
run paths_lights
run paths_world
run paths_fast_gi
run paths_terminator
run paths_caustics
run paths_filter
run paths_fur
run paths_cancel
run paths_bad
run paths_memory_cap BICYCLES_MEMORY_CAP_GB=0.05
run settings_surface
run settings_volume
run settings_layer_samples
run settings_override
run settings_fur
run settings_cancel
run settings_bad
run settings_memory_cap BICYCLES_MEMORY_CAP_GB=0.05
run inst_equal
run inst_two
run inst_motion
run inst_nested
run inst_hidden
run inst_skin_outside
run inst_excluded
run inst_many
run inst_cancel
run inst_bad
run inst_shared_skin_differs
run inst_memory_cap BICYCLES_MEMORY_CAP_GB=0.05
run inst_shared_equal
run inst_visibility_own
run inst_visibility_own_memory_cap BICYCLES_MEMORY_CAP_GB=0.05
run inst_visibility_shared
run inst_visibility_memory_cap BICYCLES_MEMORY_CAP_GB=0.05
run inst_bad_desc
run info_cycles
run info_cycles_instances_shown
run info_fur
run info_fur_instances
run info_fur_own_split
run info_fur_own_attr_per_placement
run info_fur_own_attr_per_placement_memory_cap BICYCLES_MEMORY_CAP_GB=0.05
run info_fur_own_attr_per_placement_cancel
run info_fur_own_colour_per_placement
run info_bad_desc
run info_cancel
run info_memory_cap BICYCLES_MEMORY_CAP_GB=0.05
run curves_cycles
run curves_shapes_each
run curves_hair_info
run curves_motion
run curves_instances
run curves_wrong
run curves_many
run curves_memory_cap BICYCLES_MEMORY_CAP_GB=0.05
run curves_cancel
run curves_bad_desc
run viewport_curves
run viewport_own_settings
run viewport_final_only
run viewport_own_settings_bad
run viewport_integrator_inplace
run viewport_integrator_wrong
run presets_cycles
run presets_render
run presets_user BLENDER_USER_SCRIPTS="$OUT/presets_user_scripts"
run presets_bad
run presets_cancel
run presets_memory_cap BICYCLES_MEMORY_CAP_GB=0.05
run presets_shipped
# Plan item 0: the rungs that change the picture are off by default; the
# ladder cases written before it opt in, ladder_default_keeps_picture does not.
LADDER_OPT_IN=(BICYCLES_LADDER_MOTION_KEYS=1 BICYCLES_LADDER_LINEAR_CURVES=1)
run ladder_default_keeps_picture BICYCLES_LADDER_MOTION_KEYS= BICYCLES_LADDER_LINEAR_CURVES= BICYCLES_STRAND_LOD_KEEP=
run ladder_motion_keys "${LADDER_OPT_IN[@]}"
run ladder_strand_lod "${LADDER_OPT_IN[@]}"
run ladder_strand_lod_off "${LADDER_OPT_IN[@]}"
run ladder_strand_lod_bad "${LADDER_OPT_IN[@]}"
run ladder_strand_lod_cancel "${LADDER_OPT_IN[@]}"
run ladder_vertex_buffer_refused "${LADDER_OPT_IN[@]}"
run fur_heap_kept BICYCLES_KEEP_FUR_HOST_DATA=1
run fur_heap_released
run fur_heap_capped BICYCLES_MEMORY_CAP_GB=0.05
run fur_heap_cancel
run memory_cap BICYCLES_MEMORY_CAP_GB=0.05
run scratch_missing BICYCLES_SCRATCH="$OUT/no/such/dir"

echo "Blender addon tests: $FAILED failed"
[ "$FAILED" -eq 0 ]
