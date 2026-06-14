# TODO #003 — SlurmCommandError + Subprocess Timeout

> **Priority:** 🟠 P1 — High
> **Status:** ✅ Complete
> **Branch:** main
> **PR:** —
> **Created:** 2026-06-14
> **Shipped:** 2026-06-14

---

## Problem Statement

`run_command()` currently returns `''` on both genuine empty output and on command failure (timeout, bad PATH, cluster API error). Every caller treats `''` as "no data found" and continues silently. This means:

1. A Slurm API outage causes the script to see zero pending jobs and treat it as "all clear" — no terminations, no alert.
2. A hung `scontrol show job -o` call blocks the daemon loop forever with no recovery path.

### What fails today

| Scenario | Current behaviour | Desired behaviour |
|---|---|---|
| `scontrol` hangs | Daemon blocks forever | Times out after N seconds, logs error, skips iteration |
| `sacctmgr` returns error | Returns `''`, caller sees "no limits found", assumes capacity available | Raises error, iteration aborted cleanly |
| `squeue` PATH misconfigured | Returns `''`, sees "no pending jobs", silently does nothing | Raises `SlurmCommandError`, iteration logged as failed |

---

## Goals

1. `run_command()` raises `SlurmCommandError` on `CalledProcessError` or `FileNotFoundError`.
2. `run_command()` returns `''` only for genuinely empty stdout (command succeeded, no output).
3. A configurable timeout (default 30s) is applied to every subprocess call.
4. `run_once()` catches `SlurmCommandError` at the top level and logs a clear error before returning.
5. The daemon loop continues after a failed iteration — one bad cycle doesn't kill the daemon.

## Non-Goals

- Retry logic (a single clear failure per cycle is sufficient; the daemon retries on the next interval).
- Per-command timeout overrides (a global default is sufficient for now).

---

## Design

### Architecture

```
run_command(cmd, timeout=30)
    ├── subprocess.run(..., timeout=timeout)
    ├── subprocess.TimeoutExpired  →  raise SlurmCommandError(f"timed out after {timeout}s")
    ├── subprocess.CalledProcessError  →  raise SlurmCommandError(stderr)
    ├── FileNotFoundError  →  raise SlurmCommandError(f"{cmd[0]} not found")
    └── success with empty stdout  →  return ''

run_once()
    ├── try:
    │     ... existing logic ...
    └── except SlurmCommandError as e:
          logger.error(f"slurm_command_failed error={e} action=skipping_iteration")
          return

main() daemon loop
    └── existing try/except Exception already catches this — no change needed
```

### Key Decisions

- `SlurmCommandError` is a simple subclass of `Exception` — no extra fields needed.
- Timeout default of 30s is conservative; `scontrol show job -o` on a busy cluster typically takes 1-5s.
- Do NOT add per-caller None checks — the raise/catch pattern is cleaner and prevents silent false-positives.

---

## Implementation Plan

### Step 1 — Define `SlurmCommandError`
Add at the top of the file, near other constants.

### Step 2 — Update `run_command()`
Add `timeout` parameter, update exception handling to raise `SlurmCommandError`.

### Step 3 — Add top-level catch in `run_once()`
Wrap the body in `try/except SlurmCommandError`.

### Step 4 — Add `--slurm-timeout` CLI option (optional)
Pass through to `run_once()` → `run_command()`. Default 30.

---

## Implementation Checklist

- [ ] `SlurmCommandError` defined
- [ ] `run_command()` raises on failure, times out correctly
- [ ] `run_once()` catches and logs `SlurmCommandError`
- [ ] Daemon loop survives a failed iteration (manual test with bad PATH)
- [ ] Unit test: `run_command` with mocked `subprocess.run` raising `TimeoutExpired`
- [ ] `make test` passes

---

## Test Plan

- Mock `subprocess.run` to raise `subprocess.TimeoutExpired` → assert `SlurmCommandError` raised.
- Mock `subprocess.run` to raise `subprocess.CalledProcessError` → assert `SlurmCommandError` raised.
- Mock `subprocess.run` to raise `FileNotFoundError` → assert `SlurmCommandError` raised.
- Mock `subprocess.run` to return empty stdout → assert `''` returned (no exception).

---

## Problems & Solutions

*(Add entries as encountered during implementation.)*

---

## Open Questions

1. **Should the timeout be per-command-type or global?** — Recommendation: global default for now; `scontrol show node -o` on large clusters may need a longer timeout, but that's an optimisation for later.

---

## Relationship to Other Tasks

- **#001 (helper-extraction):** Independent — can be done in either order.
- **#002 (module-split):** Should be done before the split so the error class lives cleanly in `slurm/commands.py`.
