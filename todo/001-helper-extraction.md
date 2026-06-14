# TODO #001 — Extract Shared Parsing Helpers

> **Priority:** 🟠 P1 — High
> **Status:** ⬜ Open
> **Branch:** —
> **PR:** —
> **Created:** 2026-06-14
> **Shipped:** —

---

## Problem Statement

Memory parsing (string → GB float) is copy-pasted in at least 6 places across the codebase, and GPU count parsing from TRES strings is copy-pasted in at least 5 places. Each copy has subtly different logic — some handle the two-char `GB` suffix, some only handle `G`; some multiply by core count, some don't. This is a maintenance landmine: fixing a parsing bug requires finding and patching every copy, and it's easy to miss one.

### What fails today

| Scenario | Current behaviour | Desired behaviour |
|---|---|---|
| Slurm returns `mem=16GB` (two-char suffix) | Some callers parse correctly, others return 0.0 | All callers parse correctly |
| GPU TRES format varies (`gres/gpu:1` vs `gpu:a100:2`) | Each copy handles a subset of formats | Single canonical parser handles all formats |
| Memory parsing bug found | Must patch 6+ separate locations | Patch one function |

---

## Goals

1. Single `parse_memory_to_gb(mem_str: str, num_cores: int = 1) -> float` function replaces all 6 copies.
2. Single `parse_gpu_count_from_tres(tres_str: str) -> int` function replaces all 5 copies.
3. All callers updated to use the new helpers.
4. Unit tests cover both functions including edge cases (see Test Plan below).
5. No behaviour change — all existing logic preserved in the canonical versions.

## Non-Goals

- Module split (deferred to #002).
- TypedDict job records (separate task #004).

---

## Design

### Architecture

Two new functions added near the top of `kill_preemptable_jobs.py`, before their callers:

```
parse_memory_to_gb(mem_str, num_cores=1)
    ├── handles: G, GB, M, MB, K, KB, bare number (assume MB), N/A
    ├── multiplies by num_cores (for squeue %m per-core format)
    └── returns float GB, 0.0 on unparseable

parse_gpu_count_from_tres(tres_str)
    ├── handles: "gres/gpu:N", "gpu:type:N", "gpu:N", multiple TRES items (comma-sep)
    ├── returns first GPU count found, 0 if none
    └── returns int
```

Callers to update:
- `parse_memory_to_gb`: `convert_memory_to_gb`, `check_account_capacity`, `get_account_limits`, `get_jobs_reqtres`, `get_alloc_tres_batch`, `filter_pending_jobs_by_account_capacity`, inline in `get_node_job_statistics`
- `parse_gpu_count_from_tres`: `get_account_usage`, `get_pending_jobs_with_assocgrpnodelimit`, `get_preemptable_jobs_on_nodes`, `get_nodes_with_only_preemptable_jobs`, `get_node_job_statistics`

### Key Decisions

- Keep `convert_memory_to_gb()` as a thin wrapper around `parse_memory_to_gb` (it formats the result as a string for display) rather than deleting it — it has a different return type and is used in display paths.
- Canonical memory logic: handle `GB` (two-char) before `G` (one-char) to avoid mis-truncation.

---

## Implementation Plan

### Step 1 — Add `parse_memory_to_gb()` and `parse_gpu_count_from_tres()`
Add both functions after the existing `convert_memory_to_gb()` helper. Write unit tests first (`tests/test_helpers.py`) to lock in the correct behaviour before touching callers.

### Step 2 — Update memory parsing callers
Replace all 6 inline copies with calls to `parse_memory_to_gb()`. Run tests after each replacement.

### Step 3 — Update GPU parsing callers
Replace all 5 inline copies with calls to `parse_gpu_count_from_tres()`. Run tests.

### Step 4 — Verify `convert_memory_to_gb()` delegates correctly
Update it to call `parse_memory_to_gb()` internally to avoid a 7th copy.

---

## Implementation Checklist

- [ ] `tests/test_helpers.py` created with unit tests for `parse_memory_to_gb` and `parse_gpu_count_from_tres`
- [ ] `parse_memory_to_gb()` added and tested
- [ ] `parse_gpu_count_from_tres()` added and tested
- [ ] All 6 memory parsing callers updated
- [ ] All 5 GPU parsing callers updated
- [ ] `convert_memory_to_gb()` delegates to `parse_memory_to_gb()`
- [ ] `make test` passes

---

## Test Plan

### Edge Cases for `parse_memory_to_gb`
- `"16G"` → `16.0`
- `"16GB"` → `16.0` (two-char suffix — currently broken in some callers)
- `"16384M"` → `16.0`
- `"16384MB"` → `16.0`
- `"16777216K"` → `16.0`
- `"16384"` (bare number, assume MB) → `16.0`
- `"N/A"` → `0.0`
- `""` → `0.0`
- `"16G"` with `num_cores=4` → `64.0` (per-core squeue format)

### Edge Cases for `parse_gpu_count_from_tres`
- `"gres/gpu:1"` → `1`
- `"gpu:a100:2"` → `2`
- `"gpu:2"` → `2`
- `"cpu=4,gres/gpu=2,mem=16G"` (TRES string) → `2`
- `"N/A"` → `0`
- `""` → `0`
- `"cpu=4,mem=16G"` (no GPU) → `0`

---

## Problems & Solutions

*(Add entries as encountered during implementation.)*

---

## Open Questions

*(None currently.)*
