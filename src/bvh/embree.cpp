/* SPDX-FileCopyrightText: 2018-2022 Blender Foundation
 *
 * SPDX-License-Identifier: Apache-2.0 */

/* This class implements a ray accelerator for Cycles using Intel's Embree library.
 * It supports triangles, curves, object and deformation blur and instancing.
 *
 * Since Embree allows object to be either curves or triangles but not both, Cycles object IDs are
 * mapped to Embree IDs by multiplying by two and adding one for curves.
 *
 * This implementation shares RTCDevices between Cycles instances. Eventually each instance should
 * get a separate RTCDevice to correctly keep track of memory usage.
 *
 * Vertex and index buffers are duplicated between Cycles device arrays and Embree. These could be
 * merged, which would require changes to intersection refinement, shader setup, mesh light
 * sampling and a few other places in Cycles where direct access to vertex data is required.
 */

#ifdef WITH_EMBREE

#  include <embree4/rtcore_geometry.h>

#  include <algorithm>

#  include "bvh/embree.h"

#  include "scene/fur.h"
#  include "scene/hair.h"
#  include "scene/mesh.h"
#  include "scene/object.h"
#  include "scene/pointcloud.h"

#  include "util/log.h"
#  include "util/memory_governor.h"
#  include "util/spill_alloc.h"
#  include "util/progress.h"
#  include "util/stats.h"

CCL_NAMESPACE_BEGIN

static_assert(Object::MAX_MOTION_STEPS <= RTC_MAX_TIME_STEP_COUNT,
              "Object and Embree max motion steps inconsistent");
static_assert(Object::MAX_MOTION_STEPS == Geometry::MAX_MOTION_STEPS,
              "Object and Geometry max motion steps inconsistent");

static size_t unaccounted_mem = 0;

static bool rtc_memory_monitor_func(void *userPtr, const ssize_t bytes, const bool /*unused*/)
{
  /* Bicycles: refuse allocations that would exceed the RAM budget. Embree then
   * fails the build with RTC_ERROR_OUT_OF_MEMORY, reported below, instead of
   * the process being killed by the kernel. */
  if (!MemoryGovernor::instance().embree_monitor(int64_t(bytes))) {
    return false;
  }

  Stats *stats = (Stats *)userPtr;
  if (stats) {
    if (bytes > 0) {
      stats->mem_alloc(bytes);
    }
    else {
      stats->mem_free(-bytes);
    }
  }
  else {
    /* A stats pointer may not yet be available. Keep track of the memory usage for later. */
    if (bytes >= 0) {
      atomic_add_and_fetch_z(&unaccounted_mem, bytes);
    }
    else {
      atomic_sub_and_fetch_z(&unaccounted_mem, -bytes);
    }
  }
  return true;
}

static void rtc_error_func(void * /*unused*/, enum RTCError /*unused*/, const char *str)
{
  LOG_WARNING << str;
}

static double progress_start_time = 0.0;

static bool rtc_progress_func(void *user_ptr, const double n)
{
  Progress *progress = (Progress *)user_ptr;

  if (time_dt() - progress_start_time < 0.25) {
    return true;
  }

  const string msg = string_printf("Building BVH %.0f%%", n * 100.0);
  progress->set_substatus(msg);
  progress_start_time = time_dt();

  return !progress->get_cancel();
}

BVHEmbree::BVHEmbree(const BVHParams &params_,
                     const vector<Geometry *> &geometry_,
                     const vector<Object *> &objects_)
    : BVH(params_, geometry_, objects_),
      scene(nullptr),
      rtc_device(nullptr),
      rtc_device_is_sycl(false),
      build_quality(RTC_BUILD_QUALITY_REFIT)
{
  SIMD_SET_FLUSH_TO_ZERO;
}

BVHEmbree::~BVHEmbree()
{
  if (scene) {
    rtcReleaseScene(scene);
  }
}

