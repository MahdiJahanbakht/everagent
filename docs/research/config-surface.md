# Config surface inventory — `nabat-scrum-agent`

Research note for issue #52. Date: 2026-12-09 (Gregorian ISO).
Branch: `research/config-surface`. Scope: `nabat-scrum-agent/` only.

**This is an inventory, not a design.** It records every operational knob that
exists today, its value, the exact line that owns it, the code or agent that
reads it, what changes when it moves, and whether the change needs a restart.

---

## 1. There are four different "config" channels

A knob can live in any of these, and the restart semantics differ per channel.
Every table below names the channel in its **Source** and **`config.yaml`**
columns.

| Channel | Where | Read by | When it takes effect |
|---|---|---|---|
| **A. Rendered Hermes config** | `/app/config.yaml` → rendered at start to `$HERMES_HOME/config.yaml` | Hermes gateway (LLM, gateway, skills, memory, git, MCP, cron) | Container start. Re-render only happens on start (`entrypoint.sh:149-174`). |
| **B. Pristine `config.yaml`** | `/app/config.yaml` | `tasklib` CLI, **on every command invocation** | Immediately — no restart (`capacity.py:213-233`, `configfile.py:62-69`). |
| **C. Environment / `.env`** | `env_file: .env` in `docker-compose.yml:51` | `entrypoint.sh`, Hermes, `tasklib` env readers | Container recreate. `restart` does not re-read `.env`. |
| **D. Python constants / inline literals** | `.py` files | The module that defines them | Code edit + image rebuild + recreate. |

Two consequences worth stating up front:

- `tasklib` reads the **pristine** `/app/config.yaml`, not the rendered copy.
  `capacity.resolve_config_path` tries `Path(vault).parent/config.yaml`
  (`/workspace/config.yaml`, absent) then `/app/config.yaml`
  (`capacity.py:224-233`). So `capacity`, `dedup`, `metrics`, `faults` and
  `sprint.timezone` all resolve from the un-rendered template.
  `sprint.timezone` is the one value that gets `${VAR}` expansion, in
  `commands/capacity.py:155-161`.
- Hermes **does not** consume the `schedules:` or `thresholds:` blocks. Cron is
  registered by `entrypoint.sh`; thresholds are read by the model from the skill
  text.

### Restart legend

- **no** — next tasklib invocation or next sweep sees it.
- **restart** — Hermes must restart (config rendered at start).
- **recreate** — container must be recreated (env/`.env`).
- **rebuild** — image rebuild (code constant).
- **cron re-register** — restart alone does **not** change it; the existing job
  must be deleted first (see §2).

---

## 2. Cron jobs (authoritative in `entrypoint.sh`)

Registration is **create-if-name-absent**: `cron_exists` greps
`hermes cron list` for the literal name (`entrypoint.sh:380-384`). If the job
already exists, the `create` branch is skipped. **Changing the schedule or the
prompt text in `entrypoint.sh` has no effect on an existing job** — the job must
be deleted from the Hermes store (or the container/host store reset) before the
new line is applied.

| Knob | Current value | Source | Reader | Effect of changing it | Reload | In `config.yaml`? |
|---|---|---|---|---|---|---|
| `nightly-audit-and-ping` name + schedule + prompt | `0 20 * * *`; "cross-check active Jira tasks against GitLab activity, at most one polite Mattermost DM per developer, log to `01_Daily_Clarifications.md`" | `entrypoint.sh:386-391` | Hermes cron → skill `nightly-audit-and-ping` | Moves the audit window; prompt text is the only place the "one DM" cap and the log file are stated for this run | cron re-register | doc-only — `schedules.nightly-audit` (`config.yaml:292-295`) is a pointer, not read |
| `daily-management-report` name + schedule + prompt | `0 12 * * *`; "48-hour management report with Mermaid, archive in `02_Daily_Reports/`, commit/push, post to Mattermost" | `entrypoint.sh:392-397` | Hermes cron → skill `daily-management-report` | Moves the report time; also the only trigger for fault detection (§5) | cron re-register | doc-only — `config.yaml:297-300` |
| `sprint-lifecycle-tick` name + schedule + prompt | `5 0 * * *`; "tick helper, announcements, create 14-day rollover sprint, migrate unfinished tasks, commit/push" | `entrypoint.sh:401-406` | Hermes cron → skill `sprint-lifecycle` | Moves the daily lifecycle boundary. The "14-day" is also a Python constant (§7) | cron re-register | doc-only — `config.yaml:302-305` |
| `planner-reminder-sweep` name + schedule + prompt | `0 9,12,17 * * *`; "sweep helper, private DMs inside `preferred_dm_hours`, ledger, retry, never decide or post to team channel" | `entrypoint.sh:410-415` | Hermes cron → skill `task-scheduler` | Adds/removes daily reminder slots. Catalogue logic assumes at least one morning sweep (§8) | cron re-register | doc-only — `config.yaml:310-315` explicitly marks `documentation_only: true`; `tests/test_cutover_docs.py:131` asserts that flag |
| Emergency stop | remove the tick + sweep registrations | `config.yaml:307-309` (comment) | operators | No scheduled lifecycle or reminders | cron re-register | doc-only |
| TZ for all cron | `${SPRINT_TIMEZONE:-Asia/Tehran}` | `docker-compose.yml:52-53` | Container `TZ`, Hermes scheduler | All four schedules fire in the team zone | recreate | `sprint.timezone` (env-backed) `config.yaml:180` |
| Skill-frontmatter schedule copy | `nightly 0 20 * * *`, `daily 0 12 * * *`, `lifecycle 5 0 * * *`, `scheduler 5 0 * * *; 0 9,12,17 * * *` | `vault/00_Agent_System/skills/{nightly-audit-and-ping,daily-management-report,sprint-lifecycle,task-scheduler}/SKILL.md:5` | Documentation for the model | Nothing at runtime; stale copies mislead the model | rebuild | no |

