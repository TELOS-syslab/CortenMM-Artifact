# Fresh automatic breakdowns

This directory is independent of the historical adjusted plotting code. Preserve
raw inputs and each failed trial. No sample count or period sum is presented as
an exact CPU duration. Schema version 1 is in `summary.schema.json`.

## Linux guest

Copy these Python files into the Linux guest together, with Python 3.10+ and a
matching `perf`. Use a writable results disk where possible:

```sh
python3 collect_linux.py --output /results/run-001 --workload-id metis-1 \
  --frequency 199 --timeout 600 --vmlinux /symbols/vmlinux -- \
  /benchmark/bin/metis/wrmem -s 1600 -p 1
```

Prepare inputs before invoking the collector. This profiles the whole command
and inherited descendants, including exec/startup/teardown, and explicitly does
not claim to match an internal benchmark timer. `--location host-diagnostic`
must be used for host validation rather than Linux guest evaluation.

The collector retains `perf.data`, decoded samples, raw script output, perf
header/build IDs/task records/integrity diagnostics, workload stdout/stderr,
configuration, hashes and summary. It uses CPU-clock, inherited events,
CLOCK_MONOTONIC, CPU IDs, frame-pointer callchains, and PERF_RECORD_MISC
privilege. Classification selects the innermost recognized MM/scheduler/IRQ
frame. Unresolved/truncated kernel chains remain unknown; user samples need no
symbol resolution because privilege is known. Arbitrary `remove_vm_area` is
not called munmap. Period weights produce **estimated shares**, never measured
phase nanoseconds. Sample correlation and sparse windows require repeated-run
uncertainty; no fictitious IID confidence interval is emitted.

Kernel-stack classification requires captured Linux/x86_64 architecture metadata.
It uses conservative address ranges shared by four- and five-level paging to
separate kernel frames from userspace frames, including libraries and unresolved
JIT frames. Only resolved kernel frames contribute semantic phase names.
Unsupported addresses, kernel reentry, unresolved kernel symbols and stack-depth
limits remain unknown. Five-level-only addresses and legacy vsyscall frames are
unsupported. Noncanonical userspace unwind tails can still leave a sample unknown;
explicit per-frame perf context export remains future work. Missing architecture
metadata fails closed for kernel samples. Re-analysis must retain the original
summary and record the new parser hash separately.

Output creation refuses an existing directory. Errors, timeouts, zero samples,
loss records and malformed input produce an invalid summary and exit 2. The
perf child process group is terminated on timeout. Recorded loss diagnostics
remain available even when exact lost-sample count cannot be decoded.

For disposable guests without a results disk, add `--serial-export`. Decode the
captured serial log on the host:

```sh
python3 scripts/breakdown/transport.py extract serial.log --output recovered-run
```

The archive preserves every file including perf.data. Serial transport is slow
for large traces; the coordinator's optional ext2 results disk is preferable.
The guest mounts its dedicated results disk; the host extracts it after VM exit.
No host filesystem mount is needed. Do not confuse the writable results disk
with the benchmark input disk.

## Corten profiling builds

Build both variants with `breakdown_counters`. All hooks and extra task fields
are feature-gated. The runtime-inactive recorder checks an atomic epoch; enabled
collection uses per-CPU IRQ-safe buffers, without logging, heap allocation, or a
shared write counter on each transition. RAII guards retain task identity across
sleep/migration and emit balanced exits on error. The syscall dispatcher records
MM errors, VMAR faults nest inside syscalls, scheduler switches preserve task
stacks, IRQ nesting is CPU-local, and task creation tracks descendants. Stable
feature-only task IDs prevent allocator address reuse from merging tasks.

```sh
# Guest; place input preparation before this invocation.
CORTEN_BREAKDOWN_EVENTS_PER_CPU=262144 sh collect_corten.sh /results/run-001 -- \
  /test/scale/mmap unfixed 1
```

`/proc/breakdown-counters` is root-only. Write 1 to start with 8192 events per CPU,
write 64..1048576 to choose capacity, write 0 to stop, then read immutable JSONL.
Memory is allocated before the recorded window. Buffers never overwrite old
records: exhaustion increments a loss count and invalidates the result. Large
capacities consume substantial guest RAM and must be included in the experiment
manifest. This diagnostic recorder is not a free full-workload trace for
arbitrarily long macros. Use sufficient capacity or report overflow; do not
silently shorten a workload or publish partial data as its complete breakdown.

The wrapper keeps a parent shell alive, collects the command, stops, and saves
raw events, command argv, stdout/stderr, and exit status. Set
`CORTEN_BREAKDOWN_SERIAL_EXPORT=1` to also export a base64 tar.gz.
The window is the whole child command plus shell start/wait/stop overhead. It
includes workload printing and teardown. Internal JVM thread-creation timing
requires separate Java markers; the five-launch wrapper is not that region.
After serial extraction (or results-disk extraction), run on the host:

```sh
python3 scripts/breakdown/corten_events.py recovered-run/events.raw.jsonl \
  --metadata run-identities.json --output parsed-run
```

