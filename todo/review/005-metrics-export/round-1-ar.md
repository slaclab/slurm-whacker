Now I have all the information needed for the architecture review. Let me produce the findings.

## Summary

TODO #005 proposes adding structured metrics export to slurm-whacker via either Prometheus pushgateway or JSON-lines file output. The codebase already emits rich structured `key=value` log lines at INFO level (e.g., `slurm_whacker_complete status=finished elapsed=3.42s`, `termination_result success=3 failed=0`). The existing logging is 80% of a metrics system already. The architectural question is whether to add a new export path or leverage what exists.

## Step 0 Findings

### Core structural claim
"This system exports operational metrics from a periodic Slurm preemption daemon by [emitting structured data at run_once() boundaries] where [the HPC environment may or may not have Prometheus infrastructure available]."

### Decisions already locked in
1. Metrics are additive -- existing log format is preserved (stated non-goal)
2. Emission happens at `run_once()` completion (natural boundary)
3. Click CLI is the configuration surface (flags)
4. Python 3.6.8+ compatibility constraint (limits library choices)
5. loguru is the logging framework

### Decisions being made implicitly (ADR candidates)
1. **Whether metrics are a new data path or a log-format concern** -- the task assumes a separate export mechanism, but the existing INFO logs already contain every proposed metric value
2. **Whether the tool owns its observability transport** -- pushgateway couples the tool to Prometheus; JSON-lines couples it to file I/O and rotation
3. **Whether daemon mode vs one-shot mode have different metrics needs** -- daemon mode accumulates counters across iterations; one-shot emits once and exits
4. **Whether Python 3.6.8 constraint blocks prometheus_client** -- prometheus_client 0.17+ requires Python 3.8

### Complexity check
New abstractions proposed: ~2-3 (MetricsCollector, transport adapter, possibly rotation). Acceptable.

### Innovation token check
- Prometheus pushgateway in an HPC environment: **spends 1 token** (pushgateway is common in cloud-native, uncommon in HPC)
- prometheus_client library: **spends 0 tokens** if available, but Python 3.6.8 constraint may block it
- JSON-lines file: **spends 0 tokens** (boring, proven)
- loguru structured output already in place: **spends 0 tokens**

**Total innovation tokens spent: 0-1** depending on path chosen.

---

## Service Boundary Diagram

### Current state (before metrics)

```
┌─────────────────────────────────────────────────────┐
│                kill_preemptable_jobs.py              │
│                                                      │
│  main() ─── run_once() ─── [Steps 1-11]            │
│      │            │                                  │
│      │            └── logger.info("key=val ...")     │
│      │                       │                       │
│      └── daemon loop         ▼                       │
│                          sys.stderr                   │
└─────────────────────────────────────────────────────┘
         │                    │
         ▼                    ▼
    ┌─────────┐        ┌───────────┐
    │  Slurm  │        │  stderr   │
    │ commands │        │ (loguru)  │
    └─────────┘        └───────────┘
```

### Proposed state: Option A (Pushgateway)

```
┌─────────────────────────────────────────────────────────┐
│                kill_preemptable_jobs.py                  │
│                                                          │
│  main() ─── run_once() ─── [Steps 1-11]                │
│      │            │              │                        │
│      │            │              └── metrics.record(...)  │
│      │            │                        │              │
│      │            └── logger.info(...)     │              │
│      │                     │               ▼              │
│      └── daemon loop       │     ┌──────────────────┐    │
│                            │     │ MetricsCollector  │    │
│                            │     │  (in-process)     │    │
│                            │     └────────┬─────────┘    │
└────────────────────────────│──────────────│──────────────┘
                             │              │
                             ▼              ▼
                      ┌───────────┐  ┌──────────────┐
                      │  stderr   │  │  Pushgateway │  ← NEW dependency
                      │ (loguru)  │  │  (network)   │
                      └───────────┘  └──────────────┘
```

### Proposed state: Option B (JSON-lines)