---

## 3. Capacity (`config.yaml → capacity`)

Read by `tasklib/capacity.py`. All values are re-read per command (channel B).

| Knob | Current value | Source | Reader | Effect of changing it | Reload | In `config.yaml`? |
|---|---|---|---|---|---|---|
| `capacity.workdays` | `sat,sun,mon,tue,wed` | `config.yaml:187`; default `capacity.py:31` | `capacity.py:257-258`, `compute_capacity:527`; also `faults.py:309`, and every `sprint_context` (`commands/review.py:161-168`) | Redefines the working week for gross capacity, ceremony days, holidays, reminder roll-forward, and fault evidence | no | yes |
| `capacity.hours_per_day` | `9` — **fixed** | `config.yaml:188`; `HOURS_PER_DAY = 9` at `capacity.py:32` | `capacity.py:260-272` and `:514-519` | **Any value other than 9 raises `INVALID_HOURS_PER_DAY`.** A short day is declared as partial hours off. To change the daily rate you must edit the constant *and* both guards *and* `manifest.json` code text | rebuild | yes (but only `9` is accepted) |
| `capacity.ceremony_days` | `1` | `config.yaml:189`; `capacity.py:33` | `capacity.py:274-280`, `:528-530`, `:550-560` | Reserves whole workdays at the start of the sprint as zero-delivery | no | yes |
| `capacity.task_hours_step` | `0.5` | `config.yaml:190`; `capacity.py:34` | `capacity.py:282-288`, `_round_step:196-199` | Rounding granularity for every reported hour total | no | yes |
| `capacity.utilization_decimals` | `1` | `config.yaml:191`; `capacity.py:35` | `capacity.py:290-296`, `:596-600` | Decimals on `utilization_pct` | no | yes |
| Per-sprint `planning/calendar.yaml` overrides | absent by default | `capacity.py:49`, `311-374` | `capacity.load_calendar` | Per-sprint workdays, ceremony days, and team holidays with partial hours. Holidays are capped at `HOURS_PER_DAY` (`:398-409`) | no | no (vault file) |
| `DEFAULT_TIMEZONE` fallback | `Asia/Tehran` | `capacity.py:36`; also `language.py:26` | `commands/capacity.py:142` | Fallback only when `sprint.timezone`/`SPRINT_TIMEZONE` are absent | rebuild | no |

Note: `hours_per_day` is duplicated in four places — config key, constant, both
guards, and the `manifest.json` error description
(`"capacity.hours_per_day must be the fixed v1 value 9"`).

---

## 4. Deduplication (`config.yaml → dedup`)

Read by `tasklib/dedup.py`. Merged over hard-coded defaults; an absent block
uses the defaults (`dedup.py:122-190`).

| Knob | Current value | Source | Reader | Effect of changing it | Reload | In `config.yaml`? |
|---|---|---|---|---|---|---|
| `dedup.weights.title` | `0.6` | `config.yaml:200`; `dedup.py:70` | `dedup.py:179` → `scores():246-250` | Rebalances the composite score; changes ranking and `likely duplicate` labelling | no | yes |
| `dedup.weights.cause` | `0.3` | `config.yaml:201`; `dedup.py:71` | `dedup.py:180` | Same | no | yes |
| `dedup.weights.assignee` | `0.1` | `config.yaml:202`; `dedup.py:72` | `dedup.py:181` | Same | no | yes |
| `title_threshold` | `0.6` | `config.yaml:203`; `dedup.py:73` | `dedup.py:182`, `evaluate():281-286` | Lower = more candidates shown | no | yes |
| `likely_threshold` | `0.8` | `config.yaml:204`; `dedup.py:74` | `dedup.py:183`, `:289`, `:1111`, `:1148` | Lower = more pairs labelled `likely duplicate` and more cross-developer hard collisions | no | yes |
| `shared_token_min` | `3` | `config.yaml:205`; `dedup.py:75` | `dedup.py:184`, `:278-280` | Same-assignee show rule | no | yes |
| `jira_lookback_days` | `90` | `config.yaml:206`; `dedup.py:76` | `dedup.py:186`, `_build_query:877` | Widens the JQL `updated >=` window | no | yes |
| `jira_max_results` | `50` | `config.yaml:207`; `dedup.py:77` | `dedup.py:187`, `search_corpus:1037` | Candidate sample size; a cap warning fires when Jira total exceeds it (`:1040-1044`) | no | yes |
| `max_candidates` | `3` | `config.yaml:208`; `dedup.py:78` | `dedup.py:188`, `rank_candidates:351-355` | Number of candidates shown per task | no | yes |
| `max_query_tokens` | `5` | `config.yaml:209`; `dedup.py:79` | `dedup.py:189`, `_build_query:869-875` | Width of the Jira text search | no | yes |
| `dedup.stopwords` | 32 EN + 11 FA listed | `config.yaml:210-259`; `dedup.py:52-68` | `dedup.py:140-152` | **Union with the built-in list** (`:146`) — you can add stopwords, never remove one | no | yes |
| `_DONE_STATUS_NAMES` | `done, closed, resolved, cancelled, canceled, rejected, won't do, won't fix` | `dedup.py:81-92` | `_parse_issue:843-845` | Which Jira issues count as closed when ranking | rebuild | no |
| Dedup log path / prefix | `01_Sprints/<Sprint>/planning/dedup-log.md`, `D-`, `GENESIS` | `dedup.py:43-46` | `log_path`, `_format_id` | Storage layout; changing breaks existing chains | rebuild | no |

