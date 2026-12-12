# Handling the common envelopes

- `created: true` — say the Draft is ready, name the sprint, the revision, and
  the state (`drafting` with no tasks yet). Do not claim tasks exist.
- `created: false` — say the Draft already exists at that revision; show
  `state` and `derived_state` if they differ.
- `UNAUTHORIZED`
  - `details.reason: unknown_sender` — one refusal as in Step 0, then stop.
  - `details.reason: admin_not_mapped` — say the admin must be mapped before
    owning a Draft; an admin can still read another mapped developer's Draft.
  - `details.reason: not_your_draft` — say only the owner or an admin may read
    that Draft, then stop.
  - `details.reason: not_the_assignee` — only the assignee may confirm or
    request a change to a manager-seeded task; an admin may seed but does not
    confirm on the assignee's behalf.
  - `details.reason: actor_mismatch` — the command named a different person
    than the authenticated sender. Re-run Step 0, use
    `$HERMES_SESSION_USER_NAME`, and do not retry with the same wrong name.
- `NOT_AUTHORIZED` — `my metrics` was asked for another developer. Say the
  self-view is private and point an admin to `metrics show`; do not retry.
- `FEATURE_DISABLED` — say the task flow is not enabled yet and no file was
  written; do not retry in a loop. If the sender is an admin, name the admin
  command `feature mode --mode live --actor <admin> --cutover-sprint-number <N>
  --reason "<why>"` and the cutover decision in `task-approval`, then ask them
  to run it or to authorize you to run it. Never suggest editing
  `01_Sprints/.task-feature.yaml` by hand, with `echo`, or with a redirect.
- `ADHOC_NOT_OPEN` — the sprint is still inside the day-1 23:59:59 sprint-start
  window, or it is already completed. Use `task add` before the deadline; after
  a completed sprint there is no ad-hoc path. Do not force the flag.
- `UNKNOWN_SPRINT` — list `details.candidates` and ask one question; do not
  guess a folder.
- `STALE_REVISION` — re-read with `draft show`, show the current revision, and
  ask before retrying with `--base-revision <current>`.
- `DRAFT_NOT_FOUND` — offer `draft init` for that sprint.
- `SPRINT_NOT_REGISTERED` — the sprint has no dates yet, so capacity is
  `pending`; offer `draft init`/registration before computing.
- `SPRINT_NOT_SCRUM` — the task flow only plans Scrum sprints; do not force a
  number.
- `INVALID_WORKWEEK` / `INVALID_HOURS_PER_DAY` /
  `INVALID_ESTIMATE_HOURS_PER_DAY` / `INVALID_CONFIG` / `INVALID_CALENDAR` /
  `INVALID_DECLARATION` — relay the configuration problem in plain language;
  never edit `config.yaml`, `calendar.yaml`, or the Draft by hand to work
  around it.
- `INVALID_HOLIDAY` — the team off day has a past date, a date outside the sprint
  or on a non-working day, invalid hours, or no reason. Relay the message and the
  next action; nothing was written.
- `STALE_CAPACITY` — the capacity snapshot is pending or stale. Say the plan
  changed since the number was computed and run `capacity compute` before
  consenting or reviewing; never consent against a stale number.
- `NO_OVERLOAD_GAP` — the plan fits within capacity, so there is nothing to
  consent to. Say so plainly and do not record a consent.
- `REVIEW_BLOCKED` — the gate refuses for a reason consent cannot fix, such as
  zero capacity with tasks. Relay `details.reasons` and point back to changing
  the plan or the calendar; do not retry `consent overload`.
- `CONSENT_STALE` — a consent or bundle is bound to a different plan version.
  Say the plan changed after the consent, show the new `plan show` version, and
  ask whether the developer still accepts the gap before running `consent
  overload` again.
- `DRAFT_INVALID` / `TEMPLATE_OUTDATED` / `TEMPLATE_TOO_NEW` — relay
  `details.errors` in plain language and point to the next action. Never edit
  the frontmatter or body by hand to make validation pass.
- `INVALID_TITLE` / `INVALID_HOURS` / `INVALID_CRITERIA` / `INVALID_VALUE` /
  `UNKNOWN_ASSIGNEE` — one answer was rejected. Relay the message (what failed,
  accepted form, next action) and keep the question open; the helper already
  kept every captured field. For `UNKNOWN_ASSIGNEE`, list up to three
  `details.candidates` and ask once.
- `TASK_NOT_FOUND` — the task id is not in the Draft. Run `task list` and ask
  which task they mean; never invent an id.
- `TASK_NOT_EDITABLE` — the task state or owner does not allow that change.
  Say why from `details.state` and offer `task list`. This also covers a task
  that was not seeded by a manager and therefore needs no confirmation.
