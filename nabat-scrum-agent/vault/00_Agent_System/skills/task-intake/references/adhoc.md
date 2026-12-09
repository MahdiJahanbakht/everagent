# Mid-sprint (ad-hoc) work

A task first created after the sprint is active belongs on the ad-hoc path: the
helper classifies it `phase: mid-sprint` and, when the developer authored it,
`origin: ad-hoc`. The boundary is **23:59:59 on the sprint's first day**; work
created at that second is still sprint-start work. An existing sprint-start task
is never reclassified later, even when the review opens after the sprint starts.

**Use `adhoc request`, not `task add`.** Once the sprint is active (or its first
day has ended), an `add task` / `add to current sprint` DM is an ad-hoc request.
`adhoc request` validates the whole content in one call — title, cause, proposed
solution, at least one acceptance criterion, and positive hours in steps of 0.5
— creates the task `ready`, refreshes the capacity snapshot, and opens the
developer's ad-hoc review batch. There is no drafting conversation on this path:
when a field is missing or invalid the helper creates nothing and returns
`TASK_INCOMPLETE` or the field code; ask for the missing value and re-send the
whole command.

**What the helper returns.** `data.classification` shows the phase, origin,
deadline, and whether the work is ad-hoc. `data.batch` shows the review id,
round, plan version, capacity snapshot hash, and task ids. The batch freezes
only the new task: tasks outside it stay editable and an earlier consent is not
invalidated. The helper posts one ad-hoc report to the management channel; with
`--no-send` it stores the batch without posting. If an earlier ad-hoc batch for
that developer is still undecided, the task is created but the new batch is
refused with `ALREADY_REPORTED`; a manager must decide the open batch first.

**Overload.** If the new hours push the plan past capacity, the batch does not
open and the helper returns `OVERLOAD_CONSENT_REQUIRED`. Show the gap from
`details.gate` and ask the developer to cut work or run `consent overload`; never
consent for them. The task already exists in that case; after the developer
consents, a manager opens the batch with `review open --kind adhoc --developer
<user>` in `task-approval`.

**It is not a write.** `adhoc request` never creates a Jira issue and never
approves anything. The manager's `review accept` is the consent; the writer then
writes immediately while the sprint is active, or gates the task.