void BVHEmbree::build(Progress &progress,
                      Stats *stats,
                      RTCDevice rtc_device_,
                      const bool rtc_device_is_sycl_)
{
  rtc_device = rtc_device_;
  rtc_device_is_sycl = rtc_device_is_sycl_;
  assert(rtc_device);

  rtcSetDeviceErrorFunction(rtc_device, rtc_error_func, nullptr);
  rtcSetDeviceMemoryMonitorFunction(rtc_device, rtc_memory_monitor_func, stats);

  progress.set_substatus("Building BVH");

  /* Bicycles: when the memory governor refuses an Embree allocation, move large
   * buffers that sit idle in RAM during the build (geometry attributes, fur
   * data) to the scratch disk and build again. The amount moved doubles on each
   * retry, until the build fits or nothing more can move.
   *
   * Building the same scene again grows the process by at least as much as the
   * failed attempt did before it was refused, plus the refused block: the
   * largest of its RSS growth, the Embree memory it took and the growth of the
   * heap in use (freed heap the process held when the attempt started is
   * reused without growing the RSS, so the RSS alone can say too little, and
   * the heap also holds what the build takes besides Embree's blocks). A retry without
   * moving anything is only made when that now fits: memory freed since the
   * failed attempt started (given back by the C library, or freed by the
   * degradation ladder) or a larger budget. Before, a failed build was tried
   * again up to 3 times whenever giving freed heap back returned 16 MB, each
   * attempt failing at the same point (33 motion steps of fur on the 6 GB test
   * box: 3 retries of 20 s each before the ladder stepped down). */
  MemoryGovernor &governor = MemoryGovernor::instance();
  /* Plan item 0: when nothing more can move and no rung the artist allowed is
   * left, the build runs once more with Embree's own blocks that do not fit
   * mapped from the scratch disk (Embree built with Bicycles' patch). Slower,
   * the same picture. Ended when this build ends. */
  struct DiskMode {
    MemoryGovernor &governor;
    bool on = false;
    ~DiskMode()
    {
      if (on) {
        governor.embree_to_disk_end();
      }
    }
  } disk_mode{governor};
  constexpr int max_retries = 8;
  constexpr int max_trims = 3;
  size_t moved_total = 0;
  size_t target = 0;
  int trims = 0;
  for (int attempt = 0;; attempt++) {
    governor.reset_embree_refused();
    const size_t rss_before = governor.snapshot(true).process_rss;
    const size_t embree_before = governor.embree_bytes();
    const size_t heap_before = memory_read_heap_in_use();
    const RTCError error_code = build_scene(progress);
    if (progress.get_cancel()) {
      return;
    }
    if (error_code == RTC_ERROR_NONE) {
      if (attempt > 0) {
        LOG_BICYCLES_WARNING << "Bicycles: BVH build fitted after moving "
                             << string_human_readable_size(moved_total) << " to disk in " << attempt
                             << (attempt == 1 ? " retry. " : " retries. ") << governor.describe();
      }
      return;
    }

    const bool refused_by_budget = governor.embree_refused();
    const bool out_of_memory = error_code == RTC_ERROR_OUT_OF_MEMORY || refused_by_budget;
    string not_moved;
    if (out_of_memory && attempt - trims < max_retries) {
      /* Free what the failed attempt holds before measuring and moving. */
      if (scene) {
        rtcReleaseScene(scene);
        scene = nullptr;
      }
      /* Freed memory the C library still holds counts in this process's RSS:
       * give it back first. After the degradation ladder drops fur motion
       * keys, the freed keys can be most of what stands in the way. */
      const size_t released = governor.release_free_heap();
      const size_t refused = governor.embree_last_refused_bytes();
      size_t shortfall;
      bool retry_as_is;
      if (refused_by_budget) {
        /* Memory the failed attempt still holds (Embree frees part of it only
         * when the next build starts) does not make room for the next one. */
        const size_t rss_now = governor.snapshot(true).process_rss;
        const size_t embree_held = governor.embree_held_at_refusal();
        const size_t heap_held = governor.embree_heap_at_refusal();
        const size_t rss_grew = std::max(governor.embree_refused_at_rss(), rss_before) -
                                rss_before;
        const size_t embree_grew = (embree_held > embree_before) ? embree_held - embree_before :
                                                                   size_t(0);
        const size_t heap_grew = (heap_before > 0 && heap_held > heap_before) ?
                                     heap_held - heap_before :
                                     size_t(0);
        const size_t grew = std::max({rss_grew, embree_grew, heap_grew});
        const size_t still_held = (rss_now > rss_before) ? rss_now - rss_before : 0;
        const size_t needed = grew + refused;
        shortfall = governor.ram_shortfall(needed > still_held ? needed - still_held : 0);
        retry_as_is = shortfall == 0;
        if (!retry_as_is) {
          LOG_BICYCLES_WARNING << "Bicycles: the failed BVH build grew this process by "
                               << string_human_readable_size(grew) << " (RSS "
                               << string_human_readable_size(rss_grew) << ", heap in use "
                               << ((heap_before > 0) ?
                              string_human_readable_size(heap_grew) :
                              string("unknown on ") +
                                  memory_heap_allocator_name(memory_heap_allocator()))
                               << ", Embree "
                               << string_human_readable_size(embree_grew)
                               << ") before it was refused; building it again needs "
                               << string_human_readable_size(shortfall) << " more room. "
                               << governor.describe();
        }
      }
      else {
        /* Embree itself ran out of memory: the governor knows nothing of what it held. */
        shortfall = governor.ram_shortfall(refused);
        retry_as_is = released >= (size_t(16) << 20);
      }
      if (retry_as_is && trims < max_trims) {
        trims++;
        LOG_BICYCLES_WARNING << "Bicycles: BVH build ran out of memory budget, gave "
                             << string_human_readable_size(released)
                             << " of freed memory back to the system, retrying. " << governor.describe();
        continue;
      }
      if (target == 0) {
        target = std::max({shortfall, 2 * refused, size_t(256) << 20});
      }
      else {
        target *= 2;
      }
      const size_t moved = spill_migrate(target, &not_moved);
      if (moved > 0) {
        moved_total += moved;
        /* spill_migrate counts the RAM it freed, which for a buffer only partly
         * written (a texture cache tile pool) is less than its size. When all it
         * could free is still short of the room the build needs, building again
         * would fail at the same point: the ladder steps down at once. */
        if (moved >= shortfall) {
          LOG_BICYCLES_WARNING << "Bicycles: BVH build ran out of memory budget, moved "
                               << string_human_readable_size(moved) << " to disk, retrying. "
                               << governor.describe();
          continue;
        }
        not_moved = "moving buffers to disk freed " + string_human_readable_size(moved) +
                    " of RAM, less than the " + string_human_readable_size(shortfall) +
                    " more the build needs";
      }
    }

    string message = string_printf("Embree BVH build failed: %s.", get_error_string(error_code));
    if (out_of_memory) {
      if (!not_moved.empty()) {
        message += " Nothing more could move to disk: " + not_moved + ".";
      }
      message += " " + governor.describe();
      string ladder_message;
      if (DegradationLadder::request_step_down(&progress, message, ladder_message)) {
        /* A lower rung of the degradation ladder is left: Scene::update takes it
         * and updates the scene again, so this is not the end of the render. */
        LOG_BICYCLES_WARNING << "Bicycles: " << message << " Stepping down the degradation ladder.";
        progress.set_error(ladder_message);
        return;
      }
      std::string scratch_reason;
      if (!disk_mode.on && governor.embree_host_allocator_installed() &&
          !governor.scratch_dir().empty() &&
          spill_scratch_usable(governor.scratch_dir(), size_t(64) << 20, &scratch_reason))
      {
        disk_mode.on = true;
        governor.embree_to_disk_begin();
        if (scene) {
          rtcReleaseScene(scene);
          scene = nullptr;
        }
        governor.release_free_heap();
        LOG_BICYCLES_WARNING << "Bicycles: " << message
                             << " Building the BVH again with Embree's memory that does not fit "
                                "the budget on the scratch disk (slower, the same picture).";
        continue;
      }
      if (!governor.embree_host_allocator_installed()) {
        message += " Embree's own memory cannot move to disk: this Embree lacks Bicycles' patch "
                   "(tools/bicycles/embree).";
      }
      else if (governor.scratch_dir().empty()) {
        message += " Embree's own memory cannot move to disk: no scratch directory "
                   "(BICYCLES_SCRATCH is empty).";
      }
      else if (!disk_mode.on) {
        message += " Embree's own memory cannot move to disk: " + scratch_reason + ".";
      }
      else if (!spill_scratch_usable(
                   governor.scratch_dir(), governor.embree_last_refused_bytes(), &scratch_reason))
      {
        message += " Embree's own memory was moving to disk: " + scratch_reason + ".";
      }
      message += " " + fur_ladder_kept_picture_note();
    }
    LOG_ERROR << message;
    progress.set_error(message);
    return;
  }
}

