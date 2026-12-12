# An admin never waits on a second admin

**Status:** accepted (2026-12-12)

`MM_ADMIN_USERS` is the sole source of admin authority. The old D17 guard
contradicted that: an admin who was the developer, creator or assignee of a
piece of work could not decide it. With another admin present the helper
refused (`SELF_DECISION_EXCLUDED`) and pointed at them; with only one admin it
reported `ADMIN_DEADLOCK` and nothing could ever be decided. That is not a
safeguard in a one-admin team — it is a permanent block on the only person with
authority — and it invents a second, weaker admin tier that no config expresses
and no operator can see.

**No admin waits for a second admin.** An admin consents to their own work and
decides a peer request they are a party to, always explicitly, never
automatically, and always marked. The mark, a distinct audit entry and one
daily-digest line replace the second pair of eyes that the guard pretended to
provide.

## The rule

| Situation | Before | Now |
|---|---|---|
| Admin is the batch's developer or assignee | refused / deadlock | `review accept` succeeds; tasks carry `self_consented` and `consent_source: self_consent`; the batch carries `self_consented` and `self_consent_roles` |
| Admin created or assigned the task, someone else is the developer | refused for being the creator | approved as an ordinary decision, unmarked |
| Admin decides their own dedup question | refused / deadlock | decided; task carries `self_consented` and `consent_source: self_consent` |
| Admin decides their own carry estimate change | refused / deadlock | decided like any admin decision |
| Admin is the creator or target of an escalated peer request (`override`, `extend`, `cancel`) | refused / deadlock | decided; the request carries `self_decided`, `conflict_roles` and `self_decided_at`, and a task created by a self-decided override carries the same two fields |
| Fault whose subject is an admin | proposal expires unrecorded | **unchanged** |

Every decision stays explicit. Nothing is approved at `submit`, nothing is
auto-decided when a deadline passes, and assignee confirmation on a
manager-assigned task is untouched: an admin's consent does not attest content
for the assignee.

## D2's own-work narrowing

The first half of this decision is narrower than the peer repeal. Self-consent
covers the admin's own work — the batch they develop, a task assigned to them,
their dedup question, their carry estimate and post-approval edits — and it is
recorded on the artifact: `self_consented`, `consent_source: self_consent`,
`manager_consent_by`/`manager_consent_at` and `consent_hash` for the consent,
plus a distinct `review.self_consented` or `dedup.self_consented` audit entry.

**Being the creator alone no longer excludes anything.** An admin who assigned a
task to someone else approves the batch like any other admin and without a
self-consent mark: the second pair of eyes is still missing, but the admin is
not the person whose work is being approved.

`accept-all` includes the admin's own batch instead of failing the whole
command. The explicit accept is the safety property; a wholesale refusal only
meant that one self-owned batch blocked every other developer's consent.

## Why not the alternatives

- **Require a second admin before the sprint.** Fails in a one-admin team, which
  is a legitimate shape and the case this decision exists for.
- **Expire the work or the request unrecorded.** Cancels a legitimate ask with
  nobody having decided anything, and records it as if the world had changed.
- **Route to a named manager outside `MM_ADMIN_USERS`.** Contradicts the
  identity rule and lets the conflicted admin choose their own judge.
- **Keep the guard for peer requests only.** That was the intermediate shape of
  D3 and it still deadlocks the sole admin, who is exactly the person the guard
  could never help.
- **Keep a warning when only one admin exists.** With no exclusion there is no
  eligible-decider set to be empty, so the warning has nothing to report.

## Consequences

- `SELF_DECISION_EXCLUDED`, `ADMIN_DEADLOCK`, `CARRY_SELF_DECISION`,
  `CARRY_DEADLOCK` and `rbac.refuse_self_decision` are deleted from the manifest
  and every caller. No envelope code replaces them: a decision that used to fail
  now succeeds, and a decision that was never allowed is still refused by the
  ordinary state and permission rules.
- The request model gains `self_decided`, `conflict_roles` and
  `self_decided_at`; the task model gains `self_decided` and `conflict_roles`.
  All are optional on read, so decisions recorded before the deploy keep their
  shape and nothing is backfilled.
- Each self-consented or self-decided decision gets exactly one management
  digest line (sprint, admin, subject, action, time; a peer line also names
  creator → target, verb and conflict role). No DM goes to the decider, nothing
  is sent to other admins because of the mark, and nothing reaches a team
  channel.
- **Accepted cost, made visible.** A target who is an admin can let a request
  escalate and then cancel it instead of declining, writing no refusal-ledger
  row. The mark, the audit entry and the digest line make that visible; the
  decline and contest lifecycle is otherwise unchanged.
- Faults stay deliberately asymmetric. A fault is a judgement on a person's
  record, not an issue to resolve, so its subject never decides it; if they are
  the only admin the proposal expires and **nothing is recorded**. A later reader
  must not "fix" this asymmetry.
- Peer requests do not gate sprint close, and a closing sprint already cancels
  open requests as `sprint_closed`. After this decision there is no peer state
  that can be neither decided nor closed: the deciding set is never empty.