---

## 5. Metrics (`config.yaml → metrics`)

Read by `tasklib/metrics.py`.

| Knob | Current value | Source | Reader | Effect of changing it | Reload | In `config.yaml`? |
|---|---|---|---|---|---|---|
| `metrics.enabled` | `true` | `config.yaml:265-266` | **No reader found.** No code path reads this key; there is no gate in `metrics.py` or `commands/metrics.py` | Documented as "stops appends/snapshots/proposals/queries" but nothing implements it. Changing it does nothing | — | **documentation-only** |
| `metrics.retention_sprints` | `12` | `config.yaml:267`; `DEFAULT_RETENTION_SPRINTS = 12` at `metrics.py:1377` | `metrics.retention_sprints():1388-1399` → `prune():1410` | How many closed sprints survive `metrics prune`; negative is rejected | no | yes |
| `metrics.snapshot_at_close` | `true` | `config.yaml:268` | **No reader found** | Snapshot at close is unconditional in the tick path (`manifest.json` `metrics snapshot`) | — | **documentation-only** |
| `metrics.sync_before_daily_report` | `true` | `config.yaml:269` | **No reader found.** The daily-report skill is expected to call `metrics sync` by instruction | — | — | **documentation-only** |
| `DAILY_WINDOW_HOURS` | `48` | `metrics.py:53` | daily-report section (`metrics daily`) | Length of the "48h movement" window in the daily section | rebuild | no |
| Event catalogue / envelope | frozen tuple of event names and 12 fields | `metrics.py:83-219`, `55-79` | `validate_event`, `make_event` | Adding an event is a code change, not config | rebuild | no |
| Forbidden payload keys | free-text key blocklist | `metrics.py:303-323` | `validate_payload` | Prevents free text in the log | rebuild | no |

---

## 6. Faults (`config.yaml → faults`)

Read by `tasklib/faults.py`, merged over `DEFAULT_CONFIG`
(`faults.py:74-86`). Detection piggybacks on the 12:00 report; there is no
separate cron.

| Knob | Current value | Source | Reader | Effect of changing it | Reload | In `config.yaml`? |
|---|---|---|---|---|---|---|
| `faults.proposal_hour` | `12` | `config.yaml:275`; `faults.py:75` | **`DEFAULT_CONFIG` only — no `config_int` call.** The actual 12:00 comes from the cron | Changing it does nothing | — | **documentation-only** |
| `faults.decision_working_days` | `2` | `config.yaml:276`; `faults.py:76` | `faults.py:327` | Manager decision deadline on a proposal | no | yes |
| `faults.reproposal_cooldown_sprints` | `2` | `config.yaml:277`; `faults.py:77` | `faults.py:1226` | Sprints after a dismissal before re-proposing | no | yes |
| `types.commitment_pattern.min_consecutive_sprints` | `2` | `config.yaml:280`; `faults.py:79` | `faults.py:497-501` | Evidence bar for missed commitments | no | yes |
| `types.responsiveness_pattern.min_sprints` | `2` | `config.yaml:282`; `faults.py:80` | `faults.py:584-585` | Evidence bar for unanswered required DMs | no | yes |
| `types.peer_pattern.min_expired` | `2` | `config.yaml:284`; `faults.py:81` | `faults.py:621-622` | Expired peer requests required | no | yes |
| `types.peer_pattern.min_sprints` | `2` | `config.yaml:285`; `faults.py:81` | `faults.py:621-622` | Sprints the expiries must span | no | yes |
| `severity.medium_at_consecutive_sprints` | `3` | `config.yaml:287`; `faults.py:84` | `faults.py:659-667` | Severity threshold | no | yes |
| `severity.high_at_consecutive_sprints` | `4` | `config.yaml:288`; `faults.py:85` | `faults.py:662-667` | Severity threshold | no | yes |
| Required-DM kinds / escalation kinds | `intake_reminder, carry_open, carry_reply`; `escalation, carry_decision_open, carry_reply` | `faults.py:47-48` | `faults.py` evidence builders | Which reminder kinds can count as a missed obligation | rebuild | no |
| Fault ledger path / retention | `02_Daily_Reports/team-metrics/fault-proposals.yaml`; **never pruned** | `faults.py:42-43` | `load_ledger`, `prune` skips it (`metrics.py:1421`) | Permanent history | rebuild | no |

---

## 7. Anomaly thresholds (`config.yaml → thresholds`)

No Python reader. The nightly skill tells the model to read them
(`nightly-audit-and-ping/SKILL.md:26-28`, `65-67`); the daily report references
`mr_review_wait_hours` (`daily-management-report/SKILL.md:126`).

