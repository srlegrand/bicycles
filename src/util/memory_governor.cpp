/* SPDX-FileCopyrightText: 2026 Bicycles authors
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "util/memory_governor.h"

#include <algorithm>
#include <chrono>
#include <condition_variable>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <dlfcn.h>
#include <fstream>
#include <map>
#ifdef __GLIBC__
#  include <malloc.h>
#endif
#include <sstream>
#include <thread>

#ifndef _WIN32
#  include <dlfcn.h>
#  include <unistd.h>
#endif

#include "util/log.h"
#include "util/spill_alloc.h"
#include "util/string.h"
#include "util/system.h"
#include "util/time.h"

CCL_NAMESPACE_BEGIN

/* Refresh interval for /proc and cgroup readings. */
static constexpr double SNAPSHOT_INTERVAL = 0.02;

static bool read_first_line(const std::string &path, std::string &r_line)
{
  std::ifstream f(path);
  if (!f) {
    return false;
  }
  return bool(std::getline(f, r_line));
}

/* Parse a cgroup value: a byte count, or "max" for no limit. */
static size_t parse_cgroup_value(const std::string &s)
{
  if (s.empty() || s == "max") {
    return SIZE_MAX;
  }
  char *end = nullptr;
  const unsigned long long v = strtoull(s.c_str(), &end, 10);
  if (end == s.c_str()) {
    return SIZE_MAX;
  }
  /* cgroup v1 reports "no limit" as a huge page-aligned number. */
  if (v >= (1ULL << 62)) {
    return SIZE_MAX;
  }
  return size_t(v);
}

size_t memory_read_process_rss()
{
#ifdef _WIN32
  return 0;
#else
  /* Anonymous resident memory only. File-backed pages, including spilled
   * buffers, can be written back and dropped by the kernel, so they do not
   * count against the budget. */
  std::ifstream f("/proc/self/status");
  std::string key;
  size_t value = 0;
  std::string unit;
  size_t anon = 0;
  bool found = false;
  std::string line;
  while (std::getline(f, line)) {
    std::stringstream ss(line);
    if (ss >> key >> value >> unit) {
      if (key == "RssAnon:" || key == "RssShmem:") {
        anon += value * 1024;
        found = true;
      }
    }
  }
  if (found) {
    return anon;
  }
  std::ifstream statm("/proc/self/statm");
  size_t pages_total = 0, pages_resident = 0;
  if (!(statm >> pages_total >> pages_resident)) {
    return 0;
  }
  return pages_resident * size_t(sysconf(_SC_PAGESIZE));
#endif
}

size_t memory_read_mem_available()
{
#ifdef _WIN32
  return 0;
#else
  std::ifstream f("/proc/meminfo");
  std::string key;
  size_t value = 0;
  std::string unit;
  while (f >> key >> value >> unit) {
    if (key == "MemAvailable:") {
      return value * 1024;
    }
  }
  return 0;
#endif
}

/* Path of this process's cgroup, relative to the hierarchy root.
 * v2: the "0::" line. v1: the line for the memory controller. */
static bool cgroup_relative_path(const bool v2, std::string &r_path)
{
  std::ifstream f("/proc/self/cgroup");
  std::string line;
  while (std::getline(f, line)) {
    if (v2) {
      if (line.rfind("0::", 0) == 0) {
        r_path = line.substr(3);
        return true;
      }
    }
    else {
      const size_t a = line.find(':');
      const size_t b = (a == std::string::npos) ? a : line.find(':', a + 1);
      if (b == std::string::npos) {
        continue;
      }
      const std::string controllers = line.substr(a + 1, b - a - 1);
      std::stringstream ss(controllers);
      std::string c;
      while (std::getline(ss, c, ',')) {
        if (c == "memory") {
          r_path = line.substr(b + 1);
          return true;
        }
      }
    }
  }
  return false;
}

/* Walk from the process cgroup up to the root, applying `fn` to each level. */
template<typename F> static void cgroup_walk(const std::string &root, std::string rel, F fn)
{
  while (true) {
    fn(root + rel);
    if (rel.empty() || rel == "/") {
      break;
    }
    const size_t slash = rel.find_last_of('/');
    rel = (slash == std::string::npos || slash == 0) ? std::string("/") : rel.substr(0, slash);
  }
}

