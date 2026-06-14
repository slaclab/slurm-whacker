Architecture review written to `/sdf/home/y/ytl/k8s/slurm/slurm-whacker/todo/review/003-slurm-command-error/round-1-ar.md`.

**Status: PASS WITH WARNINGS**

Key findings:

1. **All-or-nothing iteration abort (Medium)** -- A single sacctmgr timeout for one account aborts processing for all accounts. Acceptable for now; daemon retries in 60s. Revisit during #002 module split.

2. **30s timeout may be tight for scontrol show job -o (Low-Medium)** -- Called 3x per iteration, dumps all cluster jobs. Under burst load 30s may false-positive. Promote `--slurm-timeout` from optional to required.

3. **One-shot exit code (Low)** -- Process exits 0 on SlurmCommandError in one-shot mode. Schedulers cannot detect failure. Should exit non-zero.

4. **Single exception class is correct** -- No need for subtypes. The daemon's response to any Slurm failure is identical (log and retry next cycle). Adding subtypes later is backward-compatible if needed.

5. **Catching at run_once() is the right level** -- Zero changes to intermediate functions, prevents partial-state bugs, and the discarded work has no side effects.

Three decisions required before implementation: (1) accept all-or-nothing semantics, (2) confirm timeout value 30s vs 60s, (3) decide one-shot exit code behavior.
