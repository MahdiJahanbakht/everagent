# Language and dates

Status: accepted 2026-12-08. Recorded in
[ADR 0001](../adr/0001-persian-for-team-faces-english-for-agent-files.md).

The team reads and writes Persian. The agent's own machinery is English. One
rule covers almost everything:

> **Team-facing Persian, agent-facing English.**

Nabat speaks Persian to every person and writes team documents in Persian. Its
persona, skills, code, tests and engineering docs stay in English, because they
are read by agents and engineers, not by the team.

## Scope

**Persian:**

- Every Mattermost message: DMs, channel posts, threads, clarification replies.
- `vault/01_Sprints/**` human-facing bodies: sprint overview, drafts, manager
  review, dedup log, carry-over review.
- `vault/02_Daily_Reports/**` report prose and the agent-failure note.
- `99_Templates/` human fill-in forms: `sprint-input-template`,
  `daily-management-report-template`.
- `vault/Agents/*.md` team-visible knowledge notes.
- Jira issue prose the agent writes (summary and description text).
- Vault Git commit messages for sprint artifacts, composed only by
  `tasklib/language.vault_commit`: one fixed Persian subject — دریافت برنامه،
  آغاز اسپرینت، چرخه اسپرینت، گزارش روزانه، ممیزی شبانه — followed by Latin
  ids, dates, sprint names and paths. No task-skill producer and no skill
  template builds the subject itself.

**English:**

- `vault/00_Agent_System/**` — `SOUL.md`, `skills/**`, `backlog.md`,
  `capabilities.md`, `team-mapping.yaml`.
- `99_Templates/` artifact contracts: `task-draft`, `manager-plan-review`,
  `dedup-log`, `carry-over-review`, `team-metrics`.
- `config.yaml`, Python, tests, scripts, `Dockerfile`, `README`, `VERIFICATION`.
- Root `AGENTS.md`, `GLOSSARY.md`, `docs/**`, ADRs, GitHub issues and PRs.
- Code-repo Git commit messages.
- Deployment-level vault commits: the container's vault auto-scaffold and the
  Keycloak and Mattermost team-mapping syncs write operator metadata, not
  sprint artifacts, and stay English. The structural test allowlists those
  three producers by name rather than leaving them unobserved; see
  `.out-of-scope/deployment-vault-commits.md`.

Machine values are never translated, in either direction: YAML/JSON keys, enum
and status values, command names, Jira keys, file paths, URLs and log lines.
File names stay English so paths never break. `02_Daily_Reports/team-metrics/*.yaml`
is enum-only data and is not a translation surface.

## Software jargon

Keep these in their original Latin form, exactly as stored:

- Identifiers: Jira keys (`PROJ-42`), branch names, file paths, environment
  variables, task ids.
- Commands and code: every backticked token, code block, JSON, YAML, CLI
  invocation.
- Enum and status values: `In Progress`, `dry_run`, `valid`, `reduced`.
- Acronyms and protocol terms: API, CI, MR, PR, JSON, HTTP, MFA.
- Product names: Jira, GitLab, Mattermost, Mermaid.

Write established team loanwords in Persian script, not Latin: اسپرینت،
بکلاگ، ریویو، تسک. Do not transliterate an identifier. If a term has no settled
Persian form, use the Latin term and add a short Persian gloss on first use —
never a whole English sentence.

Numbers stay Latin everywhere, including counts, hours and estimates, so they
match Jira, the vault and `config.yaml`. The only exception is the Jalali
parenthetical on a date, which uses Persian digits.

## Speech and skill replies

- Answer in Persian even when the person writes English. Only an explicit
  "answer in English" switches language, and only for that reply.
- A skill document is English prose, but any literal reply it puts in the
  agent's mouth is Persian. Keep command tokens inside that reply Latin:
  «برای تأیید `review accept` را بزنید».
- A report is Persian only. No English duplicate, no parallel translation.

## Templates inside skill documents

Content beats path. A literal message the agent sends, or a template it writes
into the sprint folder or the daily report, is Persian even when the skill
document around it is English. Instructions, rationale, checklists, schemas and
envelopes stay English. `tests/test_language.py` fails a fenced sprint-folder or
daily-report template that contains no Persian, while shell, YAML, Mermaid and
directory-tree blocks stay Latin.

## Composing a failure

Every failure declares its reader (ADR 0004). `tasklib/language.failure(
problem, action, reader=...)` composes one in that reader's voice:

- `person` — Persian, second person plural, `problem؛ action`, action last.
  Use the `_Persian_` rendering from `GLOSSARY.md` for a domain term, keep
  ids, numbers, commands and enum values Latin inside backticks, and write no
  greeting, emoji or exclamation mark. The helper refuses an English sentence.
- `operator` — the exact English diagnostic stays verbatim, followed by a
  Persian clause telling the person that an admin must repair it.