size_t memory_read_cgroup_limit()
{
  size_t limit = SIZE_MAX;
  std::string rel;
  if (cgroup_relative_path(true, rel)) {
    cgroup_walk("/sys/fs/cgroup", rel, [&](const std::string &dir) {
      std::string line;
      if (read_first_line(dir + "/memory.max", line)) {
        limit = std::min(limit, parse_cgroup_value(line));
      }
    });
  }
  if (cgroup_relative_path(false, rel)) {
    cgroup_walk("/sys/fs/cgroup/memory", rel, [&](const std::string &dir) {
      std::string line;
      if (read_first_line(dir + "/memory.limit_in_bytes", line)) {
        limit = std::min(limit, parse_cgroup_value(line));
      }
    });
  }
  return limit;
}

/* Sum of the given keys in a cgroup memory.stat file. */
static size_t read_cgroup_stat(const std::string &path, const char *key_a, const char *key_b)
{
  std::ifstream f(path);
  if (!f) {
    return 0;
  }
  size_t total = 0;
  std::string key;
  size_t value = 0;
  while (f >> key >> value) {
    if (key == key_a || key == key_b) {
      total += value;
    }
  }
  return total;
}

size_t memory_read_cgroup_usage()
{
  /* memory.current and memory.usage_in_bytes include the page cache: files
   * read or written lately (scene files, textures, this process's own spill
   * files). The kernel drops those pages under pressure, so they are left out:
   * counted as other memory they would shrink the budget for nothing. */
  std::string rel, line;
  if (cgroup_relative_path(true, rel)) {
    const std::string dir = "/sys/fs/cgroup" + rel;
    if (read_first_line(dir + "/memory.current", line)) {
      const size_t usage = parse_cgroup_value(line) == SIZE_MAX ? 0 : parse_cgroup_value(line);
      const size_t file = read_cgroup_stat(dir + "/memory.stat", "active_file", "inactive_file");
      return usage > file ? usage - file : 0;
    }
  }
  if (cgroup_relative_path(false, rel)) {
    const std::string dir = "/sys/fs/cgroup/memory" + rel;
    if (read_first_line(dir + "/memory.usage_in_bytes", line)) {
      const size_t usage = parse_cgroup_value(line) == SIZE_MAX ? 0 : parse_cgroup_value(line);
      const size_t file = read_cgroup_stat(
          dir + "/memory.stat", "total_active_file", "total_inactive_file");
      return usage > file ? usage - file : 0;
    }
  }
  return 0;
}

/* jemalloc's mallctl, when this process runs on jemalloc: Gaffer preloads it
 * (`gaffer execute`, `gaffer gui`, `gaffer test`). Then glibc's malloc_trim
 * and mallinfo2 see none of the heap. */
using MallctlFunc = int (*)(const char *, void *, size_t *, void *, size_t);

static MallctlFunc find_mallctl()
{
#ifndef _WIN32
  static const MallctlFunc func = reinterpret_cast<MallctlFunc>(dlsym(RTLD_DEFAULT, "mallctl"));
  return func;
#else
  return nullptr;
#endif
}

/* oneTBB's scalable_allocation_command, when this process's malloc is TBB's
 * scalable allocator through its malloc proxy: stock Blender 5.2.0 links
 * libtbbmalloc_proxy, which replaces malloc, free and the rest for the whole
 * process. TBB keeps freed blocks in caches of its own, large ones (32 MB and
 * up) too, which glibc's malloc_trim does not see, and it has no count of the
 * bytes in use (glibc's mallinfo2 reads 0 there). */
using ScalableAllocationCommandFunc = int (*)(int, void *);

