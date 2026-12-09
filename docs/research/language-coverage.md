# Language coverage audit — which team-facing surfaces still speak English

Ticket: [#51](https://github.com/MahdiJahanbakht/everagent/issues/51)
Branch: `research/language-coverage`
Date: 2026-12-09
Scope: read-only audit of `nabat-scrum-agent/` at `6a9c689` (`main`).

Authority for every judgement below:

- `docs/agents/language.md` (team-facing Persian, agent-facing English).
- `docs/adr/0001-persian-for-team-faces-english-for-agent-files.md`.
- `nabat-scrum-agent/vault/00_Agent_System/SOUL.md` §Communication Guardrails → Language.

This note records findings and classifies them. It does **not** decide policy
and it does not change code. Items marked **open question** are for the policy
owner, not for the implementer.

---

## Verdict in one paragraph

The *prose the agent composes* is already Persian: announcements, review
reports, carry/DM bodies, fault DMs, artifact headings and Jira descriptions all
render in Persian, and the sprint-overview table writer, the report section
renderer and the reminder copy are pinned in Persian. The *prose the
deterministic helpers emit on failure* is still almost entirely English: **563
of 564 `raise` literals in `tasklib`, and 37 of 37 in
`sprint_state.py`, carry no Persian at all**,
and the skills instruct the model to "relay the message" / "relay the `ERROR:`
line verbatim". Three model-authored surfaces still contain an **English
template or English literal reply** (`sprint-kickoff` overview scaffold,
`nightly-audit-and-ping` clarification block, `agent-backlog-groomer` DMs), and
the active sprint overview in the vault already shows the first one's drift.
Vault commit messages are split: the tick commits in Persian, every other
producer commits in English.

---

## How the numbers were measured

Two AST scans over `nabat-scrum-agent/vault/00_Agent_System/skills/tasklib`
(excluding `tests/` and `__pycache__`), plus the same scan over
`sprint-lifecycle/sprint_state.py`:

1. Every `raise <Something>Error(<literal>)` first argument, classified as
   `fa` if it contains a U+0600–U+06FF character, else `en`.
2. Every string constant that looks like a prose sentence, to catch message
   strings that are returned rather than raised.

Hand verification: every line cited below was read in full. Line numbers are at
`6a9c689`.

| Bucket | English raise literals |
|---|---|
| `tasklib/commands/**` (the command layer the skills relay) | 314 |
| `tasklib/*.py` engines (`model`, `intake`, `dedup`, `carry`, `peer`, `capacity`, `plan`, `review`) | 52 |
| Mixed runtime (`tick`, `writer`, `metrics`, `faults`, `feature`, `notify`, `scheduler`, `language`) | 100 |
| Operator/diagnostic (`transports/**`, `configfile`, `manifest`, `locking`, `paths`, `checkpoint`, `rbac`, `envelope`, `cli`, `live`, `template_*`) | 97 |
| **Total** | **563** |

The single `fa` hit is `tasklib/language.py:268`, and it is English prose with a
Persian example in it (`"unrecognised date; use YYYY-MM-DD, 1405/09/17, or ۱۹ آذر"`),
so the honest count of Persian error messages is **zero**.

`sprint-lifecycle/sprint_state.py` adds 36 English `SprintError` literals
(e.g. :76 `f"{field} must be YYYY-MM-DD, got {value!r}"`), and two skills tell the
model to relay that text verbatim (`sprint-lifecycle/SKILL.md:60`,
`check-sprint-status/SKILL.md:51`).

---

## Why the error layer is a team surface, not an operator surface

ADR 0001 says "English error and diagnostic text stays English and is framed by
Persian prose, so an operator still sees exact provider messages." That covers
*provider* text. It does not cover the helper's own prose, and the skill wiring
treats it as speech:

- `task-intake/SKILL.md:135` — "On `ok: false`, relay the message and the next
  action in `details`."
- `sprint-lifecycle/SKILL.md:60` — "relay the `ERROR:` line verbatim".
- `task-scheduler/SKILL.md:18` — "you call one command and relay its [message]".
- `task-approval/references/envelopes.md:1` — a file titled "Envelopes to relay".

The model never sees a machine/person boundary; the same `message` field holds
both `"the Draft changed since you read it; re-read it and retry"`
(`commands/task.py:251`) and `"the manager-review record is unreadable; ask an
operator to repair it"` (`commands/review.py:92`). Both are relayed identically.

The project already knows how to fix this: for the one refusal that mattered,
`task-intake/SKILL.md:49-51` supplies a Persian rewrite ("give one refusal in
this spirit: «شما در نگاشت تیم پیدا نشدید …»") instead of relying on
`commands/draft.py:165`, which is still English. That is a **per-message
workaround**, and it exists for exactly one of ~314 command-layer messages.

---

## Inventory by surface

Each finding: `file:line`, the example string, and a class.

- **policy exception** — English is required or harmless under
  `docs/agents/language.md`.
- **gap** — team-facing text that the policy says is Persian and is not.
- **ambiguous** — the policy does not settle it, or two policy-compliant
  readings disagree.

### 1. DM / channel reply

| # | Where | Example | Class |
|---|---|---|---|
| 1.1 | `vault/00_Agent_System/references/soul-playbook.md:122-132` | `> Hey [name] 👋 Hope the day's going well.` … `> • **MR !89** — Looks like it's been waiting for review for about 2 days.` | **ambiguous**, high risk |
| 1.2 | `vault/00_Agent_System/references/permission-failures.md:15-21` | `> ⚠️ **Partial completion — <skill/action>**` / `> **Not done:** <the denied action …>` | **gap** |
| 1.3 | `skills/agent-backlog-groomer/SKILL.md:155-164` | `📋 **New skill ready for review: <skill-name>**` … `The skill won't be active until the MR is merged` | **gap** |
| 1.4 | `skills/agent-backlog-groomer/SKILL.md:200-204` | `📋 **Nabat-Scrum-Agent Backlog**` + `\| ID \| Title \| Status \| Priority \|` | **gap** |
| 1.5 | `skills/agent-backlog-groomer/SKILL.md:77-83` | `1. **Scope**: "What exactly should this capability do? What should it NOT do?"` | **gap** |
| 1.6 | `skills/agent-backlog-groomer/SKILL.md:50` | `Reply in Mattermost: "✅ ثبت شد: **BL-<NNN>: <title>**. …"` | *already correct* — kept as the counter-example |
| 1.7 | `tasklib/commands/*.py` (314 literals) | `commands/peer.py:174` `f"I can't find {raw!r} in the team mapping"` | **gap** |
| 1.8 | `tasklib/language.py:234,256,268,291,353,357` | `"write the full Jalali year (a two-digit year is ambiguous)"` | **gap** — these *are* the clarifying questions `language.md` promises |
| 1.9 | `tasklib/commands/scheduler.py:783` | `f"برنامه شما برای {sprint} (شروع {start}) هنوز {count} تسک دارد …"` | *already correct* |
| 1.10 | `tasklib/review.py:831-842` → `commands/review.py` report | `flags.append("overload")` → rendered in the «نشانه‌ها» column | **policy exception** (enum tokens) |

**1.1 is the highest-leverage single line in this audit.** `SOUL.md` names this
file as the DM tone reference ("Full role playbooks and the DM example:
`00_Agent_System/references/soul-playbook.md`"), and the whole example is
English. A model told "Persian" but shown an English exemplar has to override
the exemplar on every turn. It is classified ambiguous only because
`language.md` lists `00_Agent_System/**` as English; the same document's
"literal reply in the agent's mouth is Persian" rule points the other way.

### 2. Jira prose

| # | Where | Example | Class |
|---|---|---|---|
| 2.1 | `tasklib/writer.py:418-424` | `"## علت"`, `"## راه‌حل پیشنهادی"`, `"## معیارهای پذیرش"` | *already correct* |
| 2.2 | `tasklib/writer.py:603-604` | `f"{task_id}: ساعت باقی‌مانده {render_hours(old)} -> …؛ تأییدشده توسط {approver} در {at}."` | *already correct* |
| 2.3 | `tasklib/writer.py:973,1066` | `summary=title` (the developer's own title, not templated) | **policy exception** |
| 2.4 | `tasklib/writer.py:716` | `"carry description exceeds the 30,000 character limit"` | **policy exception** (provider/diagnostic limit) |

Jira prose is the cleanest surface in the repo. No action.

### 3. Vault artifact

| # | Where | Example | Class |
|---|---|---|---|
| 3.1 | `vault/01_Sprints/Sprint-4/00_Sprint_Overview.md:3,8,14,17,21,25` | `**Sprint:** #4` / `## Tasks` / `## Carried from sprint-3 (Jira)` / `## Risks & Dependencies` | **gap** — **active sprint**, today is inside its window |
| 3.2 | `skills/sprint-kickoff/SKILL.md:151-172` | `**Goal:** <Sprint Goal>` / `\| Task \| Owner \| State \|` | **gap** — the template that produced 3.1 |
| 3.3 | `skills/nightly-audit-and-ping/SKILL.md:89-102` | `## Audit — YYYY-MM-DD 20:00` / `### Anomalies Detected` / `\| Task \| Developer \| Anomaly Type \| Detail \|` | **gap** — appends English sections to `01_Sprints/<Sprint>/01_Daily_Clarifications.md` |
| 3.4 | `skills/nightly-audit-and-ping/SKILL.md:114` | `- **jane.doe** (replied YYYY-MM-DD HH:MM): "The auth service dependency was down, back now."` | **gap** |
| 3.5 | `vault/01_Sprints/sprint-2/*`, `sprint-3/*` | fully English | **policy exception** — closed-sprint history is audit evidence |
| 3.6 | `tasklib/writer.py:1874-1876` | `"# خطاهای عامل"` | *already correct* |
| 3.7 | `vault/Agents/*.md` (both files, 0 Persian lines) | `# **Agent Harness Engineering**` | **ambiguous** — `language.md` lists `vault/Agents/*.md` as Persian, but these are imported English source notes added 2026-12-05, before the policy; they read as library material, not agent prose |
| 3.8 | `tasklib/language.py:30-62` + `tasklib/writer.py:1680,1707` | artifact headings and `\| # \| کلید \| عنوان \| …` | *already correct* |

3.1 / 3.2 are one defect with a visible symptom. `sprint_state.py` does not
create the overview; `sprint-kickoff` tells the model to write it, and the only
template in the skill is English. `tasklib/language.py:79-95` already maps both
the English and Persian column headers to the same canonical key, so the writer
tolerates either — nothing forces English except the template itself.

### 4. Template

| # | Where | Class |
|---|---|---|
| 4.1 | `vault/99_Templates/sprint-input-template.md` (41 Persian lines), `daily-management-report-template.md` (31) | *already correct* |
| 4.2 | `vault/99_Templates/task-draft-template.md`, `manager-plan-review-template.md`, `dedup-log-template.md`, `carry-over-review-template.md` | **policy exception** — English contract prose, Persian body skeleton (`task-draft-template.md:391-469`, `manager-plan-review-template.md:147-200`) |
| 4.3 | `vault/99_Templates/team-metrics-template.md` (0 Persian lines) | **policy exception** — enum-only, `language.md` names it explicitly |

The template layer is exactly as designed and is the model the rest of the repo
should copy: English contract around a Persian body.

### 5. Report

| # | Where | Example | Class |
|---|---|---|---|
| 5.1 | `vault/99_Templates/daily-management-report-template.md` | Persian headings throughout | *already correct* |
| 5.2 | `skills/daily-management-report/SKILL.md:123` | `Write "None" when there is nothing outstanding.` | **gap**, and it **contradicts** the same template's `… وقتی چیزی نیست «هیچ» بنویسید` (`daily-management-report-template.md:51`) |
| 5.3 | `skills/daily-management-report/SKILL.md:140` | `keep the "No crossed exceptions" line` | **gap** — the deterministic renderer emits `—` instead (`tasklib/metrics.py:2904`), so the two disagree about the empty state |
| 5.4 | `skills/daily-management-report/SKILL.md:176-177` | `- "This is the 3rd consecutive day PROJ-42 has been flagged as stalled"` | **gap** — English exemplar for report prose the policy says is "Persian only" |
| 5.5 | `tasklib/review.py:931-1010` (manager review report) | `# {sprint} برنامه‌ریزی — بازبینی مدیر` | *already correct* |
| 5.6 | `tasklib/metrics.py:2813-2900` (`metrics daily` section pasted into the report) | `## متریک‌های فرایند (مدیریتی)` | *already correct* |
| 5.7 | `skills/daily-management-report/SKILL.md:119` | `- The verbatim error and the likely cause` | **policy exception** for the provider text; **ambiguous** for our own `TaskError` text (see §"Why the error layer…") |

### 6. Error text

| # | Where | Example | Class |
|---|---|---|---|
| 6.1 | `tasklib/transports/mattermost.py` (30), `transports/jira.py` (23), `transports/jira_write.py` (4), `transports/fixture.py` (20) | transport/HTTP failures | **policy exception** — provider/diagnostic text |
| 6.2 | `tasklib/configfile.py`, `manifest.py`, `locking.py`, `paths.py`, `envelope.py`, `entrypoint.py`, `cli.py`, `live.py` | config/CLI/plumbing failures | **policy exception** |
| 6.3 | `tasklib/commands/capacity.py:431` | `'--hours must be greater than 0 and at most 9'` | **gap** — the developer typed the number; the refusal is speech |
| 6.4 | `tasklib/commands/task.py:251` | `"the Draft changed since you read it; re-read it and retry"` | **gap** |
| 6.5 | `tasklib/commands/carry.py:1254` | `'the carry-over review missed its two-working-day grace; no estimate change is allowed'` | **gap** |
| 6.6 | `tasklib/commands/dedup.py:1019` | `'task ids look like <developer>-T<n>, for example jane.doe-T2'` | **gap** — a format hint for the person |
| 6.7 | `sprint-lifecycle/sprint_state.py:76` | `f"{field} must be YYYY-MM-DD, got {value!r}"` | **gap** — relayed verbatim by two skills |
| 6.8 | `tasklib/metrics.py:354-657`, `tasklib/faults.py:172-1204` | `'the metrics payload field {name!r} would carry free text'` | **policy exception** — invariant/ledger diagnostics |

The line between 6.3 and 6.8 is the real audit problem: both are `TaskError`,
both reach `envelope.message`, and nothing marks which one is speech.

---

## Where the model can still drift into English at runtime

Ordered by observed or near-certain risk.

1. **Sprint overview scaffold** — proven, twice over. `sprint-kickoff/SKILL.md:151-172`
   is the only template, and `vault/01_Sprints/Sprint-4/00_Sprint_Overview.md`
   (the live sprint) has English headings today. Closed sprints show the same
   shape.
2. **Nightly-audit clarification block** — `nightly-audit-and-ping/SKILL.md:89-102`
   appends English headings into a human-facing `01_Sprints/**` file on every
   audit cycle. Not yet observed only because no audit entry exists in the repo
   copy.
3. **`agent-backlog-groomer` DMs** — `SKILL.md:155-164` and `:200-204` give the
   model an English block to send; `:77-83` asks grill questions in English.
4. **Relayed helper failures** — every `ok: false` path relays an English
   `message` (§"Why the error layer…"). The model is explicitly told to relay,
   so Persian framing cannot remove the English sentence.
5. **Daily report prose** — `daily-management-report/SKILL.md:123,176-177`
   supplies English literals/examples for a Persian-only artifact, and
   contradicts its own template on the empty state.
6. **Permission-failure report** — `references/permission-failures.md:15-21`
   fully English structure sent to the requester and the management channel,
   while the deterministic note writer (`tasklib/writer.py:1874`) is Persian.
7. **Free-text DM tone** — `references/soul-playbook.md:122-132` (finding 1.1).

Not a drift risk, recorded so nobody "fixes" it: enum columns and tokens that
appear inside Persian artifacts (`overload`, `dedup`, `carried`,
`self_consented`, `In Progress`, `To Do`, `valid`, `reduced`) — `language.md`
forbids translating them.

---

## Anything that contradicts `docs/agents/language.md`

| Policy line | Contradicted by |
|---|---|
| "Vault Git commit messages" are Persian | `tasklib/checkpoint.py:39` → `f"Intake: {developer} {sprint} {event}"` (English); `sprint-kickoff/SKILL.md:183` `Sprint kickoff: <Sprint_Name>`; `nightly-audit-and-ping/SKILL.md:121` `Nightly audit: YYYY-MM-DD`; `daily-management-report/SKILL.md:160` `Daily report: YYYY-MM-DD`; `sprint-lifecycle/SKILL.md:123` `Sprint lifecycle: <action> #<number>`. The tick is the *only* Persian producer (`tasklib/tick.py:1137`, `f"چرخه اسپرینت: تیک {…}"`). |
| "`vault/01_Sprints/**` human-facing bodies" are Persian | `Sprint-4/00_Sprint_Overview.md` (active) is English; `nightly-audit-and-ping/SKILL.md:89-102` will keep adding English |
| "`vault/Agents/*.md` team-visible knowledge notes" are Persian | both files are 100% English (imported pre-policy — likely an intentional reading of "history", but the policy does not say so) |
| "Every Mattermost message: DMs, channel posts, threads, clarification replies" are Persian | `agent-backlog-groomer/SKILL.md:155-164,200-204`; `references/soul-playbook.md:122-132`; `references/permission-failures.md:15-21`; 314 relayed `commands/**` messages |
| "A skill document is English prose, but any literal reply it puts in the agent's mouth is Persian" | `sprint-kickoff/SKILL.md:151-172` writes a literal *artifact*, not a reply, but the rule's spirit (Persian template) is violated; `agent-backlog-groomer` violates the letter |
| "If a term has no settled Persian form, use the Latin term and add a short Persian gloss on first use — never a whole English sentence" | the relayed error layer is whole English sentences |
| "Stage 3 — Speech — Python message bodies module by module: intake, review, carry/peer/faults, scheduler/tick, writer/Jira" | the *engines* and *renderers* listed there were done, but the `commands/**` layer that wraps them was not: 314 of 314 English |
| "A report is Persian only. No English duplicate" | `daily-management-report/SKILL.md:123,176-177` seeds English report text |
| "Structured Jira marker lines … and all frontmatter stay pure ISO" | no contradiction found (markers are ISO, `format_date` only on prose) |

Also worth recording as an **open question**, since it is a policy call, not an
audit result: whether `00_Agent_System/references/*.md` counts as "agent-facing
English" even when it carries an English literal reply. `language.md` says yes
by path and no by content ("a literal reply … is Persian"). Findings 1.1, 1.2,
3.2, 3.3 all sit on that seam.

---

## Smallest enforcement that keeps the surface Persian

Goal: no new translation of agent-facing docs, no message catalogue, no
second-locale machinery (ADR 0001 rejects the catalogue for good reasons).

1. **One test, `tasklib/tests/test_message_language.py`**, modelled on the AST
   scan above: walk the runtime modules, take the first argument of every
   `raise <X>Error(...)` and the `message`/`next`/`detail` values of every
   `envelope.err(...)`, and fail when a string contains a three-word Latin
   sentence and no Persian letter. Allowlist the diagnostic modules
   (`transports/**`, `configfile`, `manifest`, `locking`, `paths`, `checkpoint`,
   `cli`, `live`). That turns 314 command-layer literals into a checklist and
   stops regression the moment one module is translated. It asserts structure
   (script, not wording), which matches the existing rule that tests assert
   codes and enums rather than sentences.
2. **A second, tiny assertion for templates that are written to disk**: any
   fenced `markdown` block inside `SKILL.md` that names a path under
   `01_Sprints/` or `02_Daily_Reports/` must contain at least one Persian
   letter. That is one regex over the skill files and it would have caught 3.2 and
   3.3 before they shipped.
3. **One helper for vault commit subjects** (`language.vault_commit(kind, …)`)
   plus a test that every producer calls it. Today five call sites build the
   string inline, so the Persian/English split is invisible.
4. **Extend the existing `test_language.py` template test** (`tests/test_language.py:191-203`)
   to the report's empty-state and "none" literals, so SKILL.md and the template
   cannot disagree again (findings 5.2, 5.3).

What not to do: do not add an English/Persian pair of docs for
`00_Agent_System/**`, and do not machine-translate the operator diagnostics. The
policy already tells an operator to read the English error — the gap is only
where a person, not an operator, is the reader.

---

## Suggested fix order (no policy change needed)

1. Replace the two skill templates (3.2, 3.3) and the three English DM literals
   (1.3–1.5). Small, mechanical, removes the observed drift.
2. Rewrite `soul-playbook.md:122-132` as the Persian DM example (1.1) — highest
   behavioural leverage per line changed.
3. Unify the permission-failure report structure with `writer.py:1874` (1.2).
4. Fix the daily-report contradictions against its own template (5.2–5.4).
5. Route every vault commit through one Persian helper (§enforcement 3).
6. Translate the command layer in the stage-3 batches the policy already lists,
   guarded by the new test (§enforcement 1).
7. Decide the open question about `references/*.md` literals before touching
   1.1/1.2; the answer changes whether they are gaps or exceptions.
