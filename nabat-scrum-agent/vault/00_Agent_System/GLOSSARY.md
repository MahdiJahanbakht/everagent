# Nabat-Scrum-Agent

The domain language for the AI scrum master that coordinates developer planning, manager consent, and Jira writes on Mattermost and a Git-synced Obsidian vault.

## Language

Each entry carries `_Persian_:`, the one rendering the agent uses in Persian speech and artifact headings. The English definition stays canonical.

**Draft**:
A developer's plan for one sprint, holding their tasks and the state of their interaction with the agent.
_Persian_: پیش‌نویس
_Avoid_: plan file, task list

**Intake**:
The DM or template conversation that turns a developer's intent into validated tasks in their Draft; its state lives in the Draft and its pending question, not in a separate session.
_Persian_: دریافت برنامه
_Avoid_: onboarding, interview

**Intake proposal**:
Unconfirmed field values held by an active intake question, waiting for the developer to confirm or correct them; not yet canonical task fields.
_Persian_: پیشنهاد دریافتی
_Avoid_: draft values, suggestion

**Template ingestion**:
The admin bulk intake path that parses task blocks into per-assignee Drafts and asks each assignee to confirm their tasks.
_Persian_: بارگذاری قالب
_Avoid_: bulk upload, import

**Task**:
One unit of planned work with one assignee and one estimate.
_Persian_: تسک

**Peer request**:
A proposal from one person to another to own a unit of work; it is not a Task and has no capacity until accepted.
_Persian_: درخواست همتا
_Avoid_: assignment, handoff

**Peer acceptance**:
The target's explicit agreement to own a peer request's task, attesting to its content and estimate; distinct from manager consent and from overload consent.
_Persian_: پذیرش همتا
_Avoid_: approval, sign-off

**Counter-offer**:
A target's structured proposal to change a peer request's hours or scope before accepting; at most one round per request.
_Persian_: پیشنهاد متقابل
_Avoid_: negotiation, haggling

**Peer escalation**:
The point where a peer request gets no response by its deadline, or where a decline is contested, and a manager must decide it.
_Persian_: ارجاع همتا
_Avoid_: timeout, expiry

**Decline**:
A target's terminal refusal of a peer request, carrying a catalogued reason code whose coarse band the creator can see; final unless contested inside one working day.
_Persian_: رد درخواست
_Avoid_: rejection, refusal

**Contest**:
A creator's or an admin's one-working-day reopening of a decline as an escalation, so a manager decides with the capacity snapshot, the exact reason code, the note, and the deadline.
_Persian_: اعتراض
_Avoid_: appeal, re-open

**Manager override**:
A manager's decision to assign an escalated peer request anyway, bypassing peer acceptance but not the assignee's overload consent; after a decline it is band-gated (never `wrong_ask`) and marked; an admin who is the creator or target may make it, marked as a self-decision.
_Persian_: تصمیم جایگزین مدیر
_Avoid_: forced assignment, auto-assign

**Ad-hoc task**:
Work that enters a sprint after it is active; the only post-start Jira write path.
_Persian_: تسک موردی
_Avoid_: unplanned work, extra task

**Ad-hoc review**:
One manager-consent batch per mid-sprint proposal, holding only that proposal's task and separate from both the sprint-start review and any other proposal.
_Persian_: بازبینی موردی
_Avoid_: re-review, second report

**Ad-hoc proposal**:
An ad-hoc task from the developer's request until an admin's decision, whether or not its batch exists yet; an overload-gated proposal exists before its batch is decidable.
_Persian_: پیشنهاد میان‌اسپرینت
_Avoid_: request, submission

**Proposal notice**:
The immediately posted management-channel message that starts the latency clock; distinct from a reminder, which is a scheduled private DM.
_Persian_: اعلان پیشنهاد
_Avoid_: report, announcement

**Attention DM**:
The per-admin private delivery of a proposal notice, window-bound and working-day-only.
_Persian_: پیام خصوصی توجه
_Avoid_: alert, page

**DM window**:
A recipient's preferred DM hours (default 07:00-20:00), applied on working days for the mid-sprint flow.
_Persian_: پنجره پیام خصوصی
_Avoid_: quiet hours, send time

**Assignee confirmation**:
A manager-assigned task's target explicitly confirming its content and estimate; distinct from peer acceptance because the manager, not a peer, created the task.
_Persian_: تأیید مسئول
_Avoid_: acceptance, sign-off

**Refinement round**:
One send-back cycle counted against the three-round cap; an ad-hoc approval does not consume one.
_Persian_: دور اصلاح
_Avoid_: review round, iteration

**Dedup candidate**:
An existing Jira issue, or a task or peer request in a current-sprint Draft, that may describe the same work as a new task.
_Persian_: کاندید تکراری
_Avoid_: duplicate, match

