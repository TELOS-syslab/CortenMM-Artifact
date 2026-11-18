# Evaluation guide

Initialize the pinned ADV and RW kernels with `git submodule update --init --recursive`
from the artifact root. The [README](README.md) identifies their source branches.
Use `environment/README.md` and the workspace's `container-environments/` tools
for the recovered compiler/runtime and retained workload inputs. Complete
Metis/PARSEC source-to-payload recipes remain unavailable; retain their inputs.

The local machine has 48 CPUs and 125 GiB of RAM. The original paper used a
384-CPU host. Before Avalon work, read `~/telos-server-lock`, request an own
exclusive medium50lease, require it active, and supervise renewals/preemption.
Check actual host boot/kernel/CPUs/governor/boost/KVM and other owners' work.
Do not pool changed host contexts. Keep one heavy owner per host.

Reusable measurement tools are in `scripts/evaluation/`. The application and RSS guides describe their
workloads and clock requirements. Earlier requested-memory, RISC-V and baseline
rounds keep their protocols with the local campaign data. Keep all predeclared observations,
failures and useful run configuration in ignored result directories. A prepared
runner or successful build is not performance reproduction. Retain diagnostic
scope and never replace missing data with historical or synthetic values.

Do not generate or retain provenance hashes, checksum manifests, source
fingerprints or audit receipts. Export only useful numeric tables, labels and
necessary run configuration. Older publication-audit wrappers are not part of
the current workflow; retain ordinary functional checks and measurement gates.

Artifact figures use `scripts/plot_scripts/`, `plot_summary.py` or
`plot_memory_rss.py`, independently of paper plotting. Paper figure generators
live only in `paper-asterinas-fv/bench-figs/scripts/`; follow that repository's
`BENCHMARKS.md`. It versions SVGs and derives ignored PDFs during its build.
Preserve figure style/content/size while allowing fitted y-axis ranges.

Local campaign plans, measurements and continuation notes live under `.campaigns/`
and `.local-publication/`.
