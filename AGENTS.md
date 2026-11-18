# Research and artifact workflow

- Leave changes uncommitted for user review. Do not change Git configuration or
  push without an explicit request.
- Read `README.md` and `EVALUATION_GUIDE.md` before experiments. In the research
  workspace also read `.campaigns/port-and-environment/reports/REBASE_PLAN.md`,
  `.campaigns/port-and-environment/reports/REBASE_REPORT.md` and
  `.local-publication/SESSION.md`. New user instructions override old handoffs.
- Research source lives in the `asterinas-ae` and `asterinas-ae-rw` linked
  worktrees. Preserve the original `asterinas` checkout and accepted optimizations.
  Record accepted commits in the `cortenmm-adv` and `cortenmm-rw` submodules.
- Keep reusable benchmark drivers, builders, instrumentation and raw-data
  processing here. Keep campaign work, measurements, failures and handoffs in
  ignored `.campaigns/` or `.local-publication/`; do not stage them.
- Do not generate, stage, commit or keep provenance hashes, checksum manifests,
  source fingerprints or audit receipts. Keep measurements and useful run
  configuration; use ordinary functional checks instead of audit paperwork.
- Maintain artifact plotting tools independently in `scripts/plot_scripts/`.
  Paper figure generators belong only in `paper-asterinas-fv`; do not share or
  import its plotting implementation or write its figures from this repository.
- Keep checks proportional; do not add tests for low-impact changes. Do not
  optimize Linux or change formal verification for this task.