| Knob | Current value | Source | Reader | Effect of changing it | Reload | In `config.yaml`? |
|---|---|---|---|---|---|---|
| `thresholds.stall_hours` | `24` | `config.yaml:319` | Model, via `nightly-audit-and-ping/SKILL.md:26-28,65` | Changes which In-Progress tasks are called stalled. Also hard-coded a second time as ">24h" at `SKILL.md:69` | no (model re-reads) | yes (skill-read, not code-read) |
| `thresholds.mr_review_wait_hours` | `48` | `config.yaml:320` | Model, via `nightly…/SKILL.md:67`, `daily…/SKILL.md:126` | Which MRs are flagged as waiting | no | yes (skill-read) |
| `thresholds.max_dms_per_cycle` | `1` | `config.yaml:321` | **No reader found**; the rule is restated in prose at `nightly…/SKILL.md:14` | Changing it does not change the prompt's stated cap | — | **documentation-only** |

---

## 8. Sprint lifecycle, feature switch, gates

| Knob | Current value | Source | Reader | Effect of changing it | Reload | In `config.yaml`? |
|---|---|---|---|---|---|---|
| `sprint.registry` | `/workspace/vault/01_Sprints/sprint-registry.yaml` | `config.yaml:179` | **No reader of this key.** `tasklib` hard-codes `01_Sprints/sprint-registry.yaml` (`commands/draft.py:34`, `writer.py:56`, `live.py:144`, `metrics.py:49`). Only `sprint-lifecycle` honours an override, and it is `SPRINT_REGISTRY` (env), not this key: `sprint_state.py:40-43` default, `:945` env | Pointing this key elsewhere has no effect. Moving the file needs `SPRINT_REGISTRY` for the lifecycle CLI **and** code edits for `tasklib` | — | **documentation-only** |
| `sprint.timezone` | `${SPRINT_TIMEZONE}` (default `Asia/Tehran`) | `config.yaml:180` | `commands/capacity.py:131-152` via `_expand_env`; feeds every `sprint_context` and the sweep clock | Moves all local-day math, reminder windows, deadlines | no for tasklib (env change needs recreate) | yes (env-backed) |
| Rollover sprint length | `14` days | `sprint_state.py:48`, used at `:727-731` | `sprint-lifecycle` tick | Length of the auto-created successor sprint | rebuild | no |
| Lifecycle catch-up staleness | `25` hours | `tick.py:52` (`STALE_AFTER`) | `entrypoint.sh:417-428`, `scheduler catch-up` | How old the last tick must be before startup catches up | rebuild | no |
| Scheduler global lock | `01_Sprints/.locks/scheduler` | `tick.py:51` | tick + sweep mutual exclusion | Lock location only | rebuild | no |
| Feature switch file | `01_Sprints/.task-feature.yaml`, modes `off/dry_run/live`, default `off` | `tasklib/manifest.json` `feature_switch`; `feature.py:23-24`, `paths.py:27` | `feature.read/ensure_enabled/guard` on every mutating command | Off/missing = every mutation fails closed. `dry_run` = rehearsal. `live` requires `cutover_sprint_number` (`feature.py:277-295`) | **no** — read per command | no (vault, gitignored: `vault/.gitignore:6-8`) |
| Current effective mode | **`off`** (file absent in this checkout) | `vault/01_Sprints/.task-feature.yaml` (absent) | `feature.read` | New flow cannot write until an admin sets a mode | no | no |
| Cutover sprint | none (only meaningful in `live`) | switch file `cutover_sprint_number` | `feature.guard:176-188` | Which sprint the new flow owns | no | no |
| Refinement round cap | `3` | `review.py:30` (`MAX_REFINEMENT_ROUNDS`), alias `MAX_REVIEW_ROUNDS` `:32` | `commands/review.py:494-503, 1045-1046, 1093, 2668-2692` | 4th send-back becomes an escalation (`REFINEMENT_CAP_REACHED`) | rebuild | no |
| Intake question expiry | `24` hours | `intake.py:34` (`EXPIRY_HOURS`), `_expires:118-123` | `commands/pending`, `commands/scheduler:153-163` | How long an open question waits before a re-ask reminder | rebuild | no |
| Intake attempt cap | `2` failed attempts → park | `intake.py:35` (`MAX_ATTEMPTS`) | `commands/pending.answer` | When a task is parked | rebuild | no |
| Task title / name limits | 255 / 120 chars | `model.py:27-28` | `intake.missing_fields`, `model` validators | Validation limits | rebuild | no |
| Ad-hoc open window | sprint day 1 23:59:59 | `manifest.json` `ADHOC_NOT_OPEN`; `peer.phase_for:393-394` | `commands/adhoc` | After day 1, only manager-assigned work | rebuild | no |

---

## 9. DM windows and reminder cadence

