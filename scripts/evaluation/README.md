# Repeated evaluation

Run from the repository root after `environment/build.sh` and the shared
`environment/build-initramfs.sh` have completed. The host launcher records KVM,
CPU topology/settings, and the selected container image before starting a
headless container. It does not change host settings.

The [Apache and LevelDB macrobenchmarks](file_macro/README.md) use a separate
matched-core sweep from 1 to 384 workers. Compare Linux 6.13.8, CortenMM
ADV, RW, base and +vpa, with separate Linux and ADV CPU profiles.
Use Unix-domain streams on all systems. Earlier fixed-VM tests of
mapping latency and TCP transport are documented separately.

For [RadixVM Metis and single-core microbenchmarks](baselines/radixvm-metis.md),
use the isolated 384-CPU build at every worker count, including one worker.
The [Linux RSS traces](paper_rss/README.md) track resident memory over time
for Dedup and Psearchy with 64 workers and paired sampling controls.

The [application drivers](paper_application/README.md) and the
[allocator RSS protocol](README-rss-paper.md) document their workload and clock
requirements. For controllers launched through `podman exec`, see the
[persistent parent instructions](README-container-parent.md). The research
workspace keeps earlier round-specific protocols under `.campaigns/`.

```sh
# Inspect the planned repetitions without launching guests.
bash scripts/host_run_all_experiments.sh --dry-run

# One small diagnostic batch before a full run.
CORTEN_RESULTS_DIR="$PWD/experiment_outputs/smoke-matrix" \
  bash scripts/host_run_all_experiments.sh \
  --families micro --threads '1 8' --repeats 1 --no-ablations

# Full implemented x86 matrix: five independent trials per point.
CORTEN_RESULTS_DIR="$PWD/experiment_outputs/evaluation" \
  bash scripts/host_run_all_experiments.sh

python3 scripts/evaluation/summarize_matrix.py \
  experiment_outputs/evaluation/matrix.json \
  --output experiment_outputs/evaluation/summaries --purpose evaluation
python3 scripts/evaluation/plot_summary.py \
  experiment_outputs/evaluation/summaries/micro_x86-*.json \
  --output experiment_outputs/evaluation/plots

# Alternatively summarize and plot all measured families in the new image.
CORTEN_REPORT_PURPOSE=evaluation bash scripts/host_plot_all_experiments.sh \
  experiment_outputs/evaluation/matrix.json experiment_outputs/evaluation-report
```

Use `--help` on the Python scripts for exact options. The matrix includes
microbenchmarks, JVM, Metis, dedup, psearchy, PARSEC, LMbench and the macro
single-allocator/distributed-allocator ablations. PARSEC defaults to the ten applications plotted in the paper; ferret and x264
remain available through explicit `--parsec-apps` selection. For all twelve, use
`--parsec-apps canneal dedup streamcluster blackscholes bodytrack facesim fluidanimate freqmine vips swaptions ferret x264`.
The chosen applications are frozen in the plan and determine expected guest
counts. Standalone `allparsec.sh` accepts the same space-separated selection in
`CORTEN_PARSEC_BENCHES`. This change requires a fresh plan; old frozen campaigns
are preserved and cannot resume against changed source. Memory/RSS have separate
diagnostic runners. RadixVM, NrOS, RISC-V and diagnostic breakdowns use separate
protocols; the primary x86 matrix alone does not reproduce those studies.

For a separately prepared ADV source/build tree, `--systems corten-adv
--families jvm metis dedup psearchy --only-ablation dva` runs only the existing
`corten-adv-dva` configuration; `--only-ablation base` selects `corten-base`.
Each tree keeps the same feature selection throughout its repetitions. The
plan binds the choice and make arguments, and uses ptmalloc for the two allocator
applications, matching the ordinary ablation matrix. This option rejects other
systems/families, external make flags and ordinary prebuilt products. Prepare
and validate each tree and its exact compiled feature fingerprints before
measurement. Existing frozen harnesses and their plans remain unchanged.

`CORTEN_RUNTIME` selects Podman (default) or Docker. `CORTEN_IMAGE` defaults to
`localhost/cortenmm-artifact:corten-7`. Path overrides such as `LINUX_KERNEL`,
`ARTIFACT_INITRAMFS` and `BENCH_DATA_IMAGE` must exist inside the container;
the repository is mounted at its original absolute path. `BENCH_MEM_GB` changes
guest memory, otherwise each VM gets max(64 GiB, 2 GiB per vCPU), matching the
legacy launcher. Small-memory diagnostic results must not be labeled final
paper comparisons. The Linux default command line disables THP and mitigations.

Every guest trial has a fresh directory containing configuration, raw serial
output, guest exit status, CPU pinning, source identity and hashes of the booted
kernel/initramfs (plus generated Corten Cargo.lock). The input disk is attached
with a temporary snapshot. Keep the environment payload inventory and image
identity with the results. The runner must be in the same PID namespace as QEMU;
QMP reports thread IDs in that namespace. No tmux or interactive terminal is
required. Boot and workload deadlines are configurable with
`CORTEN_BOOT_TIMEOUT` and `CORTEN_WORKLOAD_TIMEOUT`.

