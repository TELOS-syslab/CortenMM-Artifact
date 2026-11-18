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

## Reproducible guest batches

`run_guest.py` creates a fresh results disk populated with the current collectors
and a supplied guest script, runs the common bounded VM driver, extracts the
stopped disk, and validates all Corten epochs into `parsed/`. Run it inside the
same PID namespace as QEMU; serialize timed guests with other evaluation work.
It accepts an immutable Corten `--iso`, or Linux `--kernel` and `--archive`.
Kernel images and the requested QMP vCPU pinning map are recorded by the common
driver; it does not read back affinity. The launcher explicitly sends `poweroff -f`
for both Linux and Corten, matching the benchmark wrapper. `run_vm.py`'s passed
status alone means the workload marker succeeded; the matrix additionally checks
termination as described below.
`--payload-file` injects an additional standalone regression binary before boot.
`--benchmark-disk` selects a preserved benchmark/input disk for either system;
its contents still receive workload-level binary/input hashes in native batches.
For generic diagnostics such as memory accounting, `--skip-summary` retains the
same payload/results-disk transport and VM validation while omitting Corten
breakdown parsing. The default continues to validate exported breakdown epochs.

`guest_native.py --system linux|adv|rw` collects one inactive/active pair for JVM,
Metis, ptmalloc dedup and ptmalloc psearchy. It prepares input copies/database
directories before each relevant window and hashes the corpus, index and input.
The default is one workload thread on the VM's configured CPU capacity. JVM is
one entire launch, not its internal thread-creation timer. Native timings in
stdout remain available. The outer enabled elapsed time includes collector
setup/export/decoding and must not be called instrumentation overhead. A single
pair and sparse samples do not establish uncertainty or paper reproduction.
Use `--threads 8` for the eight-thread diagnostic and explicitly select
`--workloads dedup-tc psearchy-tc` for the tcmalloc variants. Both allocator
variants use their actual separately linked binaries, whose hashes are saved.
The default workload list remains the four original families. A batch plan is
written before launch, and serial start markers identify the active workload if
the guest fails. Preparation and input hashing precede every profiling window.

Generate combined reports from completed native batch directories:

```sh
python3 scripts/breakdown/report_native.py RUN_DIRECTORY [RUN_DIRECTORY ...] \
  --output REPORT_DIRECTORY
```

This emits `native-pairs.json`, copies of summaries with trial and VM identities,
and phase CSV/SVG. It parses the original program output using the evaluation
parser and preserves failed/missing collections. The JSON records the different
window definitions; it does not infer profiler overhead from the outer duration
or claim exact Linux nanoseconds. The four native JVM/Metis/dedup/psearchy
families and two allocator variants are still only part of the full evaluation.

`replay_online.py` independently validates the online implementation against a
valid raw capture: it compiles the production Rust transition functions with
host locks and a recorded clock, then compares all phase totals, operations,
errors, CPU capacity and off-CPU time against `account.py`. The retained actual
136,151-event 8-CPU trace agrees exactly.

## Independently booted matrix

`matrix.py` plans and resumes full paper-thread batches. Its default purpose is
**breakdown only**, leaving main timing execution to the evaluation coordinator.
Explicit `--purposes main` selects feature-disabled ISOs and no collector;
`--purposes overhead` rotates disabled/inactive/active controls (Linux has only
no-perf/perf). Each system/state/thread/repetition is a fresh VM boot. Five boots
per point are the default. The paper thread set is read from `paper-targets.csv`.

Provide a JSON configuration with `environment_label`, `provenance` (source,
image, build features and build manifest references), `benchmark_disk`, and
`systems`. Every disk, archive, ISO and kernel is an object with explicit `path`
and `sha256`. `systems.linux` requires `kernel` and `archive`; `systems.adv` and
`systems.rw` require `enabled_iso` for breakdown, `disabled_iso` for main, and
both for overhead. Configurable values include `memory_gib` (64), `vm_timeout`
(14400 seconds), `workload_timeout` (1800), `qmp_port` (15351), `frequency_hz`
(199), `jvm_min_samples` (1000), and `jvm_max_launches` (200).

