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
  /* Bytes Embree currently holds, as reported through the monitor. */
  size_t embree_bytes() const;
  /* Set when the monitor refused an allocation since the last reset. */
  bool embree_refused() const;
  void reset_embree_refused();
  /* Size of the last allocation the monitor refused. */
  size_t embree_last_refused_bytes() const;

  /* Bytes currently placed in file-backed spill. */
  size_t spilled_bytes() const;
  void add_spilled(int64_t bytes);
  /* Most bytes on the scratch disk at once since the last reset, for render
   * reports and image metadata. */
  size_t spilled_peak() const;
  void reset_spilled_peak();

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
  std::atomic<int64_t> spilled_bytes_{0};
  std::atomic<int64_t> spilled_peak_{0};
};

/* Low-level readers, exposed for tests. All return 0 / SIZE_MAX when unknown. */
size_t memory_read_process_rss();
size_t memory_read_mem_available();
size_t memory_read_cgroup_limit();
size_t memory_read_cgroup_usage();

CCL_NAMESPACE_END