The summarizer excludes failed/incomplete trials, retains their failure records,
and first averages samples within a VM trial. It compares the median of
independent trials against the historical figure targets in
`migration/paper-targets.csv`. Its bootstrap
interval expresses new-run variability; the historical targets have no supplied
variance. Fewer than five trials remain insufficient, and an interval crossing
the target remains inconclusive. Numeric success also requires a comparability
audit of workload, kernel, compiler, hardware and configuration. LMbench's paper
unit inconsistency is retained rather than silently converting its targets.
Historical plotting corrections and synthetic breakdown values are never
applied to new data.

`collect_memory.py` observes a synthetic mapping at explicit before/after
barriers. Workers establish their stacks and affinity before the baseline and
remain parked until both snapshots finish. `--layout contiguous-floor` preserves
the historical floor-divided assignment (including its untouched tail), while
`contiguous-balanced` covers every page and `strided` preserves the earlier
control. `--affinity distinct` pins workers to different allowed guest CPUs and
records their assignment. The probe requests MADV_NOHUGEPAGE for its data mapping
and records support. This synthetic 64 MiB scenario remains distinct from the
paper prose's 1.6 GB Metis workload.

The shared archive may contain an earlier probe. `run_memory_rss.py` compiles and
overlays the current probe/collectors through an isolated results disk without
changing the archive. Invoke it inside QEMU's PID namespace with exclusive use
of the benchmark VM slot:

```sh
python3 scripts/evaluation/run_memory_rss.py --system linux --workload memory \
  --cpus 8 --threads 1 3 8 --repeats 3 --output experiment_outputs/memory-controls
python3 scripts/evaluation/run_memory_rss.py --system linux --workload dedup \
  --cpus 8 --threads 8 --repeats 5 --smaps --output experiment_outputs/dedup-rss
python3 scripts/evaluation/run_memory_rss.py --system linux --workload psearchy \
  --cpus 8 --threads 8 --repeats 5 --smaps --output experiment_outputs/psearchy-rss
python3 scripts/evaluation/summarize_memory_rss.py \
  experiment_outputs/dedup-rss/guest/recovered --output experiment_outputs/dedup-rss-summary.json
```

Use `--prepare-only` to prepare payloads without booting. The memory summary
retains raw status/maps and optional smaps_rollup at each barrier. Linux VmPTE
excludes VMA and auxiliary heap storage. Unsupported metrics remain null.
The default-off Corten `memory_accounting` feature measures existing rooted PT
pages, actual boxed NodeState slots and BTree allocation slots; it requires its
own diagnostic build. The reported components cover only those allocations.

Allocator RSS runs use both pt/tc binaries, exact copied input outside timing,
explicit thread counts, input/binary hashes, fresh Psearchy databases and retained
raw samples. Independent unsampled, 20 ms status and optional smaps trials
rotate order across repeats. Collection covers the root command and observed
descendants until the root exits, protecting identities against PID reuse.
Summed RSS counts shared pages per process; optional PSS apportions them.
Sampling overhead is evaluated from native throughput and elapsed ratios against
unsampled controls. Peak samples may miss short-lived peaks and status RSS may
lag. Historical RSS CSV producer/thread count/units/sampler are undocumented,
so the new summaries make no direct point-equivalence claim.

Corten allocator RSS additionally requires a supplied feature-off ISO and
`--accounting-feature off`; status reads in a diagnostic image would otherwise
walk metadata. Its proc support profile marks rusage maxrss unsupported (raw
placeholder retained), and smaps sampling is unavailable. Trial accounting
distinguishes completed failures, missing summaries and unstarted planned work.
`prepare_memory_matrix.py` prepares the approved matched-CPU union through 384
without booting or compiling; its immutable accounting images predate later
production optimizations. Read the source binding and scope in each plan.

Breakdowns have a separate collector and validation schema under
`../breakdown/`. Profiling must be disabled for primary performance runs.
`results_disk.py` optionally creates an ext2 result disk and extracts it after
QEMU has stopped without requiring a host mount. Serial archive transport is
also available in the breakdown collector. Do not mount or extract a result
disk while a guest is writing to it.


## Results and plotting

Keep raw measurements, logs, failures and useful configuration under ignored
results directories. Do not produce provenance hashes, checksum manifests or
audit receipts. Validate measured values, completeness, units and actual run
configuration directly.

Artifact plots use `plot_summary.py`, `plot_memory_rss.py` or the independent
`scripts/plot_scripts/` tools. Paper SVGs are generated only by
`paper-asterinas-fv/bench-figs/scripts/`; export plain CSV measurements rather
than invoking paper plotting from this repository. The paper's `BENCHMARKS.md`
defines its import and plotting workflow.
