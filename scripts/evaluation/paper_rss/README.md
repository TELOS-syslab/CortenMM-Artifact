# Linux process-tree RSS collector

## Resident memory over time

Use the [Dedup benchmark setup](../file_macro/README.md#dedup-and-the-single-page-unmap-controls)
with Linux 6.13.8, `app.img` and `common/benchmark-disk.img`. Run in the
image directory with `driver` set to the absolute path of `scripts/evaluation`.
Use a fresh results directory. On Avalon, keep the exclusive lease supervised
and check it with the guard before each boot.

```sh
set -e
work=rss
for r in 0 1 2 3 4 5; do
  for app in dedup psearchy; do
    ./guard
    python3 -B "$driver/file_macro/boot.py" linux 64 "$work/$app-$r" rss "$app" "$r"
  done
  if [ "$r" = 0 ]; then
    python3 -B "$driver/paper_rss/export_rss.py" "$work" --check-pilot
  fi
done
python3 -B "$driver/paper_rss/export_rss.py" "$work" --export "$work/tables"
```

Each boot uses 64 pinned vCPUs and 128 GiB. The launcher stages
`track_rss.py` and `collect_rss_tree.py` on a separate disk and extracts
the guest's `results` directory after shutdown. Each workload runs with
64 workers under ptmalloc and tcmalloc, once with 20 ms status sampling
and once without. Even measurement rounds reverse both orders.

Round 0 checks that sampled throughput reaches 95% of the paired control
for each workload and allocator. For rounds 1–5 the same threshold applies
to the lower endpoint of the 95% bootstrap interval for the median ratio.
The exporter checks the boot, clocks, process exits and samples before
writing `rss-functional.csv`, `rss-processes.csv` and `rss-curves.csv`.
The curves contain all 20 measured traces at their actual elapsed times.
RSS sums the observed processes' resident bytes. Missing readings stay
blank. The pilot and unsampled controls contribute no curve points.

## Process discovery

`collect_rss_tree.py` retains the full-descendant collector's native status RSS,
20 ms default sampling interval, subreaper lifetime, process identity checks,
raw samples and cleanup through `ECHILD`. It does not generate checksums.

Some Linux configurations omit `/proc/PID/task/TID/children`. When that API is
unavailable, discovery falls back to native parent IDs from `/proc/PID/stat`.
A single fallback scan is shared across each tree traversal. Processes are
still checked again for parentage and start time before observation or cleanup.
An available but empty native children file retains its normal meaning.
Once that scan exists, subsequent processes use it directly, avoiding another
walk of every thread's unavailable children file. The regression checks both
process coverage and the absence of those redundant probes.

The fallback also retains each actual identity read during that traversal.
Known owned identities can reuse this observation; new identities still undergo
a fresh parentage check before registration. Status sampling retains that
pre-status identity and rechecks the PID/start time after reading status.
Cleanup keeps its pidfd identity checks. This removes duplicate procfs reads
without changing the sampling interval, process scope, RSS fields or quality
thresholds. Reused PIDs and unrelated new identities are explicitly rejected
by regression tests.

The missing-API fallback also records a baseline before launching the workload,
when the collector has verified that it has no children. Those existing unrelated
processes cannot become descendants of the subsequently launched root. For each
usable baseline entry, the collector opens a pidfd and rechecks its start time.
It polls the held pidfds together before and after each directory traversal.
If an excluded process exits during traversal, its numeric PID is reread before
the snapshot is used, so a replacement cannot hide behind the earlier exclusion.
Process exit removes the exclusion; a reused numeric PID or any new process goes
through normal discovery. If a pidfd is unavailable, full discovery remains in use. Baseline
identities are retained in the native summary and all held descriptors are closed
when collection ends. This avoids repeatedly reading unrelated kernel processes
without changing sampling cadence or descendant scope.

Run the small native process tests from the artifact root:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest discover \
  -s scripts/evaluation/paper_rss -p test_discovery.py -v
```

The tests cover a live direct child, an available empty children API, and a
child that outlives its parent. The last case requires at least ten nonempty
samples, live memory above 16 MiB, successful native exits and complete reaping.
The original collector fails the missing-API cases with zero observed samples.

The launcher uses this collector directly. The discovery tests do not
replace the pilot or the five measurement rounds.
