# Job 4 — metrics replay

`metrics sync --actor scheduler [--sprint "<Sprint name>"] [--dry-run]` compares
the Draft audits, the manager-review and carry-over records, and every
notification ledger with the per-developer logs under
`02_Daily_Reports/team-metrics/`. It appends every missing event with the same
deterministic id the transition would have used, so a duplicate is a no-op.

- Run it before the daily report and whenever a transition warns that its
  metrics append failed. The transition is already committed; never re-run the
  transition to "fix" the log.
- `dry_run` reports the plan and writes nothing. Use `--dry-run` when you only
  need the counts.
- One user's failure does not stop the others. `METRICS_SYNC_FAILED` means the
  audit still holds the event; the next run retries it. A recovered failure
  leaves one `system.metrics_sync_failed` and one `system.metrics_sync_recovered`
  event in that user's log.
- Never read a log aloud, post it to a team channel, or compare developers.
  Metrics are private; team channels receive nothing, ever.
