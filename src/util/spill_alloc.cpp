/* SPDX-FileCopyrightText: 2026 Bicycles authors
 *
 * SPDX-License-Identifier: Apache-2.0 */

#include "util/spill_alloc.h"

#include <atomic>
#include <mutex>
#include <string>
#include <unordered_map>
#include <vector>

#ifndef _WIN32
#  include <fcntl.h>
#  include <sys/mman.h>
#  include <sys/statvfs.h>
#  include <unistd.h>
#endif

#include "util/log.h"
#include "util/memory_governor.h"
#include "util/string.h"

CCL_NAMESPACE_BEGIN

/* Free space always left on the scratch disk. */
static constexpr size_t SCRATCH_MARGIN = size_t(2) << 30;

/* Live spill allocations, so frees skip the registry lookup when there are none. */
static std::atomic<int64_t> spill_live_count{0};

static std::mutex &spill_mutex()
{
  static std::mutex m;
  return m;
}

static std::unordered_map<const void *, size_t> &spill_registry()
{
  static std::unordered_map<const void *, size_t> registry;
  return registry;
}

#ifndef _WIN32

void *spill_alloc(const size_t size)
{
  MemoryGovernor &governor = MemoryGovernor::instance();
  const std::string dir = governor.scratch_dir();
  if (dir.empty() || size == 0) {
    return nullptr;
  }

  struct statvfs vfs;
  if (statvfs(dir.c_str(), &vfs) != 0) {
    LOG_WARNING << "Bicycles: scratch directory " << dir << " is not usable for spill.";
    return nullptr;
  }
  const size_t disk_free = size_t(vfs.f_bavail) * size_t(vfs.f_frsize);
  if (disk_free < size + SCRATCH_MARGIN) {
    LOG_WARNING << "Bicycles: scratch disk " << dir << " has "
                << string_human_readable_size(disk_free) << " free, cannot spill "
                << string_human_readable_size(size) << ".";
    return nullptr;
  }

  std::string templ = dir + "/bicycles-spill-XXXXXX";
  std::vector<char> path(templ.begin(), templ.end());
  path.push_back('\0');
  const int fd = mkstemp(path.data());
  if (fd < 0) {
    return nullptr;
  }
  /* Unlink at once: the file lives only as long as the mapping. */
  unlink(path.data());

  /* Reserve the blocks up front, so running out of disk fails here and not
   * later with SIGBUS when a page is first written. */
  if (posix_fallocate(fd, 0, off_t(size)) != 0) {
    close(fd);
    LOG_WARNING << "Bicycles: could not reserve " << string_human_readable_size(size)
                << " in " << dir << ".";
    return nullptr;
  }

  void *ptr = mmap(nullptr, size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
  close(fd);
  if (ptr == MAP_FAILED) {
    return nullptr;
  }

  {
    const std::lock_guard lock(spill_mutex());
    spill_registry()[ptr] = size;
  }
  spill_live_count++;
  governor.add_spilled(int64_t(size));
  LOG_INFO << "Bicycles: spilled " << string_human_readable_size(size) << " to " << dir << ".";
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

void spill_free(void *ptr)
{
  if (ptr == nullptr || spill_live_count.load() == 0) {
    return;
  }
  size_t size = 0;
  {
    const std::lock_guard lock(spill_mutex());
    auto it = spill_registry().find(ptr);
    if (it == spill_registry().end()) {
      return;
    }
    size = it->second;
    spill_registry().erase(it);
  }
  munmap(ptr, size);
  spill_live_count--;
  MemoryGovernor::instance().add_spilled(-int64_t(size));
}

#endif

void *util_spill_try_alloc(const size_t size)
{
  MemoryGovernor &governor = MemoryGovernor::instance();
  if (size < governor.spill_min_size() || governor.fits_in_ram(size)) {
    return nullptr;
  }
  return spill_alloc(size);
}

bool util_spill_free_if_owned(void *ptr)
{
  if (!spill_owns(ptr)) {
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

bool spill_owns(const void * /*ptr*/)
{
  return false;
}

void spill_free(void * /*ptr*/) {}

#endif

CCL_NAMESPACE_END
