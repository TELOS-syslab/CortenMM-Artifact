# RadixVM Metis and single-core microbenchmarks

Use the artifact's GCC 4.8 environment. From the artifact root, create a
private tree from the tracked baseline. The patch raises the QEMU CPU
limit to 384 and the user thread stack from 8 to 64 KiB to accommodate
Metis's per-CPU arrays. It also supplies the compiler header, bounds the
console cursor, matches the guest timer to the 2.25 GHz TSC and prints
the word count after timing.

~~~sh
tools=scripts/evaluation/baselines
work=$(mktemp -d .campaigns/radix-metis.XXXXXX)
mkdir "$work/source"
git archive HEAD:baselines/radixvm | tar -xC "$work/source"
cp "$tools/radixvm_syscalls_python3.py" "$work/source/tools/syscalls.py"
patch -p1 -d "$work/source" < "$tools/radixvm-metis.patch"
make -C "$work/source" -j10 HW=qemu PYTHON=python3 \
  CC=/usr/bin/gcc-4.8 CXX=/usr/bin/g++-4.8 o.qemu/kernel.elf
~~~

Use an idle KVM host with SMT and turbo disabled. On Avalon, follow
~/telos-server-lock and hold a supervised exclusive priority-50 lease.
Use one vCPU per worker, pinned by index. Guest RAM is twice the worker
count in GiB, bounded between 64 and 256 GiB to fit the legacy direct map.
Use the same ELF for every run. The runner takes an optional --qemu path.

~~~sh
python3 -B "$tools/radixvm_metis.py" boot "$work/source/o.qemu/kernel.elf" \
  384 "$work/r1-384-1"
~~~

The paper uses all 27 complete boots from the 384-CPU build. The first
round covers 384, 192, 320, 256, 128, 64, 32, 16, 8, 4, 2 and 1 workers.
The second covers 384 through 4 and the third covers 384 through 128.
Name each output directory rROUND-NNN-ATTEMPT with a three-digit worker
count. Check the lease before every boot. Keep interrupted boots and
retry in a new directory. A complete boot
must report 419,430,400 words for a 1,600 MiB input and 8 MiB allocation
units. Before and after each workload, check that a one-second guest
sleep takes 0.98–1.05 host seconds and that measured cycles per second
are within 1% of 2.25 GHz. Preserve the native milliseconds.

~~~sh
python3 -B "$tools/radixvm_metis.py" export "$work" \
  --boots-per-width 1 1 2 2 2 2 2 3 3 3 3 3 > "$work/radix-metis.csv"
~~~

The exporter replays both clock traces and the native output. It requires
exactly the requested number of successful boots at each width. Compute
each rate as 60,000 divided by the native milliseconds and plot the
median rate at each width.

## Single-core memory operations

Use the same build, KVM settings and clock checks with one pinned vCPU
and 64 GiB. Check the lease and host before each boot. For rounds 1
through 6, set `r` to the round number and run

~~~sh
python3 -B "$tools/radixvm_metis.py" single "$work/source/o.qemu/kernel.elf" \
  "$r" "$work/single-$r"
~~~

Each boot runs the five low-contention cases with one worker. Their
relative order matches the Linux and CortenMM single-core cases in that
round. After all six boots run

~~~sh
python3 -B "$tools/radixvm_metis.py" export-single "$work" > "$work/radix-single.csv"
~~~

The exporter validates each case header, thread count and 32 positive
latency means. Divide 1,000 by the mean of the final 16 positions in
nanoseconds and take the median of the six rates for each case.