| Knob | Current value | Source | Reader | Effect of changing it | Reload | In `config.yaml`? |
|---|---|---|---|---|---|---|
| Default DM window | `09:00-17:00` | `identity.py:16`; `scheduler.py:22` | `identity.dm_hours`, `scheduler.preferred_window` | Fallback when a person has no `preferred_dm_hours` | rebuild | no |
| Per-person `preferred_dm_hours` | `09:00-17:00` for all four developers | `team-mapping.yaml:17,21,25,29` | `scheduler.preferred_window_for`, `identity.dm_hours`, nightly skill | The window a reminder/DM may be delivered in; preserved across syncs | no | no (vault) |
| `MM_DEFAULT_DM_HOURS` | `09:00-17:00` | `.env.example:56`; `sync_mattermost_team.py:179` | Mattermost team sync | Value written into `team-mapping.yaml` for new people | recreate (then sync at start) | no (env) |
| `KEYCLOAK_DEFAULT_DM_HOURS` | `09:00-17:00` | `.env.example:68`; `sync_keycloak_team.py:206` | Keycloak sync | Same, for the optional Keycloak path | recreate | no (env) |
| Sweep slots | `09:00, 12:00, 17:00` | `entrypoint.sh:411` | Hermes cron | Delivery opportunities per day | cron re-register | doc-only (`config.yaml:312`) |
| Intake reminder days | 09:00 on **T-2, T-1, day 1** (working-day offsets) | `scheduler.py:23, 79-85`; `commands/scheduler.py:104-140` | sweep | Reminder cadence before sprint start | rebuild | no |
| Awaiting-consent nudges | `00:05` and `09:00` while a batch is open; 00:05 is the only out-of-window DM | `scheduler.py:25-26`; `commands/scheduler.py:208-211, 195-244` | sweep | Admin nudge cadence and allowed quiet-hours exception | rebuild | no |
| Day-2 escalation | 09:00 on the first working day after start | `commands/scheduler.py:278-299` | sweep | When admins are escalated | rebuild | no |
| Provisional-sprint nudge max age | `7` days | `commands/scheduler.py:39` (`PROVISIONAL_MAX_AGE`) | sweep | How long a Draft on an unregistered sprint keeps nudging | rebuild | no |
| Generic deadline end-of-day | `23:59:59` local | `scheduler.py:27`, `:99-100` | every reminder deadline | When a reminder is considered missed | rebuild | no |
| Peer request deadline | close of the **next working day's** window | `peer.py:355-371` | `commands/peer.create` | How long a target has to accept | rebuild | no |
| Peer counter reply deadline | close of the next working day's window | `peer.py:374-390` | `commands/peer.counter` | Creator's reply window | rebuild | no |
| Peer extension | +1 working day, once | `peer.py:641-661`; `commands/peer.py:2197-2285` | admin `request extend` | Single extension size | rebuild | no |
| Carry open / reply / decision times | open 09:00 (2nd-to-last working day), reply deadline **17:00** (last working day), decision 09:00, close tick 00:05 | `carry.py:31-34`; `schedule_from_context:264-...` | carry flow | The whole carry-over calendar | rebuild | no |
| Carry grace window | `2` working days into the successor sprint | `carry.py:49` (`GRACE_WORKING_DAYS`), `grace_deadline:1326-1345` | `carry import` | How long late carry replies are accepted | rebuild | no |
| Primary report timing | send immediately inside **08:00–19:00**, else 09:00 next day, else T-1 **12:00** fallback | `review.py:85-88, 308-340` | `review open` | When the manager report is posted | rebuild | no |
| Reminder catalogue | 13 kinds (`intake_reminder` … `adhoc_consent`), each fixing flow, due moment, audience | `notify.py:42-108` | sweep, `deliver_dm` | Adding a kind is code; the sweep refuses unknown kinds (`notify.py:480-485`) | rebuild | no |
| Sending-stale recovery | `10` minutes | `notify.py:34` (`SENDING_STALE_AFTER`) | sweep claim/adopt | How quickly a crashed send may be re-adopted by `ref` | rebuild | no |
| Reply ref prefix | `nabat-reminder/` | `notify.py:35` | sweep + `find_dm_post` | Crash-recovery search key | rebuild | no |

---

## 10. Retention

| Knob | Current value | Source | Reader | Effect of changing it | Reload | In `config.yaml`? |
|---|---|---|---|---|---|---|
| Metrics event retention | current + last `12` closed sprints | `config.yaml:267`; `metrics.py:1377` | `metrics.prune` | Older events drop from per-user logs; snapshots and the fault ledger are never pruned (`metrics.py:1370-1375`, `1421`) | no | yes |
| Snapshots | permanent | `metrics.py:51` (`metrics-snapshot.yaml`) | close tick | Immutable sprint history | rebuild | no |
| Fault ledger | permanent, append-only history | `faults.py:42-43` | faults commands | Never pruned by design | rebuild | no |
| Notification ledger | per sprint, permanent | `notify.py:32` | sweep | Audit of every send attempt | rebuild | no |
| Dedup log | per sprint, append-only hash chain | `dedup.py:43-47` | dedup commands | Tamper-evident history | rebuild | no |
| Drafts / reports | runtime state, gitignored | `vault/.gitignore:11-16` | all commands | — | no | no |

---

## 11. Timeouts and staleness (all Python constants)

