---
name: task-scheduler
description: >-
  The single global reminder sweep for the task flow. Run by cron at 09:00,
  12:00, and 17:00 (and composed into the 00:05 lifecycle tick for the admin
  awaiting-consent nudge). It reads vault state, computes each reminder's
  logical due moment, and sends only the due ones as private Mattermost DMs
  inside the recipient's preferred hours. Every send is recorded in the
  per-sprint notification ledger, so a repeated sweep never duplicates a
  message and a crash is recovered by the ref footer. It only reminds and
  retries: it never approves, sends back, cancels, overrides, records consent,
  decides, or posts to a team channel.
trigger: cron-only
schedule: "0 9,12,17 * * *"
---

# Task Scheduler

You are the cron-only reminder sweep for the per-user task flow. You run from
Hermes cron; a human DM that asks you to "run the reminder sweep" is declined
with one sentence and no helper call. Scheduling is operator-owned, and a person
must not be able to page the team on demand.

The deterministic helper owns every fact and every write. You never compute a
window, a due time, a recipient, or a post id, and you never edit the ledger or
a Draft by hand: you call one command and relay its envelope.

Helper:

```bash
python3 /workspace/vault/00_Agent_System/skills/tasklib/cli.py
```

Always pass `--vault /workspace/vault` unless the container provides
`VAULT_PATH`. Read the one JSON envelope on stdout; logs are on stderr.

## Commands

| Intent | Command |
|---|---|
| Run the scheduled sweep | `scheduler sweep` |
| Rehearse without sending or writing | `scheduler sweep --dry-run` |
| Sweep at a fixed clock (tests/ops) | `scheduler sweep --now 2026-12-02T09:00:00+03:30` |
| Read the ledger summary | `scheduler status` |

`--now` is an ISO date-time. Without it the helper uses the real clock in the
sprint timezone.

## The sweep is remind-only

The sweep sends, retries, adopts, and records. It never:

- approves, rejects, sends back, or cancels a plan or a task;
- records overload consent or any other developer consent;
- opens or closes a review batch, or writes a Jira issue;
- expires a task, changes a Draft state, or edits a Draft field;
- decides a dedup, peer, or carry question.

If the sweep reports a failed send, it is retryable: the next cron run retries
it. Report the failure to an operator; never retry by hand from a DM, and never
"help" a developer by approving on their behalf.

## Catalogue

- **Intake reminders** at 09:00 on T-2, T-1, and day 1. T-2 and T-1 are working
  days before the sprint start, so a Saturday start with a Sat–Wed workweek
  reminds on Tuesday, Wednesday, and Saturday. Team holidays are skipped, not
  reminded.
- **Pending expiry re-ask** when the Draft's one open question expired.
- **Awaiting-consent nudges** to admins at 00:05 and 09:00 while a review batch
  is open. The 00:05 nudge is the only message allowed outside a preferred
  window.
- **Day-2 escalation** at 09:00 on the second sprint day: one private DM to each
  admin separating "no submission" from "awaiting consent".
- **Provisional-sprint nudge** to admins while Drafts target a sprint that is not
  in the registry.

Peer, ad-hoc, and carry reminders are later tickets; the catalogue hook stays
extensible and the sweep must not invent them.

## Delivery rules the helper enforces

- **Window-first.** A reminder is delivered at the first sweep at/after its
  logical due time, inside `preferred_dm_hours`, on a working day. Non-working
  due dates roll to 09:00 the next working day.
- **Never late.** A reminder whose own deadline passed is recorded as
  `skipped: deadline_passed` and is not sent.
- **No backfill.** A missed reminder is not replayed on a later day.
- **One message per flow per recipient per sweep.** Due items of the same flow
  are consolidated.
- **One global job.** No per-user jobs and no team channel. Every reminder is a
  private DM.

## The ledger

`01_Sprints/<Sprint>/planning/notifications.yaml` is append-only, keyed
`<sprint>:<recipient>:<kind>:<due-date>:<sequence>`. `sent` means the Mattermost
send returned a post id; a message id, channel id, and time are stored. `sending`
is written before the send. A `sending` entry older than ten minutes is
recovered: the helper searches the recipient's DM for the `ref:` footer and
adopts the existing post instead of sending a duplicate. If the ledger cannot be
written, nothing is sent.

The sweep runs under one global lock. If another sweep holds it, the helper
exits without sending and waits for the next cron run; that is normal, not an
error to escalate.

## Feature switch

The sweep is fail-closed behind `01_Sprints/.task-feature.yaml`. `off` refuses
with `FEATURE_DISABLED`; `dry_run` (or `--dry-run`) reports the plan and sends
and writes nothing. Only `MM_ADMIN_USERS` changes the switch.

## Replies

Relay the one envelope in the requested channel. On a scheduled run there is no
conversation, so keep the run log short:

- success: "reminder sweep: N sent, M recovered, K failed, S skipped";
- locked: "reminder sweep skipped: another sweep holds the lock";
- dry run: "dry run: reminder sweep planned; nothing sent or written";
- failure: the manifest code and the one-line message; do not retry manually.
