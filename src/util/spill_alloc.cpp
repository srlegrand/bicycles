/* SPDX-FileCopyrightText: 2026 Bicycles authors
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "util/spill_alloc.h"

#include <algorithm>
#include <atomic>
#include <cerrno>
#include <cstdint>
#include <cstring>
#include <mutex>
#include <string>
#include <unordered_map>
#include <vector>

#ifndef _WIN32
#  include <fcntl.h>
#  include <sys/mman.h>
#  include <sys/statfs.h>
#  include <sys/statvfs.h>
#  include <unistd.h>
#endif

#include "util/log.h"
#include "util/memory_governor.h"
#include "util/string.h"

CCL_NAMESPACE_BEGIN

/* Free space always left on the scratch disk. */
static constexpr size_t SCRATCH_MARGIN = size_t(2) << 30;

/* Migration writes and syncs in pieces of this size, so the page cache never
 * holds more than this much of a buffer as dirty pages. */
static constexpr size_t MIGRATE_PIECE = size_t(64) << 20;

struct SpillEntry {
  /* Mapped length, a whole number of pages. */
  size_t size = 0;
  /* Backed by a scratch file (true) or anonymous RAM (false). */
  bool on_disk = false;
};

/* Live allocations of either kind, so frees skip the registry lookup when there are none. */
static std::atomic<int64_t> spill_live_count{0};
/* Smallest size ever registered, so sized frees of smaller blocks skip the lookup. */
static std::atomic<size_t> spill_smallest{SIZE_MAX};
/* Movable bytes still in RAM. */
static std::atomic<int64_t> spill_movable_ram{0};
/* Open migration windows. */
static std::atomic<int> spill_windows{0};

static std::mutex &spill_mutex()
{
  static std::mutex m;
  return m;
}

static std::unordered_map<const void *, SpillEntry> &spill_registry()
{
  static std::unordered_map<const void *, SpillEntry> registry;
  return registry;
}

SpillMigrationWindow::SpillMigrationWindow()
{
  spill_windows++;
}

SpillMigrationWindow::~SpillMigrationWindow()
{
  spill_windows--;
}

size_t spill_movable_bytes()
{
  return size_t(std::max<int64_t>(0, spill_movable_ram.load()));
}

bool spill_owns_sized(const void *ptr, const size_t size)
{
  if (size < spill_smallest.load()) {
    return false;
  }
  return spill_owns(ptr);
}

#ifndef _WIN32

/* tmpfs and ramfs keep their pages in RAM, so spilling there frees nothing. */
static constexpr long TMPFS_MAGIC_ = 0x01021994;
static constexpr long RAMFS_MAGIC_ = 0x858458f6;

static size_t page_round(const size_t size)
{
  const size_t page = size_t(sysconf(_SC_PAGESIZE));
  return (size + page - 1) / page * page;
}

/* `requested` is the size the caller asked for, which sized frees pass back. */
static void registry_add(void *ptr, const size_t mapped, const size_t requested, const bool on_disk)
{
  size_t smallest = spill_smallest.load();
  while (requested < smallest && !spill_smallest.compare_exchange_weak(smallest, requested)) {
  }
  {
    const std::lock_guard lock(spill_mutex());
    spill_registry()[ptr] = SpillEntry{mapped, on_disk};
  }
  spill_live_count++;
}

bool spill_scratch_usable(const std::string &dir, const size_t size, std::string *r_reason)
{
  auto fail = [&](const std::string &reason) {
    if (r_reason) {
      *r_reason = reason;
    }
    return false;
  };
  if (dir.empty()) {
    return fail("spill is disabled (BICYCLES_SCRATCH is empty)");
  }
  struct statfs fs;
  if (statfs(dir.c_str(), &fs) != 0) {
    return fail("scratch directory " + dir + " is not usable: " + strerror(errno));
  }
  if (long(fs.f_type) == TMPFS_MAGIC_ || long(fs.f_type) == RAMFS_MAGIC_) {
    return fail("scratch directory " + dir + " is on a RAM file system, spilling there frees no RAM");
  }
  struct statvfs vfs;
  if (statvfs(dir.c_str(), &vfs) != 0) {
    return fail("scratch directory " + dir + " is not usable: " + strerror(errno));
  }
  const size_t disk_free = size_t(vfs.f_bavail) * size_t(vfs.f_frsize);
  if (disk_free < size + SCRATCH_MARGIN) {
    return fail("scratch disk " + dir + " has " + string_human_readable_size(disk_free) +
                " free, " + (size ? "needs " + string_human_readable_size(size) + " plus " : "") +
                string_human_readable_size(SCRATCH_MARGIN) + " kept free");
  }
  return true;
}