- `TASK_INCOMPLETE` — a manager-seeded task still needs fields. Relay
  `details.missing_fields` and ask the first one; the task stays `drafting` and
  is not confirmed until it is complete.
- `ASSIGNMENT_DECLINED` — this person declined this exact content in this
  sprint, as an assigned task or as a peer request (`details.refused_source`).
  Do not re-create it; offer different content or another assignee.
- `TEMPLATE_NOT_COLLECTING` — only a collecting template buffer can be reset.
- `REQUEST_NOT_FOUND` — the request id is malformed or is not in the creator's
  Draft for that sprint. Run `request status` with the id from the DM; never
  invent one.
- `REQUEST_NOT_OPEN` — the request state no longer allows the action (already
  declined, already countered, already settled). Relay `details.state` and the
  next action; do not retry the same command.
- `REQUEST_NOT_TARGET` / `REQUEST_NOT_CREATOR` — only the target may accept,
  counter, or decline, and only the creator may accept a counter or withdraw.
  Stop and do not act on someone else's request.
- `REQUEST_SELF_TARGET` — a request cannot target the creator; offer `task add`
  for their own work.
- `REQUEST_TARGET_EXEMPT` — the target is exempt from the task flow this
  sprint. Do not retry with another name unless the sender chooses one.
- `REQUEST_AFTER_SPRINT_END` / `REQUEST_SPRINT_MISMATCH` — the sprint is
  closed, past its end date, or the Draft belongs to another sprint. Say so and
  point to the open sprint.
- `REQUEST_ALREADY_ACCEPTED` — the request already produced a task and cannot
  be withdrawn or changed as a proposal.
- `REQUEST_ALREADY_COUNTERED` — one counter per request; the creator must
  accept it or withdraw.
- `REQUEST_DECLINED_BEFORE` — this person already declined the same work this
  sprint, as a peer request or as an assigned task (`details.refused_source`
  says which). Do not send it again; offer different content or another target.
- `REQUEST_DECLINE_REASON_REQUIRED` — a peer decline needs `--reason-code` from
  the closed catalogue. Ask the target which one fits and send it with
  `details.field`; do not guess.
- `REQUEST_DECLINE_REASON_UNKNOWN` — the code is not in the catalogue.
  `details.accepted` lists the six accepted values; ask once more.
- `REQUEST_NOT_CONTESTABLE` — the request is not a fresh, banded decline with an
  open window, or its one contest already has an outcome. Do not retry the
  contest; read `request status`.
- `REQUEST_CONTEST_WINDOW_CLOSED` — the one-working-day contest window passed.
  The decline is final; a materially revised ask is a new request.
- `REQUEST_NOT_EXTENDABLE_AFTER_DECLINE` — a declined request, or an escalation
  sourced from a decline, is never extended. Offer a new, revised request.
- `REQUEST_OVERRIDE_NOT_ALLOWED_FOR_REASON` — the decline's band is `wrong_ask`
  and the target must not be forced; `details.reason_band` names it. Use
  `request uphold` or tell the creator to revise the ask.
- `REQUEST_EXPIRED` — the creator's counter reply window passed and the request
  is cancelled with `creator_no_response`. Do not reopen it.
  An ingested plan is the record; do not offer reset as an undo.
- `NO_PENDING` — there is no open question (or it belongs to another task).
  If `details.parked` is true, the task is parked: point to `task edit`. Do not
  re-ask an expired or parked question in a loop.
- `DRAFT_FROZEN` — the task is in the open review batch. Say the change was
  recorded as deferred and was not applied; do not retry.
- `DEDUP_REQUIRED` — the task or peer request is escalated or dedup is
  otherwise unsettled. For a task, say a manager must decide it; for a peer
  request, list the candidates and offer `--dedup new` and `--dedup cancel`,
  and never send an unresolved request. Do not offer a developer `update` and
  do not retry `dedup resolve` in a loop.
- `DEDUP_UPDATE_INVALID` — the update target is not allowed: wrong project, a
  missing key, a hard-collision override that only a manager can give, or an
  unsafe issue state. Relay the reason and offer `new` or `cancel` instead.
- `ALREADY_DECIDED` — a dedup decision already exists. Report the winner from
  `details.winner` and do not apply the conflicting choice.
- `DEDUP_LOG_CORRUPT` — the append-only dedup log failed its hash-chain check.
  Nothing was written; escalate the file to an admin and do not edit it by hand.
- `REVIEW_BLOCKED` — the review gate refuses for a reason consent cannot fix.
  Zero capacity with tasks blocks `submit`; relay `details.reasons` and point
  back to changing the plan or the calendar. Never retry blindly.
- `DRY_RUN` — describe the planned write from `details.planned`; nothing was
  created.
- `LOCK_TIMEOUT` — say another writer holds the Draft and ask the sender to
  retry in a moment.