static ScalableAllocationCommandFunc find_tbb_allocation_command()
{
#ifndef _WIN32
  static const ScalableAllocationCommandFunc func = []() -> ScalableAllocationCommandFunc {
    /* The proxy is what makes TBB the process's malloc: libtbbmalloc alone
     * (loaded by a library that uses scalable_malloc itself) is not. The
     * malloc this process calls is the proxy's when it comes first in the
     * lookup order, as it does in Blender. */
    if (dlsym(RTLD_DEFAULT, "__TBB_malloc_proxy") == nullptr) {
      return nullptr;
    }
    void *malloc_symbol = dlsym(RTLD_DEFAULT, "malloc");
    Dl_info info;
    if (malloc_symbol == nullptr || dladdr(malloc_symbol, &info) == 0 ||
        info.dli_fname == nullptr || strstr(info.dli_fname, "tbbmalloc_proxy") == nullptr)
    {
      return nullptr;
    }
    return reinterpret_cast<ScalableAllocationCommandFunc>(
        dlsym(RTLD_DEFAULT, "scalable_allocation_command"));
  }();
  return func;
#else
  return nullptr;
#endif
}

HeapAllocator memory_heap_allocator()
{
  if (find_tbb_allocation_command()) {
    return HeapAllocator::TBB;
  }
  if (find_mallctl()) {
    return HeapAllocator::JEMALLOC;
  }
#ifdef __GLIBC__
  return HeapAllocator::GLIBC;
#else
  return HeapAllocator::OTHER;
#endif
}

const char *memory_heap_allocator_name(const HeapAllocator allocator)
{
  switch (allocator) {
    case HeapAllocator::GLIBC:
      return "glibc's malloc";
    case HeapAllocator::JEMALLOC:
      return "jemalloc";
    case HeapAllocator::TBB:
      return "TBB's scalable allocator";
    case HeapAllocator::OTHER:
      break;
  }
  return "the system's malloc";
}

size_t memory_read_heap_in_use()
{
  const HeapAllocator allocator = memory_heap_allocator();
  if (allocator == HeapAllocator::JEMALLOC) {
    const MallctlFunc mallctl = find_mallctl();
    /* jemalloc's statistics are a snapshot taken when the epoch moves on. */
    uint64_t epoch = 1;
    size_t length = sizeof(epoch);
    mallctl("epoch", &epoch, &length, &epoch, length);
    size_t allocated = 0;
    length = sizeof(allocated);
    if (mallctl("stats.allocated", &allocated, &length, nullptr, 0) == 0) {
      return allocated;
    }
    return 0;
  }
  if (allocator != HeapAllocator::GLIBC) {
    /* TBB's scalable allocator counts nothing it hands out. */
    return 0;
  }
#if defined(__GLIBC__) && (__GLIBC__ > 2 || (__GLIBC__ == 2 && __GLIBC_MINOR__ >= 33))
  const struct mallinfo2 info = mallinfo2();
  return info.uordblks + info.hblkhd;
#else
  return 0;
#endif
}

/* Gives jemalloc's freed pages back to the system: every arena's dirty pages. */
static void jemalloc_purge(const MallctlFunc mallctl)
{
  /* Before jemalloc 5, the arena index arenas.narenas stands for every arena;
   * from jemalloc 5 on, MALLCTL_ARENAS_ALL (4096) does. */
  unsigned narenas = 0;
  size_t length = sizeof(narenas);
  if (mallctl("arenas.narenas", &narenas, &length, nullptr, 0) == 0) {
    const std::string name = "arena." + std::to_string(narenas) + ".purge";
    if (mallctl(name.c_str(), nullptr, nullptr, nullptr, 0) == 0) {
      return;
    }
  }
  mallctl("arena.4096.purge", nullptr, nullptr, nullptr, 0);
}

MemoryGovernor &MemoryGovernor::instance()
{
  static MemoryGovernor governor;
  return governor;
}

MemoryGovernor::MemoryGovernor()
{
  load_environment();
}

static size_t env_gigabytes(const char *name, const size_t fallback)
{
  const char *value = getenv(name);
  if (value == nullptr || value[0] == '\0') {
    return fallback;
  }
  const double gb = atof(value);
  if (gb <= 0.0) {
    return fallback;
  }
  return size_t(gb * double(size_t(1) << 30));
}