**Dedup resolution**:
The human decision to treat a candidate as different work, update the existing issue, or cancel the new task.
_Persian_: تصمیم تکراری‌زدایی
_Avoid_: merge, auto-match

**Hard collision**:
A duplicate signal a developer cannot clear alone: a Jira key already referenced by another Draft task, or a strong cross-developer Draft-only match.
_Persian_: تداخل سخت
_Avoid_: conflict

**Review batch**:
The set of one developer's tasks submitted together for manager consent; the unit of freeze, versioning, and consent.
_Persian_: دسته بازبینی
_Avoid_: submission, package

**Review round**:
One consent cycle for one developer in one sprint, beginning with a submission and ending with a decision.
_Persian_: دور بازبینی

**Readiness gate**:
The condition that every active developer's plan for the sprint is reviewable.
_Persian_: دروازه آمادگی

**Primary report**:
The single batched manager report for a sprint, containing one block per ready developer.
_Persian_: گزارش اصلی
_Avoid_: digest, daily report

**Supplemental review**:
A later, per-developer review for someone who was not ready when the primary report was sent.
_Persian_: بازبینی تکمیلی
_Avoid_: second report, addendum

**Plan version**:
A hash of the material content of a review batch and its capacity snapshot; consent attaches to this value.
_Persian_: نسخه برنامه
_Avoid_: revision, checksum

**Capacity snapshot**:
The immutable record of a developer's available hours and the inputs that produced them for one review round.
_Persian_: تصویر ظرفیت
_Avoid_: capacity estimate, availability

**Estimate day**:
The unit a developer plans in, fixed at eight hours and converted to hours at the boundary, so no artifact stores or re-renders a day; it is shorter than the capacity day because the last hour is overhead, not planned task time.
_Persian_: روز برآورد
_Avoid_: work day, capacity day, person-day

**Capacity day**:
The nine-hour working day capacity is computed from, one hour longer than the estimate day, because admin and meeting overhead is not planned task time.
_Persian_: روز ظرفیت
_Avoid_: workday, estimate day

**Half day**:
Half of the estimate day (4 hours) when a developer plans work, but half of the capacity day (4.5 hours) when an admin declares leave; the two differ on purpose.
_Persian_: نیم‌روز
_Avoid_: 4.5-hour day, partial day

**Estimate day**:
The unit a developer plans in, fixed at eight hours and converted to hours at the boundary, so no artifact stores or re-renders a day; it is shorter than the capacity day because the last hour is overhead, not planned task time.
_Persian_: روز برآورد
_Avoid_: work day, capacity day, person-day

**Capacity day**:
The nine-hour working day capacity is computed from, one hour longer than the estimate day, because admin and meeting overhead is not planned task time.
_Persian_: روز ظرفیت
_Avoid_: workday, estimate day

**Half day**:
Half of the estimate day (4 hours) when a developer plans work, but half of the capacity day (4.5 hours) when an admin declares leave; the two differ on purpose.
_Persian_: نیم‌روز
_Avoid_: 4.5-hour day, partial day

**Sprint calendar**:
The per-sprint record of declared exceptions to baseline capacity — team off days and workday or ceremony overrides — and the only channel through which capacity may change while a sprint is active.
_Persian_: تقویم اسپرینت
_Avoid_: schedule, config (baseline capacity lives in config, not here)

**Team off day**:
A whole or part of a working day that the whole team loses after the sprint has started, declared by an admin into that sprint's calendar and deducted from everyone's remaining capacity; it never rewrites an estimate or rebalances a plan on its own.
_Persian_: تعطیلی تیمی
_Avoid_: holiday, outage (a personal day off is capacity leave, not this)

**Send-back**:
A manager decision returning a developer's whole open batch for refinement, with notes.
_Persian_: بازگشت برای اصلاح
_Avoid_: rejection, decline

**Escalation**:
The point where automatic handling stops and a human decision is required; qualified by flow, such as review escalation, dedup escalation, or peer escalation.
_Persian_: ارجاع
_Avoid_: timeout, auto-reject

**Late consent**:
Manager consent recorded after the sprint has started.
_Persian_: تأیید دیرهنگام
_Avoid_: retroactive approval

**Self-consent**:
An admin's explicit consent to their own work — the batch they develop, a task assigned to them, their dedup question, their carry estimate or a post-approval edit — marked `self_consented` and recorded with a distinct audit entry and one digest line; it still needs the assignee's content confirmation on a manager-assigned task.
_Persian_: تأیید شخصی
_Avoid_: implied consent, auto-approval

**Self-decision**:
An admin's decision on a peer request they created or are the target of, marked `self_decided` with `conflict_roles` and recorded with a distinct audit entry and one digest line; the deciding admin is never asked for a second admin.
_Persian_: تصمیم شخصی
_Avoid_: self-approval, bypass

