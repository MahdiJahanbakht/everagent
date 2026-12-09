# Manager metrics

`metrics user`, `metrics sprint`, `metrics team`, and `metrics daily` are the
admin-only manager surface. `metrics user` is the same read as `metrics show`.
The helper renders counters from the immutable sprint snapshot when it exists
and from the current log otherwise; it computes utilization and averages at
read time, so never add a ratio to a file. Read one developer's rows with
`metrics user`, the whole sprint with `metrics team`, and the daily report
section with `metrics daily` (team totals plus 48h movement and only the
rows whose signal crossed a threshold — no ranking).

The primary manager report carries the counter table and the admin-only
pending-proposals section. `faults pending` returns only open, unexpired
proposals with the proposal id, subject, type, severity, evidence count, and
deadline; a dismissed or expired proposal never appears there and an open
proposal never appears in the subject's `my metrics`. Never invent a proposal or
promise a pending fault. A non-manager gets `NOT_AUTHORIZED`, and a developer
asking for another user's record gets the same refusal; `my metrics` in
`task-intake` is the only self-view.