void MemoryGovernor::load_environment()
{
  user_cap_ = env_gigabytes("BICYCLES_MEMORY_CAP_GB", 0);
  headroom_ = env_gigabytes("BICYCLES_MEMORY_HEADROOM_GB", headroom_);
  const char *spill_min = getenv("BICYCLES_SPILL_MIN_MB");
  if (spill_min && atof(spill_min) > 0.0) {
    spill_min_size_ = size_t(atof(spill_min) * double(size_t(1) << 20));
  }
  const char *scratch = getenv("BICYCLES_SCRATCH");
  if (scratch) {
    scratch_dir_ = scratch;
  }
  else {
    const char *tmp = getenv("TMPDIR");
    scratch_dir_ = (tmp && tmp[0]) ? tmp : "/var/tmp";
  }
}

void MemoryGovernor::set_user_cap(const size_t bytes)
{
  const std::lock_guard lock(mutex_);
  user_cap_ = bytes;
}

size_t MemoryGovernor::user_cap() const
{
  const std::lock_guard lock(mutex_);
  return user_cap_;
}

void MemoryGovernor::set_headroom(const size_t bytes)
{
  const std::lock_guard lock(mutex_);
  headroom_ = bytes;
}

size_t MemoryGovernor::headroom() const
{
  const std::lock_guard lock(mutex_);
  return headroom_;
}

void MemoryGovernor::set_scratch_dir(const std::string &dir)
{
  const std::lock_guard lock(mutex_);
  scratch_dir_ = dir;
}

std::string MemoryGovernor::scratch_dir() const
{
  const std::lock_guard lock(mutex_);
  return scratch_dir_;
}

void MemoryGovernor::set_spill_min_size(const size_t bytes)
{
  const std::lock_guard lock(mutex_);
  spill_min_size_ = bytes;
}

size_t MemoryGovernor::spill_min_size() const
{
  const std::lock_guard lock(mutex_);
  return spill_min_size_;
}

void MemoryGovernor::refresh() const
{
  snapshot_.process_rss = memory_read_process_rss();
  snapshot_.system_available = memory_read_mem_available();
  snapshot_.cgroup_limit = memory_read_cgroup_limit();
  snapshot_.cgroup_usage = memory_read_cgroup_usage();
  snapshot_time_ = time_dt();
}

size_t MemoryGovernor::release_free_heap()
{
  const size_t before = snapshot(true).process_rss;
  switch (memory_heap_allocator()) {
    case HeapAllocator::JEMALLOC:
      jemalloc_purge(find_mallctl());
      break;
    case HeapAllocator::TBB:
      /* TBBMALLOC_CLEAN_ALL_BUFFERS: every thread's caches and the large
       * block cache. Blocks glibc handed out before TBB took over (or to
       * code calling __libc_malloc) are glibc's, so trim those too. */
      find_tbb_allocation_command()(0, nullptr);
#ifdef __GLIBC__
      malloc_trim(0);
#endif
      break;
    case HeapAllocator::GLIBC:
#ifdef __GLIBC__
      malloc_trim(0);
#endif
      break;
    case HeapAllocator::OTHER:
      break;
  }
  const size_t after = snapshot(true).process_rss;
  return (before > after) ? before - after : 0;
}

MemorySnapshot MemoryGovernor::snapshot(const bool force_refresh) const
{
  const std::lock_guard lock(mutex_);
  if (force_refresh || snapshot_time_ < 0.0 || time_dt() - snapshot_time_ > SNAPSHOT_INTERVAL) {
    refresh();
    embree_since_refresh_ = 0;
  }
  return snapshot_;
}

size_t MemoryGovernor::budget() const
{
  const MemorySnapshot s = snapshot();
  size_t budget = system_physical_ram();
  if (budget == 0) {
    budget = SIZE_MAX;
  }
  const size_t cap = user_cap();
  if (cap > 0) {
    budget = std::min(budget, cap);
  }
  if (s.cgroup_limit != SIZE_MAX) {
    /* Other processes in the same cgroup count against its limit. */
    const size_t others = (s.cgroup_usage > s.process_rss) ? s.cgroup_usage - s.process_rss : 0;
    budget = std::min(budget, (s.cgroup_limit > others) ? s.cgroup_limit - others : 0);
  }
  return budget;
}