```
┌─────────────────────────────────────────────────────────┐
│                kill_preemptable_jobs.py                  │
│                                                          │
│  main() ─── run_once() ─── [Steps 1-11]                │
│      │            │              │                        │
│      │            │              └── metrics.record(...)  │
│      │            │                        │              │
│      │            └── logger.info(...)     │              │
│      │                     │               ▼              │
│      └── daemon loop       │     ┌──────────────────┐    │
│                            │     │ MetricsCollector  │    │
│                            │     │  (in-process)     │    │
│                            │     └────────┬─────────┘    │
└────────────────────────────│──────────────│──────────────┘
                             │              │
                             ▼              ▼
                      ┌───────────┐  ┌──────────────────┐
                      │  stderr   │  │  .jsonl file     │  ← NEW I/O path
                      │ (loguru)  │  │  (filesystem)    │
                      └───────────┘  └──────────────────┘
```

### Option C: Structured log scraping (not in task, but should be evaluated)

```
┌─────────────────────────────────────────────────────────┐
│                kill_preemptable_jobs.py                  │
│                                                          │
│  main() ─── run_once() ─── [Steps 1-11]                │
│      │            │                                      │
│      │            └── logger.info("key=val ...")         │
│      │                       │                           │
│      └── daemon loop         ▼                           │
│                          sys.stderr ──┐                  │
└──────────────────────────────────────│──────────────────┘
                                       │
                          ┌────────────┴────────────┐
                          │  loguru sink (JSON mode) │  ← config change only
                          └────────────┬────────────┘
                                       │
                          ┌────────────▼────────────┐
                          │  /var/log/slurm-whacker │
                          │  (JSON-structured logs) │
                          └─────────────────────────┘
                                       │
                          (scraped by existing log infra)
```

---

## Issues Found

### Issue 1: The metrics already exist in the logs (CRITICAL)

**Severity:** Architecture smell -- accidental complexity

Every metric proposed in the task is already emitted as a structured logger.info() call:

| Proposed metric | Existing log line |
|---|---|
| `jobs_canceled_total` | `termination_result ... success=3 failed=0` |
| `pending_jobs_gauge` | `pending_jobs total_found=12 ... exclusive=3 non_exclusive=9` |
| `preemptable_jobs_gauge` | `preemptable_jobs_on_nodes count=47` |
| `facilities_at_limit_gauge` | `pending_jobs ... at_limit=5` |

Adding a parallel metrics collection path duplicates data that is already emitted. The core question is not "how to emit metrics" but "how to make the existing log lines consumable as metrics."

**Recommendation:** Before building a new MetricsCollector, evaluate whether adding a JSON-structured loguru sink (a two-line config change) solves the problem. loguru natively supports `serialize=True` which outputs JSON. This turns the existing log lines into machine-parseable metrics with zero new code paths.

### Issue 2: Prometheus pushgateway is the wrong default for HPC

**Severity:** High -- wrong technology for the environment

HPC clusters (SLAC S3DF) are not Kubernetes clusters. Pushgateway assumptions:
- Requires a running pushgateway service (who operates this?)
- Requires network access from compute/login nodes to the pushgateway
- Pushgateway is designed for batch jobs -- correct use case -- but adds an operational dependency the HPC team must maintain
- If pushgateway is down, the tool must decide: block and retry? fail silently? Either is bad.

Pushgateway is a reasonable *optional* backend for sites that already have Prometheus, but it must not be the primary design target.

### Issue 3: Python 3.6.8 constraint blocks prometheus_client

**Severity:** Blocker for Option A as specified

The `prometheus_client` library dropped Python 3.6 support at version 0.15. The requirements.txt explicitly targets Python 3.6.8+. Using prometheus_client requires either:
- Pinning to an old, unmaintained version (0.14.x)
- Dropping the Python 3.6 support commitment
- Rolling custom pushgateway HTTP POST (trivial, but adds code to maintain)

### Issue 4: JSON-lines file rotation is unaddressed

**Severity:** Medium -- operational gap

