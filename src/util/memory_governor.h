/* SPDX-FileCopyrightText: 2026 Bicycles authors
 *
 * SPDX-License-Identifier: Apache-2.0 */

/* Bicycles memory governor.
 *
 * Decides whether a large allocation may live in RAM, using the tightest of:
 * - a user cap (BICYCLES_MEMORY_CAP_GB, or set_user_cap),
 * - the cgroup memory limit of this process (v2, falling back to v1),
 * - the system's MemAvailable.
 *
 * Large host allocations that do not fit are placed in file-backed memory on a
 * scratch disk (see util/spill_alloc.h), so the kernel pages them out instead of
 * killing the process. Embree allocations are checked through its memory
 * monitor, so a BVH build that would exceed the budget fails cleanly with an
 * error instead of being OOM-killed. */

#pragma once

#include <atomic>
#include <functional>
#include <cstddef>
#include <cstdint>
#include <mutex>
#include <string>

#include "util/defines.h"

CCL_NAMESPACE_BEGIN

struct MemorySnapshot {
  /* Resident set size of this process. */
  size_t process_rss = 0;
  /* MemAvailable from /proc/meminfo. */
  size_t system_available = 0;
  /* cgroup limit and usage, SIZE_MAX / 0 when there is no limit. */
  size_t cgroup_limit = SIZE_MAX;
  size_t cgroup_usage = 0;
};

class MemoryGovernor {
 public:
  static MemoryGovernor &instance();

  /* Hard cap on this process, 0 for none. */
  void set_user_cap(size_t bytes);
  size_t user_cap() const;

  /* RAM kept free at all times, for the OS, the host application and stacks. */
  void set_headroom(size_t bytes);
  size_t headroom() const;

  /* Directory for file-backed spill. Empty disables spilling. */
  void set_scratch_dir(const std::string &dir);
  std::string scratch_dir() const;

  /* Allocations smaller than this always use RAM. */
  void set_spill_min_size(size_t bytes);
  size_t spill_min_size() const;

  /* Current measurements, refreshed at most every few milliseconds. */
  MemorySnapshot snapshot(bool force_refresh = false) const;

  /* Total RAM this process may use. */
  size_t budget() const;

  /* True when `bytes` more of RAM fits inside the budget and leaves the headroom. */
  bool fits_in_ram(size_t bytes) const;
  /* RAM that would have to be freed for `bytes` more to fit, 0 when it fits. */
  size_t ram_shortfall(size_t bytes) const;

  /* Embree memory monitor hook. Returns false to make Embree fail the allocation. */
  bool embree_monitor(int64_t bytes);
  /* Plan item 0: Embree's own memory on the scratch disk. With Embree built
   * with Bicycles' patch (tools/bicycles/embree), Embree takes its blocks
   * through the governor's allocator; while a BVH build is in disk mode
   * (`EmbreeToDiskScope`), a block the budget would refuse is mapped from a
   * scratch file instead, as large host buffers spill. Installed once per
   * process; false when this Embree lacks the hook (a stock Embree). */
  static bool embree_host_allocator_installed();
  /* Whether a block of `bytes` the budget refuses can go to disk now: a build
   * in disk mode, the hook installed, the scratch disk able to take it. */
  bool embree_to_disk_possible(size_t bytes) const;
  void embree_to_disk_begin();
  void embree_to_disk_end();
  bool embree_to_disk_active() const;
  /* Bytes of Embree's memory on the scratch disk now, and at most at once. */
  size_t embree_on_disk_bytes() const;
  size_t embree_on_disk_peak() const;
  void add_embree_on_disk(int64_t bytes);
  /* Bytes Embree currently holds, as reported through the monitor. */
  size_t embree_bytes() const;
  /* Set when the monitor refused an allocation since the last reset. */
  bool embree_refused() const;
  void reset_embree_refused();
  /* Size of the last allocation the monitor refused. */
  size_t embree_last_refused_bytes() const;
  /* RAM the process held when the monitor refused its last allocation: its RSS
   * plus what Embree took since the RSS was read. */
  size_t embree_refused_at_rss() const;
  /* Bytes Embree held (embree_bytes()) when the monitor refused its last allocation. */
  size_t embree_held_at_refusal() const;
  /* Heap in use (memory_read_heap_in_use()) when the monitor refused its last
   * allocation, 0 when unknown. */
  size_t embree_heap_at_refusal() const;

  /* Bytes currently placed in file-backed spill. */
  size_t spilled_bytes() const;
  void add_spilled(int64_t bytes);
  /* Most bytes on the scratch disk at once since the last reset, for render
   * reports and image metadata. */
  size_t spilled_peak() const;
  void reset_spilled_peak();

  /* Returns memory the allocator holds freed but not given back to the system,
   * so RSS counts only what is in use: glibc's malloc_trim, jemalloc's purge of
   * every arena when the process runs on jemalloc (Gaffer preloads it), or the
   * cleaning of TBB's caches when TBB's malloc proxy is the process's malloc
   * (Blender links it). A
   * scene update that frees many mid-sized buffers (fur dropping motion keys)
   * otherwise keeps them in this process's RSS. Returns how much the RSS
   * dropped. */
  size_t release_free_heap();

  /* One line for logs and render metadata. */
  std::string describe() const;

 private:
  MemoryGovernor();
  void load_environment();
  void refresh() const;