bool MemoryGovernor::fits_in_ram(const size_t bytes) const
{
  const MemorySnapshot s = snapshot();
  const size_t pending = size_t(std::max<int64_t>(0, embree_since_refresh_.load()));
  const size_t head = headroom();

  /* Process budget: cap and cgroup. */
  const size_t need = s.process_rss + pending + bytes + head;
  if (need > budget()) {
    return false;
  }
  /* Machine: other processes may hold memory we can not see in our own RSS. */
  if (s.system_available > 0 && s.system_available < pending + bytes + head) {
    return false;
  }
  return true;
}

size_t MemoryGovernor::ram_shortfall(const size_t bytes) const
{
  const MemorySnapshot s = snapshot();
  const size_t pending = size_t(std::max<int64_t>(0, embree_since_refresh_.load()));
  const size_t head = headroom();
  size_t shortfall = 0;
  const size_t need = s.process_rss + pending + bytes + head;
  const size_t limit = budget();
  if (need > limit) {
    shortfall = need - limit;
  }
  if (s.system_available > 0 && s.system_available < pending + bytes + head) {
    shortfall = std::max(shortfall, pending + bytes + head - s.system_available);
  }
  return shortfall;
}

namespace {
/* Plan item 0: the block the monitor just let through on this thread because
 * it goes to disk. Embree calls the monitor and then allocates the block on the
 * same thread (FastAllocator::Block::create, aligned_monitored_allocator). */
thread_local size_t embree_block_to_disk = 0;
std::atomic<int64_t> embree_disk_blocks{0};
/* Blocks under this size share scratch file arenas of EMBREE_DISK_ARENA bytes
 * instead of a file each: Embree takes many small blocks (tens of KB, its
 * per-thread allocations) once the large ones are on disk, and a build
 * refused for one of them fails as surely as for a large one. */
constexpr size_t EMBREE_DISK_SMALL_BLOCK = size_t(1) << 20;
constexpr size_t EMBREE_DISK_ARENA = size_t(64) << 20;

struct DiskArena {
  char *base = nullptr;
  size_t size = 0;
  size_t used = 0;
  int64_t live = 0;
};
std::mutex &arena_mutex()
{
  static std::mutex m;
  return m;
}
std::map<const char *, DiskArena> &arenas()
{
  static std::map<const char *, DiskArena> a;
  return a;
}
DiskArena *current_arena = nullptr;

/* The arena holding `ptr`, under arena_mutex. */
DiskArena *find_arena(const void *ptr)
{
  std::map<const char *, DiskArena> &all = arenas();
  auto it = all.upper_bound(static_cast<const char *>(ptr));
  if (it == all.begin()) {
    return nullptr;
  }
  --it;
  DiskArena &arena = it->second;
  return (static_cast<const char *>(ptr) < arena.base + arena.size) ? &arena : nullptr;
}

void *arena_alloc(const size_t size, size_t align)
{
  align = std::max<size_t>(align, 16);
  const std::lock_guard lock(arena_mutex());
  auto offset = [&](const DiskArena *a) { return (a->used + align - 1) & ~(align - 1); };
  if (current_arena == nullptr || offset(current_arena) + size > current_arena->size) {
    char *base = static_cast<char *>(spill_alloc(EMBREE_DISK_ARENA));
    if (base == nullptr) {
      return nullptr;
    }
    DiskArena &arena = arenas()[base];
    arena.base = base;
    arena.size = EMBREE_DISK_ARENA;
    /* The arena it replaces is freed once its last block is. */
    if (current_arena != nullptr && current_arena->live == 0) {
      const char *old = current_arena->base;
      spill_free(current_arena->base);
      MemoryGovernor::instance().add_embree_on_disk(-int64_t(current_arena->size));
      embree_disk_blocks--;
      arenas().erase(old);
    }
    current_arena = &arena;
    embree_disk_blocks++;
    MemoryGovernor::instance().add_embree_on_disk(int64_t(EMBREE_DISK_ARENA));
  }
  const size_t off = offset(current_arena);
  current_arena->used = off + size;
  current_arena->live++;
  return current_arena->base + off;
}

/* Frees a block of an arena; the arena goes once its last block does. */
bool arena_release(const void *ptr)
{
  const std::lock_guard lock(arena_mutex());
  DiskArena *arena = find_arena(ptr);
  if (arena == nullptr) {
    return false;
  }
  if (--arena->live == 0) {
    if (arena == current_arena) {
      arena->used = 0;
    }
    else {
      const char *base = arena->base;
      const size_t size = arena->size;
      spill_free(arena->base);
      arenas().erase(base);
      MemoryGovernor::instance().add_embree_on_disk(-int64_t(size));
      embree_disk_blocks--;
    }
  }
  return true;
}

void *embree_host_alloc(const size_t size, const size_t align)
{
  const size_t pending = embree_block_to_disk;
  if (pending == 0) {
    return nullptr;
  }
  /* The monitor saw the block's size plus its alignment (aligned blocks) or
   * its committed size (blocks that reserve more than they commit). A smaller
   * allocation made in between (Embree's own bookkeeping) stays in RAM and
   * leaves the block to come. */
  if (align > 4096 || size + 4096 < pending) {
    return nullptr;
  }
  embree_block_to_disk = 0;
  if (size < EMBREE_DISK_SMALL_BLOCK) {
    return arena_alloc(size, align);
  }
  void *ptr = spill_alloc(size);
  if (ptr != nullptr) {
    embree_disk_blocks++;
    MemoryGovernor::instance().add_embree_on_disk(int64_t(spill_size(ptr)));
  }
  return ptr;
}

bool embree_host_owns(const void *ptr)
{
  if (embree_disk_blocks.load(std::memory_order_relaxed) == 0) {
    return false;
  }
  {
    const std::lock_guard lock(arena_mutex());
    if (find_arena(ptr) != nullptr) {
      return true;
    }
  }
  return spill_owns(ptr);
}

bool embree_host_release(void *ptr)
{
  if (embree_disk_blocks.load(std::memory_order_relaxed) == 0) {
    return false;
  }
  if (arena_release(ptr)) {
    return true;
  }
  const size_t size = spill_size(ptr);
  if (size == 0) {
    return false;
  }
  spill_free(ptr);
  embree_disk_blocks--;
  MemoryGovernor::instance().add_embree_on_disk(-int64_t(size));
  return true;
}
}  // namespace