If the tool runs daemonized every 60s, a JSON-lines file grows by ~50-100 lines/hour, ~2400 lines/day. Without rotation:
- File grows unbounded
- No tool owns cleanup
- Permission errors on shared filesystem paths are common in HPC

loguru has built-in rotation (`rotation="10 MB"`, `rotation="1 day"`). A JSON-structured loguru sink inherits this for free.

### Issue 5: Opt-in via flag is correct but flag design matters

**Severity:** Low -- design refinement

The task proposes `--metrics-file` or `--pushgateway-url`. This is the right pattern (disabled by default, opt-in). However:
- For the JSON-log approach, the flag should be `--metrics-log PATH` (a loguru sink, not a custom I/O path)
- For pushgateway, use an env var (`PUSHGATEWAY_URL`) since it is site infrastructure, not per-invocation config

### Issue 6: Daemon mode counter semantics

**Severity:** Medium -- correctness

In daemon mode, should `jobs_canceled_total` be:
- Per-iteration (reset each `run_once()`)? Then it is a gauge, not a counter.
- Cumulative across daemon lifetime? Then it is a true counter but resets on restart.

The existing log lines are per-iteration. If building cumulative counters, state must be held across iterations (simple in-process int), but the metric name should reflect semantics correctly. For a tool that runs as a periodic job, per-invocation gauges are more natural and simpler to reason about.

---

## Decisions Required

### Decision 1: New export path vs structured log sink?

**Options:**
- A) Build MetricsCollector with pluggable backends (pushgateway, jsonl)
- B) Add a JSON-structured loguru sink with rotation (2-line config change + flag)
- C) Both -- structured log sink as primary, optional pushgateway for sites that want it

**Recommendation:** Option C, phased. Ship the loguru JSON sink first (minimal code, zero new dependencies, inherits rotation). Add pushgateway adapter later if demand materializes.

### Decision 2: Counter semantics

**Options:**
- Per-iteration snapshot (gauge semantics, matches current log lines)
- Cumulative counters (counter semantics, requires in-process state)

**Recommendation:** Per-iteration gauges. The tool already works this way. Cumulative counters can be derived downstream by the scraping system.

### Decision 3: Python 3.6 constraint vs prometheus_client

**Options:**
- Drop Python 3.6 requirement
- Use old prometheus_client
- Custom HTTP POST to pushgateway (trivial REST endpoint)

**Recommendation:** Custom HTTP POST if pushgateway support is needed. It is 10 lines of code vs. a dependency with version-pinning issues. But defer this until someone asks for it.

---

## ADRs

### ADR-005-A: Use loguru JSON sink as primary metrics export

**Status:** Proposed

**Context:** The slurm-whacker already emits every proposed metric as structured `key=value` log lines. Adding a separate metrics collection system would duplicate this data through a parallel code path, adding complexity and maintenance burden. loguru natively supports JSON serialization via `serialize=True` on a sink, and has built-in file rotation.

**Decision:** The primary metrics export mechanism will be a second loguru sink configured with `serialize=True` and file rotation, activated by `--metrics-log PATH`. This converts existing INFO-level log lines into machine-parseable JSON documents without any changes to the logging call sites.

**Consequences:**
- Good: Zero new code paths for metric emission. Every log line becomes a metric automatically.
- Good: Inherits loguru's rotation, compression, and retention for free.
- Good: No new dependencies.
- Good: Any existing log aggregator (Loki, Fluentd, journald, ELK) can consume the output.
- Bad: Metric names are not Prometheus-native (no TYPE/HELP). Requires a scraper to map log fields to Prometheus metrics if desired.
- Bad: Less structured than a dedicated metrics schema -- log line format changes could break downstream parsers.

**Alternatives considered:**
1. Prometheus pushgateway -- Rejected as primary. Adds operational dependency (who runs the pushgateway?), has Python 3.6 compatibility issues with the client library, and requires network access from compute nodes. Suitable as a future optional adapter.
2. Custom JSON-lines file writer -- Rejected. Reinvents what loguru already provides (JSON serialization, rotation, atomic writes). Adds code for no benefit.
3. StatsD/Graphite -- Not considered. Even less likely to exist in HPC environments than Prometheus.