  mutable std::mutex mutex_;
  mutable MemorySnapshot snapshot_;
  mutable double snapshot_time_ = -1.0;

  size_t user_cap_ = 0;
  size_t headroom_ = size_t(2) << 30;
  size_t spill_min_size_ = size_t(64) << 20;
  std::string scratch_dir_;

  std::atomic<int64_t> embree_bytes_{0};
  mutable std::atomic<int64_t> embree_since_refresh_{0};
  std::atomic<bool> embree_refused_{false};
  std::atomic<int64_t> embree_last_refused_{0};
  std::atomic<int64_t> embree_refused_at_rss_{0};
  std::atomic<int64_t> embree_held_at_refusal_{0};
  std::atomic<int64_t> embree_heap_at_refusal_{0};
  std::atomic<int> embree_to_disk_{0};
  std::atomic<int64_t> embree_on_disk_{0};
  std::atomic<int64_t> embree_on_disk_peak_{0};
  std::atomic<int64_t> spilled_bytes_{0};
  std::atomic<int64_t> spilled_peak_{0};
};

/* Degradation ladder (plan item 2): the steps a render takes, from free to
 * visible, when it does not fit its memory budget. Moving buffers to the
 * scratch disk is the first rung (see BVHEmbree::build); the next is fur with
 * 2 motion keys (shutter open and close) instead of the skin's N.
 *
 * Scene::update opens a ladder scope around each scene update, keyed by the
 * update's Progress, and says whether a lower rung is left. When a BVH build
 * (on any thread: Cycles builds object BVHs in a task pool) still does not fit
 * after moving what it can to disk, it asks for that rung instead of stopping
 * the render, stops the update with the scope's message, and Scene::update
 * takes the rung and updates the scene again. Scopes are keyed by Progress, so
 * two sessions in one process never take each other's rungs. */
class DegradationLadder {
 public:
  /* Opens the scope of `key`. `can_step_down` says whether a lower rung is left;
   * it is asked when a build runs out of budget, since the scene's fur is only
   * made during the update. */
  static void begin(const void *key, std::function<bool()> can_step_down);
  /* Closes the scope. Returns true when a step down was asked for in it, with
   * the error message the update was stopped with. */
  static bool end(const void *key, std::string &r_message);
  /* Asks for the next rung in the scope of `key`. Returns false when there is no
   * scope or no lower rung. Otherwise returns true and sets `r_message` to the
   * error to stop the update with: `message` from the first build that asked,
   * the same text for every later one, so Scene::update can tell the step down
   * from any other error. */
  static bool request_step_down(const void *key, const std::string &message, std::string &r_message);
  /* Whether `message`, an error a host reads from the Progress `key` while the
   * scene updates, is the one a step down stops the update with: Scene::update
   * clears it and goes on to the next rung, so the host should not report it
   * as an error (GafferBicycles reads the error while the update runs). True
   * from the step down's request until the next one, or until `forget`. */
  static bool is_step_down_message(const void *key, const std::string &message);
  /* The last step down of `key` was not taken after all (no rung applied): its
   * message is the render's error. */
  static void forget(const void *key);
};

/* Most anonymous RAM this process held (memory_read_process_rss: RssAnon plus
 * RssShmem) while the sampler was alive, read every `interval_ms` from a
 * thread of its own. This is the memory the governor keeps under the budget.
 * The kernel's own peak (getrusage's ru_maxrss, VmHWM) also counts file-backed
 * pages: the program's and its libraries' code (about 65 MB for
 * bicycles_furtest, built against Ubuntu 24.04's libraries or Gaffer's) and
 * spilled buffers. The kernel can drop those, so the governor
 * leaves them out, and a peak that counts them can stand over a cap the render
 * never broke. Being sampled, the peak can miss a rise shorter than the
 * interval. For tests and render reports. */
class MemoryPeakSampler {
 public:
  explicit MemoryPeakSampler(int interval_ms = 1);
  ~MemoryPeakSampler();
  MemoryPeakSampler(const MemoryPeakSampler &) = delete;
  MemoryPeakSampler &operator=(const MemoryPeakSampler &) = delete;
  /* Most anonymous RAM seen so far, a reading taken now included. */
  size_t peak();

 private:
  void sample();
  struct Impl;
  Impl *impl_;
};

/* Low-level readers, exposed for tests. All return 0 / SIZE_MAX when unknown. */
size_t memory_read_process_rss();
size_t memory_read_mem_available();
size_t memory_read_cgroup_limit();
size_t memory_read_cgroup_usage();
/* The allocator behind this process's malloc: jemalloc when Gaffer's
 * launcher preloads it, TBB's scalable allocator when TBB's malloc proxy
 * replaces malloc (stock Blender 5.2.0 links libtbbmalloc_proxy), else glibc's
 * malloc. */
enum class HeapAllocator { GLIBC, JEMALLOC, TBB, OTHER };
HeapAllocator memory_heap_allocator();
const char *memory_heap_allocator_name(HeapAllocator allocator);
/* Bytes the process's allocator has handed out and not freed: jemalloc's
 * stats.allocated when the process runs on jemalloc, glibc's mallinfo2 (in use
 * in the arenas plus mmapped chunks) when on glibc's malloc. Unlike the RSS it
 * grows when freed memory the allocator still holds is used again. 0 when
 * unknown: TBB's scalable allocator keeps no such count. */
size_t memory_read_heap_in_use();

CCL_NAMESPACE_END
