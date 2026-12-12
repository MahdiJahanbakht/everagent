# Peer escalation decisions

**When.** At the first reminder sweep at/after a peer request's deadline with no
target response, the scheduler records `state: escalated` and `escalated_at`,
and DMs every admin the request summary and the target's current capacity
snapshot. That DM is private; never post it to the team channel. A
question-only reply from the target is relayed to the creator and does not move
the deadline, so the request still escalates.

**Only an escalated request is decidable.** `request override`, `request
extend`, and `request cancel` all refuse any other state with
`REQUEST_NOT_ESCALATED` before the deadline and `ALREADY_DECIDED` after a
terminal outcome (accepted, overridden, declined, cancelled, or expired).
**First valid action wins.** A later action returns `ALREADY_DECIDED` with the
current state; never retry a different decision.

**Override.** `request override` creates a new `<target>-T<n>` in the target's
Draft **without acceptance**: `origin: peer-assigned`, `peer_override: true`,
`override_by/at/reason`, `manager_consent: approved`,
`consent_source: peer_override`, and `state: approved`. The request becomes
`overridden` with the task id and the reason. The target gets one private DM
with the content, the capacity impact, and the reason. **Overload consent is
still required:** if the task pushes the target over capacity without a consent
bound to the current plan version, the task stays approved but is gated on
`overload_consent_required` (`jira.write_status: gated`), and the DM says so.
The target's refusal is silence; a manager reduces the hours
(`task edit --field hours_needed`) or cancels (`task cancel`) the task. An
override never records overload consent for the target.

**Extend.** `request extend` moves the deadline to the close of the next working
day (skipping non-workdays, team holidays, and the target's declared full days
off), sets `extended: true`, and returns the request to `pending_target`. It is
allowed exactly once: a second attempt returns `REQUEST_ALREADY_EXTENDED`. The
sweep schedules a fresh 09:00 reminder on the new deadline day. If the new
deadline is missed too, the request escalates again and may be overridden or
cancelled, but not extended again.

**Cancel.** `request cancel` closes the request with
`cancellation_reason: manager_cancelled` and the manager's reason in `note`. No
task is created.

**Declines and other terminal states.** A decline is final unless the creator,
or an admin on their behalf, contests it inside the one-working-day window. A
bare declined request cannot be overridden; `request override` returns
`ALREADY_DECIDED` and the manager creates a manager-assigned task through
`task add` instead. An accepted, written, expired, or cancelled request is
likewise refused; a manager cannot revive it.

**A contested decline is an escalation with a source.** `request contest`
reopens the request as `state: escalated` with `escalation_source: declined`,
and the next reminder sweep DMs every admin privately with the request, the
target's capacity snapshot, the exact decline code and note, and the contest
deadline. The target is never told. The contest is the only path from a decline
to a decision, and it is opened once; a second attempt returns
`REQUEST_NOT_CONTESTABLE`, a late one `REQUEST_CONTEST_WINDOW_CLOSED`.

**Uphold.** `request uphold --reason "<why>"` agrees with the target: the
request returns to a final `target_declined` with
`contest.outcome: upheld`, no task is created, and the creator is told the
outcome. It is deliberately not `request cancel`: nothing was cancelled, the
decline stood. A later `request override` returns `ALREADY_DECIDED`.

**Override after a decline is band-gated.** The target's band decides: a
`wrong_ask` decline can never be overridden (`REQUEST_OVERRIDE_NOT_ALLOWED_FOR_REASON`);
a `not_now` decline may be. That override creates the task as usual plus
`override_after_decline: true` and
`consent_source: peer_override_after_decline`, records
`contest.outcome: overridden`, and tells the creator the outcome and task id.
Overload consent remains the target's own; the task is gated exactly like a
timeout override.

**No extend after a decline.** `request extend` returns
`REQUEST_NOT_EXTENDABLE_AFTER_DECLINE` for a declined request and for a
decline-sourced escalation. Extending a "no" is meaningless; a materially
revised ask is a new request and is allowed.

**The refusal ledger.** The same content refused by this person in this sprint —
as a peer request or as a manager-assigned task — cannot come back through
either door. `task assign` returns `ASSIGNMENT_DECLINED` and `request create`
returns `REQUEST_DECLINED_BEFORE`; the only exception is the marked, band-gated
override above.

**Self-decision is allowed and marked.** The decider is never refused for being
the creator or the target, sole admin or not: `override`, `extend` and `cancel`
all belong to a party. The decision is explicit and never automatic. The request
carries `self_decided: true`, `conflict_roles: ["creator"]` or `["target"]`, and
`self_decided_at`; a task created by a self-decided override carries
`self_decided` and `conflict_roles` too, while `consent_source` stays
`peer_override`. A second audit entry (`request.self_decided`) sits beside the
normal `request.overridden`, `request.extended` or `request.cancelled` entry, and
the daily digest gets one line (sprint, request, creator to target, verb, admin,
role) with no capacity, content or reason code. The decision DM to the other
party says the deciding admin is a party; the decider gets no DM and nothing goes
to other admins because of the mark. Never edit a Draft or `MM_ADMIN_USERS` to
route around a decision.

**Relay.** Report the winning action, the target task id and state, the gate (if
any), and the next reminder. Never post the capacity, the reason, or the
decision to a team channel; the target and admins are private audiences.