RTCError BVHEmbree::build_scene(Progress &progress)
{
  /* Clear any error left over from an earlier build on this thread. */
  rtcGetDeviceError(rtc_device);

  if (scene) {
    rtcReleaseScene(scene);
    scene = nullptr;
  }

  const bool dynamic = params.bvh_type == BVH_TYPE_DYNAMIC;
  const bool compact = params.use_compact_structure;

  scene = rtcNewScene(rtc_device);
  if (scene == nullptr) {
    return rtcGetDeviceError(rtc_device);
  }
  const RTCSceneFlags scene_flags = (dynamic ? RTC_SCENE_FLAG_DYNAMIC : RTC_SCENE_FLAG_NONE) |
                                    (compact ? RTC_SCENE_FLAG_COMPACT : RTC_SCENE_FLAG_NONE) |
                                    RTC_SCENE_FLAG_ROBUST |
                                    RTC_SCENE_FLAG_FILTER_FUNCTION_IN_ARGUMENTS;
  rtcSetSceneFlags(scene, scene_flags);
  build_quality = dynamic ? RTC_BUILD_QUALITY_LOW :
                            (params.use_spatial_split ? RTC_BUILD_QUALITY_HIGH :
                                                        RTC_BUILD_QUALITY_MEDIUM);
  if (build_quality == RTC_BUILD_QUALITY_HIGH && rtc_device_is_sycl) {
    /* To work around a known issue in the Intel GPU driver regarding the High
     * quality BVH build option, we reduce it to Medium. There is no impact on
     * render quality from this change. There is a small expected performance
     * impact on intersection speed and BVH building speed, but this is
     * unavoidable at the moment - using High quality leads to crashes, so we
     * have no choice. This workaround can be removed once the fix appears in
     * public drivers and we raise the minimum oneAPI backend driver version
     * accordingly. */
    /* This workaround is applied only to GPU, per Sergey. See #158123. */
    LOG_INFO
        << "Due to a known issue in Intel GPU drivers, overriding RTC_BUILD_QUALITY_HIGH to "
           "RTC_BUILD_QUALITY_MEDIUM to prevent crashes. This workaround will be removed only "
           "in a future Blender release.";
    build_quality = RTC_BUILD_QUALITY_MEDIUM;
  }
  rtcSetSceneBuildQuality(scene, build_quality);

  int i = 0;
  for (Object *ob : objects) {
    if (params.top_level) {
      if (!ob->is_traceable()) {
        ++i;
        continue;
      }
      if (!ob->get_geometry()->is_instanced()) {
        add_object(ob, i);
      }
      else {
        add_instance(ob, i);
      }
    }
    else {
      add_object(ob, i);
    }
    ++i;
    if (progress.get_cancel()) {
      return RTC_ERROR_NONE;
    }
    /* Bicycles: a refused buffer allocation fails the attempt here, before
     * the commit builds on incomplete geometry. */
    const RTCError error_code = rtcGetDeviceError(rtc_device);
    if (error_code != RTC_ERROR_NONE) {
      return error_code;
    }
  }

  if (progress.get_cancel()) {
    return RTC_ERROR_NONE;
  }

  rtcSetSceneProgressMonitorFunction(scene, rtc_progress_func, &progress);
  rtcCommitScene(scene);

  return rtcGetDeviceError(rtc_device);
}

