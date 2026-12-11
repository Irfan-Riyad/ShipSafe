# Postmortem: <short title>

Fill this in after you run a failure test (for example `make release-errors` or
`chaos/redis-outage.sh`). Use real times and numbers from your run.

**Date:**
**Duration of impact:**
**Severity:** low / medium / high

## Summary
One or two sentences: what broke and what users would have seen.

## Timeline (local time)
| Time | Event |
|------|-------|
|      | Release / failure started |
|      | First alert or failed check |
|      | Rollback or recovery started |
|      | Back to normal |

## Detection
Which signal caught it (SafeRelease check, Prometheus alert, dashboard)? How long did it take?

## Impact
What share of traffic was affected, and for how long? (Check the Grafana dashboard.)

## Root cause
Why did it happen?

## What went well

## What to improve
- [ ] Action item
- [ ] Action item
