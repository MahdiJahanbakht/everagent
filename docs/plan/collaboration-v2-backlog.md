# Collaboration policy v2 — implementation backlog

Status: **ready for hand-off** (2026-12-12).
Source: map [Nabat collaboration policy v2](https://github.com/MahdiJahanbakht/everagent/issues/50); sequenced by
[How do the settled v2 decisions sequence into an implementation backlog?](https://github.com/MahdiJahanbakht/everagent/issues/65).

This document is the canonical backlog. It is not a spec: every behavioural question is
already answered in the decision ticket named on each slice. A slice that discovers an
unsettled policy question **stops and files a fresh map ticket**; it never decides it in code.

Nineteen slices. Four of them are the Persian literal sweep, which runs last on purpose.

---

## 1. Ground rules

### 1.1 The slice contract (backward compatibility)

Every slice must be deployable **alone**, onto the live vault, mid-sprint, without a
coordinated window. Concretely:

1. **Ships alone.** After its deploy the system is fully functional; no slice requires the
   next one to be safe. The only exception is a declared co-landing pair (§1.2).
2. **Config: absent means default, invalid means refuse.** Any key a slice introduces is
   optional; when absent the code uses the documented default, which is today's behaviour.
   When present and invalid, startup and `task config check` fail closed.
3. **Old state is read, never rewritten.** Drafts, reviews, peer requests, carry proposals and
   snapshots written before the deploy keep working. New fields are optional on read. Nothing
   re-renders or migrates a historical artifact.
4. **No mandatory vault migration.** `task templates verify --strict` must pass against the
   live vault, which contains runtime records this repo does not mirror.
5. **In-flight records keep their rules.** A behaviour change applies to records created after
   the deploy, except where its decision explicitly says otherwise (a broadcast, for instance,
   takes effect on the next post).
6. **New commands stay behind the feature switch.** `off` / `dry_run` / `live` keeps working for
   any command a slice adds or re-aims; the slice's checklist step says when to flip it.
7. **Forward only.** No backfill, no rewriting history — this is explicit in
   [How far does Persian reach: errors, templates, commits?](https://github.com/MahdiJahanbakht/everagent/issues/62)
   and [What reaches town-square, and how fast?](https://github.com/MahdiJahanbakht/everagent/issues/59).

### 1.2 Co-landing pairs

Two pairs may not ship apart; each is **one deploy step with two commits**:

- **S1 + S2** — the config schema must exist before cron reconciliation reads it.
- **S7 + S8** — a decline that cannot be contested is a half-implemented policy.

### 1.3 The proof standard

Every slice ends green on all three layers, or it is not done:

- **Unit/integration:** `run_offline_gate.sh` → `0 failed`. The suite is 857 `test_` methods
  across 41 `tasklib` modules plus `sprint-lifecycle`, sharded by module.
- **Structure:** the three meta-tests in `tests/test_manifest.py` are the cheap, non-negotiable
  gate — a new code must be in `manifest.json`, reachable from a test, and its command
  documented in the owning `SKILL.md`. `verify.sh --self-test` plus `single_writer_scan` must
  stay green.
- **Live:** `docker compose exec -T nabat-scrum-agent /app/verify.sh` → `0 failed`, which
  includes the git section (vault `HEAD == origin/main`, clean worktree, hermes-owned creds).

### 1.4 Execution and deploy mechanics

- One branch per slice, `slice/<n>-<slug>`, one PR, squash-merged to `main`.
- Deploy sync after every merge, per `docs/agents/deployment-sync.md`: push, then rebuild and
  recreate **when the slice touched image content** (any of `Dockerfile`, `entrypoint.sh`,
  `verify.sh`, `run_offline_gate.sh`, `config.yaml`, `requirements.txt`, `mattermost_scope.py`,
  `sync_*.py`, `certs/`, `vault/` — that is nearly every slice), then `verify.sh` to `0 failed`.
  Docs-only slices stop at push + gate build.
- Vault commits run as `hermes`. Space recreates at least a minute apart: more than five
  gateway starts in 120 seconds trips the respawn-storm backoff.
- Everything is serial until S13. S14–S17 (the sweep) may run in parallel worktrees: their
  modules are disjoint, but `manifest.json` is shared, so they merge in the fixed order
  S14 → S15 → S16 → S17, rebasing each on the last.

---

## 2. What is being implemented

| # | Decision | Ticket | ADR |
|---|---|---|---|
| D1 | An estimate day is 8h, a capacity day stays 9h | [#58](https://github.com/MahdiJahanbakht/everagent/issues/58) | [0002](../adr/0002-estimate-day-eight-hours.md) |
| D2 | Admin self-approval of own work, marked and digested | [#55](https://github.com/MahdiJahanbakht/everagent/issues/55) | — |
| D3 | The peer half of the self-decision exclusion is repealed | [#63](https://github.com/MahdiJahanbakht/everagent/issues/63) | 0005 (S6) |
| D4 | A decline is final but contestable for one working day | [#56](https://github.com/MahdiJahanbakht/everagent/issues/56) | — |
| D5 | Team totals in town-square, personal rows in leadership, a series beyond retention | [#59](https://github.com/MahdiJahanbakht/everagent/issues/59) | [0003](../adr/0003-two-audiences-for-metrics.md) |
| D6 | A mid-sprint proposal reaches the admin at commit, any hour | [#61](https://github.com/MahdiJahanbakht/everagent/issues/61) | — |
| D7 | Every admin decision reaches the developer as a private DM | [#64](https://github.com/MahdiJahanbakht/everagent/issues/64) | — |
| D8 | `config.yaml` owns every knob, including crons | [#60](https://github.com/MahdiJahanbakht/everagent/issues/60) | — |
| D9 | Reader-typed errors, Persian person-facing copy, Persian commits | [#62](https://github.com/MahdiJahanbakht/everagent/issues/62) | 0004 (S3) |

Research that feeds these (no slice of its own): [#52](https://github.com/MahdiJahanbakht/everagent/issues/52)
hardcoded knobs, [#53](https://github.com/MahdiJahanbakht/everagent/issues/53) mid-sprint wait,
[#51](https://github.com/MahdiJahanbakht/everagent/issues/51) English surfaces,
[#54](https://github.com/MahdiJahanbakht/everagent/issues/54) close artifacts.

Out of scope, and absent from this document on purpose: sprint-close cleanup
([#57](https://github.com/MahdiJahanbakht/everagent/issues/57)), ceremonies and sprint length,
multi-team mapping, the growth ladder's contents, replacing Jira/GitLab/Mattermost, metrics
semantics beyond D2's boundary, rewriting history, model/provider changes. See the map's
*Out of scope* section.

### 2.1 Decision × slice

| Slice | D1 | D2 | D3 | D4 | D5 | D6 | D7 | D8 | D9 |
|---|---|---|---|---|---|---|---|---|---|
| S0 | | | | | | | | | |
| S1 | | | | | | | | ● | |
| S2 | | | | | | | | ● | |
| S3 | | | | | | | | | ● |
| S4 | | | | | | | | | ● |
| S5 | ● | | | | | | | ● | |
| S6 | | ● | ● | | | | | | |
| S7 | | | | ● | | | | | |
| S8 | | | | ● | | | | | |
| S9 | | | | | | ● | | | |
| S10 | | | | | | ● | | | |
| S11 | | | | | | | ● | | |
| S12 | | | | | ● | | | | |
| S13 | | ● | | | ● | | | | |
| S14 | ● | | | | | | | | ● |
| S15 | | ● | | ● | | | ● | | ● |
| S16 | | | | ● | | ● | | | ● |
| S17 | | | | | ● | | | | ● |
| S18 | | | | | | | | ● | ● |

---

## 3. The slices

### S0 — Bookkeeping: commit what is settled

**Decisions:** none; this is the record layer the rest assumes.
**Surface:** `docs/adr/`, `nabat-scrum-agent/vault/00_Agent_System/GLOSSARY.md`.

Commit ADR 0002 (already on `main`), ADR 0003 and the two dirty GLOSSARY entries (*Sprint
calendar*, *Team off day*), then add the three terms ADR 0002 promised and never landed:
*Estimate day*, *Capacity day*, *Half day* — the last naming the leave collision explicitly.
Add ADR 0005's header only if S6 is being started in the same breath; otherwise S6 owns it.

**Proof:** the glossary is checked by `verify.sh`'s posture section; `run_offline_gate.sh`
must stay green (`tests/test_cutover_docs.py` reads these vault files).
**Compat:** documentation only; no runtime path changes.
**Deploy:** vault content changed → hermes commit and push, mirror back into
`nabat-scrum-agent/vault/`, recreate, `verify.sh` 0 failed.

### S1 — Config: one schema, one reader, a `nabat:` zone

**Decisions:** D8 (first half), informed by #52.
**Surface:** new `tasklib/config_schema.py`, `tasklib/configfile.py`, the six call sites
(`capacity.py:240`, `dedup.py:195`, `writer.py:267`, `faults.py:127`, `metrics.py:1381`,
`metrics.py:2234`), the two private readers that must die
(`commands/capacity.py:131` `_timezone`, `tick.py:156` `registry_path`), `config.yaml`,
`cli.py`, `verify.sh`.

Move every entrypoint/tasklib/skill knob into a single `nabat:` subtree — `capacity`,
`dedup`, `metrics`, `faults`, `schedules`, `thresholds`, `sprint`, and the tasklib
read-side of `jira` — while Hermes's own schema (`agent`, `model`, `providers`, `llm`,
`mcp_servers`, `mattermost`, `gateway`, `memory`, `skills`, `git`, `gitlab`, `display`,
`fallback_providers`, `jira.mcp`) stays top-level. One declarative schema drives: startup
validation, a new `task config check` command, a generated reference section in the README,
and the tests. Delete the inert `gateway.mattermost` block and the five
documentation-only keys, or implement them — the decision allows neither to linger.

**Proof:** new `tests/test_config_schema.py` (every key typed, defaulted, documented;
unknown key warns; invalid value fails closed; `${VAR}` only names an env source), the
existing `test_error_codes.InvalidConfigTest` still passes, and
`tests/test_cutover_docs`'s config assertions are updated, not deleted.
**Compat:** the old top-level blocks are still read for one release with a deprecation
warning from `task config check`; no key's default changes value.
**Deploy:** image content (`config.yaml`, `vault/`) → recreate, then run
`task config check` in the container and paste the clean output at the stop point.

### S2 — Config: cron reconcile, one definition *(co-lands with S1)*

**Decisions:** D8 (second half).
**Surface:** `entrypoint.sh:377-417`, `config.yaml` `schedules:`, the five `SKILL.md`
frontmatter cron lines, new `tasklib/commands/cron.py` or a `tasklib/cron.py` helper.

`nabat.schedules` becomes the only cron definition. A new idempotent `task cron reconcile`
lists Hermes jobs and creates, edits in place, or removes the difference — replacing the
four `hermes cron create` calls and their long prompt strings. SKILL frontmatter cron
expressions become pointers (`schedule: config`) so the job's identity exists once. A
schedule change rides a container recreate; there is no live reload.

**Proof:** idempotency tests against a fake `hermes` (create, no-op, edit, remove, and a
failed edit that leaves the old job), plus `tests/test_cutover_docs`'s sweep-pointer test
rewritten to assert `nabat.schedules` is the sole definition. Live check: `hermes cron list`
shows exactly four jobs with the expected crons.
**Compat:** the four jobs keep their names and crons, so the first reconcile is a no-op.
**Deploy:** entrypoint changed → recreate, verify cron list, `verify.sh` 0 failed.

### S3 — Errors: declare the reader on every failure

**Decisions:** D9 (first move), ADR 0004.
**Surface:** `tasklib/errors.py`, the twelve module-local subclasses, `tasklib/envelope.py`,
`manifest.json` (99 codes), `tasklib/commands/*` (201 `envelope` calls), `references/`.

Add a `reader` (`person` | `operator` | `agent`) to the error base class, declared on each
subclass and overridable at a raise site only where one class serves mixed audiences. Carry
it in the envelope as a new field and in `manifest.json` per code. Write ADR 0004: the
taxonomy, the three readers, and the «problem؛ action» voice (the voice itself lands in S4).
Classify the 444 English message literals by class, not one by one.

**Proof:** a structural test that every declared code has a reader; `test_envelope.py`
updated for the new field and its fixed order; `test_manifest.py::test_every_documented_error_code_is_reachable_from_a_test`
still passes (no code is added or removed here).
**Compat:** the envelope gains a field; consumers that read by key are unaffected. No message
text changes in this slice, so operators see identical output.
**Deploy:** image → recreate, `verify.sh` 0 failed.

### S4 — Language: the voice helper and Jalali input

**Decisions:** D9 (foundation for the sweep).
**Surface:** `tasklib/language.py`, `docs/agents/language.md`, the date-taking commands
(intake, carry reply, capacity declaration), `references/`.

Two small foundations every later slice leans on:

1. **The voice.** A helper that composes a person-facing failure in the settled
   «problem؛ action» shape, and a short exemplar set (three or four canonical messages) so
   S5–S13 write final-voice copy instead of English the sweep must revisit.
2. **Jalali input.** `language.parse_date` (the Jalali parser) is reachable from **no
   command** today; the settled rule that people may enter Jalali dates has no code path
   behind it. Wire it into every command that accepts a date, store Gregorian ISO, and show
   the Jalali date in parentheses.

**Proof:** unit tests for the helper's shape (problem, separator, action, no English); a
table-driven test that each date-taking command accepts a Jalali string and stores ISO;
`tests/test_language.py` extended.
**Compat:** ISO input keeps working; Jalali is additive.
**Deploy:** image → recreate, `verify.sh` 0 failed.

### S5 — Estimates: eight-hour day, four-hour half day

**Decisions:** D1, plus D8's pinned-key lifecycle.
**Surface:** `tasklib/intake.py:327` `parse_field`, `commands/peer.py` create/counter `--hours`,
`commands/adhoc.py`, `commands/carry.py` remaining estimates, `commands/draft.py`,
`tasklib/capacity.py` (`HOURS_PER_DAY`, the pin check at `:514`), `99_Templates/task-draft-template.md`
(`hours_per_day: null`), `config.yaml`.

One deterministic parser converts `روز`, `day`, `d`, `نیم‌روز`, `half day`, `quarter day` into
hours at 8h/day, landing on the existing 0.5 step: 8, 4, 2, 12. Add
`nabat.capacity.estimate_hours_per_day: 8`, validated as a positive 0.5 multiple no greater
than `hours_per_day`. Day and half-day are **input units only**: never stored, never
re-rendered, and every `_hours`/`render_hours` formatter stays hours-only. Capacity leave
stays hours off the nine-hour day, and the copy says why a half-day of leave is 4.5h.

**Proof:** table-driven accepted/rejected forms (including a rejection that names the
accepted forms); a structural test that no renderer emits a day unit; `test_capacity_model`'s
`test_hours_per_day_is_fixed_at_nine` still passes while the new key is rejected when > 9;
`test_intake`'s 58 tests stay green.
**Compat:** existing drafts hold hours, so they need no migration; only new entries accept days.
**Deploy:** image → recreate, `verify.sh` 0 failed.

### S6 — Consent: admin self-approval and the peer repeal

**Decisions:** D2 + D3; ADR 0005.
**Surface:** `tasklib/rbac.py:94` `refuse_self_decision`, its call sites in
`commands/review.py` (six), `commands/dedup.py` (one), `commands/peer.py:1838` (three),
the decision records (`commands/review.py:2103` `_decide_record`), `manifest.json`,
six `references/*.md` pages, `SOUL.md:79-80`.

Delete the peer half of the exclusion: an admin, sole or not, decides a peer request they
created or are the target of, and the decision is **marked** `self_decided` with
`conflict_roles`, audited, and digested as one line. The same marker covers review, dedup and
peer decisions. Remove `SELF_DECISION_EXCLUDED` and `ADMIN_DEADLOCK` from the manifest and
every caller; keep faults excluded and carry's assignee self-consent unchanged. Redraw
`SOUL.md` §7 without weakening the privacy sentence the cutover test pins.

**Proof:** replaced tests assert the decision is allowed, marked, and audited
(`test_review_decisions:114,137`, `test_dedup:506,520`, `test_peer_escalation:639,656`);
a test asserts faults still refuse; `test_manifest`'s hardcoded code list drops the two
codes; the digest line has a test.
**Compat:** decisions recorded before the deploy keep their shape; `self_decided` is optional
on read.
**Deploy:** image → recreate, `verify.sh` 0 failed. Stop point: post the marked-decision
example before continuing.

### S7 — Peer decline: catalogue, terminal write, refusal ledger

**Decisions:** D4 (first half).
**Surface:** `tasklib/peer.py:481` `decline_fields`, `commands/peer.py:1444` `decline`,
`commands/task.py:1357` `decline`, `tasklib/metrics.py` (refusal events),
`99_Templates/task-draft-template.md`.

A decline carries a required `reason_code` from a fixed catalogue (the
`DEFAULT_CANCELLATION_REASONS` pattern is the model) plus an optional note. The exact code
lives only in the target's Draft; the creator receives a coarse **band**. A `wrong_ask` band
**blocks** any later override. One refusal ledger per person per sprint covers both peer
requests and manager-assigned tasks, so `task decline` joins the same ledger. No `extend`
move for a decline; one digest line per refusal.

**Proof:** tests that the reason is required, that the creator's payload cannot contain the
exact code, that the wrong_ask band blocks override, that the ledger dedupes across both
decline paths, and that expiry does not invent a reason.
**Compat:** existing declines have no reason; they read as an `unspecified` band and are
never re-rendered.
**Deploy:** one deploy step with S8.

### S8 — Peer decline: the one-day contest path *(co-lands with S7)*

**Decisions:** D4 (second half).
**Surface:** `commands/review.py` (a new `declined` source case; there is none today),
`commands/peer.py`, `manifest.json`, `references/peer.md`, `references/envelopes.md`.

A decline is contestable for one working day by the creator **or any admin**, reopening the
existing escalation as a `declined`-sourced case rather than a second mechanism. `request
uphold` is the manager's other move. No auto-escalation. Expiry tells the developer.

**Proof:** tests for the window boundary (inside opens, after it refuses with a named code),
for both openers, for uphold, and for the case record's source field; the new code is in the
manifest and reached by a test.
**Compat:** no existing state can be a `declined` source, so nothing to migrate.
**Deploy:** same step as S7, then `verify.sh` 0 failed.

### S9 — Mid-sprint: first notice at commit, overload auto-opens

**Decisions:** D6 (first half), informed by #53.
**Surface:** `commands/adhoc.py:68-403` (including the post-write failure path at `:393`),
`commands/review.py:1098` `_adhoc_gate` and `:1255` `open_adhoc`, `tasklib/notify.py`
catalogue, `tasklib/scheduler.py:22` window, `tasklib/identity.py:14`, `commands/peer.py:407`
and `commands/task.py:946` direct-DM sites.

Kill the silent drop: the first notice is a **management-channel post at commit**, any hour,
p95 ≤ 2 minutes, and it is ledgered. Every admin DM happens inside a 07:00–20:00 working-day
window with a ledgered deferral row instead of a dropped message. One batch per proposal.
Overload **auto-opens** the batch instead of returning `OVERLOAD_CONSENT_REQUIRED` after the
task was already created. Route the eight direct `transport.send_dm` sites through
`notify.deliver_dm` so the first message is never unledgered.

**Proof:** tests that a commit at 22:00 posts immediately and defers only the DM; that a
deferred admin DM has a ledger row; that overload produces an open batch, not a failure
after a write; and that no ad-hoc path calls `transport.send_dm` directly.
**Compat:** proposals already open keep their batch; only new commits get the post.
**Deploy:** image → recreate, `verify.sh` 0 failed.

### S10 — Mid-sprint: nudges and the expiry notice

**Decisions:** D6 (second half).
**Surface:** `commands/scheduler.py:195` `_awaiting_consent_reminders`, `tick.py:705`
`expire_reviews`, `commands/review.py:3201` `expire`, `notify.py` catalogue.

Ledgered 09:00 and 17:00 nudges while a proposal waits, and a close-time expiry that tells
the developer plainly: no Jira write, no carry.

**Proof:** tests that each nudge is ledgered once per slot, that expiry sends one message and
never writes to Jira, and that the wording states both facts.
**Compat:** none; new messages only.
**Deploy:** image → recreate, `verify.sh` 0 failed.

### S11 — Review: every decision reaches the developer

**Decisions:** D7.
**Surface:** `commands/review.py` decision paths (accept, send-back, cancel, expiry), the
render functions in `tasklib/review.py`, `notify.py`, `references/task-approval.md`.

Every review decision and the close-time expiry reach the developer as a ledgered private
Persian DM: code-sent, window-bound with a deferred row, truthful about whether the Jira
write happened, send-back naming the next `submit`, expiry saying no write and no carry.
Self-decisions send nothing and rely on S6's digest line.

**Proof:** one test per decision kind asserting the DM exists, is windowed, is ledgered, and
tells the truth about the write; a self-decision sends nothing; a send-back names `submit`.
**Compat:** decisions taken before the deploy send nothing retroactively.
**Deploy:** image → recreate, `verify.sh` 0 failed.

### S12 — Town-square: team totals, no silent fallback

**Decisions:** D5 (first half), ADR 0003.
**Surface:** `tasklib/transports/mattermost.py:240` `resolve_team_channel`, `tick.py:929,981`
`send_team`, `tasklib/metrics.py:2741` `_team_lines`, `commands/review.py:338` report path,
`SOUL.md:82-96`, `tests/test_snapshot.py:312`.

Team totals — attribution-free, floor of three active developers, no vault reference, no
sub-group counts — go to `MM_TEAM_CHANNEL`. Personal metric rows stay in the leadership
digest, unranked and untrended. **Delete** the silent team→management fallback: a missing or
unreachable team channel is a loud, ledgered failure with a retried broadcast and a reported
management fallback, never a quiet substitution. Redraw `SOUL.md` §7 and retire Level 2 team
escalation.

**Proof:** a structural test that no individual figure can reach the team renderer (no
username, no count that names one person); a floor test at two and three active developers;
a test that the fallback is gone (the transport fails loudly instead); the privacy assertions
in `test_cutover_docs` and `test_snapshot:312` updated, not removed.
**Compat:** posts before the deploy stand; no backfill.
**Deploy:** image → recreate, `verify.sh` 0 failed. Stop point: show one team post and one
leadership row.

### S13 — Metrics: the series that outlives retention

**Decisions:** D5 (second half), D2's compensation line.
**Surface:** `tasklib/metrics.py:1402` `prune`, `:2272` `_build_snapshot`, `:2527`
`sprint_metrics`, `daily_section:2858`, `99_Templates/team-metrics-template.md`.

An append-only per-person series, written at close, that survives `prune()` — which today
rewrites each per-user log and would delete the ladder's data. Leadership rows gain
planned/done, committed/delivered hours and merged MRs. The series is enum-only and
deterministic-id per D5; the ladder's contents stay out of scope.

**Proof:** a test that `prune` drops events but not series points, that ids are stable across
re-runs, that no ratio is stored (snapshot counts and sums only), and that the template's new
section is verified by `templates verify --strict`.
**Compat:** existing logs gain the section lazily; no historical recalculation.
**Deploy:** image → recreate, `verify.sh` 0 failed.

### S14 — Persian sweep A: intake, capacity, drafts

**Decisions:** D9, D1's copy.
**Surface:** `commands/capacity.py` (12 Persian / 17 English), `tasklib/capacity.py` (22),
`tasklib/intake.py` (22), `commands/draft.py` (16), `tasklib/model.py` (33),
`99_Templates/task-draft-template.md`, `test_language.py`.

Translate person-facing failures and confirmations into the S4 voice; leave `operator` and
`agent` messages English and framed. No structural change: this is text, tests, and the
literal inventory.

**Proof:** the module's literals are Persian in the person-facing path and English in the
diagnostic path; `test_language` extended; no code changes beyond strings.
**Compat:** none.
**Deploy:** image → recreate, `verify.sh` 0 failed.

### S15 — Persian sweep B: review and decisions

**Decisions:** D9, D7's copy, D4's band wording.
**Surface:** `commands/review.py` (64), `tasklib/review.py` (81), `commands/scheduler.py` (61),
`99_Templates/manager-plan-review-template.md`.

The densest cluster: 200+ literals. Same rule — person-facing Persian, diagnostics English.
The review artifact body and the plan-review template must keep the headings
`template_verify` pins.

**Proof:** gate green; `templates verify --strict` against the live vault; a test that the
review DM and the report agree in language.
**Compat:** none.
**Deploy:** image → recreate, `verify.sh` 0 failed.

### S16 — Persian sweep C: peer, carry, ad-hoc, reminders

**Decisions:** D9, D4/D6 copy.
**Surface:** `tasklib/peer.py` (41), `commands/peer.py` (33), `tasklib/carry.py` (46),
`commands/carry.py` (41), `commands/task.py` (54), `tick.py` (37), `commands/tick.py` (13),
`notify.py`'s 13-kind catalogue text, `99_Templates/carry-over-review-template.md`.

**Proof:** gate green; every catalogue kind renders Persian; the carry and draft bodies keep
their pinned headings.
**Compat:** none.
**Deploy:** image → recreate, `verify.sh` 0 failed.

### S17 — Persian sweep D: metrics, faults, commits, templates

**Decisions:** D9 (including the commit rule), D5's copy.
**Surface:** `tasklib/metrics.py` (28), `commands/metrics.py` (21), `tasklib/faults.py` (27),
`commands/faults.py` (12), `tasklib/writer.py` (14), `tasklib/checkpoint.py:34` (English
commit messages), the five `SKILL.md` commit templates, `99_Templates/team-metrics-template.md`
(0 Persian today), `language.py` (66).

One helper composes every vault commit message in Persian, replacing `checkpoint.message`'s
English events and the agent-composed commit strings in the skill prose. The two imported
`vault/Agents` notes and the live Sprint-4 overview stay the only history exceptions.

**Proof:** a test that every commit path goes through the helper and the message is Persian;
`language.py`'s 25 headings and 60 references untouched; `templates verify --strict` green.
**Compat:** history is not rewritten.
**Deploy:** image → recreate, `verify.sh` 0 failed.

### S18 — Close-out

**Decisions:** D8 and D9 bookkeeping only.
**Surface:** `README.md`, `VERIFICATION.md`, `docs/runbooks/task-management-rollout.md`,
`verify.sh`, `vault/00_Agent_System/backlog.md`, `capabilities.md`.

Regenerate the config reference; update the runbook's command inventory; add the slices'
new sections to `verify.sh`; close or re-status the `backlog.md` items this work touches
(BL-006 is superseded by D9's voice — keep its test green); record the rollout status.

**Proof:** `verify.sh` 0 failed from a clean container; `run_offline_gate.sh` green;
`test_cutover_docs::BacklogTest` still passes.
**Compat:** docs only.
**Deploy:** docs-only → push + gate build; no recreate unless `verify.sh` changed the image.

---

## 4. Sequencing constraints

- **S1 before S2** — the schema must exist before reconcile reads it. One deploy.
- **S1 before S5** — `estimate_hours_per_day` is a schema key.
- **S3 before S4** — the reader is what the voice speaks to. (The helper is additive, so S4
  could technically precede S3; it should not, or the exemplars teach a taxonomy that is
  not there yet.)
- **S4 before S5–S13** — those slices write new copy; if the voice lands later, they write
  English the sweep must revisit.
- **S5 before S9** — ad-hoc and peer hours parsing share the new parser.
- **S6 before S11** — a self-decision sends nothing; the rule must exist before the DM path
  enumerates decisions.
- **S7 before S8** — same deploy step.
- **S9 before S10 before S11** — one proposal's life, in order.
- **S12 before S13** — the renderers and the fallback come before the series.
- **S3 and S4 before S14–S17** — taxonomy before the sweep, voice before the sweep.
- **Everything before S18.**

Parallel: S14–S17 only, in worktrees, merging in order. Nothing else overlaps safely —
`commands/review.py` is touched by S6, S8, S9, S11 and S15; `commands/peer.py` by S5, S6, S7,
S8 and S16.

---

## 5. Hand-off checklist

Execute top to bottom. **Stop after every slice's deploy** and report: what changed, the
`verify.sh` tail, and anything surprising. Do not start the next slice without a go-ahead.

For each slice, in order:

- [ ] Read every decision ticket the slice names, plus its ADR if it has one.
- [ ] Open a `ready-for-agent` issue for this slice only, with this document's slice text
      pasted in, and assign it.
- [ ] Branch `slice/<n>-<slug>`; if a co-landing pair, note the partner.
- [ ] Implement, with the tests the slice names written as you go.
- [ ] `run_offline_gate.sh` → `0 failed`.
- [ ] Update `manifest.json`, the owning `SKILL.md`/references, and any pinned test in the
      same commit — the meta-tests will say so if you forgot.
- [ ] PR, review the diff against the slice contract (§1.1), squash-merge to `main`.
- [ ] Deployment sync (`docs/agents/deployment-sync.md`): push; vault commit as `hermes` and
      mirror back if vault content changed; rebuild and recreate if image content changed;
      `verify.sh` → `0 failed`.
- [ ] **STOP.** Report and wait.

### Slice order

| # | Slice | Co-lands with | Stop-point evidence |
|---|---|---|---|
| S0 | Bookkeeping | — | glossary terms visible in the container |
| S1 | Config schema | S2 | `task config check` clean |
| S2 | Cron reconcile | S1 | four jobs in `hermes cron list` |
| S3 | Reader taxonomy | — | a `person` error and an `agent` error side by side |
| S4 | Voice + Jalali input | — | one Jalali date stored as ISO |
| S5 | Estimate units | — | `1.5 روز` → 12h in a draft |
| S6 | Self-approval + repeal | — | one marked `self_decided` decision |
| S7 | Decline: catalogue | S8 | a banded reason at the creator |
| S8 | Decline: contest | S7 | a reopened `declined` case |
| S9 | First notice | — | a 22:00 commit posts immediately |
| S10 | Nudges + expiry | — | one ledgered nudge, one expiry DM |
| S11 | Decision DMs | — | accept, send-back, cancel each DM the developer |
| S12 | Town-square totals | — | one team post, one leadership row |
| S13 | Per-person series | — | a point survives `prune` |
| S14 | Sweep A | — | no English in the intake flow |
| S15 | Sweep B | — | no English in review |
| S16 | Sweep C | — | no English in peer/carry/reminders |
| S17 | Sweep D | — | Persian commit message, Persian metrics template |
| S18 | Close-out | — | `verify.sh` green from a clean start |

### When a slice is wrong

A slice that finds a settled question genuinely unsettled — a rule that cannot be implemented
as written, or two decisions that contradict — **stops at the boundary**. It posts the
contradiction with file and line evidence, and a fresh map ticket is filed. It does not pick
a policy in code, and it does not widen its slice to cover the gap.

---

## 6. Deliberately not here

- **The sweep's exact literal list.** S3 classifies readers; S14–S17 empty the list module by
  module. A frozen inventory would be stale by S14.
- **The growth ladder's contents and bands** — v2 of v2, explicitly out of scope on the map.
- **Sprint-close cleanup** ([#57](https://github.com/MahdiJahanbakht/everagent/issues/57)) —
  out of scope; S0 records nothing about it.
- **The legacy Kanban path** (BL-005) and **the DM copy-and-tone pass** (BL-006, superseded by
  D9's voice but not retired until S18).
- **Any estimate of calendar effort.** Slices are sessions, not days.

## 7. Change log

- 2026-12-12 — created from map issue 50, ticket 65. Nineteen slices; sweep last; two
  co-landing pairs.
