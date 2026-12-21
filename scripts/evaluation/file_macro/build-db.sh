#!/bin/bash
# Run in LevelDB 1.23 source with Debian's matching development libraries.
set -eu
prefix=${1:-/usr}
lib=$prefix/lib/x86_64-linux-gnu
# Only use the string generator from testutil, avoiding its gtest headers.
sed '/#include "util\/testutil.h"/d' util/testutil.cc > strings.inc
# Report the wall interval of all workers and distinguish missing keys from I/O errors.
# Use the next deterministic seed when reading a database from a separate invocation.
sed -e 's|"util/testutil.h"|"strings.inc"|' \
    -e '/void Report(const Slice.*{/a\    std::printf("workers_done=%d wall_us=%.0f\\n", done_, finish_ - start_);' \
    -e '/^  void ReadRandom(/,/^  }/s/if (db_->Get(options, key.slice(), \&value).ok()) {/Status result = db_->Get(options, key.slice(), \&value); if (!result.ok() \&\& !result.IsNotFound()) std::abort(); if (result.ok()) { if (value.size() != FLAGS_value_size) std::abort();/' \
    -e 's/1000 + total_thread_count_/(FLAGS_use_existing_db ? 1001 : 1000) + total_thread_count_/' \
    -e '/^  void ReadRandom(/,/^  }/s/found, num_/found, reads_/' \
    benchmarks/db_bench.cc > driver.cc
g++ -O3 -DNDEBUG -DLEVELDB_PLATFORM_POSIX -DHAVE_SNAPPY=1 -I. -I"$prefix/include" \
    driver.cc util/histogram.cc "$lib/libleveldb.a" "$lib/libsnappy.a" -pthread -o db_bench
