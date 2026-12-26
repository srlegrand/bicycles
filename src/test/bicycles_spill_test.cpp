/* SPDX-FileCopyrightText: 2026 Bicycles authors
 *
 * SPDX-License-Identifier: Apache-2.0 */

/* bicycles_spilltest: checks movable allocations and moving them to disk.
 *
 * Runs without a test framework, so it builds whether or not GTests are on.
 * Exit code 0 when every check passes, 1 otherwise. Scratch files go to the
 * directory given as the first argument, default the current directory. */

#include <atomic>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <thread>
#include <vector>

#ifndef _WIN32
#  include <sys/resource.h>
#  include <sys/stat.h>
#  include <unistd.h>
#endif

#include "util/guarded_allocator.h"
#include "util/log.h"
#include "util/memory_governor.h"
#include "util/progress.h"
#include "util/spill_alloc.h"
#include "util/vector.h"

using namespace ccl;

static int failures = 0;

#define SPILL_CHECK(cond) \
  do { \
    if (!(cond)) { \
      fprintf(stderr, "FAILED %s:%d: %s\n", __FILE__, __LINE__, #cond); \
      failures++; \
    } \
  } while (0)

static constexpr size_t MiB = size_t(1) << 20;

static void fill(void *ptr, const size_t size, const unsigned seed)
{
  unsigned *p = static_cast<unsigned *>(ptr);
  for (size_t i = 0; i < size / sizeof(unsigned); i++) {
    p[i] = unsigned(i) * 2654435761u + seed;
  }
}

static bool intact(const void *ptr, const size_t size, const unsigned seed)
{
  const unsigned *p = static_cast<const unsigned *>(ptr);
  for (size_t i = 0; i < size / sizeof(unsigned); i++) {
    if (p[i] != unsigned(i) * 2654435761u + seed) {
      return false;
    }
  }
  return true;
}

static void test_movable(const std::string &scratch)
{
  printf("movable allocation and migration\n");
  MemoryGovernor &governor = MemoryGovernor::instance();
  governor.set_scratch_dir(scratch);

  const size_t size = 96 * MiB + 123;
  void *ptr = spill_alloc_movable(size);
  SPILL_CHECK(ptr != nullptr);
  if (ptr == nullptr) {
    return;
  }
  SPILL_CHECK(spill_owns(ptr));
  SPILL_CHECK(spill_owns_sized(ptr, size));
  SPILL_CHECK(spill_movable_bytes() >= size);
  fill(ptr, size, 1);

  /* Outside a window nothing moves. */
  std::string reason;
  SPILL_CHECK(spill_migrate(size, &reason) == 0);
  SPILL_CHECK(!reason.empty());
  SPILL_CHECK(intact(ptr, size, 1));

  const size_t rss_before = memory_read_process_rss();
  const size_t spilled_before = governor.spilled_bytes();
  size_t moved = 0;
  {
    SpillMigrationWindow window;
    moved = spill_migrate(size, &reason);
  }
  if (moved == 0) {
    fprintf(stderr, "  not moved: %s\n", reason.c_str());
  }
  SPILL_CHECK(moved >= size);
  const size_t rss_after = memory_read_process_rss();
  printf("  moved %zu MiB, anonymous RSS %zu -> %zu MiB\n",
         moved / MiB,
         rss_before / MiB,
         rss_after / MiB);
  /* The anonymous pages are gone from the process. */
  SPILL_CHECK(rss_after + 64 * MiB < rss_before);
  SPILL_CHECK(governor.spilled_bytes() >= spilled_before + size);
  SPILL_CHECK(spill_movable_bytes() == 0);

  /* Same address, same data, still writable. */
  SPILL_CHECK(intact(ptr, size, 1));
  fill(ptr, size, 2);
  SPILL_CHECK(intact(ptr, size, 2));

  /* Moving again finds nothing left in RAM from this buffer. */
  {
    SpillMigrationWindow window;
    const size_t again = spill_migrate(size, &reason);
    SPILL_CHECK(again == 0);
  }
  SPILL_CHECK(intact(ptr, size, 2));

  spill_free(ptr);
  SPILL_CHECK(!spill_owns(ptr));
  SPILL_CHECK(governor.spilled_bytes() == spilled_before);
}

/* A movable buffer only partly written, as a texture cache tile pool holding
 * a few tiles: moving it frees the RAM its written pages hold, not its size,
 * and only those pages are copied; a buffer never written does not move. */
static void test_partly_written(const std::string &scratch)
{
  printf("partly written buffers\n");
  MemoryGovernor &governor = MemoryGovernor::instance();
  governor.set_scratch_dir(scratch);
  const size_t size = 200 * MiB;

  void *empty = spill_alloc_movable(size);
  SPILL_CHECK(empty != nullptr);
  std::string reason;
  {
    SpillMigrationWindow window;
    SPILL_CHECK(spill_migrate(size, &reason) == 0);
  }
  printf("  never written: %s\n", reason.c_str());
  SPILL_CHECK(reason.find("hold no RAM yet") != std::string::npos);

  void *ptr = spill_alloc_movable(size);
  SPILL_CHECK(ptr != nullptr);
  if (ptr == nullptr || empty == nullptr) {
    return;
  }
  /* 4 MiB at the start and 2 MiB in the middle written, the rest untouched. */
  char *bytes = static_cast<char *>(ptr);
  fill(bytes, 4 * MiB, 7);
  fill(bytes + 100 * MiB, 2 * MiB, 8);
  const size_t rss_before = memory_read_process_rss();
  size_t freed = 0;
  {
    SpillMigrationWindow window;
    freed = spill_migrate(size, &reason);
  }
  const size_t rss_after = memory_read_process_rss();
  printf("  freed %zu MiB of a %zu MiB buffer, anonymous RSS %zu -> %zu MiB\n",
         freed / MiB,
         size / MiB,
         rss_before / MiB,
         rss_after / MiB);
  /* About the 6 MiB written, not the 200 MiB mapped. */
  SPILL_CHECK(freed >= 6 * MiB && freed <= 8 * MiB);
  SPILL_CHECK(rss_after + 5 * MiB < rss_before);
  /* The written pages hold their data, the others read as zeros, and every
   * page can still be written. */
  SPILL_CHECK(intact(bytes, 4 * MiB, 7));
  SPILL_CHECK(intact(bytes + 100 * MiB, 2 * MiB, 8));
  bool zeros = true;
  for (size_t i = 4 * MiB; i < 100 * MiB && zeros; i += 4096) {
    zeros = bytes[i] == 0;
  }
  for (size_t i = 102 * MiB; i < size && zeros; i += 4096) {
    zeros = bytes[i] == 0;
  }
  SPILL_CHECK(zeros);
  fill(bytes + 50 * MiB, MiB, 9);
  SPILL_CHECK(intact(bytes + 50 * MiB, MiB, 9));
  /* The buffer never written stayed in RAM, still movable. */
  SPILL_CHECK(spill_movable_bytes() >= size);

  spill_free(ptr);
  spill_free(empty);
  SPILL_CHECK(spill_movable_bytes() == 0);
}

static void test_bad_scratch(const std::string &dir, const char *what)
{
  printf("migration with %s\n", what);
  MemoryGovernor &governor = MemoryGovernor::instance();
  const std::string old_dir = governor.scratch_dir();
  governor.set_scratch_dir(dir);

  const size_t size = 80 * MiB;
  void *ptr = spill_alloc_movable(size);
  SPILL_CHECK(ptr != nullptr);
  if (ptr == nullptr) {
    governor.set_scratch_dir(old_dir);
    return;
  }
  fill(ptr, size, 3);
  std::string reason;
  {
    SpillMigrationWindow window;
    SPILL_CHECK(spill_migrate(size, &reason) == 0);
  }
  printf("  refused: %s\n", reason.c_str());
  SPILL_CHECK(!reason.empty());
  SPILL_CHECK(intact(ptr, size, 3));
  SPILL_CHECK(spill_alloc(size) == nullptr);
  spill_free(ptr);
  SPILL_CHECK(!spill_owns(ptr));
  governor.set_scratch_dir(old_dir);
}

#ifndef _WIN32
/* A full disk: the file size limit makes the reservation fail like ENOSPC does. */
static void test_disk_full(const std::string &scratch)
{
  printf("migration onto a full disk\n");
  MemoryGovernor::instance().set_scratch_dir(scratch);
  struct rlimit old_limit;
  getrlimit(RLIMIT_FSIZE, &old_limit);
  signal(SIGXFSZ, SIG_IGN);
  struct rlimit limit = old_limit;
  limit.rlim_cur = 16 * MiB;
  SPILL_CHECK(setrlimit(RLIMIT_FSIZE, &limit) == 0);

  const size_t size = 72 * MiB;
  void *ptr = spill_alloc_movable(size);
  SPILL_CHECK(ptr != nullptr);
  if (ptr != nullptr) {
    fill(ptr, size, 4);
    std::string reason;
    {
      SpillMigrationWindow window;
      SPILL_CHECK(spill_migrate(size, &reason) == 0);
    }
    printf("  refused: %s\n", reason.c_str());
    SPILL_CHECK(intact(ptr, size, 4));
    SPILL_CHECK(spill_alloc(size) == nullptr);
    spill_free(ptr);
  }
  setrlimit(RLIMIT_FSIZE, &old_limit);
  signal(SIGXFSZ, SIG_DFL);
}
#endif

static void test_guarded_allocator(const std::string &scratch)
{
  printf("guarded allocator routing\n");
  MemoryGovernor &governor = MemoryGovernor::instance();
  governor.set_scratch_dir(scratch);
  governor.set_spill_min_size(64 * MiB);

  {
    vector<char> small(1 * MiB);
    SPILL_CHECK(!spill_owns(small.data()));
    /* Just over the spill size and not a whole number of pages. */
    vector<char> big(64 * MiB + 1);
    SPILL_CHECK(spill_owns(big.data()));
    big[0] = 1;
    big[big.size() - 1] = 2;
    big.resize(130 * MiB);
    SPILL_CHECK(spill_owns(big.data()));
    SPILL_CHECK(big[0] == 1);
  }
  SPILL_CHECK(spill_movable_bytes() == 0);

  /* Over the budget the allocation goes straight to a scratch file. */
  const size_t spilled_before = governor.spilled_bytes();
  governor.set_user_cap(1);
  {
    vector<char> big(70 * MiB);
    SPILL_CHECK(spill_owns(big.data()));
    SPILL_CHECK(governor.spilled_bytes() >= spilled_before + 70 * MiB);
    big[big.size() - 1] = 3;
  }
  governor.set_user_cap(0);
  SPILL_CHECK(governor.spilled_bytes() == spilled_before);
}

/* Threads allocate and free large vectors while another thread moves an idle
 * buffer to disk. Nothing may crash and the idle buffer must stay intact. */
static void test_concurrent(const std::string &scratch)
{
  printf("allocation and free during migration\n");
  MemoryGovernor::instance().set_scratch_dir(scratch);
  const size_t size = 200 * MiB;
  void *idle = spill_alloc_movable(size);
  SPILL_CHECK(idle != nullptr);
  if (idle == nullptr) {
    return;
  }
  fill(idle, size, 5);

  std::atomic<bool> stop{false};
  std::atomic<int> rounds{0};
  auto churn = [&]() {
    while (!stop.load()) {
      vector<unsigned> v(20 * MiB);
      v[0] = 1;
      v[v.size() - 1] = 2;
      rounds++;
    }
  };
  std::thread a(churn), b(churn);
  while (rounds.load() < 4) {
    std::this_thread::yield();
  }
  size_t moved = 0;
  {
    SpillMigrationWindow window;
    /* Churn vectors are movable too, so only the idle buffer is asked for:
     * migration takes the largest first. */
    moved = spill_migrate(size);
  }
  const int rounds_at_migration_end = rounds.load();
  while (rounds.load() < rounds_at_migration_end + 4) {
    std::this_thread::yield();
  }
  stop = true;
  a.join();
  b.join();
  printf("  moved %zu MiB during %d allocations\n", moved / MiB, rounds.load());
  SPILL_CHECK(moved >= size);
  SPILL_CHECK(intact(idle, size, 5));
  spill_free(idle);
  SPILL_CHECK(spill_movable_bytes() == 0);
}

#ifndef _WIN32
/* Stands in for an Embree with Bicycles' patch (tools/bicycles/embree): keeps
 * the allocator the governor installs. */
static void *(*embree_alloc)(size_t, size_t) = nullptr;
static bool (*embree_release)(void *) = nullptr;
extern "C" __attribute__((visibility("default"), used)) void rtcBicyclesSetHostAllocator(
    void *(*alloc)(size_t, size_t), bool (*release)(void *), bool (* /*owns*/)(const void *))
{
  embree_alloc = alloc;
  embree_release = release;
}

/* Several builds take blocks at once right at the budget with Embree's memory
 * allowed on disk: no block may be refused, whatever the other threads take or
 * free meanwhile. */
static void test_embree_to_disk(const std::string &scratch)
{
  printf("Embree blocks at the budget from several threads\n");
  MemoryGovernor &governor = MemoryGovernor::instance();
  governor.set_scratch_dir(scratch);
  SPILL_CHECK(MemoryGovernor::embree_host_allocator_installed());
  if (embree_alloc == nullptr) {
    return;
  }
  governor.set_user_cap(governor.snapshot(true).process_rss + 48 * MiB);
  governor.embree_to_disk_begin();
  constexpr int num_threads = 8;
  constexpr int num_blocks = 4;
  constexpr size_t block = 2 * MiB;
  std::atomic<int> refused{0}, on_disk{0}, in_ram{0};
  auto build = [&]() {
    for (int round = 0; round < 1500; round++) {
      void *blocks[num_blocks] = {};
      for (void *&ptr : blocks) {
        if (!governor.embree_monitor(int64_t(block))) {
          refused++;
          continue;
        }
        ptr = embree_alloc(block, 64);
        ptr ? on_disk++ : in_ram++;
        if (ptr == nullptr) {
          ptr = malloc(block);
        }
        memset(ptr, 1, block);
      }
      for (void *ptr : blocks) {
        if (ptr != nullptr) {
          if (!embree_release(ptr)) {
            free(ptr);
          }
          governor.embree_monitor(-int64_t(block));
        }
      }
    }
  };
  std::vector<std::thread> threads;
  for (int i = 0; i < num_threads; i++) {
    threads.emplace_back(build);
  }
  for (std::thread &t : threads) {
    t.join();
  }
  governor.embree_to_disk_end();
  governor.set_user_cap(0);
  printf("  %d blocks in RAM, %d on disk, %d refused\n",
         in_ram.load(), on_disk.load(), refused.load());
  SPILL_CHECK(on_disk.load() > 0);
  SPILL_CHECK(in_ram.load() > 0);
  SPILL_CHECK(refused.load() == 0);
  SPILL_CHECK(governor.embree_on_disk_bytes() == 0);
}
#endif

/* The degradation ladder's scopes and the error it clears again. */
static void test_ladder()
{
  Progress progress_a, progress_b;
  std::string message;

  /* No scope: no step down. */
  SPILL_CHECK(!DegradationLadder::request_step_down(&progress_a, "x", message));

  /* A scope without a lower rung refuses, and asks only when asked. */
  int asked = 0;
  DegradationLadder::begin(&progress_a, [&]() {
    asked++;
    return false;
  });
  SPILL_CHECK(asked == 0);
  SPILL_CHECK(!DegradationLadder::request_step_down(&progress_a, "x", message));
  SPILL_CHECK(asked == 1);
  SPILL_CHECK(!DegradationLadder::end(&progress_a, message));

  /* Two builds ask (on two threads): both get the first one's message. Another
   * session's scope is not touched. */
  DegradationLadder::begin(&progress_a, []() { return true; });
  DegradationLadder::begin(&progress_b, []() { return false; });
  std::string m1, m2;
  std::thread t1([&]() { DegradationLadder::request_step_down(&progress_a, "first", m1); });
  t1.join();
  std::thread t2([&]() { DegradationLadder::request_step_down(&progress_a, "second", m2); });
  t2.join();
  SPILL_CHECK(m1 == "first" && m2 == "first");
  SPILL_CHECK(!DegradationLadder::end(&progress_b, message));
  SPILL_CHECK(DegradationLadder::end(&progress_a, message) && message == "first");
  /* Closed: nothing more to ask. */
  SPILL_CHECK(!DegradationLadder::end(&progress_a, message));
  SPILL_CHECK(!DegradationLadder::request_step_down(&progress_a, "x", message));

  /* The error clears only when it is the ladder's and no cancel was asked for,
   * before or after it. */
  Progress p1;
  p1.set_error("ladder");
  SPILL_CHECK(!p1.clear_error_if("other"));
  SPILL_CHECK(p1.clear_error_if("ladder"));
  SPILL_CHECK(!p1.get_error() && !p1.get_cancel() && p1.get_error_message().empty());
  /* A cancel asked for before or after the ladder's error: the error goes, the
   * cancel stays with its own message, and the scene is not updated again. */
  Progress p2;
  p2.set_cancel("user");
  p2.set_error("ladder");
  SPILL_CHECK(!p2.clear_error_if("ladder"));
  SPILL_CHECK(p2.get_cancel() && !p2.get_error() && p2.get_cancel_message() == "user");
  Progress p3;
  p3.set_error("ladder");
  p3.set_cancel("user");
  SPILL_CHECK(!p3.clear_error_if("ladder"));
  SPILL_CHECK(p3.get_cancel() && !p3.get_error() && p3.get_cancel_message() == "user");
  /* Another error stays as it is. */
  Progress p4;
  p4.set_error("other");
  SPILL_CHECK(!p4.clear_error_if("ladder"));
  SPILL_CHECK(p4.get_error() && p4.get_error_message() == "other");
  printf("Degradation ladder checks done\n");
}

/* TBB's scalable allocator (stock Blender 5.2.0's malloc, through TBB's malloc
 * proxy) keeps freed blocks in caches of its own, large ones too: 20 freed
 * blocks of 32 MiB stay in this process's RSS until release_free_heap cleans
 * the caches (glibc's malloc_trim, all it did before, gave back none of them).
 * It counts nothing it hands out, so the heap in use reads 0 (unknown). */
static void test_heap_on_tbb()
{
  MemoryGovernor &governor = MemoryGovernor::instance();
  printf("heap in use on TBB's scalable allocator: %zu bytes\n", memory_read_heap_in_use());
  SPILL_CHECK(memory_read_heap_in_use() == 0);
  for (const size_t block : {size_t(64) << 10, size_t(32) << 20}) {
    const int count = int((size_t(640) << 20) / block);
    std::vector<char *> blocks(count);
    for (int i = 0; i < count; i++) {
      blocks[i] = static_cast<char *>(malloc(block));
      memset(blocks[i], i & 0xff, block);
    }
    const size_t rss_full = governor.snapshot(true).process_rss;
    for (int i = 0; i < count; i++) {
      free(blocks[i]);
    }
    const size_t rss_freed = governor.snapshot(true).process_rss;
    const size_t released = governor.release_free_heap();
    const size_t rss_released = governor.snapshot(true).process_rss;
    printf("%d blocks of %zu KiB: RSS %zu MiB in use, %zu MiB freed, %zu MiB released "
           "(release_free_heap: RSS dropped %zu MiB)\n",
           count,
           block >> 10,
           rss_full >> 20,
           rss_freed >> 20,
           rss_released >> 20,
           released >> 20);
    /* Whatever TBB gave back by itself, the freed blocks are no longer in the
     * RSS once released. */
    SPILL_CHECK(rss_released + (size_t(640) << 20) * 9 / 10 <= rss_full);
  }
}

/* The heap in use grows as freed memory the allocator holds is used again,
 * which the RSS does not, and release_free_heap gives freed memory back to the
 * system with glibc's malloc, with jemalloc (Gaffer preloads it: run this test
 * with LD_PRELOAD naming Gaffer's libjemalloc.so to try that one) and with
 * TBB's scalable allocator (LD_PRELOAD naming libtbbmalloc_proxy.so.2, as
 * Blender links it). */
static void test_heap_in_use()
{
  MemoryGovernor &governor = MemoryGovernor::instance();
  printf("heap allocator: %s\n", memory_heap_allocator_name(memory_heap_allocator()));
  if (memory_heap_allocator() == HeapAllocator::TBB) {
    test_heap_on_tbb();
    return;
  }
  /* 2,000 blocks of 64 KiB: under the mmap threshold of both allocators, so
   * they stay in the heap when freed. */
  constexpr int count = 2000;
  constexpr size_t block = 64 * 1024;
  const size_t heap_start = memory_read_heap_in_use();
  printf("heap in use at start: %zu bytes\n", heap_start);
  SPILL_CHECK(heap_start > 0);
  std::vector<char *> blocks(count);
  for (int i = 0; i < count; i++) {
    blocks[i] = static_cast<char *>(malloc(block));
    memset(blocks[i], i & 0xff, block);
  }
  const size_t heap_full = memory_read_heap_in_use();
  printf("heap in use with %d blocks: %zu bytes\n", count, heap_full);
  SPILL_CHECK(heap_full >= heap_start + size_t(count) * block * 9 / 10);
  /* Free every block but the last, so the heap's top stays in use. */
  for (int i = 0; i < count - 1; i++) {
    free(blocks[i]);
  }
  const size_t heap_freed = memory_read_heap_in_use();
  const size_t rss_freed = governor.snapshot(true).process_rss;
  SPILL_CHECK(heap_freed + size_t(count - 1) * block * 9 / 10 <= heap_full);
  /* Used again: the heap in use grows, the RSS hardly does. */
  for (int i = 0; i < count - 1; i++) {
    blocks[i] = static_cast<char *>(malloc(block));
    memset(blocks[i], 1, block);
  }
  const size_t heap_again = memory_read_heap_in_use();
  const size_t rss_again = governor.snapshot(true).process_rss;
  printf("used again: heap in use grew %zu bytes, RSS %lld bytes\n",
         heap_again - heap_freed,
         (long long)rss_again - (long long)rss_freed);
  SPILL_CHECK(heap_again >= heap_freed + size_t(count - 1) * block * 9 / 10);
  /* jemalloc gives freed pages back by itself past an eighth of the memory in
   * use (its default lg_dirty_mult); then there is nothing left to release. */
  const bool kept_freed = rss_again < rss_freed + size_t(count - 1) * block / 2;
  for (int i = 0; i < count - 1; i++) {
    free(blocks[i]);
  }
  /* Freed memory goes back to the system. */
  const size_t released = governor.release_free_heap();
  printf("release_free_heap: RSS dropped %zu bytes\n", released);
  if (kept_freed) {
    SPILL_CHECK(released >= size_t(count - 1) * block / 2);
  }
  else {
    printf("  the allocator gave freed memory back by itself: release not checked\n");
  }
  free(blocks[count - 1]);
}

int main(int argc, const char **argv)
{
  log_init(nullptr);
  std::string scratch = (argc > 1) ? argv[1] : ".";
#ifndef _WIN32
  mkdir(scratch.c_str(), 0755);
#endif
  MemoryGovernor::instance().set_headroom(0);

  test_movable(scratch);
  test_partly_written(scratch);
  test_bad_scratch(scratch + "/does-not-exist", "a missing scratch directory");
  test_bad_scratch("", "spill disabled");
#ifndef _WIN32
  struct stat st;
  if (stat("/dev/shm", &st) == 0) {
    test_bad_scratch("/dev/shm", "a scratch directory in RAM");
  }
  test_disk_full(scratch);
  test_embree_to_disk(scratch);
#endif
  test_guarded_allocator(scratch);
  test_concurrent(scratch);
  test_ladder();
  test_heap_in_use();

  if (failures) {
    printf("%d checks failed\n", failures);
    return 1;
  }
  printf("All spill checks passed\n");
  return 0;
}