| Knob | Current value | Source | Reader | Effect of changing it | Reload | In `config.yaml`? |
|---|---|---|---|---|---|---|
| Jira transport timeout | `20.0` s | `transports/jira.py:101` | every Jira call | Slow-Jira failure mode | rebuild | no |
| Mattermost transport timeout | `20.0` s | `transports/mattermost.py:70` | every MM call | Slow-MM failure mode | rebuild | no |
| Lock timeout | `10` s | `tasklib/manifest.json` `lock.timeout_seconds` | `locking.default_timeout:48-55` | How long a writer waits before `LOCK_TIMEOUT` | rebuild | no |
| Lock timeout override | unset | `TASK_LOCK_TIMEOUT` env, `locking.py:48-55` | `locking.default_timeout` | Same, per environment | recreate | no (env) |
| Checkpoint git timeout | `20` s | `checkpoint.py:31` (`_GIT_TIMEOUT`) | checkpoint commits | A hung git push cannot block the conversation | rebuild | no |
| Stale Jira write | `600` s | `writer.py:54` (`STALE_WRITING_SECONDS`) | `writer` stuck detection | When an in-flight write is considered abandoned | rebuild | no |
| Consecutive failures → stuck | `3` | `writer.py:75` (`STUCK_AFTER`) | `writer` failure state | When a task is marked `write_stuck` | rebuild | no |
| Permission-failure cooldown | `86400` s (24 h) | `writer.py:76` | writer | How long a permission error suppresses retries | rebuild | no |
| Jira write retries | `1` | `writer.py:104` default; every caller passes `retries=1` | writer | One in-run retry for transient/unknown classes | rebuild | no |
| Jira search page size | `50` | `writer.py:55` (`SEARCH_LIMIT`) | marker adoption / preflight | Page size only | rebuild | no |
| Jira description limit | `30 000` chars | `writer.py:53` (`DESCRIPTION_LIMIT`) | write validation | Max managed description | rebuild | no |
| Hermes healthcheck | 30 s interval, 10 s timeout, 3 retries, 15 s start | `docker-compose.yml:68-73` | Docker | Restart behaviour | recreate | no |
| Log rotation | `20m×3` (jira-mcp), `50m×3` (agent) | `docker-compose.yml:36-37, 77-78` | Docker | Disk use | recreate | no |
| Identity-sync retries at start | `3` attempts, 2 s apart | `entrypoint.sh:357-372` | startup | Tolerates a slow Mattermost | restart | no |
| Mattermost API timeout (scope resolve) | `10` s | `entrypoint.sh:225` | startup scope resolution | Startup fail-closed timing | restart | no |

---

## 12. Channels, scope, identity, admin

| Knob | Current value | Source | Reader | Effect of changing it | Reload | In `config.yaml`? |
|---|---|---|---|---|---|---|
| Team name | `MM_TEAM_NAME` | `.env.example:43` | `entrypoint.sh:201-346`, scope guard | Which Mattermost team the bot is confined to | recreate | no (env) |
| Team channel | `MM_TEAM_CHANNEL` | `.env.example:44` | `entrypoint.sh:242-256`; `config.yaml:106-108` `listen_channels` | Home channel the bot joins/listens to | recreate | yes, as `${MM_TEAM_CHANNEL}` in `listen_channels` |
| Management channel | `MM_MANAGEMENT_CHANNEL` | `.env.example:45` | `entrypoint.sh:276-277`; `config.yaml:107-108` | Where review reports and admin notices go; free-response channel | recreate | yes (as a placeholder) |
| `mattermost.require_mention` | `true` | `config.yaml:89` | Hermes gateway | Whether channel messages need `@bot` | restart | yes |
| `listen_dms` | `true` | `config.yaml:109` | Hermes gateway | Whether the bot accepts DMs | restart | yes |
| `outbound_enabled` | `true` | `config.yaml:110` | Hermes gateway | Channel posts, DMs, threads | restart | yes |
| Fail-closed channel sentinel | `__scope_unresolved__` | `config.yaml:99-100`; `entrypoint.sh:342-343` | Hermes + scope guard | Nothing matches when scope resolution fails | restart | yes |
| DM allowlist | members of the bot's team channels, plus persisted add/remove deltas | `entrypoint.sh:279-306`; `mattermost_scope.py` | scope guard | Who may DM the bot | restart for base; runtime add/remove is live | no |
| Scope state file | `NABAT_SCOPE_STATE_PATH` (`/var/lib/nabat-scope/mattermost_scope.json`) | `entrypoint.sh:290-295`; `Dockerfile:108` | entrypoint + guard | Where runtime allowlist deltas persist | recreate | no (env) |
| `MATTERMOST_ALLOW_ALL_USERS` | `false` (default-deny) | `entrypoint.sh:199`; `Dockerfile:107` | Hermes + guard | Opens DMs to everyone if true | recreate | no |
| `MM_ADMIN_USERS` | list in `.env` | `.env.example:48`; rendered into `config.yaml:118` at `entrypoint.sh:171` | `rbac.admins:57-60`; scope guard commands | **The sole admin authority.** Changing it changes who can decide, enable the feature, and edit the allowlist | recreate (rendered at start) | yes (rendered placeholder) |
| `gateway.mattermost.rbac` lists | admin-only and all-user skill lists | `config.yaml:116-131` | **Nobody.** Marked `documentation_only: true` | Inert; does not grant power | — | **documentation-only** |
| Agent persona path | `/workspace/vault/00_Agent_System/SOUL.md` | `config.yaml:15`; symlinked `entrypoint.sh:175-177` | Hermes | Persona | restart | yes |
| Team mapping path | `/workspace/vault/00_Agent_System/team-mapping.yaml` | `config.yaml:16` | Hermes + tasklib (`identity.py`) | Identity source | restart | yes |
| MCP Jira tool allowlist | 12 read/write/agile tools; everything else excluded | `config.yaml:66-85` | Hermes MCP client | Which Jira tools the model may call | restart | yes |
| Jira project keys | `${JIRA_PROJECT_KEY}` (one) | `config.yaml:171-172` | `dedup.project_key:734-746` (requires exactly one), `writer.load_config:265-300` | Dedup scope and write target; more than one disables dedup clearing | recreate | yes (env placeholder) |
| Jira board id / name / aliases | `${JIRA_BOARD_ID}` empty, `${JIRA_BOARD_NAME}`, `${JIRA_BOARD_ALIASES}` | `config.yaml:173-175`; `.env.example:52-60` | `sprint-lifecycle/jira_board.py:39-64`; `writer.load_config` | Which scrum board lifecycle rollover uses | recreate | yes (env placeholders) |
| Jira service username | `${JIRA_SERVICE_USERNAME}` | `config.yaml:170` | `writer.load_config` | Reporter fallback | recreate | yes |
| `jira.cancel_status` | unset | not in `config.yaml`; `writer.load_config:292` reads it | `tasks cancel` | Preferred cancel transition | no | **no** (read but undocumented key) |