**Consent record**:
The append-only record binding a manager decision to one developer, one round, one plan version, and one capacity snapshot.
_Persian_: رکورد تأیید
_Avoid_: approval log, sign-off

**Manager**:
A person authorized to consent to plans; in this system the manager and admin roles are the same people.
_Persian_: مدیر
_Avoid_: approver, reviewer

**Carry-over review**:
The closing sprint's per-developer review of unfinished work, collecting remaining hours and a validity signal before the successor sprint.
_Persian_: بازبینی انتقال
_Avoid_: rollover, backlog review

**Carry proposal**:
One developer's structured reply about one carried task (`valid`, `reduced`, `extend`, `blocked`, or `scope changed`), and the manager decision it awaits.
_Persian_: پیشنهاد انتقال
_Avoid_: carry note, status update

**Remaining hours**:
The last known estimate left on a carried task, never inferred from Jira; silence keeps this value.
_Persian_: ساعت باقی‌مانده
_Avoid_: leftover, burn-down

**Consent bundle**:
The plan version, capacity snapshot hash, and per-task hashes that together prove what a manager approved.
_Persian_: بسته تأیید
_Avoid_: approval package, snapshot

**Overload consent**:
A developer's explicit agreement to plan more hours than their capacity, bound to one plan version.
_Persian_: تأیید اضافه‌بار
_Avoid_: approval, waiver

**Write marker**:
The `Nabat-Draft-ID` line at the start of a Nabat-managed Jira description; it is the idempotency key the writer searches before creating.
_Persian_: نشانگر نوشتن
_Avoid_: tag, label

**Pending action**:
A queued writer operation recorded in the Draft (`attach`, `update`, `verify`, `cancel`) for the single writer to perform later.
_Persian_: اقدام در انتظار
_Avoid_: retry, TODO

**Notification ledger**:
The per-sprint append-only record of every reminder and its delivery state; `sent` means Mattermost returned a post id.
_Persian_: دفتر اعلان
_Avoid_: send log, outbox

**Reminder**:
One scheduled private DM and its ledger entry: a catalogued `kind`, a recipient, a due moment, and the recipient's preferred window.
_Persian_: یادآور
_Avoid_: ping, nudge

**Reminder sweep**:
The single global cron job that collects every due reminder, groups them by flow and recipient, and sends at most one message per group per run.
_Persian_: پویش یادآورها
_Avoid_: reminder job, cron fan-out

**Decision notice**:
The one private Persian DM that tells a developer an admin accepted, edited, sent back, or cancelled their batch; it is ledgered like a reminder but triggered by a decision.
_Persian_: اعلان تصمیم
_Avoid_: notification, alert

**Review expiry warning**:
The last-working-day reminder to a developer listing the undecided batches that sprint close will expire.
_Persian_: هشدار پایان مهلت
_Avoid_: countdown, final call

**Feature switch**:
The vault file that sets `off`, `dry_run`, or `live`, read by every mutation and fail-closed on a missing or unreadable value.
_Persian_: کلید ویژگی
_Avoid_: flag, toggle

**Cutover**:
The first sprint number owned by the new task flow; earlier or already-active sprints keep `sprint-kickoff` for registration and scaffolding only, because Scrum task planning always belongs to `task-intake`.
_Persian_: نقطه گذار
_Avoid_: migration, switchover

**Exemption**:
An admin's recorded decision that a developer is outside the active review set for one sprint, with a reason.
_Persian_: معافیت
_Avoid_: opt-out, skip

**Provisional Draft**:
A Draft opened for a sprint that is not registered yet; it becomes canonical when the sprint is registered.
_Persian_: پیش‌نویس موقت
_Avoid_: temporary plan, unlinked draft

**Sprint snapshot**:
The immutable close-time record of one sprint's counts and sums, including the single Jira done-read.
_Persian_: تصویر اسپرینت
_Avoid_: report, summary

**Metrics log**:
The private per-developer append-only event log at `02_Daily_Reports/team-metrics/<username>.yaml`.
_Persian_: دفتر متریک
_Avoid_: analytics, dashboard

**Series point**:
One append-only row per person per closed sprint, holding planned and done counts, committed and delivered hours, merged MRs and two process counts; it survives event pruning so the growth ladder can be derived later.
_Persian_: نقطه سری
_Avoid_: score, history

**Team digest**:
The town-square message carrying sprint identity and aggregate team totals only, above a floor of three active developers, with no name, ranking, sub-group count or vault reference.
_Persian_: خلاصه تیمی
_Avoid_: scoreboard, report card

**Leadership digest**:
The admin-only metrics section: team totals and the full per-developer table ordered by username, with no delta, ranking or "who improved" line.
_Persian_: خلاصه مدیریتی
_Avoid_: leaderboard, performance review

**Fault**:
A repeated process pattern proposed privately to managers and recorded only with their decision; never a public call-out.
_Persian_: ایراد
_Avoid_: warning, strike