The metadata should identify run/workload, source revision, build features,
allocator, thread count, VM CPU count/affinity, command, exit status, input hashes,
and paired uninstrumented run IDs. Normalization preserves the raw stream and
checks every CPU's start state, stop acknowledgement, sequence, and record count.
The common analysis window starts at the last CPU's first observed event. The
captured prefix is replayed to seed state; its excluded duration is recorded.
Unobserved CPUs invalidate capacity accounting. Stop records a common timestamp,
disables writes, and acquires each buffer lock to acknowledge in-flight writers;
raw events after the boundary are preserved but excluded from accounting.

The first real 8-vCPU child-process trace passed all nesting, scope, loss, clock
ordering and accounting invariants. The hook set is now attested complete. Start
sends marker IPIs and waits at most one second for every CPU's initial state
before returning to the command shell; timeout is explicit and invalidates the
result. The rebuilt rendezvous passed an 8-vCPU MM smoke capture with 136,151
events, 13 tasks, and zero lost/unmatched/negative/unknown/accounting errors.
Cross-CPU clock calibration and paired instrumentation overhead still need
measurement for each evaluated configuration. Accounting validity does not
establish acceptable measurement overhead or paper-level reproducibility. Scoped asynchronous remote TLB work
is not assigned to its initiator; guest-wide unrelated/IRQ time stays separate.

## Exact accounting contract and checks

`account.py METADATA EVENTS.jsonl --output SUMMARY.json` handles normalized
integer nanosecond events. Event kinds: snapshot, fork, switch, mode, enter,
exit, task_exit, irq_enter, irq_exit, marker, lost, invalid. Snapshots give CPU,
current TID (null for idle), and IRQ depth. Task identities must not be reused.
Entries/exits carry TID and phase, exits may carry `error: true`. Switches carry
previous/next TID. Forks carry parent TID and child TID. The event list is ordered
by global timestamp, preserving per-CPU order at equal timestamps.

Exclusive phases sum exactly to scoped active CPU time. Nested faults supersede
syscalls exclusively; inclusive operation totals remain separate diagnostics.
Off-CPU task-wall time includes overlapping thread waits, is accumulated only
while the task is alive, and is never added to the CPU denominator. Concurrent
CPUs may legitimately exceed elapsed wall time. Idle and unrelated CPU capacity
are separate. Unknowns are retained, not clamped away. Initial/open stacks
permit explicitly clipped windows; missing exits, negative intervals, losses,
CPU double scheduling, invalid records, stack-depth overflow and incomplete
hook sets invalidate a report.

```sh
python3 -m unittest discover -s scripts/breakdown/tests -v
cc -O2 -Wall -Wextra scripts/breakdown/controls.c -o /tmp/breakdown-controls
python3 scripts/breakdown/collect_linux.py --output /tmp/cpu-run \
  --workload-id cpu-control --location host-diagnostic -- /tmp/breakdown-controls cpu
python3 scripts/breakdown/report.py /tmp/cpu-run/summary.json --output /tmp/figures
```

Controls cover CPU, faults, mmap/mprotect/madvise/munmap, sleep, fork, and failed
operations. They print native monotonic wall time and rusage CPU time for
independent checks. Fixtures cover nested faults/IRQ, concurrent CPUs, unrelated
work, sleep/migration, errors, clipped boundaries, loss, malformed records,
sequence gaps, overflow and missing CPU acknowledgements. `report.py` exports
CSV and an SVG from fresh summaries only, labels estimated versus exact shares,
and displays invalidity instead of plotting invalid percentages.

Exact Linux syscall/fault/scheduler/IRQ tracing is **not implemented** by this
sampling collector. The common exact accounting engine can consume such traces
when a separately capability-validated trace producer exists. Do not claim the
sampling collector supplies measured phase ns, operation/error counts, off-CPU
time, or guest-wide capacity.

## Bounded whole-command online mode

Write `2` to start online aggregation, then `0` and read compact JSONL. This is
now the guest wrapper default. The same transition semantics accumulate exact
instrumented CPU intervals without storing per-event traces. Storage is bounded
by 65,536 task slots and 64 nested phases; exhaustion invalidates the report.
The scope is the collector shell and descendants created after collection starts.
Task stacks survive migration; IRQ, off-CPU, idle and unrelated capacity remain
separate. Start/stop acquire all CPU locks briefly to establish a common window.
Those control costs are profiling overhead, and no overhead is subtracted.

```sh
# Guest: current wrapper, results disk, no serial archive by default.
sh collect_corten.sh /results/run-001 -- /benchmark/bin/metis/wrmem -s 1600 -p 1
# Host: validate stopped raw aggregate counters.
python3 scripts/breakdown/corten_aggregate.py recovered-run/events.raw.jsonl \
  --metadata run-identities.json --output parsed-run
python3 scripts/breakdown/test_online_core.py
```

Set `CORTEN_BREAKDOWN_MODE=262144` for the retained raw validation mode and
`CORTEN_BREAKDOWN_SERIAL_EXPORT=1` for optional serial transport. Older guest
archives contain the raw-only wrapper: use `CORTEN_BREAKDOWN_EVENTS_PER_CPU=2`
with that wrapper or inject the current script. Never pass aggregate JSONL to
the raw-event parser. The `exact_online` summary kind denotes exact instrumented
intervals; it does not imply negligible overhead or benchmark-internal markers.

The earlier 230 ms MM smoke produced 136,151 raw events and 17.8 MB serial
output, requiring 148.6 seconds to export. Online mode removes event-count growth;
a results disk separately removes serial throughput limits.
