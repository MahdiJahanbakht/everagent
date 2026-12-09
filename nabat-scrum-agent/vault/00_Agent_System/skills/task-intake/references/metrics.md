# My metrics

`my metrics` is the developer's private self-view. It returns only the caller's
own current-sprint counters, up to the last three sprints, and any recorded
faults with the path to correct them. It never returns another developer,
a comparison, a dismissed proposal, or an open proposal about the caller.

Run it only with the sender as `--actor`; `--developer` exists so the helper can
refuse a mismatch. If a developer asks about someone else, or for a ranking,
reply once that the self-view is private and stop; an admin uses
`metrics show` from `task-approval`. **Only a recorded fault appears here.** A
proposal that is still open, a dismissed proposal, and a cooldown are never
shown, because the fault ledger is manager-only. A recorded fault shows its
correction path: the developer asks an admin to run `faults correct` (correct
the severity or retract it), and the correction or retraction is a new event
rather than an edit.

Every workflow transition appends one enum-only event to
`02_Daily_Reports/team-metrics/<username>.yaml`. Titles, notes, blocker
reasons, and raw errors are never stored. Nothing from this log is ever posted
to a team channel.
