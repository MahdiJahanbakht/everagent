# Two audiences for metrics: totals in town-square, rows in leadership

**Status:** accepted (2026-12-12)

The team channel and the leadership channel carry the same computation to
different audiences, and the boundary between them is the audience, not the
data. **`town-square` receives team totals only** — aggregate sprint figures
that no reader can attribute to one person, by name or by elimination, and no
reference to a vault file. **The leadership channel receives personal metric
rows** — one line per developer per sprint, and the per-developer table behind
the totals.

The vault is admin-only, so stored individual data never had a developer
audience; what this decision adds is that the *channel* is not a second, weaker
boundary. A row that reaches a team channel has escaped a private store; a row
that reaches the leadership channel has not. That is why the leadership channel
may carry planned-versus-done rows while `SOUL.md`'s ban on individual data in
team channels stays absolute rather than being narrowed.

Elimination is part of the ban, not a loophole: with four developers, "three
tasks carried over" plus "two developers active" names people. Team totals
below three active developers are therefore not published at all, and no
sub-group counts ("two of four", "the backend pair") are ever published.

Collection is justified by fairness rather than by surveillance: a growth ladder
compares each person against role bands over many sprints, which needs an
append-only per-person series that outlives snapshot retention. The ladder's
contents are v2; its storage shape is decided here.

## Considered options

- **Personal rows in `town-square`, consent-gated** — rejected: consent does not
  survive a four-person scoreboard, and a visible opt-out marker is its own
  pressure.
- **Only the total plus exception rows in the leadership channel** (today's
  report) — rejected: it hides the rows a manager needs to discuss one person,
  and pushes every conversation into an on-demand `metrics team` run.
- **Fit the growth ladder inside the 12-sprint snapshot retention** — rejected:
  pruning the series would make the ladder unrecomputable, and a fairness claim
  that cannot be re-derived is not a fairness claim.
- **A third channel for team broadcasts** — rejected: the team channel already
  has the audience, and a second room is one more place a leak can happen.

## Consequences

- `town-square` is `MM_TEAM_CHANNEL`, addressed directly; no new channel key.
- Two renderers over one metrics read: the team renderer is never handed the
  per-person rows, so no filter can later be "fixed" to leak them.
- Team totals are suppressed below three active developers; the team digest is
  working-day-only and silent when empty.
- Broadcasts are best-effort and never block the operation, but a failed post is
  ledgered, retried, and reported to admins — and the silent fallback that sends
  team-addressed copy to the management channel is removed.
- `SOUL.md`'s "manager queries are private DMs, never a comparison" is redrawn
  for the leadership channel; Level 2 team-channel escalation is retired.
- A person keeps seeing their own trend; ladder bands stay manager-side until v2.
