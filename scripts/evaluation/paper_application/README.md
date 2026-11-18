# Native application protocol

These controllers run the original application payload without changing its
commands, working sets, allocator choices, launch counts or native units.
`application_protocol.py` accepts Dedup's native result when its final number
and the shell's `***TEST_END***` delimiter share a line. Only that exact numeric
result boundary is normalized. Missing, duplicate, malformed, failed or
wrong-worker results remain errors.

Run the decoder and design regression checks from the artifact root:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest discover \
  -s scripts/evaluation/paper_application -p test_native_metrics.py -v
```

The declared matrix has 48 excluded endpoint functional boots and 1,440 primary
boots: 24 system/family/allocator configurations, 12 worker counts and five
independent boots per cell. Five native JVM launches within one boot produce
one boot median. Metis uses the original 1,600 MiB input. Throughput conversions
preserve native fixed-work definitions. Raw serial data, timestamps, actual
launch commands and pre/post clock checks are required for every observation.
Guest input sizes, CPU count and the full affinity mask are written to serial
before their assertions. Raw review independently requires the expected count
and every configured CPU; a failed check retains its actual observation.
After those observations, the guest emits a nonce-bound READY and waits for
the host's exact GO before its unchanged one-second probe. The host records
the actual send time and byte count, and raw replay checks READY/GO/START
ordering. The receiver avoids serializing the full configuration after GO.
The guest constructs marker names from split string literals. The echoed Python
source therefore contains no complete output marker that terminal wrapping could
mistake for a second report. Actual output bytes are unchanged, and the raw
decoder still rejects missing or duplicate reports rather than filtering them.
The host interval uses the first received byte of each fixed START/END marker
prefix. Numeric END report delivery can lag the marker and is recorded separately;
it is outside the clock interval. The full raw stream and receive journal remain
required. Fragmented-report tests reject incorrect TSC and monotonic scales.
TSC, guest monotonic and host-arrival bounds remain unchanged; no time is scaled.
The fresh functional design checks all 24 configurations at 384 workers first,
then at one worker. Primary trial order is unchanged.

Input qualification compares retained source, executable modes, symlinks,
payloads, SDKs and native build products directly. The current retained-build
selector explicitly names the original accepted ordinary products; it must
not be relabelled as a build of a later source revision. A new source/product
selection needs its own actual build configuration and qualification.

`build_fixed_product.py` builds a new Git-free generation at canonical
`/work/source`, using its own initially empty Cargo home, the pinned compiler
and a cache-only supplement. It records actual commands, environment, compiler
and resolved features, compares source bytes/modes/links before and after,
and checks the resulting ISO's ELF and payload directly. It launches no VM.
Each declared ordinary, ablation or counter product uses a separate generation.

`qualify_fresh_application_inputs.py` consumes those actual native build and
host configurations. It requires successful completion, the expected fixed
features, matching canonical SDKs, direct source/product/payload comparisons
and the original performance Linux from the immutable image. Its explicit plan
supplies the current lease and physical boot. Fresh products have a distinct
configuration kind and template policy; they cannot inherit retained-build
claims or an old hardcoded resource admission. Neither build success nor cold
qualification establishes remote readiness or performance.

Invoke controllers as files in this directory, or stage these modules together
in a private read-only runtime. Runtime admission still requires an own active
Avalon lease, current host/PID1 context, KVM access, complete inherited cgroup
limits, native firmware and a predeclared complete matrix. The scripts do not
acquire or renew leases. Corrected attempts retain old failures separately;
there is no automatic guest retry, partial export or context pooling.

`export_application_tables.py` consumes only a complete independently replayed
matrix. Its output is saved numeric data for separately maintained artifact
and paper plotters; this package does not render paper figures.

Both kernel submodules include the [task-exit fix and regression](../../../cortenmm-adv/ostd/src/task/processor.rs). The regression fails on the original task-exit sequence
and passes with the fix on local one-vCPU ADV and two-vCPU RW guests. Profiling
scope closure remains mandatory.

The [affinity-size check](../../../cortenmm-adv/kernel/core/src/syscall/sched_affinity.rs)
fixes a Linux syscall compatibility bug: a successful short affinity copy hid
CPUs from callers that grow their buffers after `EINVAL`. Short or misaligned
buffers are now rejected before any write. The native regression checks the
error, untouched buffers, complete masks and successful-copy boundaries. A
small local KVM guest exercises both that regression and Python's affinity API.

The [proc-stat snapshot implementation](../../../cortenmm-adv/kernel/core/src/fs/fs_impls/procfs/stat.rs)
keeps CPU records stable across chunked reads while decimal counters grow.
Regenerating the entire file at each byte offset can lose CPU records and make
libc report fewer CPUs than the full affinity mask. Each open now retains its
snapshot until a read starts again at offset zero. The public C regression reads
small chunks under concurrent CPU load, checks every CPU ID and all ten numeric
fields, and reaps every worker. It passes on native Linux and the fixed small KVM
guest; the original kernel fails the CPU-record check. The benchmark still
requires exact guest CPU counts and full affinity before and after each workload.
