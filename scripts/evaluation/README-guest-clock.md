# Explicit guest clocks

A protocol requiring a particular TSC frequency must request it in QEMU before
checking the realized value. An implicit host clock can differ from the required
constant even when it is close to that nominal frequency.

The native Linux launcher and the accepted Corten benchmark argument helper
support `CORTEN_GUEST_TSC_HZ`. Setting it to `2250000000` adds only
`tsc-frequency=2250000000` to their original CPU model. Omitting it preserves
the previous argument output; invalid nonpositive or noninteger values fail
before launch. Both kernel submodules include the [benchmark argument helper](../../cortenmm-adv/tools/qemu_benchmark_args.sh).

Use `qmp_journal.QMPJournal` to retain the actual greeting, requests, arguments
and replies before applying realization checks. Check KVM, memory, CPU count,
thread ownership and each vCPU's frequency against the declared protocol.
`require_frequency` rejects a mismatch after the actual reply has been saved.
The journal also preserves QMP error replies and incomplete-command evidence.

A correct QMP property establishes configuration, not elapsed-time calibration
or performance. Keep the protocol's independent native clock checks and workload
timers. A failed observation remains failed; do not relabel an older run with a
new clock contract or restart it under a different context.

Regression checks:

```sh
PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest discover \
  -s scripts/evaluation -p test_qmp_journal.py -v
```

Local paused one-vCPU KVM checks also exercised both the original and explicit
clock models and retained their real QMP replies. They establish property
handling, not Avalon readiness or a benchmark result. All Avalon probes and
sweeps still require a freshly verified own active lease and supervision.
