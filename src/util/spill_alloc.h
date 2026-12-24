/* SPDX-FileCopyrightText: 2026 Bicycles authors
 *
 * SPDX-License-Identifier: Apache-2.0 */

/* File-backed allocations for large host buffers that do not fit the RAM budget.
 *
 * Two kinds of allocation are tracked here:
 * - Spilled: a shared mapping of an unlinked file in the governor's scratch
 *   directory. Under memory pressure the kernel writes its pages back to that
 *   file instead of killing the process.
 * - Movable: an anonymous mapping in RAM that can later be moved to a scratch
 *   file at the same address (spill_migrate), so its owner never sees the
 *   pointer change.
 *
 * Files disappear when the mapping is released or the process exits. */

#pragma once

#include <cstddef>
#include <string>

#include "util/defines.h"

CCL_NAMESPACE_BEGIN

/* File-backed allocation. Returns nullptr when spilling is disabled, the scratch
 * directory is missing or on a RAM file system, or the scratch disk does not
 * have `size` plus a safety margin free. */
void *spill_alloc(size_t size);

/* Anonymous allocation in RAM that spill_migrate may later move to disk.
 * Page aligned. Returns nullptr when the mapping fails. */
void *spill_alloc_movable(size_t size);

/* True when `ptr` was returned by spill_alloc or spill_alloc_movable and is
 * still live. */
bool spill_owns(const void *ptr);

/* Same, but skips the registry lookup when no live allocation is as small as
 * `size`. For hot free paths that know the allocation size. */
bool spill_owns_sized(const void *ptr, size_t size);

/* Mapped size of a live file-backed allocation (spill_alloc), 0 for any other
 * pointer. */
size_t spill_size(const void *ptr);
/* Release an allocation of either kind. Does nothing for pointers it does not own. */
void spill_free(void *ptr);

/* Plan item 0: while one of these is alive on a thread, allocations made on
 * that thread through GuardedAllocator (util_spill_try_alloc) from `min_size`
 * bytes up, rather than from the governor's spill size, are their own
 * mappings: file-backed when they do not fit the budget, else movable to disk
 * later. FurProcedural holds one while it makes a fur's keys, so a fur's many
 * chunk buffers, each below the spill size, can go to disk when the next fur
 * (a herd's next copy) needs the room. Nests; the smallest size wins. */
class SpillMinSizeScope {
 public:
  explicit SpillMinSizeScope(size_t min_size);
  ~SpillMinSizeScope();
  SpillMinSizeScope(const SpillMinSizeScope &) = delete;
  SpillMinSizeScope &operator=(const SpillMinSizeScope &) = delete;

 private:
  size_t previous_;
};

/* The size from which allocations on this thread are their own mappings: the
 * governor's spill size, or a smaller one a SpillMinSizeScope set. */
size_t spill_min_size_on_this_thread();

/* Bytes of movable allocations still in RAM. */
size_t spill_movable_bytes();

/* Moves movable allocations from RAM to scratch files, those holding the most
 * RAM first, until at least `want` bytes of RAM are freed or nothing more can
 * move. What a buffer frees is the RAM its pages hold, which can be less than
 * its size (pages never written hold none); buffers holding no RAM do not move,
 * and pages never written are not copied. Addresses do not change. Returns the
 * RAM freed, 0 outside a migration window or when nothing could move;
 * `r_reason` then says why.
 *
 * Moving copies a buffer to disk and then replaces its pages, so a write made
 * to the buffer by another thread during the copy would be lost. It is therefore
 * only allowed inside a SpillMigrationWindow, opened by code that knows no
 * thread writes movable buffers meanwhile (the object BVH builds). */
size_t spill_migrate(size_t want, std::string *r_reason = nullptr);

/* While one of these is alive, spill_migrate may move buffers. */
class SpillMigrationWindow {
 public:
  SpillMigrationWindow();
  ~SpillMigrationWindow();
  SpillMigrationWindow(const SpillMigrationWindow &) = delete;
  SpillMigrationWindow &operator=(const SpillMigrationWindow &) = delete;
};

/* Checks that `dir` can hold `size` more bytes of spill: it exists, is not a RAM
 * file system and keeps the safety margin free. Sets `r_reason` when not. */
bool spill_scratch_usable(const std::string &dir, size_t size, std::string *r_reason);

CCL_NAMESPACE_END
