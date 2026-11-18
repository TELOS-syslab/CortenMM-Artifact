# CortenMM-Artifact

The artifact of the SOSP '25 paper "CortenMM: Efficient Memory Management with Strong Correctness Guarantees".

The `follow-up` branch contains post-release maintenance. The `main` branch
preserves the SOSP '25 artifact.

## Kernel sources

Initialize the two Asterinas submodules after checking out this branch.

```sh
git submodule update --init --recursive
```

| Artifact path | Branch in [junyang-zh/asterinas](https://github.com/junyang-zh/asterinas) |
| --- | --- |
| `cortenmm-adv/` | `corten-7-ae` |
| `cortenmm-rw/` | `corten-7-ae-rw` |

Each artifact commit pins both kernels. Run the same update command after
switching artifact revisions. To adopt a kernel change, commit it on the
corresponding Asterinas branch, check out that commit in the submodule, and
stage the submodule path in the artifact.

Keep each evaluation round's plans, results and handoffs in a subdirectory of
the ignored `.campaigns/` directory. The port and evaluation reports in this
workspace live in `.campaigns/port-and-environment/reports/`.

## Artifact Evaluation Guide

Thanks for your willingness to evaluate our code and reproduce the claims in the paper. See [the evaluation guide](./EVALUATION_GUIDE.md) for the instructions.

## Contributing

We are dedicated to contribute this work to the upstream [Asterinas kernel](https://github.com/asterinas/asterinas) and [the OSTD verification project](https://github.com/asterinas/vostd). Most parts of this work, e.g., the advanced RCU-based page table lock protocol and some of its verification, are already merged. If you are interested in contributing to these parts, please contribute directly to the upstream.

## License

The artifact is released under [MPL-2.0](./LICENSE), in accordance with [the upstream](https://asterinas.github.io/book/index.html#licensing).