---

### ADR-005-B: Defer Prometheus pushgateway support until requested

**Status:** Proposed

**Context:** The task lists Prometheus pushgateway as Option A. However: (1) the prometheus_client library requires Python 3.8+ (incompatible with our 3.6.8 floor), (2) pushgateway requires a running service that someone must operate, (3) network access from Slurm compute/login nodes to a pushgateway is not guaranteed in HPC environments. No user has requested Prometheus integration.

**Decision:** Do not implement pushgateway support in the initial metrics work. Document it as a future extension point. If requested, implement as a 10-line custom HTTP POST to the pushgateway REST API rather than pulling in the prometheus_client dependency.

**Consequences:**
- Good: No new dependency. No Python version conflict.
- Good: Simpler initial implementation. Fewer failure modes.
- Good: Reversible -- can be added later without changing the metrics collection interface.
- Bad: Sites with existing Prometheus infrastructure cannot directly scrape this tool.
- Mitigation: Prometheus can scrape JSON logs via log-based exporters (mtail, grok_exporter), or a 10-line pushgateway POST can be added when needed.

**Alternatives considered:**
1. Ship pushgateway support now -- Rejected. Spends an innovation token in an environment where it is unproven, adds a dependency with version constraints, and no user has asked for it.
2. Pin prometheus_client==0.14.x -- Rejected. Pins to unmaintained software for a feature nobody has requested.

---

### ADR-005-C: Metrics are per-invocation gauges, not cumulative counters

**Status:** Proposed

**Context:** The tool runs either as a one-shot command or as a daemon loop (every 60s). Each `run_once()` invocation produces a complete snapshot: pending jobs found, jobs canceled, facilities at limit. The question is whether metrics should accumulate across daemon iterations or reset per iteration.

**Decision:** Metrics are per-invocation snapshots (gauge semantics). Each metric line represents the state of that single run. Cumulative aggregation (e.g., total cancellations over time) is the responsibility of the downstream log aggregation system, not this tool.

**Consequences:**
- Good: Matches existing log line semantics exactly (no behavioral change).
- Good: One-shot and daemon modes emit identical metric shapes.
- Good: No in-process state to manage, corrupt, or reset on restart.
- Bad: Downstream systems must SUM/COUNT to derive rates. This is standard practice.

**Alternatives considered:**
1. Cumulative counters in-process -- Rejected. Resets on process restart (misleading), requires state management, semantically wrong for one-shot mode.

---

## NOT In Scope

- **TODO #002 (module-split):** The task correctly notes metrics should come after module-split stabilizes log call sites. However, if we use the loguru JSON sink approach, metrics are decoupled from call sites entirely (they inherit whatever logger.info emits). This removes the sequencing dependency -- #005 could ship before #002.
- **Alerting rules:** How to alert on metric thresholds is out of scope for this tool.
- **Dashboard design:** What a Grafana/Kibana dashboard looks like is a downstream concern.
- **Log format stability contract:** Whether log line `key=value` field names are part of a public API. This deserves its own ADR if the JSON sink approach is adopted.

---

## Status: PASS WITH WARNINGS

**Warnings:**
1. The task as specified risks building a parallel metrics system when the existing structured logs already contain every proposed metric. Recommend pivoting to the loguru JSON sink approach (ADR-005-A).
2. Prometheus pushgateway is the wrong default for this HPC environment. Defer until requested (ADR-005-B).
3. Python 3.6.8 constraint blocks the prometheus_client library. This is not called out in the task's open questions.
4. The sequencing dependency on #002 (module-split) is unnecessary if the loguru sink approach is adopted.

**Minimal implementation path:**
1. Add a `--metrics-log PATH` CLI flag
2. When set, add a second loguru sink: `logger.add(path, serialize=True, rotation="50 MB", retention="7 days", level="INFO")`
3. Done. Every existing `logger.info()` call becomes a JSON metric line. No new code paths, no new dependencies, no new failure modes.