bool MemoryGovernor::embree_host_allocator_installed()
{
  static const bool installed = []() {
    using SetFunc = void (*)(void *(*)(size_t, size_t), bool (*)(void *), bool (*)(const void *));
    SetFunc set = reinterpret_cast<SetFunc>(dlsym(RTLD_DEFAULT, "rtcBicyclesSetHostAllocator"));
    if (set == nullptr) {
      return false;
    }
    set(embree_host_alloc, embree_host_release, embree_host_owns);
    return true;
  }();
  return installed;
}

bool MemoryGovernor::embree_to_disk_possible(const size_t bytes) const
{
  return embree_to_disk_.load() > 0 && bytes > 0 && embree_host_allocator_installed() && !scratch_dir().empty() &&
         spill_scratch_usable(scratch_dir(), bytes, nullptr);
}

void MemoryGovernor::embree_to_disk_begin()
{
  embree_to_disk_++;
}

void MemoryGovernor::embree_to_disk_end()
{
  embree_to_disk_--;
}

bool MemoryGovernor::embree_to_disk_active() const
{
  return embree_to_disk_.load() > 0;
}

size_t MemoryGovernor::embree_on_disk_bytes() const
{
  return size_t(std::max<int64_t>(0, embree_on_disk_.load()));
}

size_t MemoryGovernor::embree_on_disk_peak() const
{
  return size_t(std::max<int64_t>(0, embree_on_disk_peak_.load()));
}

