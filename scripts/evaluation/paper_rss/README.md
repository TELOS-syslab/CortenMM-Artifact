# Linux process-tree RSS collector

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

Stage this module beside the hash-free `collect_rss.py` guest entry point in a
new RSS protocol preparation. Preserve the original workload, sampler controls,
quantity definitions and quality thresholds. Local tests establish discovery
behavior; they do not establish the cause of a historical guest failure or
qualify a full paper cohort. New functional gates and all primary observations
remain required before updating the RSS figure.