Use paths visible in the execution namespace. Plan there as well: collector
source paths/hashes are frozen and checked on execution. New schema-v2 plans also
bind `scripts/evaluation/{run_vm,results_disk,summarize}.py` and
`scripts/step_by_step_scripts/start_linux.sh` in `collector_sources`. The new
executor refuses older plans; preserve their results and create a fresh plan
for new work. Historical reports remain readable and explicitly retain the
older validation semantics. Never mix the preserved
v5 archive/input disk with the rebuilt final environment under the same label.
For final-environment runs record archive SHA256
`aa08d0e7e4d09d5cd4a83852ae31bccdfdb9d6e673a860e7d7087444e272c8e8`
and select `environment/output/bench_data-rebuilt.img` explicitly.

```sh
# First prepare only the high-scale smoke stage. These commands do not boot.
python3 scripts/breakdown/matrix.py plan --config matrix-config.json \
  --output smoke-matrix --threads 64 384 --repetitions 1
python3 scripts/breakdown/matrix.py run smoke-matrix > smoke-dryrun.jsonl
# Only after the coordinator grants the exclusive VM slot, in QEMU's namespace:
python3 scripts/breakdown/matrix.py run smoke-matrix --execute --max-runs 1
# Resume after inspecting the first result; failures require an explicit retry.
python3 scripts/breakdown/matrix.py run smoke-matrix --execute
python3 scripts/breakdown/report_matrix.py smoke-matrix --output smoke-report.json
# After smoke gates pass, plan the default full 12-thread/five-repeat breakdown.
python3 scripts/breakdown/matrix.py plan --config matrix-config.json --output full-matrix
```

Execution checks immutable input/collector hashes, serializes matrix processes,
creates fresh numbered attempts, and stops on the first failed VM or invalid
native/profile record. Schema-v2 execution requires guest exit 0, launcher exit 0
for Linux or 33 for Corten's ISA debug-exit, and no `forced_shutdown` flag
(`run_vm.py` sets it on shutdown timeout and omits it on clean termination).
This checks the recorded VM termination, not host descendant release: the common
driver always calls its process-group cleanup routine. Independent host lifecycle
audits remain required. Reports link the actual invocation, command, status,
batch/trial records and VM result alongside the matrix plan; this path produces
no `vm/config.json`. Reports describe saved status and do not revalidate runs.
`--retry-failed` preserves the failed attempt and creates
a new one; passed jobs are skipped. Interrupted attempts are also preserved.
The process lock does not replace scheduling with other benchmark/build owners.
Corten active results require the declared CPU scope, valid per-CPU capacity and
rendezvous accounting, and zero unknown CPU time. Independent clock calibration
is still a separate gate; parser validity does not establish calibrated timing.

Linux JVM breakdowns use at least 20 distinct whole-process captures per boot,
continuing until 1000 total samples or 200 launches. Every raw launch and native
metric is retained. `adaptive_jvm.insufficient_at_cap` explicitly marks unmet
sample targets; reaching the target does not establish independent samples or
stable estimates. Main/overhead JVM trials use one launch. `report_matrix.py`
retains each launch's phase estimate and sample count, reports within-boot phase
variance, pools period weights within each boot, and computes bootstrap median
intervals across at least five independent boots. It keeps Linux exact phase ns
null. The report also uses native fixed-work timings for overhead ratios, never
outer collector setup/export/decoding times. Smoke results do not establish
paper parity, small overhead, or cross-CPU clock calibration.

Selected execution still requires separately reviewed RAM/CPU settings, matched
enabled/disabled products, input/tool/firmware identities, per-configuration clock
gates and exclusive host lifecycle ownership. This adapter does not supply those
gates or change measurement phases, scheduling, estimators or tuning defaults.
