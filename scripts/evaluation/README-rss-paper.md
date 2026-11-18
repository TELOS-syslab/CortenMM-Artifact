The opt-in RSS paper workflow measures Linux ptmalloc and tcmalloc on Dedup
and Psearchy. It is a new, explicit protocol:64 workers,64 vCPUs,128GiB RAM,
20ms `/proc/PID/status` samples, five independent boots per application. Each
boot executes four native processes: both allocator binaries, each with an
unsampled and a sampled run. Allocator and sampling order rotate by the frozen
repeat index. Historical RSS worker counts, period and units are unproven.

`collect_rss.py --full-descendants` enables the Linux subreaper collector in
`collect_rss_tree.py`. It follows children of every task, adopts orphaned
children, waits until `ECHILD`, and records PID/start identities, native wait
statuses and every discovery/reap event. Every observed/reaped native status
must be zero; an orphan exiting7 blocks success even if its root exits0. SIGINT, SIGTERM, exceptions and deadlines
enter verified pidfd cleanup. A workload root exiting first does not end the
measurement. The unsampled control only waits/reaps; periodic ownership and RSS
scans are disabled. It discovers descendants only if interruption requires
cleanup. The existing default collector and old evidence keep their original
root-exit semantics. Native Psearchy itself waits for workers but does not inspect
their wait statuses; strict acceptance also requires empty native stderr and its
single64-worker positive native result. Exit statuses consumed by an intermediate
parent are unavailable to the collector; these guards do not prove Psearchy
worker exit statuses. This does not rewrite the producer.

RSS is the sum of observed processes' resident counters. Shared pages may be
counted repeatedly. Counters and scans are sequential, can lag, and can miss
short-lived children or peaks. Missing counters stay null. A sampled peak is a
lower bound on the continuous-time peak. This is not unique physical memory,
PSS, allocator heap charge or a CortenMM memory-accounting result.

The dedicated `run_rss_vm.py` checks the realized64 vCPUs/128GiB and KVM before
sending the guest command. It verifies that all QMP thread IDs belong to its
recorded direct QEMU PID, then verifies distinct affinities. The Linux launcher
execs QEMU in that same recorded session. `rss_owned_process.py` binds PID,
start ticks, boot ID, session and ancestry before launch; SIGTERM cleanup gives
the runtime60 seconds before a verified pidfd fallback. The outer controller
owns the root runner process group. Forced/fallback shutdown, orphan survival,
nonzero observed/reaped native exits or missing result extraction block acceptance. SIGKILL or
host failure can leave incomplete evidence; no interrupted attempt is retried
or made eligible automatically.

Prepare and review a new campaign; these source operations do not build or boot:

```sh
python3 scripts/evaluation/prepare_rss_paper.py \
  --output .campaigns/rss-paper-NEW/source-plan
```

Stage/freeze the complete helper directory structure before creating the source
plan if using a private harness. Helper paths are exact provenance, not labels;
retain documented aliases when transporting immutable records. Every template
binds the source plan, all guest/transport/start_linux/analysis helpers, QEMU and
Python bytes, kernel/archive/input-disk bytes, host receipt and original build
receipts. The public common `run_vm.py` is not modified by this workflow.

After obtaining exclusive resources and the medium-priority TELOS lease on
Avalon, collect `host-preflight` on the physical host and in the execution
container. It requires64 available CPUs,128GiB available RAM and KVM API12.
Retain the physical host hostname/boot ID/topology separately from a container
hostname. Create `inputs-context.json` with `kind: rss_paper_input_context`,
`status: passed`, `inputs` containing the exact kernel/archive/benchmark_disk
`{path,sha256}` bindings, `physical_host` binding the physical preflight file,
`container_image` as `{id, inspect}`: the full immutable image ID and a `{path,sha256}` binding
to actual `podman inspect` JSON of the running read-only container.
`source_build_provenance`
listing original `{path,sha256}` receipt files, and
`exclusive_resource_and_lease_context` describing the actual resource/lease
ownership. The two host receipts must have the same physical boot ID. Do not
rewrite old build paths to imply new validation.

Run this workflow in a distinct container with `--read-only`, the immutable
image, writable result/harness mounts and required tmpfs mounts. Preserve actual
`podman inspect` output after launch. Its `Id` and `Image` must match the runtime
`/run/.containerenv` id/imageid; the runtime also checks the actual root filesystem
read-only flag. A human image label alone cannot satisfy acceptance. Offline
verification reparses the saved raw containerenv bytes against that original
inspection; it does not claim the old container is still running.

The context also requires `firmware: {bios, data_inventory}`. `bios` is the exact
explicit SeaBIOS `{path,sha256}` file; `data_inventory` binds the JSON emitted by:

```sh
python3 scripts/evaluation/rss_execution_context.py \
  --data-dir EXACT_QEMU_DATA_DIR --output qemu-data-inventory.json
```

The inventory retains every file byte/hash, file symlink target and directory
membership, rejects directory symlinks, and is rechecked before launch and by
the strict adapter. The new owned mode passes explicit `-bios` and `-L` arguments.
The Linux launcher's existing default keeps both new argument lists empty.
This firmware choice is part of the new protocol and needs its own functional
gates; no equivalence to unbound historical default BIOS bytes is inferred.

```sh
python3 scripts/evaluation/rss_paper_matrix.py host-preflight --output HOST.json
python3 scripts/evaluation/rss_paper_matrix.py template \
  --source-plan SOURCE_PLAN/plan.json --context inputs-context.json \
  --host-receipt HOST.json --kernel KERNEL --archive INITRAMFS \
  --benchmark-disk DATA_DISK --qemu QEMU --output template.json
python3 scripts/evaluation/rss_paper_matrix.py run --purpose functional \
  --protocol template.json --output functional --max-trials 1
# Continue only after retained evidence passes validation and resources/lease
# are available; a cooperative checkpoint exits3. No max means all remaining.
python3 scripts/evaluation/rss_paper_matrix.py run --purpose functional \
  --protocol template.json --output functional
```

Two fresh functional boots are required, one per application. Each must pass all
four native runs, unchanged prepared inputs, actual allocator binary identities,
complete descendant reaping, at least ten nonempty samples for each sampled run,
and status/unsampled native throughput ratio>=0.95 for both allocators. An
independent reviewer must inspect the raw gates and provide a JSON receipt with
`kind: rss_paper_functional_review`, `status: accepted`, `template` and
`functional_matrix` exact `{path,sha256}` bindings. These functional guests are
excluded from evaluation and cannot be reused as its five repetitions.

The controller retains every invocation, including preflight/lock failures, and
requires exactly one original passing attempt per evaluation slot. It does not
retry or discard failures. The strict adapter rechecks all ten boots/40 native
processes, source/input/boot/owner/QMP/argv/deadline bindings, unique guest boot
IDs and original raw sample arithmetic. Each allocator/application has five
within-boot native status/unsampled throughput ratios. The lower endpoint of the
deterministic two-sided95% median bootstrap interval must be>=0.95. A failure
blocks figure eligibility and preserves every ratio; there is no performance
filtering or scaling. Bootstrap uses the shared bound5000-resample, seed0
implementation. Native throughput, not setup/teardown elapsed time, measures
sampling overhead.

The renderer shows all five raw sampled traces for each allocator in each
application panel. It converts bytes to MiB and nanosecond offsets to seconds,
leaves null gaps, and does not stretch, smooth, extend or select traces. It also
writes all20 sampled peaks and every raw time-series point to CSV. Paper prose
and captions must state this new scope when actual measurements are available;
source preparation alone does not refresh the historical paper figure.

Small source fixtures (no benchmark build or VM):
