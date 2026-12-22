# File-backed mapping workloads

These two application scalability experiments adapt Section 7.3 of Kim, Kwon
and Kang, *Scalable Address Spaces using Concurrent Interval Skiplist*,
SOSP 2025, DOI 10.1145/3731569.3764807. The independent sample is a new VM
boot. Use the same binaries, snapshots and QEMU for all configurations.

## Build and prepare

Use x86-64 Debian 13, GCC, Make, OpenSSL development headers, Snappy and
LevelDB development packages, Apache binaries and APR libraries. Extract
packages into a staging prefix or use the corresponding system packages.
The runs used apache2-bin 2.4.72-1~deb13u1, APR 1.7.5, APR-util 1.6.3,
libleveldb-dev 1.23-5+b2 and libsnappy-dev 1.2.2-1. Place fresh source
trees from [LevelDB 1.23](https://github.com/google/leveldb/releases/tag/1.23)
and [wrk 4.1.0](https://github.com/wg/wrk/releases/tag/4.1.0) in the prefix.
The build helpers modify these disposable trees. Use a prefix without spaces.

```sh
driver=$PWD/scripts/evaluation/file_macro
prefix=/path/to/stage
experiment=/path/to/new/experiment
mkdir -p "$experiment"
(cd "$prefix/leveldb-1.23" && bash "$driver/build-db.sh" "$prefix/usr")
(cd "$prefix/wrk-4.1.0" && bash "$driver/build-wrk.sh")
HTTP_TRANSPORT=unix bash "$driver/package.sh" "$prefix" "$experiment/app"
cd "$experiment"
bash "$driver/prepare.sh"
```

The helper packages the executable loader and libraries. The wrk change retries
nonblocking reads on EAGAIN. The db_bench driver reports the operation count
and the duration from the earliest worker start to the latest finish. Its
standard micros/op sums thread time and cannot give aggregate throughput.
The driver rejects I/O errors and incorrect value lengths. Starting read
seeds one after the fill seed avoids replaying the writer's key stream in
reader zero. The reported hit count describes only the first worker.

Populate a single database using two million random writes with 4 KiB values.
Repeated keys overwrite earlier values. Keep this image fixed across boots.
The database staging directory printed by prepare.sh is disposable after
successful image creation. Set TMPDIR to a large scratch filesystem if needed.

## Guest inputs and execution

Use the ordinary release-LTO ADV and RW ISOs in adv.iso and rw.iso,
the matching OVMF.fd, and the same shared archive embedded in the ISOs.
Place bzImage (Linux 6.13.8), artifact-initramfs.cpio.gz, ext2.img and
exfat.img under common/. Use the QEMU installation under qemu/ with
bin/qemu-system-x86_64 and share/qemu/ (10.0.2 in the measured run).
These guests automatically mount the first benchmark disk under
/benchmark/bin/vm_scale_bench_data. Each boot gets writable temporary
snapshots. The full sweep needs KVM and CPUs 0–383. Use rootless Podman for local KVM.

Follow the artifact evaluation guide for a supervised exclusive lease before
Avalon access. Supply an executable guard that exits nonzero if that lease,
host boot, or exclusive use has changed. Keep the watcher and heartbeat
under supervision. Do not run concurrent guests.

## Matched-core sweep for the paper

Use the Unix-stream build of both programs. With the full ADV and RW
kernels, use release LTO and the benchmark features
`artifact_busy_poll,lazy_tlb_flush_on_unmap`. Build two more ISOs from
the same ADV code with only `artifact_busy_poll` as a benchmark feature.
For `base.iso` enable `FEATURES=single_vmar_alloc`, and for `vpa.iso`
leave FEATURES empty. Prepare `adv-profile.iso` as described in the
profiling section. The same ext2 data and output disk layout applies to
every boot. Use fresh output directories.

```sh
python3 -B "$driver/scale.py" runs --guard ./guard
python3 -B "$driver/scale.py" runs --export tables
python3 -B "$driver/../../plot_scripts/plot_file_macro.py" tables plots
```

Match workers and pinned vCPUs at 1, 2, 4, 8, 16, 32, 64, 128, 192,
256, 320 and 384. Allocate max(64, 2 × workers) GiB. Each fresh boot
warms the database and runs Apache and LevelDB once. Use 10 wrk threads
and 400 persistent Unix-domain connections across the sweep so the
connection count exceeds the maximum Apache width. Use 15,360 random
lookups at each width so each thread gets the same integer share.
The first worker's hit count is a diagnostic. Use the completed operation
count and wall interval of all workers for the rate.

Request a three-second Apache load. Use wrk's actual elapsed interval
including worker shutdown, accepting 3.00–4.00 s on all five kernels
and both profiled builds. Cross-check the reported rate against the
request count and elapsed time. Reject socket, timeout and HTTP errors.

Five rounds rotate the widths and order of seven configurations, reversing
configuration order on even rounds. The uninstrumented boots supply the
five throughput series and the controls for separate Linux and ADV profile
boots. A full export checks 420 guests and yields 600 rates and 240 CPU
profiles. Place a STOP file under the output directory to pause between
boots. Keep excluded pilots and failed attempts separately before resuming.
Do not mix these measurements with the original fixed-VM experiments.

## Original 32-vCPU series

```sh
python3 -B "$driver/series.py" --guard ./guard --gates
python3 -B "$driver/series.py" --guard ./guard
python3 -B "$driver/export.py" results tables
python3 -B "$driver/../../plot_scripts/plot_file_macro.py" tables plots
```

The excluded checks cover 1 and 32 workers on each kernel. Five subsequent
rounds rotate kernel and width order. Every boot uses 32 pinned vCPUs, 64 GiB
and a 2.25 GHz TSC. The runner checks QMP and compares guest TSC and monotonic
time with the host before and after the suite (1% tolerance). Retain failed
attempts and all raw observations. The runner refuses to overwrite a failed
directory. Keep it separately if a replacement boot is needed.

- Apache serves one static 64 KiB file in a single process with worker MPM,
  mmap enabled, sendfile disabled and persistent connections. The event MPM
  produced socket errors in preliminary trials. Ten in-guest wrk threads
  offer 100 loopback connections for three seconds. The client shares the
  guest CPUs. Throughput counts completed responses. A separate fetch checks
  the entire body. Reject socket errors, timeouts and HTTP error summaries.
- The guest reads every SSTable before timing. Each width opens the same
  boot-local database and distributes 16,384 random reads evenly among
  workers. The 64-file limit induces table cache eviction and remapping.
  The database can compact during reads. A fresh snapshot starts each boot.
- After ordinary timings, fresh application processes run separate probes
  with 1 and 32 workers, using two seconds and 8,192 reads respectively.
  The preload library counts and times successful file-backed mmap calls and
  all successful munmap calls in those processes. The HTTP client is excluded.
  This includes setup and concurrent waits. The server counters are sampled
  just after wrk exits. These are elapsed times at the userspace interface,
  not kernel CPU shares or measurements of a specific lock.

Export all five rates and probe totals per point. Only the paper repository
produces the paper SVGs. The artifact plotter writes independent previews.

## Matched local-stream experiment

The optimization target is at least twice the matched Linux 6.13.8 median
on **each** application at 32 workers, first for ADV and then for RW. Use
five independent boots per system. Report all widths and retain the
separate TCP results.

To isolate local file service from the guest TCP implementation, run the
same packaging command with the following environment variable in a fresh
experiment directory.

```sh
HTTP_TRANSPORT=unix bash "$driver/package.sh" "$prefix" "$experiment/app"
```

Use this image for **every** kernel in the comparison. The default is TCP.
The optional local.so adapter connects Apache and wrk through abstract
Unix-domain stream sockets. The readiness check verifies the HTTP status
and the complete response over that same transport. Apache still opens
and maps the file, and wrk still reads the complete HTTP responses.
LevelDB never loads the adapter. This is a local file-serving comparison.
It does not measure TCP performance.

Use the adapter only for this isolated single-listener guest. It translates
the loopback port into a Unix socket name, presents a placeholder peer
port to APR and ignores TCP-specific socket options. It cannot provide
network peer identity or network access control. The guest emits
`HTTP_TRANSPORT` and the exporter checks that all boots agree. Legacy
logs from the original TCP experiment predate this marker. The exported
`http-transport.txt` records the protocol for each set of tables.

Run `python3 -B "$driver/compare.py" results` to check the goal directly
from the raw boots. It returns zero only when all four ratios reach 2×
before rounding. Apache rates are requests/s and LevelDB rates are lookups/s.

## Whole-command CPU profiles

Prepare the same Unix-stream payload and database as for throughput. Use
the ordinary optimized ADV build as `adv.iso` and a second release-LTO
build of that same source with `FEATURES=breakdown_counters` as
`adv-profile.iso`. Keep the benchmark features unchanged. The Linux guest
needs perf and readable kernel symbols. The host needs mke2fs and debugfs.
Use a fresh directory for the paired boots and a guard that admits only an
isolated host under the experimenter's active lease.

```sh
python3 -B "$driver/cpu_series.py" --guard ./guard --output paired
python3 -B "$driver/export_cpu.py" paired profile-tables
```

Each round alternates Linux and ADV and balances profile and control order.
Each system has five fresh profile boots and five separate uninstrumented
control boots. A single boot includes both workloads at all five widths in
the same rotated order as the throughput series. The additional ext2 disk
collects profiling output. Preserve failed runs separately before resuming.

Linux perf records inherited cpu-clock samples and frame-pointer call chains
at 199 Hz. ADV enables the online counters in the parent shell and drains
for 250 ms after the application exits. The controller and wrk are outside
the recorded process tree. The scopes cover startup and teardown, including
the HTTP readiness check on the server side. LevelDB profiles cover the
entire command, including database open. For throughput, the ordinary
timers cover wrk's load interval and the database workers' lookup interval.

The exporter uses the common breakdown classifiers and keeps unknown
weight in the denominator. It rejects lost samples, invalid CPU counts,
counter discrepancies and unfinished stacks. `file-cpu-weights.csv` contains
one row per profiled application and worker count per boot. `file-traces.csv`
contains additional call-chain diagnostics and ADV operation counts. Linux
diagnostics count sample period weight for stacks containing the named
kernel frame. They overlap CPU phases and must never be added to the
phase totals. `file-overhead.csv` reports 100 × (control rate / profile rate
− 1), the change in elapsed time per operation. No correction is applied
to either throughput or CPU shares.

The CPU table also carries the paired rates and the diagnostics used in
the paper. On ADV, `mmap_entries` and `munmap_entries` count syscall
entries for the entire command. On Linux, `unknown_with_munmap` counts
the period weight of unknown samples containing `__x64_sys_munmap`.
`mapping_rwsem` counts samples by period when the kernel stack contains
`rwsem_down_write_slowpath` together with `__x64_sys_munmap`,
`__x64_sys_mmap`, `ksys_mmap_pgoff` or `vm_mmap_pgoff`. Divide each
weight by the sum of the phase weights in that boot before averaging
the five shares. Take separate medians of syscall counts and of the
five ratios of paired rates. These diagnostics never enter phase totals.

For the artifact preview, write both exports into the same tables
directory and run the same plot command as above. With CPU weights
present the preview shows throughput, Linux CPU shares and ADV CPU
shares. A throughput-only export still supports the original latency
diagnostics.

## Dedup and the single-page unmap controls

Reuse the same four CortenMM builds, Linux kernel, QEMU, pinning and VM
sizes as the application scaling runs. Keep the regular benchmark disk at
`common/benchmark-disk.img`. Dedup uses the 805,000,000-byte input on
that disk, the unmodified initramfs script and the clocks on `app.img`.
Each boot runs only one allocator and worker count.

```sh
python3 -B "$driver/dedup.py" runs --plan
python3 -B "$driver/boot.py" base 256 runs/r1-256-base-pt dedup pt
```

The first command prints the arguments for all boots in execution order.
The second illustrates the first boot. Check the active exclusive lease
and host activity before each boot. Keep failed or overlapping guests
outside `runs` and retry the same configuration. The first sweep covers
the three ADV builds and Linux with ptmalloc, plus the other configurations
at 64 workers. The second covers all remaining RW and tcmalloc cells.
Each configuration has five fresh boots at each of the twelve widths.

```sh
python3 -B "$driver/dedup.py" runs > dedup-rates.csv
```

The exporter checks VM settings, both time intervals, the allocator,
the native result and the compression statistics. Divide jobs per hour
by 60 and plot the median jobs per minute.

For the single-page comparison use the +vpa and ADV builds above.
Build a third image with the ADV features and change only the call
to `cursor.unmap()` in `remove_private_leaf_page` in
`kernel/core/src/vm/vmar/vmar_impls/unmap.rs` in a private copy.
Use `cursor.unmap_for_synchronous_flush()` there. This keeps the
single-page metadata update and uses the existing flush completion
before the cursor is released.

Run six one-vCPU, 64 GiB boots of each image. In place of the Dedup
command between the two clock checks, run `/test/scale/munmap 0 1`
and `/test/scale/munmap_virt 0 1`. Reverse the order in even rounds.
Alternate the +vpa and ADV builds by round. Run the six synchronous
controls separately. Verify the one-worker header and 32 positive
latencies for each case, then report the mean of the last 16 in ns.
Use all six inverse latencies to compute each median rate.