void MemoryGovernor::add_embree_on_disk(const int64_t bytes)
{
  const int64_t now = embree_on_disk_ += bytes;
  int64_t peak = embree_on_disk_peak_.load();
  while (now > peak && !embree_on_disk_peak_.compare_exchange_weak(peak, now)) {
  }
  /* The monitor counted the block in Embree's RAM since the last reading when
   * it was freed (a negative amount): a block that was on disk never was. */
  if (bytes < 0) {
    embree_since_refresh_ -= bytes;
  }
}

bool MemoryGovernor::embree_monitor(const int64_t bytes)
{
  if (bytes <= 0) {
    embree_bytes_ += bytes;
    embree_since_refresh_ += bytes;
    return true;
  }
  /* Every block is checked: a BVH made of many small blocks can outgrow the
   * budget as surely as one made of large blocks. The check uses the cached
   * snapshot plus what Embree took since it was read, so it stays cheap. */
  if (!fits_in_ram(size_t(bytes))) {
    /* Asked once: other threads take and free memory all the time, so near the
     * budget the same question asked twice can be answered yes, then no, and a
     * build with its blocks on disk was then refused all the same. */
    if (embree_to_disk_possible(size_t(bytes))) {
      /* Plan item 0: the block goes to a scratch file (embree_host_alloc), so
       * it takes no RAM from the budget. */
      embree_block_to_disk = size_t(bytes);
      embree_bytes_ += bytes;
      return true;
    }
    embree_last_refused_ = bytes;
    embree_held_at_refusal_ = embree_bytes_.load();
    embree_refused_at_rss_ = int64_t(snapshot().process_rss) +
                             std::max<int64_t>(0, embree_since_refresh_.load());
    embree_heap_at_refusal_ = int64_t(memory_read_heap_in_use());
    if (!embree_refused_.exchange(true)) {
      LOG_BICYCLES_WARNING << "Bicycles: refused Embree allocation of "
                           << string_human_readable_size(size_t(bytes)) << ". " << describe();
    }
    return false;
  }
  embree_bytes_ += bytes;
  embree_since_refresh_ += bytes;
  return true;
}

size_t MemoryGovernor::embree_bytes() const
{
  return size_t(std::max<int64_t>(0, embree_bytes_.load()));
}

bool MemoryGovernor::embree_refused() const
{
  return embree_refused_.load();
}

void MemoryGovernor::reset_embree_refused()
{
  embree_refused_ = false;
}

size_t MemoryGovernor::embree_last_refused_bytes() const
{
  return size_t(std::max<int64_t>(0, embree_last_refused_.load()));
}

size_t MemoryGovernor::embree_refused_at_rss() const
{
  return size_t(std::max<int64_t>(0, embree_refused_at_rss_.load()));
}

size_t MemoryGovernor::embree_held_at_refusal() const
{
  return size_t(std::max<int64_t>(0, embree_held_at_refusal_.load()));
}

size_t MemoryGovernor::embree_heap_at_refusal() const
{
  return size_t(std::max<int64_t>(0, embree_heap_at_refusal_.load()));
}

size_t MemoryGovernor::spilled_peak() const
{
  return size_t(std::max<int64_t>(0, spilled_peak_.load()));
}

void MemoryGovernor::reset_spilled_peak()
{
  spilled_peak_ = std::max<int64_t>(0, spilled_bytes_.load());
}

size_t MemoryGovernor::spilled_bytes() const
{
  return size_t(std::max<int64_t>(0, spilled_bytes_.load()));
}

void MemoryGovernor::add_spilled(const int64_t bytes)
{
  const int64_t now = spilled_bytes_ += bytes;
  int64_t peak = spilled_peak_.load();
  while (now > peak && !spilled_peak_.compare_exchange_weak(peak, now)) {
  }
}