const char *BVHEmbree::get_error_string(RTCError error_code)
{
#  if RTC_VERSION >= 40303
  return rtcGetErrorString(error_code);
#  else
  switch (error_code) {
    case RTC_ERROR_NONE:
      return "no error";
    case RTC_ERROR_UNKNOWN:
      return "unknown error";
    case RTC_ERROR_INVALID_ARGUMENT:
      return "invalid argument error";
    case RTC_ERROR_INVALID_OPERATION:
      return "invalid operation error";
    case RTC_ERROR_OUT_OF_MEMORY:
      return "out of memory error";
    case RTC_ERROR_UNSUPPORTED_CPU:
      return "unsupported cpu error";
    case RTC_ERROR_CANCELLED:
      return "cancelled";
    default:
      /* We should never end here unless enum for RTC errors would change. */
      return "unknown error";
  }
#  endif
}

#  if defined(WITH_EMBREE_GPU) && RTC_VERSION >= 40302
/* offload_scenes_to_gpu() uses rtcGetDeviceError() which also resets Embree error status,
 * we propagate its value so it doesn't get lost. */
RTCError BVHEmbree::offload_scenes_to_gpu(const vector<RTCScene> &scenes)
{
  /* Having BVH on GPU is more performance-critical than texture data.
   * In order to ensure good performance even when running out of GPU
   * memory, we force BVH to migrate to GPU before allocating other textures
   * that may not fit. */
  for (const RTCScene &embree_scene : scenes) {
    RTCSceneFlags scene_flags = rtcGetSceneFlags(embree_scene);
    scene_flags = scene_flags | RTC_SCENE_FLAG_PREFETCH_USM_SHARED_ON_GPU;
    rtcSetSceneFlags(embree_scene, scene_flags);
    rtcCommitScene(embree_scene);
    /* In case of any errors from Embree, we should stop
     * the execution and propagate the error. */
    RTCError error_code = rtcGetDeviceError(rtc_device);
    if (error_code != RTC_ERROR_NONE) {
      return error_code;
    }
  }
  return RTC_ERROR_NONE;
}
#  endif

void BVHEmbree::add_object(Object *ob, const int i)
{
  Geometry *geom = ob->get_geometry();

  if (geom->is_mesh() || geom->is_volume()) {
    Mesh *mesh = static_cast<Mesh *>(geom);
    if (mesh->num_triangles() > 0) {
      add_triangles(ob, mesh, i);
    }
  }
  else if (geom->is_hair()) {
    Hair *hair = static_cast<Hair *>(geom);
    if (hair->is_traceable()) {
      add_curves(ob, hair, i);
    }
  }
  else if (geom->is_pointcloud()) {
    PointCloud *pointcloud = static_cast<PointCloud *>(geom);
    if (pointcloud->num_points() > 0) {
      add_points(ob, pointcloud, i);
    }
  }
}

void BVHEmbree::add_instance(Object *ob, const int i)
{
  BVHEmbree *instance_bvh = static_cast<BVHEmbree *>(ob->get_geometry()->bvh.get());
  assert(instance_bvh != nullptr);

  const size_t num_object_motion_steps = ob->use_motion() ? ob->get_motion().size() : 1;
  const size_t num_motion_steps = min(num_object_motion_steps, (size_t)RTC_MAX_TIME_STEP_COUNT);
  assert(num_object_motion_steps <= RTC_MAX_TIME_STEP_COUNT);

  RTCGeometry geom_id = rtcNewGeometry(rtc_device, RTC_GEOMETRY_TYPE_INSTANCE);
  rtcSetGeometryInstancedScene(geom_id, instance_bvh->scene);
  rtcSetGeometryTimeStepCount(geom_id, num_motion_steps);

  if (ob->use_motion()) {
    array<DecomposedTransform> decomp(ob->get_motion().size());
    transform_motion_decompose(decomp.data(), ob->get_motion().data(), ob->get_motion().size());
    for (size_t step = 0; step < num_motion_steps; ++step) {
      RTCQuaternionDecomposition rtc_decomp;
      rtcInitQuaternionDecomposition(&rtc_decomp);
      rtcQuaternionDecompositionSetQuaternion(
          &rtc_decomp, decomp[step].x.w, decomp[step].x.x, decomp[step].x.y, decomp[step].x.z);
      rtcQuaternionDecompositionSetScale(
          &rtc_decomp, decomp[step].y.w, decomp[step].z.w, decomp[step].w.w);
      rtcQuaternionDecompositionSetTranslation(
          &rtc_decomp, decomp[step].y.x, decomp[step].y.y, decomp[step].y.z);
      rtcQuaternionDecompositionSetSkew(
          &rtc_decomp, decomp[step].z.x, decomp[step].z.y, decomp[step].w.x);
      rtcSetGeometryTransformQuaternion(geom_id, step, &rtc_decomp);
    }
  }
  else {
    rtcSetGeometryTransform(
        geom_id, 0, RTC_FORMAT_FLOAT3X4_ROW_MAJOR, (const float *)&ob->get_tfm());
  }

  rtcSetGeometryUserData(geom_id,
#  if RTC_VERSION >= 40400
                         (void *)rtcGetSceneTraversable(instance_bvh->scene)
#  else
                         (void *)instance_bvh->scene
#  endif
  );

  rtcSetGeometryMask(geom_id, ob->visibility_for_tracing());
  rtcSetGeometryEnableFilterFunctionFromArguments(geom_id, true);

  rtcCommitGeometry(geom_id);
  rtcAttachGeometryByID(scene, geom_id, i * 2);
  rtcReleaseGeometry(geom_id);
}

