// Prospective native RadixVM diagnostic producer. Build only in a private stage.
// Original s_mem_use.cc/old_s_mem.cc and kernel counters remain unchanged.
#include <atomic>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>

#include "types.h"
#include "user.h"
#include "pthread.h"

static const size_t page_size = 4096;
static const size_t page_count = 16384;
static const size_t max_workers = 128;
static pthread_barrier_t initialized, begin_population, populated, finish;
static pthread_t threads[max_workers];
static unsigned char *region;
static size_t workers;
static bool balanced;

struct worker_record {
  size_t ordinal;
  pthread_t tid;
  int affinity_result;
};
static worker_record records[max_workers];

static void fail(const char *message)
{
  printf("RADIX_MEMORY_FAIL %s\n", message);
  fflush(stdout);
  exit(1);
}

static void *worker(void *argument)
{
  worker_record *record = static_cast<worker_record *>(argument);
  record->tid = pthread_self();
  record->affinity_result = setaffinity(static_cast<int>(record->ordinal));
  pthread_barrier_wait(&initialized);
  pthread_barrier_wait(&begin_population);
  size_t count = page_count / workers;
  size_t first = record->ordinal * count;
  if (balanced) {
    size_t remainder = page_count % workers;
    first += record->ordinal < remainder ? record->ordinal : remainder;
    count += record->ordinal < remainder;
  }
  for (size_t index = first; index < first + count; ++index)
    region[index * page_size] = 1;
  pthread_barrier_wait(&populated);
  pthread_barrier_wait(&finish);
  return 0;
}

struct counter_pair {
  unsigned long pt_pages;
  unsigned long aux_requested;
};

static counter_pair read_counters()
{
  long pages = pt_pages();
  long requested = radix_size();
  if (pages <= 0 || requested < 0)
    fail("invalid existing kernel counter");
  counter_pair result = {static_cast<unsigned long>(pages), static_cast<unsigned long>(requested)};
  return result;
}

static bool same(const counter_pair &left, const counter_pair &right)
{
  return left.pt_pages == right.pt_pages && left.aux_requested == right.aux_requested;
}

static void snapshot(const char *phase)
{
  // Every mutating worker is held at begin_population or finish. The sampling
  // main thread executes the existing read-only process-vmap syscalls itself;
  // RadixVM has no cross-process version of these counters. Unlike the Linux
  // external observer, it is not sleeping during the syscall observations.
  counter_pair first = read_counters();
  if (!same(first, read_counters()) || !same(first, read_counters()))
    fail("held-worker counters changed");
  printf("RADIX_MEMORY_PHASE phase=%s workers=%lu pt_pages=%lu pt_bytes=%lu aux_requested_bytes=%lu\n",
         phase, static_cast<unsigned long>(workers), first.pt_pages,
         first.pt_pages * page_size, first.aux_requested);
  fflush(stdout);
  // Detect counter growth caused by output/stdio after the recorded reads.
  if (!same(first, read_counters()))
    fail("counter output changed the measured structure");
}

int main(int argc, char **argv)
{
  static_assert(sizeof(unsigned long) == 8, "64-bit native RadixVM required");
  if (argc != 3)
    fail("usage: radixvm_memory WORKERS contiguous-balanced|contiguous-floor");
  workers = 0;
  for (const char *digit = argv[1]; *digit; ++digit) {
    if (*digit < '0' || *digit > '9' || workers > max_workers)
      fail("invalid decimal worker count");
    workers = workers * 10 + static_cast<size_t>(*digit - '0');
  }
  if (workers < 1 || workers > max_workers)
    fail("worker count outside1..128");
  if (!strcmp(argv[2], "contiguous-balanced"))
    balanced = true;
  else if (!strcmp(argv[2], "contiguous-floor"))
    balanced = false;
  else
    fail("unknown ownership policy");
  // Initialize stdio before the baseline. Metadata output later is serialized
  // by main; worker log interleaving cannot hide a missing worker record.
  printf("RADIX_MEMORY_CONFIG workers=%lu bytes=%lu pages=%lu layout=%s address_policy=kernel-unused-area\n",
         static_cast<unsigned long>(workers), page_count * page_size, page_count, argv[2]);
  fflush(stdout);
  if (pthread_barrier_init(&initialized, 0, workers + 1) ||
      pthread_barrier_init(&begin_population, 0, workers + 1) ||
      pthread_barrier_init(&populated, 0, workers + 1) ||
      pthread_barrier_init(&finish, 0, workers + 1))
    fail("barrier initialization");
  for (size_t index = 0; index < workers; ++index) {
    records[index].ordinal = index;
    if (pthread_create(&threads[index], 0, worker, &records[index]))
      fail("pthread_create");
  }
  pthread_barrier_wait(&initialized);
  for (size_t index = 0; index < workers; ++index) {
    if (records[index].affinity_result < 0 || records[index].tid <= 0)
      fail("worker affinity/identity");
    for (size_t prior = 0; prior < index; ++prior)
      if (records[index].tid == records[prior].tid)
        fail("duplicate worker identity");
    printf("RADIX_MEMORY_WORKER worker=%lu tid=%d requested_core=%lu affinity_result=%d\n",
           static_cast<unsigned long>(index), records[index].tid,
           static_cast<unsigned long>(index), records[index].affinity_result);
  }
  fflush(stdout);
  snapshot("BASELINE");
  // In this kernel ANY nonzero start is fixed and can overwrite mappings,
  // regardless of MAP_FIXED. Only start0 selects a lock-checked unused area.
  void *mapped = mmap(0, page_count * page_size,
                      PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
  if (mapped == MAP_FAILED)
    fail("unused mapping unavailable");
  region = static_cast<unsigned char *>(mapped);
  pthread_barrier_wait(&begin_population);
  pthread_barrier_wait(&populated);
  snapshot("READY");
  pthread_barrier_wait(&finish);
  for (size_t index = 0; index < workers; ++index)
    if (pthread_join(threads[index], 0))
      fail("pthread_join");
  if (munmap(region, page_count * page_size))
    fail("munmap");
  size_t touched = balanced ? page_count : page_count / workers * workers;
  unsigned long base = reinterpret_cast<unsigned long>(region);
  unsigned long last = base + page_count * page_size - 1;
  printf("RADIX_MEMORY_PASS workers=%lu mapped_bytes=%lu touched_bytes=%lu base=%#lx end=%#lx offset_2m=%lu offset_1g=%lu spans_2m=%lu spans_1g=%lu\n",
         static_cast<unsigned long>(workers), page_count * page_size, touched * page_size,
         base, last, base % (1UL << 21), base % (1UL << 30),
         (last >> 21) - (base >> 21) + 1, (last >> 30) - (base >> 30) + 1);
  fflush(stdout);
  return 0;
}