/* Creates an unlinked scratch file with `size` bytes reserved. Returns -1 and
 * sets `r_reason` on failure. */
static int scratch_file(const std::string &dir, const size_t size, std::string &r_reason)
{
  if (!spill_scratch_usable(dir, size, &r_reason)) {
    return -1;
  }
  std::string templ = dir + "/bicycles-spill-XXXXXX";
  std::vector<char> path(templ.begin(), templ.end());
  path.push_back('\0');
  const int fd = mkstemp(path.data());
  if (fd < 0) {
    r_reason = "could not create a file in " + dir + ": " + strerror(errno);
    return -1;
  }
  /* Unlink at once: the file lives only as long as the mapping. */
  unlink(path.data());

  /* Reserve the blocks up front, so running out of disk fails here and not
   * later with SIGBUS when a page is first written. */
  const int err = posix_fallocate(fd, 0, off_t(size));
  if (err != 0) {
    close(fd);
    r_reason = "could not reserve " + string_human_readable_size(size) + " in " + dir + ": " +
               strerror(err);
    return -1;
  }
  return fd;
}

void *spill_alloc(const size_t size)
{
  MemoryGovernor &governor = MemoryGovernor::instance();
  if (size == 0 || governor.scratch_dir().empty()) {
    /* Spill turned off: nothing to warn about. */
    return nullptr;
  }
  const size_t mapped = page_round(size);
  std::string reason;
  const int fd = scratch_file(governor.scratch_dir(), mapped, reason);
  if (fd < 0) {
    LOG_BICYCLES_WARNING << "Bicycles: cannot spill " << string_human_readable_size(size) << ": "
                         << reason << ".";
    return nullptr;
  }

  void *ptr = mmap(nullptr, mapped, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
  close(fd);
  if (ptr == MAP_FAILED) {
    return nullptr;
  }

  registry_add(ptr, mapped, size, true);
  governor.add_spilled(int64_t(mapped));
  LOG_INFO << "Bicycles: spilled " << string_human_readable_size(size) << " to "
           << governor.scratch_dir() << ".";
  return ptr;
}

void *spill_alloc_movable(const size_t size)
{
  if (size == 0) {
    return nullptr;
  }
  const size_t mapped = page_round(size);
  void *ptr = mmap(nullptr, mapped, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
  if (ptr == MAP_FAILED) {
    return nullptr;
  }
  registry_add(ptr, mapped, size, false);
  spill_movable_ram += int64_t(mapped);
  return ptr;
}

bool spill_owns(const void *ptr)
{
  if (ptr == nullptr || spill_live_count.load() == 0) {
    return false;
  }
  const std::lock_guard lock(spill_mutex());
  return spill_registry().count(ptr) != 0;
}

size_t spill_size(const void *ptr)
{
  if (ptr == nullptr || spill_live_count.load() == 0) {
    return 0;
  }
  const std::lock_guard lock(spill_mutex());
  auto it = spill_registry().find(ptr);
  return (it == spill_registry().end() || !it->second.on_disk) ? 0 : it->second.size;
}

void spill_free(void *ptr)
{
  if (ptr == nullptr || spill_live_count.load() == 0) {
    return;
  }
  SpillEntry entry;
  {
    const std::lock_guard lock(spill_mutex());
    auto it = spill_registry().find(ptr);
    if (it == spill_registry().end()) {
      return;
    }
    entry = it->second;
    spill_registry().erase(it);
    /* Unmap under the lock, so a migration can never touch freed pages. */
    munmap(ptr, entry.size);
  }
  spill_live_count--;
  if (entry.on_disk) {
    MemoryGovernor::instance().add_spilled(-int64_t(entry.size));
  }
  else {
    spill_movable_ram -= int64_t(entry.size);
  }
}

/* Which pages of a movable buffer hold anything: for each page, whether it is
 * in RAM (`r_resident`, the RAM moving it frees) and whether it was ever
 * written (`r_written`: in RAM or swapped out; a page never written reads as
 * zeros). Buffers are not always filled: Cycles' texture cache makes its tile
 * pools 64 tiles at a time and writes each tile as the render first needs it,
 * so a 260 MiB pool can hold a single 4 MiB tile. Read from the kernel's page
 * map; returns false when it cannot be read, and the buffer then counts as
 * written and in RAM throughout. */
static bool page_map(const void *ptr,
                     const size_t size,
                     size_t &r_resident,
                     std::vector<uint8_t> &r_written)
{
  const size_t page = size_t(sysconf(_SC_PAGESIZE));
  const size_t pages = size / page;
  const int fd = open("/proc/self/pagemap", O_RDONLY | O_CLOEXEC);
  if (fd < 0) {
    return false;
  }
  r_resident = 0;
  r_written.assign(pages, 0);
  const uint64_t first = uint64_t(reinterpret_cast<uintptr_t>(ptr)) / page;
  constexpr size_t BATCH = 8192;
  uint64_t entries[BATCH];
  for (size_t done = 0; done < pages;) {
    const size_t want = std::min(BATCH, pages - done);
    const ssize_t n = pread(
        fd, entries, want * sizeof(uint64_t), off_t((first + done) * sizeof(uint64_t)));
    if (n <= 0 || size_t(n) % sizeof(uint64_t) != 0) {
      close(fd);
      return false;
    }
    const size_t got = size_t(n) / sizeof(uint64_t);
    for (size_t i = 0; i < got; i++) {
      const bool present = (entries[i] >> 63) & 1;
      const bool swapped = (entries[i] >> 62) & 1;
      if (present) {
        r_resident += page;
      }
      r_written[done + i] = present || swapped;
    }
    done += got;
  }
  close(fd);
  return true;
}

/* Copies one movable buffer to a scratch file and maps the file over it.
 * Called with the registry locked, so the buffer can not be freed meanwhile.
 * `written`, when not empty, says which pages hold anything: the others are
 * left as the file's reserved blocks, which read as zeros, as those pages do. */
static bool migrate_one(void *ptr,
                        const size_t size,
                        const std::vector<uint8_t> &written_pages,
                        const std::string &dir,
                        std::string &r_reason)
{
  const int fd = scratch_file(dir, size, r_reason);
  if (fd < 0) {
    return false;
  }
  const char *src = static_cast<const char *>(ptr);
  const size_t page = size_t(sysconf(_SC_PAGESIZE));
  const size_t pages = size / page;
  auto page_written = [&](const size_t i) {
    return written_pages.empty() || written_pages[i] != 0;
  };
  size_t unsynced_from = 0, unsynced = 0;
  for (size_t i = 0; i < pages;) {
    if (!page_written(i)) {
      i++;
      continue;
    }
    /* A run of written pages, at most a piece long. */
    size_t end = i + 1;
    while (end < pages && page_written(end) && (end - i) * page < MIGRATE_PIECE) {
      end++;
    }
    const size_t offset = i * page, length = (end - i) * page;
    size_t done = 0;
    while (done < length) {
      const ssize_t n = pwrite(fd, src + offset + done, length - done, off_t(offset + done));
      if (n < 0) {
        if (errno == EINTR) {
          continue;
        }
        r_reason = string("writing to the scratch file failed: ") + strerror(errno);
        close(fd);
        return false;
      }
      done += size_t(n);
    }
    if (unsynced == 0) {
      unsynced_from = offset;
    }
    unsynced += length;
    i = end;
    /* Write what was copied out and drop it from the page cache every piece,
     * so the copy itself does not use the RAM it is meant to free. */
    if (unsynced >= MIGRATE_PIECE || i >= pages) {
      if (fdatasync(fd) != 0) {
        r_reason = string("syncing the scratch file failed: ") + strerror(errno);
        close(fd);
        return false;
      }
      posix_fadvise(fd,
                    off_t(unsynced_from),
                    off_t(offset + length - unsynced_from),
                    POSIX_FADV_DONTNEED);
      unsynced = 0;
    }
  }
  if (unsynced > 0) {
    if (fdatasync(fd) != 0) {
      r_reason = string("syncing the scratch file failed: ") + strerror(errno);
      close(fd);
      return false;
    }
    posix_fadvise(fd, 0, off_t(size), POSIX_FADV_DONTNEED);
  }

  /* Replace the anonymous pages with the file at the same address. */
  void *mapped = mmap(ptr, size, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_FIXED, fd, 0);
  close(fd);
  if (mapped == MAP_FAILED) {
    /* MAP_FIXED failing leaves the old mapping in place. */
    r_reason = string("mapping the scratch file failed: ") + strerror(errno);
    return false;
  }
  return true;
}

size_t spill_migrate(const size_t want, std::string *r_reason)
{
  auto fail = [&](const std::string &reason) -> size_t {
    if (r_reason) {
      *r_reason = reason;
    }
    return 0;
  };
  if (spill_windows.load() == 0) {
    return fail("moving buffers to disk is only allowed while BVHs build");
  }
  MemoryGovernor &governor = MemoryGovernor::instance();
  const std::string dir = governor.scratch_dir();
  std::string reason;
  if (!spill_scratch_usable(dir, 0, &reason)) {
    return fail(reason);
  }

  const std::lock_guard lock(spill_mutex());

  /* What moving each buffer frees is the RAM it holds, not its size: a buffer
   * whose pages were never all written (a texture cache tile pool with a few
   * tiles in it) frees only those pages. Before 19/12/2026 every buffer
   * counted as its whole size, so a 260 MiB tile pool holding one 4 MiB tile
   * was taken to free 260 MiB: the build was tried again in vain, and 260 MiB
   * were written to the scratch disk to free 4 MiB. Buffers holding no RAM
   * are not moved; the others go largest in RAM first. */
  struct Candidate {
    void *ptr;
    size_t size;
    size_t resident;
    std::vector<uint8_t> written;
  };
  std::vector<Candidate> candidates;
  size_t empty_bytes = 0;
  for (const auto &item : spill_registry()) {
    if (item.second.on_disk) {
      continue;
    }
    Candidate c{const_cast<void *>(item.first), item.second.size, item.second.size, {}};
    if (!page_map(c.ptr, c.size, c.resident, c.written)) {
      c.resident = c.size;
      c.written.clear();
    }
    if (c.resident == 0) {
      empty_bytes += c.size;
      continue;
    }
    candidates.push_back(std::move(c));
  }
  if (candidates.empty()) {
    if (empty_bytes > 0) {
      return fail("the " + string_human_readable_size(empty_bytes) +
                  " of buffers that could move hold no RAM yet");
    }
    return fail("no buffer in RAM can be moved to disk");
  }
  std::sort(candidates.begin(), candidates.end(), [](const Candidate &a, const Candidate &b) {
    return a.resident > b.resident;
  });

  size_t moved = 0, moved_size = 0;
  for (const Candidate &c : candidates) {
    if (moved >= want) {
      break;
    }
    if (!migrate_one(c.ptr, c.size, c.written, dir, reason)) {
      /* A full disk stays full: stop at the first failure. */
      LOG_BICYCLES_WARNING << "Bicycles: could not move " << string_human_readable_size(c.size)
                           << " to disk: " << reason << ".";
      break;
    }
    SpillEntry &entry = spill_registry()[c.ptr];
    entry.on_disk = true;
    spill_movable_ram -= int64_t(c.size);
    governor.add_spilled(int64_t(c.size));
    moved += c.resident;
    moved_size += c.size;
  }
  if (moved == 0) {
    return fail(reason);
  }
  /* The process RSS just dropped: make the next budget check see it. */
  governor.snapshot(true);
  LOG_INFO << "Bicycles: moved " << string_human_readable_size(moved_size) << " of buffers to "
           << dir << ", freeing " << string_human_readable_size(moved) << " of RAM.";
  return moved;
}

#endif

/* 0: no SpillMinSizeScope on this thread. */
static thread_local size_t spill_min_size_override = 0;

SpillMinSizeScope::SpillMinSizeScope(const size_t min_size) : previous_(spill_min_size_override)
{
  const size_t size = std::max(min_size, size_t(1));
  spill_min_size_override = previous_ == 0 ? size : std::min(previous_, size);
}

SpillMinSizeScope::~SpillMinSizeScope()
{
  spill_min_size_override = previous_;
}

size_t spill_min_size_on_this_thread()
{
  const size_t governor_min = MemoryGovernor::instance().spill_min_size();
  return spill_min_size_override == 0 ? governor_min : std::min(governor_min, spill_min_size_override);
}

void *util_spill_try_alloc(const size_t size)
{
  MemoryGovernor &governor = MemoryGovernor::instance();
  if (size < spill_min_size_on_this_thread()) {
    return nullptr;
  }
  if (!governor.fits_in_ram(size)) {
    if (void *ptr = spill_alloc(size)) {
      return ptr;
    }
  }
  /* Large buffers that fit stay in RAM but can move to disk later, when a BVH
   * build runs out of budget. */
  return spill_alloc_movable(size);
}

bool util_spill_free_if_owned(void *ptr, const size_t size)
{
  if (!spill_owns_sized(ptr, size)) {
    return false;
  }
  spill_free(ptr);
  return true;
}

#ifdef _WIN32

void *spill_alloc(const size_t /*size*/)
{
  return nullptr;
}

void *spill_alloc_movable(const size_t /*size*/)
{
  return nullptr;
}

bool spill_owns(const void * /*ptr*/)
{
  return false;
}

void spill_free(void * /*ptr*/) {}

size_t spill_migrate(const size_t /*want*/, std::string *r_reason)
{
  if (r_reason) {
    *r_reason = "moving buffers to disk is not supported on this platform";
  }
  return 0;
}

bool spill_scratch_usable(const std::string & /*dir*/,
                          const size_t /*size*/,
                          std::string *r_reason)
{
  if (r_reason) {
    *r_reason = "spill is not supported on this platform";
  }
  return false;
}

#endif

CCL_NAMESPACE_END