---

## 13. Language and dates

| Knob | Current value | Source | Reader | Effect of changing it | Reload | In `config.yaml`? |
|---|---|---|---|---|---|---|
| Display timezone default | `Asia/Tehran` | `language.py:26` | `language.today_in`, `format_date` | Jalali conversion reference date | rebuild | no |
| Heading strings (Persian) | fixed dict of 30+ headings | `language.py:29-63` | every renderer + contract validator | Changing a heading changes every artifact and its contract together | rebuild | no |
| Persian month names | fixed tuple | `language.py:95-108` | `_jalali_label` | Month label spelling | rebuild | no |
| Date display rule | `2026-12-08 (۱۷ آذر)` — ISO Gregorian + Jalali in parentheses, Persian digits | `language.py:142-192` | renderers | Team-facing date format | rebuild | no |
| Input date parsing | Jalali and Gregorian accepted | `language.parse_date:203-272` | all commands taking dates | How «۱۹ آذر» is resolved | rebuild | no |
| `target_language` | not a knob; Persian is hard-coded | `language.py` docstring; `docs/agents/language.md` | renderers | Switching language is a code change | rebuild | no |

---

## 14. Hermes runtime blocks (channel A — rendered at start)

These are read by Hermes at startup from `$HERMES_HOME/config.yaml`. Changing
them needs a **restart**; changing the template in the image needs a **rebuild**.

| Knob | Current value | Source | Reader | Effect of changing it | Reload | In `config.yaml`? |
|---|---|---|---|---|---|---|
| `model.default` / provider / base_url | `${LITELLM_MODEL}` / `custom` / `${LITELLM_API_BASE}` | `config.yaml:19-22`; rendered `entrypoint.sh:158-174` | Hermes | Primary model. Empty model or base aborts startup (`entrypoint.sh:150-157`) | restart | yes |
| `llm.temperature` | `0.3` | `config.yaml:37` | Hermes | Model randomness | restart | yes |
| `llm.max_tokens` | `15000` | `config.yaml:38` | Hermes | Response ceiling | restart | yes |
| Fallback chain | `qwen-chat`, then `qwen3.8-flash` | `config.yaml:45-53` | Hermes | Failover on rate-limit/overload/connection errors. Names are literal because Hermes does not expand `${VAR}` here | restart | yes |
| `skills.external_dirs` / `directory` | `/workspace/vault/00_Agent_System/skills` | `config.yaml:135-137` | Hermes | Where skills are discovered | restart | yes |
| `skills.write_approval` | `true` | `config.yaml:138` | Hermes | New/edited skills stage for admin MR | restart | yes |
| `memory.write_approval` | `true` | `config.yaml:142` | Hermes | Core-memory mutations need admin OK | restart | yes |
| `memory.core_paths` | SOUL, team-mapping, capabilities | `config.yaml:144-146` | Hermes | Locked paths | restart | yes |
| `memory.operational_paths` | `01_Sprints/`, `02_Daily_Reports/` | `config.yaml:148-149` | Hermes | Unlocked write paths | restart | yes |
| `git.vault_repo/path/token` | `${OBSIDIAN_GIT_REPO_URL}` / `${VAULT_PATH}` / `${OBSIDIAN_GIT_TOKEN}` | `config.yaml:153-155` | Hermes + entrypoint clone | Vault source. Entrypoint clones/pulls at start (`:97-112`) | recreate | yes |
| `git.commit_strategy` | `batch-per-skill` | `config.yaml:156` | **No reader found** (Hermes custom block) | — | — | **documentation-only** |
| `git.conflict_resolution` | `rebase-retry` | `config.yaml:157` | **No reader found** | Actual behaviour is `git pull --rebase` in entrypoint (`:102`) and checkpoint retries | — | **documentation-only** |
| `git.author_name/email` | `Nabat-Scrum-Agent` / fixed address; checkpoints instead use `nabat-intake` | `config.yaml:158-159`; also `entrypoint.sh:43-44`; `checkpoint.py:32` (`_AUTHOR`) | git | Commit authorship. The intake helper deliberately commits as `nabat-intake`, so this is two identities, not one | restart | yes (duplicated in two shell/py places) |
| `gitlab.base_url/token` | `${GITLAB_BASE_URL}` / `${GITLAB_TOKEN}` | `config.yaml:163-164` | Hermes/glab; `entrypoint.sh:56-94` | GitLab auth | recreate | yes |
| `display.busy_input_mode` | `queue` | `config.yaml:327-328` | Hermes | What happens to a DM during a scheduled skill | restart | yes |
| `agent.name` | `nabat-scrum-agent` | `config.yaml:14`; also `metrics.AGENT_NAME:52` | Hermes | Agent identity in logs | restart | yes |
| `mcp_servers.jira` auth/tools | bearer `${JIRA_TOKEN}`, 12 tools | `config.yaml:56-85` | Hermes MCP | Jira access surface | restart | yes |
| Hermes version | `hermes-agent==0.19.0`; `mcp==1.30.0` | `requirements.txt` (`Direct` section) | pip | **Do not bump `mcp` to 2.x** — 0.19 gates HTTP MCP on `streamablehttp_client` | rebuild | no |
| jira-mcp toolset | `TOOLSETS=all` | `docker-compose.yml:20` | jira-mcp container | Exposes agile/sprint tools | recreate | no |
| Python base image | `python:3.11-slim` (Arvan mirror) | `Dockerfile:16` | build | Runtime version | rebuild | no |

