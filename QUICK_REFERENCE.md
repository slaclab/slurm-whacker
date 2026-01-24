# Quick Reference Guide

## Account Format

Slurm accounts use the format: `<facility>:<repo>@<cluster>`

Examples:
- `fpd:g4sim@milano`
- `fpd:repo1@roma`
- `atlas:data@generic`

## Matching Modes

### 🏢 Facility Matching (Default - Recommended)

**Command:**
```bash
make dry-run
# or
python kill_preemptable_jobs.py --dry-run
```

**Behavior:**
- Matches by facility only (part before `:`)
- Broader scope - affects all repos in facility
- Example: `fpd:g4sim@milano` matches ALL `fpd:*` accounts
- **This is the DEFAULT behavior**

**Use when:**
- You want to clear resources across entire facility (most common)
- Multiple repos in same facility need resources
- You need effective resource cleanup
- Default choice for most situations

---

### 🎯 Full Account Matching (Use for Precision)

**Command:**
```bash
make dry-run-full-account
# or
python kill_preemptable_jobs.py --dry-run --match-full-account
```

**Behavior:**
- Matches complete account string exactly
- Narrower scope - most precise option
- Example: `fpd:g4sim@milano` only matches `fpd:g4sim@milano`

**Use when:**
- You need precise control over specific repo
- You want to minimize impact scope
- You're targeting a specific account issue
- You understand the narrower scope may be less effective

---

## Quick Commands

### Safe Testing (Always Start Here!)

```bash
# Facility matching (default - broader)
make dry-run              # Summaries only
make dry-run-v            # Summaries + tables
make dry-run-vv           # Summaries + tables + debug

# Full account matching (narrower)
make dry-run-full-account
```

### Execution (Will Kill Jobs!)

```bash
# Facility matching (default - recommended)
make run                  # Summaries only
make run-v                # Summaries + tables
make run-vv               # Summaries + tables + debug

# Full account matching (narrower scope)
make run-full-account
```

---

## Verbosity Levels

Control how much output you see:

- **No flag** (default): Summaries only (~47 lines) - Recommended for regular use
- **`-v`**: Summaries + tables (~67 lines) - See resource breakdowns
- **`-vv`**: Everything including debug (~154+ lines) - Troubleshooting

```bash
# Minimal output (default)
make dry-run

# Show tables with resource details
make dry-run-v

# Full debug output
make dry-run-vv
```

---

## Decision Tree

```
Start: Need to free resources?
│
├─► Want to clear resources across entire facility?
│   └─► Use: make dry-run (DEFAULT - facility matching)
│
├─► Need precise control over specific repo only?
│   └─► Use: make dry-run-full-account (full account matching)
│
└─► Not sure?
    └─► Start with: make dry-run (default is usually best)
```

---

## Safety Checklist

Before executing (not dry-run):

- [ ] Tested with `--dry-run` first
- [ ] Reviewed list of jobs to be killed
- [ ] Confirmed correct matching mode (facility vs full account)
- [ ] Understand impact scope (facility = broader, full account = narrower)
- [ ] Have necessary permissions

---

## Examples

### Example 1: Clear Facility Resources (Most Common)
```bash
# Pending jobs: fpd:g4sim@milano
# Want to kill: All fpd:* preemptable jobs (any repo in facility)

make dry-run           # Test (default behavior)
make run               # Execute
```

### Example 2: Precise Repo Targeting
```bash
# Pending jobs: fpd:g4sim@milano
# Want to kill: Only fpd:g4sim@milano preemptable jobs

make dry-run-full-account  # Test
make run-full-account      # Execute
```

---

## Comparison Table

| Feature | Facility Matching (Default) | Full Account Matching |
|---------|----------------------------|----------------------|
| Scope | Broader (all repos in facility) | Narrower (specific repo) |
| Flag | None (default) | `--match-full-account` |
| Example Match | `fpd:*` | `fpd:g4sim@milano` only |
| Use Case | Clear facility resources | Precise repo control |
| Effectiveness | More effective | May be limited |
| Make Target | `make run` | `make run-full-account` |

---

## Troubleshooting

**Q: Nothing happens / No jobs found**
- Check if there are pending jobs with `AssocGrpNodeLimit`
- Run with `--verbose` to see debug info
- Verify account names match expected format

**Q: Not enough jobs being targeted**
- You might be using `--match-full-account` when you need facility matching
- Remove `--match-full-account` flag or use `make dry-run` instead
- Default facility matching is usually more effective

**Q: Want to see what's happening**
- Use `-v` for tables or `-vv` for full debug
- Example: `make dry-run-v` or `make dry-run-vv`

**Q: Which mode should I use?**
- Default (facility matching) is recommended for most cases
- Use `--match-full-account` only when you need precise control

---

## Remember

⚠️ **ALWAYS** test with `--dry-run` first!

🏢 **Default is facility matching** - Broader scope, more effective

🎯 **Full account matching is narrower** - Use only when needed

📊 **Check the output** - Review job lists before executing

💡 **When in doubt** - Use the default (facility matching)