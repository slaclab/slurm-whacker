# TODO #005 — Structured Metrics / Observability Export

> **Priority:** 🟡 P2 — Medium
> **Status:** ⬜ Open
> **Branch:** —
> **PR:** —
> **Created:** 2026-06-14
> **Shipped:** —

---

## Problem Statement

The script already emits machine-parseable `key=value` log lines (e.g. `job_canceled`, `resource_analysis`, `termination_result`, `pending_jobs`) but they're mixed with human-readable debug output on stderr. There's no way to track trends — termination rate, pending job backlog depth, facilities at limit — without grepping logs manually.

### What fails today

| Scenario | Current behaviour | Desired behaviour |
|---|---|---|
| Operator wants to know termination rate over time | Manual grep of stderr logs | Dashboard or Prometheus counter |
| Sudden spike in jobs killed | No alert | Anomaly detectable from metrics |
| Check which facilities are most frequently at limit | Read logs | Query metric |

---

## Goals

1. Key operational events are exported as countable/gaugeable metrics.
2. Existing log format is not changed (metrics are additive).
3. At minimum: jobs_canceled_total, pending_jobs_gauge, preemptable_jobs_gauge, facilities_at_limit_gauge.

## Non-Goals

- Real-time streaming metrics.
- Replacing the existing log output.

---

## Design

### Architecture

Two implementation options to evaluate during draft-prd:

**Option A — Prometheus Pushgateway**
```
run_once()
  └── at completion: push metrics to pushgateway URL
      (requires PUSHGATEWAY_URL env var)
```

**Option B — JSON-lines sidecar file**
```
run_once()
  └── at completion: append JSON line to /var/log/slurm-whacker-metrics.jsonl
      (parseable by any log aggregator)
```

### Key Decisions

*(To be decided during draft-prd.)*

---

## Implementation Plan

*(To be filled during draft-prd.)*

---

## Implementation Checklist

- [ ] Draft-prd complete
- [ ] Implementation approach chosen
- [ ] Metrics emitted on each `run_once()` completion
- [ ] Docs updated

---

## Problems & Solutions

*(Add entries as encountered during implementation.)*

---

## Open Questions

1. **Prometheus pushgateway or JSON-lines?** — Depends on what monitoring infrastructure is available at the facility.
2. **Should this be opt-in via a flag?** — Recommendation: yes — `--metrics-file` or `--pushgateway-url`, disabled by default.

---

## Relationship to Other Tasks

- **#002 (module-split):** More valuable after the split stabilises the log call sites.
- **#001, #003, #004:** No dependency.