---

## 15. Findings that matter for a config decision

1. **Four knobs are documentation-only with no reader at all:**
   `metrics.enabled` (`config.yaml:266`), `metrics.snapshot_at_close` (`:268`),
   `metrics.sync_before_daily_report` (`:269`), `thresholds.max_dms_per_cycle`
   (`:321`), `faults.proposal_hour` (`:275`). Each describes behaviour the
   operator would reasonably expect to control, and changing it silently does
   nothing.
2. **Three keys claim to configure a location but are overridden by constants:**
   `sprint.registry` (`config.yaml:179` vs hard-coded `01_Sprints/sprint-registry.yaml`),
   `git.commit_strategy`, `git.conflict_resolution`.
3. **`hours_per_day` cannot be changed through config at all.** `9` appears in
   the key, the constant, two guards, and a manifest error string. This is
   intentional v1 design (`config.yaml:184-185`) but it means any "configurable
   capacity" decision must touch code.
4. **Cron is not declarative.** `entrypoint.sh` is authoritative and only
   creates missing jobs; `config.yaml → schedules` is a pointer, explicitly
   `documentation_only: true` for the sweep (`:311`). A config-driven scheduler
   would need to reconcile updates/deletes, not just creates.
5. **Scale is duplicated between config and code.** Dedup, capacity, faults,
   and metrics each carry the same defaults in both `config.yaml` and a
   `DEFAULT_*` structure. They agree today; nothing enforces that they keep
   agreeing.
6. **Two channels for the same value in a few places:** DM windows
   (`identity.DEFAULT_DM_HOURS`, `scheduler.DEFAULT_WINDOW`,
   `MM_DEFAULT_DM_HOURS`, `KEYCLOAK_DEFAULT_DM_HOURS`, per-person mapping) and
   the DM-hours default in three skills.
7. **Several "obvious" knobs are invisible:** `jira.cancel_status` is read but
   absent from `config.yaml`; `TASK_CONFIG` / `CONFIG_PATH` /
   `TASK_LOCK_TIMEOUT` / `TASK_JIRA_FIXTURE` are env-only escape hatches;
   `NABAT_SCOPE_STATE_PATH` controls durable allowlist state.
8. **Reload semantics split cleanly by channel:** tasklib blocks
   (capacity/dedup/metrics/faults/sprint.timezone/feature switch) are live on
   the next command; Hermes blocks need a restart; `.env` needs a recreate;
   Python constants need a rebuild; cron needs an explicit delete +
   re-register.

---

## 16. Complete key list (`config.yaml`) with reader status

| Key | Read by | Status |
|---|---|---|
| `agent.name/persona/team_mapping` | Hermes | live |
| `model.*`, `providers.*`, `llm.*` | Hermes (rendered) | live |
| `fallback_providers` | Hermes | live |
| `mcp_servers.jira` | Hermes | live |
| `mattermost.require_mention`, `allowed_channels` | Hermes / guard | live |
| `gateway.mattermost.*` | Hermes | live |
| `gateway.mattermost.rbac` | nobody | doc-only |
| `skills.*` | Hermes | live |
| `memory.*` | Hermes | live |
| `git.*` | Hermes (partial) | `commit_strategy`/`conflict_resolution` doc-only |
| `gitlab.*` | Hermes / glab | live |
| `jira.*` | `writer`, `dedup`, `jira_board` | live (except `cancel_status` absent) |
| `sprint.registry` | nobody | doc-only |
| `sprint.timezone` | `commands/capacity.py` | live |
| `capacity.*` | `capacity.py` | live (`hours_per_day` fixed) |
| `dedup.*` | `dedup.py` | live |
| `metrics.enabled/snapshot_at_close/sync_before_daily_report` | nobody | doc-only |
| `metrics.retention_sprints` | `metrics.py` | live |
| `faults.*` | `faults.py` | live except `proposal_hour` |
| `schedules.*` | nobody | doc-only (entrypoint authoritative) |
| `thresholds.*` | model via skill text | skill-read (`max_dms_per_cycle` unused) |
| `display.busy_input_mode` | Hermes | live |
