# Fault proposals and consent

A fault is a **repeated, developer-attributable pattern**, never a single missed
deadline, a blocked task, a scope change, an underestimate, a declined peer
request, leave, or any agent/operational failure. Those stay process signals or
system counters. Detection runs inside the existing 12:00 daily report through
`faults propose`; it is not a new cron.

The three types and their thresholds:

- `commitment_pattern` — at least two **consecutive** sprints with a written
  sprint-plan task that ended not Done, with no carry proposal and no accepted
  clarification. A manager-cancelled task, a never-written task, and a
  clarified-blocked task never contribute.
- `responsiveness_pattern` — at least two sprints with a required workflow DM
  unanswered after its escalation (intake day-2, carry grace, ad-hoc review).
  Notices and reminders that needed no reply are excluded.
- `peer_pattern` — at least two expired peer requests across at least two
  sprints. An explicit decline is a valid choice and never counts.

**Proposal.** `faults propose` appends one `proposed` history row to
`02_Daily_Reports/team-metrics/fault-proposals.yaml` with ids-only evidence,
sets a deadline two working days after delivery, and sends one private DM to
**every admin except the subject**. The DM respects `preferred_dm_hours`. The
ledger is manager-only, append-only at the history level, and never pruned.
There is one open proposal per subject and type. If the subject is the only
admin, the proposal expires undecided; there is no self-decision and no
auto-record. This asymmetry is deliberate: a peer request is an issue to
resolve, so an admin decides one they are a party to, but a fault is a judgement
on a person's record and its subject never decides it.

**Decision.** `faults decide --proposal <id> --decision record|dismiss` is
admin-only and first-wins. Severity defaults to `low` at the threshold, `medium`
at three consecutive sprints, and `high` at four or more; an admin may set it
explicitly on `record`.

- `record` writes `fault.recorded` to the developer's metrics log and sends one
  neutral DM with the type, severity, evidence summary, and the correction path.
- `dismiss` writes only the ledger (a reason code is one of `not_a_fault`,
  `insufficient_evidence`, `already_addressed`, `manager_discretion`), starts a
  two-sprint cooldown, and sends **no** developer DM. A dismissed type may be
  proposed again in the third sprint.
- Silence at the deadline or sprint close expires the proposal: nothing is
  recorded and the developer is not told.

**Correction and appeal.** `faults correct` appends `fault.corrected` with a new
severity or `fault.retracted` referencing `corrects_event_id`. History is never
deleted, the latest state wins when rendering, and a closed sprint snapshot is
untouched. A retraction excludes the fault from current and future counting but
leaves the historical snapshot and ledger rows intact.

**Privacy.** The ledger and every proposal DM are admin-only and DM-only.
`fault.proposed` and `fault.dismissed` never enter the developer's log; only
`fault.recorded`, `fault.corrected`, and `fault.retracted` do. Never post a
proposal, a decision, a fault type, a severity, or an evidence id to a team
channel. The subject must not receive a proposal DM, and an admin who is the
subject cannot decide or correct it.

**No team-channel output.** Metrics, counters, snapshots, fault proposals, and
exception rows are DM/management-only. Never post a log, a counter table, a
ranking, or a fault into a team channel; team channels receive no metrics at
all. The `metrics daily` text belongs inside the management report, not the
team channel.

A metrics append failure never invalidates a transition that already committed.
The scheduler's `metrics sync` replays the missing event from the audit; do not
ask an admin to retry the transition or edit the log.
