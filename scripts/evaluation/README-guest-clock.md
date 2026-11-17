# Explicit guest clocks

A protocol requiring a particular TSC frequency must request it in QEMU before
checking the realized value. An implicit host clock can differ from the required
constant even when it is close to that nominal frequency.

The native Linux launcher and the accepted Corten benchmark argument helper
support `CORTEN_GUEST_TSC_HZ`. Setting it to `2250000000` adds only
`tsc-frequency=2250000000` to their original CPU model. Omitting it preserves
the previous argument output; invalid nonpositive or noninteger values fail
before launch. Both kernel submodules include the [benchmark argument helper](../../cortenmm-adv/tools/qemu_benchmark_args.sh).
