# Repeated evaluation

Run from the repository root after `environment/build.sh` and the shared
`environment/build-initramfs.sh` have completed. The host launcher records KVM,
CPU topology/settings, and the selected container image before starting a
headless container. It does not change host settings.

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

```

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