void BVHEmbree::add_triangles(const Object *ob, const Mesh *mesh, const int i)
{
  const size_t prim_offset = mesh->prim_offset;

  const Attribute *attr_P = nullptr;
  size_t num_motion_steps = 1;
  if (mesh->has_motion_blur()) {
    attr_P = mesh->attributes.find(ATTR_STD_POSITION);
    if (attr_P->has_motion()) {
      num_motion_steps = mesh->get_motion_steps();
    }
  }

  assert(num_motion_steps <= RTC_MAX_TIME_STEP_COUNT);
  num_motion_steps = min(num_motion_steps, (size_t)RTC_MAX_TIME_STEP_COUNT);

  const size_t num_triangles = mesh->num_triangles();

  RTCGeometry geom_id = rtcNewGeometry(rtc_device, RTC_GEOMETRY_TYPE_TRIANGLE);
  rtcSetGeometryBuildQuality(geom_id, build_quality);
  rtcSetGeometryTimeStepCount(geom_id, num_motion_steps);

  const int *triangles = mesh->get_triangles().data();
  if (!rtc_device_is_sycl) {
    rtcSetSharedGeometryBuffer(geom_id,
                               RTC_BUFFER_TYPE_INDEX,
                               0,
                               RTC_FORMAT_UINT3,
                               triangles,
                               0,
                               sizeof(int) * 3,
                               num_triangles);
  }
  else {
    /* NOTE(sirgienko): If the Embree device is a SYCL device, then Embree execution will
     * happen on GPU, and we cannot use standard host pointers at this point. So instead
     * of making a shared geometry buffer - a new Embree buffer will be created and data
     * will be copied. */
    int *triangles_buffer = nullptr;
#  if RTC_VERSION >= 40400
    rtcSetNewGeometryBufferHostDevice(
#  else
    triangles_buffer = (int *)rtcSetNewGeometryBuffer(
#  endif
        geom_id,
        RTC_BUFFER_TYPE_INDEX,
        0,
        RTC_FORMAT_UINT3,
        sizeof(int) * 3,
        num_triangles
#  if RTC_VERSION >= 40400
        ,
        (void **)(&triangles_buffer),
        nullptr
#  endif
    );
    assert(triangles_buffer);
    if (triangles_buffer) {
      static_assert(sizeof(int) == sizeof(uint));
      std::memcpy(triangles_buffer, triangles, sizeof(int) * 3 * (num_triangles));
    }
  }
  set_tri_vertex_buffer(geom_id, mesh, false);

  rtcSetGeometryUserData(geom_id, (void *)prim_offset);
  rtcSetGeometryMask(geom_id, ob->visibility_for_tracing());
  rtcSetGeometryEnableFilterFunctionFromArguments(geom_id, true);

  rtcCommitGeometry(geom_id);
  rtcAttachGeometryByID(scene, geom_id, i * 2);
  rtcReleaseGeometry(geom_id);
}

void BVHEmbree::set_tri_vertex_buffer(RTCGeometry geom_id, const Mesh *mesh, const bool update)
{
  const Attribute *attr_P = mesh->attributes.find(ATTR_STD_POSITION);
  size_t num_motion_steps = 1;
  if (mesh->has_motion_blur() && attr_P->has_motion()) {
    num_motion_steps = mesh->get_motion_steps();
    if (num_motion_steps > RTC_MAX_TIME_STEP_COUNT) {
      assert(0);
      num_motion_steps = RTC_MAX_TIME_STEP_COUNT;
    }
  }
  const size_t num_verts = mesh->num_verts();

  for (int t = 0; t < num_motion_steps; ++t) {
    const packed_float3 *verts = attr_P->data_at_time_step<packed_float3>(t, num_motion_steps);

    if (update) {
      rtcUpdateGeometryBuffer(geom_id, RTC_BUFFER_TYPE_VERTEX, t);
    }
    else {
      if (!rtc_device_is_sycl) {
        rtcSetSharedGeometryBuffer(geom_id,
                                   RTC_BUFFER_TYPE_VERTEX,
                                   t,
                                   RTC_FORMAT_FLOAT3,
                                   verts,
                                   0,
                                   sizeof(packed_float3),
                                   num_verts);
      }
      else {
        /* NOTE(sirgienko): If the Embree device is a SYCL device, then Embree execution will
         * happen on GPU, and we cannot use standard host pointers at this point. So instead
         * of making a shared geometry buffer - a new Embree buffer will be created and data
         * will be copied. */
        /* As float3 is packed on GPU side, we map it to packed_float3. */
        /* There is no need for additional padding in rtcSetNewGeometryBuffer since Embree 3.6:
         * "Fixed automatic vertex buffer padding when using rtcSetNewGeometry API function". */
        packed_float3 *verts_buffer = nullptr;
#  if RTC_VERSION >= 40400
        rtcSetNewGeometryBufferHostDevice(
#  else
        verts_buffer = (packed_float3 *)rtcSetNewGeometryBuffer(
#  endif
            geom_id,
            RTC_BUFFER_TYPE_VERTEX,
            t,
            RTC_FORMAT_FLOAT3,
            sizeof(packed_float3),
            num_verts
#  if RTC_VERSION >= 40400
            ,
            (void **)(&verts_buffer),
            nullptr
#  endif
        );
        assert(verts_buffer);
        if (verts_buffer) {
          for (size_t i = (size_t)0; i < num_verts; ++i) {
            verts_buffer[i].x = verts[i].x;
            verts_buffer[i].y = verts[i].y;
            verts_buffer[i].z = verts[i].z;
          }
        }
      }
    }
  }
}

/**
 * Packs the hair motion curve data control variables (CVs) into float4s as [x y z radius]
 */
template<typename T>
void pack_motion_verts(const size_t num_curves,
                       const Hair *hair,
                       const T *verts,
                       const float *curve_radius,
                       float4 *rtc_verts,
                       CurveShapeType curve_shape)
{
  for (size_t j = 0; j < num_curves; ++j) {
    const Hair::Curve c = hair->get_curve(j);
    int fk = c.first_key;

    if (curve_shape == CURVE_THICK_LINEAR) {
      for (int k = 0; k < c.num_keys; ++k, ++fk) {
        rtc_verts[k].x = verts[fk].x;
        rtc_verts[k].y = verts[fk].y;
        rtc_verts[k].z = verts[fk].z;
        rtc_verts[k].w = curve_radius[fk];
      }
      rtc_verts += c.num_keys;
    }
    else {
      for (int k = 1; k < c.num_keys + 1; ++k, ++fk) {
        rtc_verts[k].x = verts[fk].x;
        rtc_verts[k].y = verts[fk].y;
        rtc_verts[k].z = verts[fk].z;
        rtc_verts[k].w = curve_radius[fk];
      }
      /* Duplicate Embree's Catmull-Rom spline CVs at the start and end of each curve. */
      rtc_verts[0] = rtc_verts[1];
      rtc_verts[c.num_keys + 1] = rtc_verts[c.num_keys];
      rtc_verts += c.num_keys + 2;
    }
  }
}

bool BVHEmbree::set_curve_vertex_buffer(RTCGeometry geom_id, const Hair *hair, const bool update)
{
  const Attribute *attr_P = hair->attributes.find(ATTR_STD_POSITION);
  const Attribute *attr_R = hair->attributes.find(ATTR_STD_RADIUS);
  size_t num_motion_steps = 1;
  if (hair->has_motion_blur() && attr_P->has_motion()) {
    num_motion_steps = hair->get_motion_steps();
  }

  const size_t num_curves = hair->num_curves();
  size_t num_keys = 0;
  for (size_t j = 0; j < num_curves; ++j) {
    const Hair::Curve c = hair->get_curve(j);
    num_keys += c.num_keys;
  }

  /* Catmull-Rom splines need extra CVs at the beginning and end of each curve.
   * Bicycles: linear curves do not, so their buffer holds only their keys. */
  size_t num_keys_embree = num_keys;
  if (hair->curve_shape != CURVE_THICK_LINEAR) {
    num_keys_embree += num_curves * 2;
  }

  /* Bicycles (plan item 3): when the scene update filled the device's curve
   * key table before the BVH build, Embree reads the keys there instead of
   * holding a copy of every key at every motion step. Linear curves need
   * exactly the table's keys (position and radius, no extra CVs); Catmull-Rom
   * curves and ribbons need their extra CVs, which a padded hair's table holds
   * in the same layout as Embree's own copy below (`Hair::pad_device_keys`). */
  const bool layout_shareable = hair->curve_shape == CURVE_THICK_LINEAR ||
                                (hair->pad_device_keys &&
                                 hair->num_device_keys() == num_keys_embree);
  const float4 *shared_keys = (layout_shareable && !rtc_device_is_sycl) ? hair->device_keys :
                                                                          nullptr;
  if (shared_keys != nullptr) {
    for (int t = 0; t < num_motion_steps; ++t) {
      const int attr_step = attr_P->time_step_to_attr_step(t, num_motion_steps);
      rtcSetSharedGeometryBuffer(geom_id,
                                 RTC_BUFFER_TYPE_VERTEX,
                                 t,
                                 RTC_FORMAT_FLOAT4,
                                 shared_keys + size_t(attr_step) * num_keys_embree,
                                 0,
                                 sizeof(float4),
                                 num_keys_embree);
      if (update) {
        rtcUpdateGeometryBuffer(geom_id, RTC_BUFFER_TYPE_VERTEX, t);
      }
    }
    const_cast<Hair *>(hair)->embree_shared_keys = shared_keys;
    return true;
  }
  /* A buffer shared before is the device's: never write into it, take one of
   * Embree's own. */
  const bool reuse_buffers = update && hair->embree_shared_keys == nullptr;
  const_cast<Hair *>(hair)->embree_shared_keys = nullptr;

  /* Copy the CV data to Embree */
  for (int t = 0; t < num_motion_steps; ++t) {
    float4 *rtc_verts = nullptr;
    if (reuse_buffers) {
      rtc_verts = (float4 *)rtcGetGeometryBufferData(geom_id, RTC_BUFFER_TYPE_VERTEX, t);
    }
    else {
#  if RTC_VERSION >= 40400
      rtcSetNewGeometryBufferHostDevice(
#  else
      rtc_verts = (float4 *)rtcSetNewGeometryBuffer(
#  endif
          geom_id,
          RTC_BUFFER_TYPE_VERTEX,
          t,
          RTC_FORMAT_FLOAT4,
          sizeof(float) * 4,
          num_keys_embree
#  if RTC_VERSION >= 40400
          ,
          (void **)(&rtc_verts),
          nullptr
#  endif
      );
    }

    if (rtc_verts == nullptr) {
      /* Bicycles: the memory governor refused the buffer. The error stays set
       * on the device and fails this build attempt; committing the geometry
       * without this time step's vertices makes Embree read buffers it never
       * got (a crash in rtcCommitGeometry, seen through Blender after the
       * degradation ladder's linear curves rung, 19/12/2026). */
      LOG_BICYCLES_WARNING << "Bicycles: the memory budget refused Embree a curve vertex buffer of "
                           << string_human_readable_size(sizeof(float) * 4 * num_keys_embree)
                           << " (motion step " << (t + 1) << " of " << num_motion_steps
                           << "); this BVH build attempt fails before its geometry is committed.";
      return false;
    }
    {
      const size_t num_curves = hair->num_curves();
      pack_motion_verts<packed_float3>(
          num_curves,
          hair,
          attr_P->data_at_time_step<packed_float3>(t, num_motion_steps),
          attr_R->data_at_time_step<float>(t, num_motion_steps),
          rtc_verts,
          hair->curve_shape);
    }

    if (update) {
      rtcUpdateGeometryBuffer(geom_id, RTC_BUFFER_TYPE_VERTEX, t);
    }
  }
  return true;
}

bool BVHEmbree::set_point_vertex_buffer(RTCGeometry geom_id,
                                        const PointCloud *pointcloud,
                                        const bool update)
{
  const Attribute *attr_P = pointcloud->attributes.find(ATTR_STD_POSITION);
  const Attribute *attr_R = pointcloud->attributes.find(ATTR_STD_RADIUS);
  size_t num_motion_steps = 1;
  if (pointcloud->has_motion_blur() && attr_P->has_motion()) {
    num_motion_steps = pointcloud->get_motion_steps();
  }

  const size_t num_points = pointcloud->num_points();

  /* Copy the point data to Embree. */
  for (int t = 0; t < num_motion_steps; ++t) {

    float4 *rtc_verts = nullptr;
    if (update) {
      rtc_verts = (float4 *)rtcGetGeometryBufferData(geom_id, RTC_BUFFER_TYPE_VERTEX, t);
    }
    else {
#  if RTC_VERSION >= 40400
      rtcSetNewGeometryBufferHostDevice(
#  else
      rtc_verts = (float4 *)rtcSetNewGeometryBuffer(
#  endif
          geom_id,
          RTC_BUFFER_TYPE_VERTEX,
          t,
          RTC_FORMAT_FLOAT4,
          sizeof(float) * 4,
          num_points
#  if RTC_VERSION >= 40400
          ,
          (void **)(&rtc_verts),
          nullptr
#  endif
      );
    }

    if (rtc_verts == nullptr) {
      /* Bicycles: refused by the memory governor, as for curves. */
      LOG_BICYCLES_WARNING << "Bicycles: the memory budget refused Embree a point vertex buffer of "
                           << string_human_readable_size(sizeof(float) * 4 * num_points)
                           << " (motion step " << (t + 1) << " of " << num_motion_steps
                           << "); this BVH build attempt fails before its geometry is committed.";
      return false;
    }
    {
      const packed_float3 *verts = attr_P->data_at_time_step<packed_float3>(t, num_motion_steps);
      const float *radius = attr_R->data_at_time_step<float>(t, num_motion_steps);
      for (size_t j = 0; j < num_points; ++j) {
        rtc_verts[j] = make_float4(float3(verts[j]), radius[j]);
      }
    }

    if (update) {
      rtcUpdateGeometryBuffer(geom_id, RTC_BUFFER_TYPE_VERTEX, t);
    }
  }
  return true;
}

void BVHEmbree::add_points(const Object *ob, const PointCloud *pointcloud, const int i)
{
  const size_t prim_offset = pointcloud->prim_offset;

  size_t num_motion_steps = 1;
  if (pointcloud->has_motion_blur()) {
    const Attribute *attr_P = pointcloud->attributes.find(ATTR_STD_POSITION);
    if (attr_P->has_motion()) {
      num_motion_steps = pointcloud->get_motion_steps();
    }
  }

  const enum RTCGeometryType type = RTC_GEOMETRY_TYPE_SPHERE_POINT;

  RTCGeometry geom_id = rtcNewGeometry(rtc_device, type);

  rtcSetGeometryBuildQuality(geom_id, build_quality);
  rtcSetGeometryTimeStepCount(geom_id, num_motion_steps);

  if (!set_point_vertex_buffer(geom_id, pointcloud, false)) {
    /* Bicycles: a refused vertex buffer; the error stays set on the device. */
    rtcReleaseGeometry(geom_id);
    return;
  }

  rtcSetGeometryUserData(geom_id, (void *)prim_offset);
  rtcSetGeometryMask(geom_id, ob->visibility_for_tracing());
  rtcSetGeometryEnableFilterFunctionFromArguments(geom_id, true);

  rtcCommitGeometry(geom_id);
  rtcAttachGeometryByID(scene, geom_id, i * 2);
  rtcReleaseGeometry(geom_id);
}

void BVHEmbree::add_curves(const Object *ob, const Hair *hair, const int i)
{
  const size_t prim_offset = hair->curve_segment_offset;

  const Attribute *attr_P = hair->attributes.find(ATTR_STD_POSITION);
  size_t num_motion_steps = 1;
  if (hair->has_motion_blur() && attr_P->has_motion()) {
    num_motion_steps = hair->get_motion_steps();
  }

  assert(num_motion_steps <= RTC_MAX_TIME_STEP_COUNT);
  num_motion_steps = min(num_motion_steps, (size_t)RTC_MAX_TIME_STEP_COUNT);

  const size_t num_curves = hair->num_curves();
  size_t num_segments = 0;
  for (size_t j = 0; j < num_curves; ++j) {
    const Hair::Curve c = hair->get_curve(j);
    assert(c.num_segments() > 0);
    num_segments += c.num_segments();
  }

  const enum RTCGeometryType type = (hair->curve_shape == CURVE_THICK_LINEAR ?
                                         RTC_GEOMETRY_TYPE_ROUND_LINEAR_CURVE :
                                     hair->curve_shape == CURVE_RIBBON ?
                                         RTC_GEOMETRY_TYPE_FLAT_CATMULL_ROM_CURVE :
                                         RTC_GEOMETRY_TYPE_ROUND_CATMULL_ROM_CURVE);

  RTCGeometry geom_id = rtcNewGeometry(rtc_device, type);
  rtcSetGeometryTessellationRate(geom_id, params.curve_subdivisions + 1);
  unsigned *rtc_indices = nullptr;
#  if RTC_VERSION >= 40400
  rtcSetNewGeometryBufferHostDevice(
#  else
  rtc_indices = (unsigned *)rtcSetNewGeometryBuffer(
#  endif
      geom_id,
      RTC_BUFFER_TYPE_INDEX,
      0,
      RTC_FORMAT_UINT,
      sizeof(int),
      num_segments
#  if RTC_VERSION >= 40400
      ,
      (void **)(&rtc_indices),
      nullptr
#  endif
  );

  if (rtc_indices == nullptr) {
    /* Bicycles: the memory governor refused the buffer. The error stays set
     * on the device and fails this build attempt. */
    rtcReleaseGeometry(geom_id);
    return;
  }

  size_t rtc_index = 0;
  for (size_t j = 0; j < num_curves; ++j) {
    const Hair::Curve c = hair->get_curve(j);
    for (size_t k = 0; k < c.num_segments(); ++k) {
      rtc_indices[rtc_index] = c.first_key + k;
      if (hair->curve_shape != CURVE_THICK_LINEAR) {
        /* Room for extra CVs at Catmull-Rom splines. */
        rtc_indices[rtc_index] += j * 2;
      }

      ++rtc_index;
    }
  }

  rtcSetGeometryBuildQuality(geom_id, build_quality);
  rtcSetGeometryTimeStepCount(geom_id, num_motion_steps);

  if (!set_curve_vertex_buffer(geom_id, hair, false)) {
    /* Bicycles: a refused vertex buffer; the error stays set on the device
     * and fails this build attempt, as a refused index buffer above. */
    rtcReleaseGeometry(geom_id);
    return;
  }

  rtcSetGeometryUserData(geom_id, (void *)prim_offset);
  rtcSetGeometryMask(geom_id, ob->visibility_for_tracing());
  rtcSetGeometryEnableFilterFunctionFromArguments(geom_id, true);

  rtcCommitGeometry(geom_id);
  rtcAttachGeometryByID(scene, geom_id, i * 2 + 1);
  rtcReleaseGeometry(geom_id);
}

void BVHEmbree::refit(Progress &progress)
{
  progress.set_substatus("Refitting BVH nodes");

  /* Update all vertex buffers, then tell Embree to rebuild/-fit the BVHs. */
  unsigned geom_id = 0;
  for (Object *ob : objects) {
    if (!params.top_level || (ob->is_traceable() && !ob->get_geometry()->is_instanced())) {
      Geometry *geom = ob->get_geometry();

      if (geom->is_mesh() || geom->is_volume()) {
        Mesh *mesh = static_cast<Mesh *>(geom);
        if (mesh->num_triangles() > 0) {
          RTCGeometry geom = rtcGetGeometry(scene, geom_id);
          set_tri_vertex_buffer(geom, mesh, true);
          rtcSetGeometryUserData(geom, (void *)mesh->prim_offset);
          rtcCommitGeometry(geom);
        }
      }
      else if (geom->is_hair()) {
        Hair *hair = static_cast<Hair *>(geom);
        if (hair->is_traceable()) {
          RTCGeometry geom = rtcGetGeometry(scene, geom_id + 1);
          set_curve_vertex_buffer(geom, hair, true);
          rtcSetGeometryUserData(geom, (void *)hair->curve_segment_offset);
          rtcCommitGeometry(geom);
        }
      }
      else if (geom->is_pointcloud()) {
        PointCloud *pointcloud = static_cast<PointCloud *>(geom);
        if (pointcloud->num_points() > 0) {
          RTCGeometry geom = rtcGetGeometry(scene, geom_id);
          set_point_vertex_buffer(geom, pointcloud, true);
          rtcCommitGeometry(geom);
        }
      }
    }
    geom_id += 2;
  }

  rtcCommitScene(scene);
}

CCL_NAMESPACE_END

#endif /* WITH_EMBREE */
