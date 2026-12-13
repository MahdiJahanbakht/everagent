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
  Metrics are private; a team channel receives totals only.

# Job 5 — town-square digest

`metrics digest --actor scheduler [--sprint "<Sprint name>"] [--now <ISO>] [--dry-run]`
renders and posts the team digest. The helper owns every word: sprint identity,
day-of-sprint, committed-versus-done totals, remaining hours, and added/carried
counts, from a fixed Persian template over aggregate totals only. The team
renderer is never handed the per-developer rows, so there is no filter to "fix".

- Run it once at `nabat.metrics.digest_hour` (default 12:00), after the
  management report (which is DMs/management channel only). Before that hour it
  is skipped with `reason: before_hour`. Do not write a team post yourself and do
  not paraphrase the envelope into the channel.
- It is skipped on a non-working day (Sat–Wed), when nothing happened since the
  last digest, when the sprint is empty, and below three developers **active that
  day**. The floor counts the people with activity dated today, not the sprint
  roster; a skipped run is a normal result, so say nothing in the channel.
  `TEAM_DIGEST_BELOW_FLOOR` is the renderer's operator guard for a caller that
  bypassed that check; nothing was published, and the caller must not retry with
  a hand-built totals mapping.
- A missing or unreachable `MM_TEAM_CHANNEL` is `TEAM_CHANNEL_UNAVAILABLE`: the
  helper writes a ledger row with the time, the error and the attempt count,
  DMs the admins the channel and the fix, and retries on the next run. Never
  substitute the management channel and never re-post by hand.
- The ledger is `01_Sprints/<Sprint>/planning/team-digest.yaml`. A stored post id
  makes a retry adopt the existing post rather than duplicate it.
- No vault path, permalink, Draft id, review id, name, ranking, average or
  sub-group count may appear in team copy. If you must add context, it is not a
  metric and it belongs in a private DM.