- `agent` — English only. `language.relayable(reader)` is false, so it is never
  repeated to a person.

`language.EXEMPLARS` holds the four canonical `person` messages; later slices
copy their voice instead of writing new English. `OPERATOR_EXEMPLAR` and
`AGENT_EXEMPLAR` pin the two frames.

## Runtime constraint: no invisible Unicode in agent files

Hermes scans context and skill files for prompt injection and treats invisible
Unicode as a finding. A context file (for example `SOUL.md`) that contains
U+200C, the Persian half-space, is **blocked wholesale** and never reaches the
system prompt; a skill edit or install with the same character is rejected by
the skills guard.

Write a normal space instead of a half-space in `SOUL.md` and in every
`SKILL.md`. Message text and generated vault artifacts may keep proper Persian
typography — they are not scanned. `tests/test_language.py` fails if an agent
instruction file reintroduces one.

## Dates

**Storage stays Gregorian ISO.** Frontmatter, the sprint registry, `config.yaml`,
Jira fields and every machine envelope keep `YYYY-MM-DD`. Jalali is a display
and input form, never a stored form.

**Display** keeps the ISO date and adds the Jalali date in parentheses:

- `2026-12-08 (۱۷ آذر)`
- The Jalali year appears only when it differs from today's Jalali year, so a
  cross-Nowruz date stays unambiguous: `2027-04-05 (۱۶ فروردین ۱۴۰۶)`.
- A range gets one parenthetical: `2026-12-08 → 2026-12-19 (۱۷ آذر → ۲۸ آذر)`.
- Clock times stay Latin and outside the parentheses: `09:00`.
- Persian digits appear inside the parentheses only.

**Input** accepts all of these, after normalising Persian (۰–۹) and
Arabic-Indic (٠–٩) digits:

- Gregorian: `2026-12-08`, `2026/12/08`
- Jalali numeric: `۱۴۰۵/۰۹/۱۷` (a first component of 1200–1599 is Jalali)
- Month name: `۱۹ آذر`, `۱۹ آذر ۱۴۰۵`

The deterministic helper (`tasklib/language.py`) parses dates; the model never
does date arithmetic. Two-digit years are rejected with a clarifying question.

A year-less month-name date resolves inside the window the command owns:

- Declared days off resolve inside the sprint window.
- Sprint dates resolve around today, nearest occurrence first, a tie preferring
  the future.
- If two candidates land inside the window, or none do, the helper asks one
  clarifying question instead of guessing.

Structured Jira marker lines (`Nabat-Estimate`, `Nabat-Remaining`,
`Nabat-Reviewed`) and all frontmatter stay pure ISO. Jira prose gets the
parenthetical; the markers do not.

Timestamps in audit, ledger and metrics rows are data and stay ISO
(`2026-12-08T17:44:44+03:30`). The parenthetical belongs to a date a person acts
on — a sprint window, a deadline, a declared day off, a due date.

## Terminology

`GLOSSARY.md` is the authority. Each entry carries its `_Persian_` rendering;
that is the one word the agent uses for the concept in speech and in artifact
headings. Do not invent a second Persian word for a term the glossary already
names.

## History

The rule is forward-only, with two named exceptions. The current sprint overview
is translated once (its seven headings and table header); the two imported
`vault/Agents` notes stay English as pre-policy library material. Existing
reports, closed-sprint drafts, manager-review and carry-over records, consent
records and sprint snapshots stay in English and are never rewritten. Those
files are audit evidence, and the snapshot and consent records are explicitly
immutable.

## Enforcement

- `tasklib/tests/test_language.py` pins the date rules, including a full-year
  round trip, leap years, both digit sets, and ambiguity refusal.
- The build gate fails if this file disappears or `AGENTS.md` stops linking it.
- From the artifact stage, a test requires the human-facing templates to
  contain Persian.
- D9's five structural tests (readers, artifact-template fences, the vault-commit
  helper, the report's empty state and manifest coverage) are reachable from
  `verify.sh --section policy` and the offline gate.
- The person-reader AST walk covers every runtime module, not an allowlist: a
  `person` raise or failure envelope whose literal copy has no Persian fails the
  build.
- Tests assert structure (codes, enums, ids, counts, the expected Persian term),
  not whole English sentences.

## Rollout

The change is staged because the deterministic helpers hold the real speech:

1. **Policy and plumbing** — this document, the glossary renderings, the ADR,
   the `SOUL.md` rule, and `tasklib/language.py` with tests. The persona rule
   flips the agent's own prose; deterministic messages stay English until
   stage 3.
2. **Artifacts** — generated bodies and headings, the two human templates, and
   the heading validators, in one change set.
3. **Speech** — Python message bodies module by module: intake, review,
   carry/peer/faults, scheduler/tick, writer/Jira.
4. **Skill strings** — the literal replies inside `SKILL.md` files.

Until a stage ships, that surface is still English. Do not half-translate one
message.