std::string MemoryGovernor::describe() const
{
  const MemorySnapshot s = snapshot();
  std::stringstream ss;
  ss << "Memory: process " << string_human_readable_size(s.process_rss) << ", budget "
     << string_human_readable_size(budget()) << ", available "
     << string_human_readable_size(s.system_available) << ", cgroup limit "
     << ((s.cgroup_limit == SIZE_MAX) ? std::string("none") :
                                         string_human_readable_size(s.cgroup_limit))
     << ", headroom " << string_human_readable_size(headroom()) << ", spilled "
     << string_human_readable_size(spilled_bytes()) << ", movable "
     << string_human_readable_size(spill_movable_bytes()) << ", embree "
     << string_human_readable_size(embree_bytes());
  if (embree_on_disk_peak() > 0) {
    ss << " (on disk " << string_human_readable_size(embree_on_disk_bytes()) << ", at most "
       << string_human_readable_size(embree_on_disk_peak()) << ")";
  }
  return ss.str();
}

namespace {
struct LadderScope {
  std::function<bool()> can_step_down;
  bool requested = false;
  std::string message;
};
std::mutex ladder_mutex;
std::map<const void *, LadderScope> ladder_scopes;
/* The message of each key's last step down, kept after its scope closes: a
 * host may read the error after the scope ends and before Scene::update
 * clears it. */
std::map<const void *, std::string> ladder_step_messages;
}  // namespace

void DegradationLadder::begin(const void *key, std::function<bool()> can_step_down)
{
  const std::lock_guard<std::mutex> lock(ladder_mutex);
  LadderScope &scope = ladder_scopes[key];
  scope = LadderScope();
  scope.can_step_down = std::move(can_step_down);
}

bool DegradationLadder::end(const void *key, std::string &r_message)
{
  const std::lock_guard<std::mutex> lock(ladder_mutex);
  auto it = ladder_scopes.find(key);
  if (it == ladder_scopes.end()) {
    r_message.clear();
    return false;
  }
  const bool requested = it->second.requested;
  r_message = it->second.message;
  ladder_scopes.erase(it);
  return requested;
}

bool DegradationLadder::is_step_down_message(const void *key, const std::string &message)
{
  if (message.empty()) {
    return false;
  }
  const std::lock_guard<std::mutex> lock(ladder_mutex);
  auto it = ladder_step_messages.find(key);
  return it != ladder_step_messages.end() && it->second == message;
}

void DegradationLadder::forget(const void *key)
{
  const std::lock_guard<std::mutex> lock(ladder_mutex);
  ladder_step_messages.erase(key);
}

bool DegradationLadder::request_step_down(const void *key,
                                          const std::string &message,
                                          std::string &r_message)
{
  const std::lock_guard<std::mutex> lock(ladder_mutex);
  auto it = ladder_scopes.find(key);
  if (it == ladder_scopes.end()) {
    return false;
  }
  LadderScope &scope = it->second;
  if (!scope.requested) {
    if (!scope.can_step_down || !scope.can_step_down()) {
      return false;
    }
    scope.requested = true;
    scope.message = message;
    ladder_step_messages[key] = message;
  }
  r_message = scope.message;
  return true;
}

struct MemoryPeakSampler::Impl {
  std::mutex mutex;
  std::condition_variable wake;
  bool stop = false;
  std::atomic<size_t> peak{0};
  std::thread thread;
};

MemoryPeakSampler::MemoryPeakSampler(const int interval_ms) : impl_(new Impl)
{
  sample();
  const auto interval = std::chrono::milliseconds(std::max(interval_ms, 1));
  impl_->thread = std::thread([this, interval]() {
    std::unique_lock<std::mutex> lock(impl_->mutex);
    while (!impl_->wake.wait_for(lock, interval, [this]() { return impl_->stop; })) {
      lock.unlock();
      sample();
      lock.lock();
    }
  });
}

MemoryPeakSampler::~MemoryPeakSampler()
{
  {
    const std::lock_guard<std::mutex> lock(impl_->mutex);
    impl_->stop = true;
  }
  impl_->wake.notify_all();
  impl_->thread.join();
  delete impl_;
}

void MemoryPeakSampler::sample()
{
  const size_t now = memory_read_process_rss();
  size_t seen = impl_->peak.load();
  while (now > seen && !impl_->peak.compare_exchange_weak(seen, now)) {
  }
}

size_t MemoryPeakSampler::peak()
{
  sample();
  return impl_->peak.load();
}

CCL_NAMESPACE_END
