# Three readers for every failure, and one voice for the person

**Status:** accepted (2026-12-12)

Every failure the helper runtime produces now declares **who it is for**, and
the envelope carries that answer. There are three readers and no silent
default:

- **`person`** — the teammate the agent is talking to. Their input, state,
  permission or timing caused the failure and they can act on it, so the agent
  relays it as its own speech, in Persian, and never quotes the English.
- **`operator`** — the admin who runs the deployment. Plumbing, a provider, an
  invariant guard or stored data has to be repaired by someone with the vault,
  the gateway or `config.yaml`; the exact English text is kept verbatim and
  framed in Persian for the person who saw it.
- **`agent`** — the model itself. The invocation was malformed or an internal
  failure escaped (exit 3 or 4); the text is English and is never repeated to a
  person.

The reader belongs to the **code**, declared once in `manifest.json`, because a
code is the smallest thing the CLI guarantees. `envelope.reader` mirrors
`envelope.code`: a top-level field directly after `code`, `null` on success,
otherwise the reader name. A concrete error class also declares the reader of
the code it owns — `tests/test_readers.py` fails an unmarked class and fails a
class whose declaration disagrees with the manifest, so a new failure cannot
ship without an audience. A raise overrides the reader with `reader=` only
where one code genuinely serves two audiences; in this slice that is
`UNAUTHORIZED` alone (a permission refusal is `person`, an unmapped sender an
admin must add is `operator`, a call that named the wrong sender is `agent`).

The person-facing voice is **«problem؛ action»**: one or two sentences, second
person plural, `<what is wrong>؛ <what to do next>`, the action clause last, a
glossary rendering for every domain term, Latin for ids, numbers, commands and
enum values, and no greeting, emoji or exclamation mark. This decision fixes
the shape; the composing helper and its exemplars land in **S4**, and the
Persian body text of the roughly 330 person-facing literals lands in the sweep
(S14–S17). This slice changes no message text at all: 444 English literals are
classified by the class/code that raises them, not rewritten one by one.

## Considered options

- **Translate all ~600 `raise` literals now** — rejected: it destroys the
  provider's exact diagnostic (an HTTP status, an MCP error body) that an
  operator needs, and ADR 0001 already keeps error and diagnostic text English
  and frames it with Persian prose.
- **Keep every message English and let the model improvise the Persian
  explanation each turn** — rejected: two turns explain the same refusal
  differently, nothing can be tested, and the persona rule has no enforceable
  boundary.
- **Infer the reader from the exit code** — rejected: 96 of 99 codes are exit
  2, which covers `person` and `operator` alike; only exit 3/4 map cleanly to
  `agent`.
- **Infer the reader from the exception class** — rejected: `TaskError` itself
  is raised directly with 44 different codes, and `CapacityError` raises both
  config codes and a developer's declaration code; the class cannot know.
- **Declare the reader only at each raise site** — rejected: 542 raises, no
  single place to review, and a new raise would default to silence.
- **Nest `reader` under `details`** — rejected: `details` is per-command
  payload; tooling and tests must read the audience without knowing the code.
- **A gettext-style catalogue keyed by message** — rejected for the same reason
  as in ADR 0001: about 800 strings exist once each and there is no second
  locale to justify the key indirection.

## Consequences

- The envelope gains one field after `code`; a consumer that reads by key is
  unaffected, and `reader` is `null` on every success and dry run.
- `manifest.json` carries a `readers` vocabulary and one reader per code: 75
  `person`, 21 `operator`, 2 `agent`, and `DRY_RUN` null at this date. A code
  without a reader fails `tests/test_readers.py`; no code was added or removed.
- `test_envelope.py` pins the field order and one envelope of each reader, and
  the validator refuses a failure without a reader and a success with one.
- `UNAUTHORIZED` is the one mixed code; the five overrides live at the raises
  that need them, so the manifest keeps one default per code.
- Operators see identical output: no message string changed in this slice, so
  the only observable difference is the extra envelope field.
- The sweep inherits the taxonomy: a `person` literal becomes Persian in the
  «problem؛ action» voice, while `operator` and `agent` literals stay English
  and are framed. A new code must pick a reader before it can ship.
- S4 adds the voice helper, the four canonical exemplars and the Jalali input
  path; S3 deliberately stops at the declaration and the envelope.

## Appendix: the classification at this date

Classified once, by code, not literal by literal (444 English literals in the
error layer inherit their raise's code):

- **`person` — 75 codes.** Everything a teammate caused and can act on: intake
  and Draft validation, task/request/carry state, review and dedup decisions,
  the ad-hoc window, fault proposals and decisions, permission refusals
  (`UNAUTHORIZED`, `NOT_AUTHORIZED`), sprint naming and capacity snapshots.
- **`operator` — 21 codes.** `FEATURE_DISABLED`, `LOCK_TIMEOUT`,
  `INVALID_WORKWEEK`, `INVALID_HOURS_PER_DAY`, `INVALID_CONFIG`,
  `INVALID_CALENDAR`, `TEMPLATE_OUTDATED`, `TEMPLATE_TOO_NEW`,
  `TEMPLATE_INVALID`, `TEMPLATE_MIGRATION_REQUIRED`, `DEDUP_LOG_CORRUPT`,
  `NOTIFICATION_LEDGER_INVALID`, `CARRY_JIRA_UNAVAILABLE`, `REGISTRY_TICK_FAILED`,
  `JIRA_MIGRATION_FAILED`, `METRICS_INVALID`, `METRICS_LOG_INVALID`,
  `METRICS_WRITE_FAILED`, `METRICS_SYNC_FAILED`, `SNAPSHOT_ALREADY_WRITTEN`,
  `FAULT_LEDGER_INVALID`.
- **`agent` — 2 codes.** `USAGE_ERROR` (exit 4) and `INTERNAL_ERROR` (exit 3).
- **`null` — 1 code.** `DRY_RUN`, the only `ok` code, so a dry run carries no
  reader.
- **mixed — 1 code.** `UNAUTHORIZED`: `person` by default, `operator` for an
  unmapped sender only an admin can add, `agent` for a call that named another
  sender or ran without a gateway session. Five raise sites override it.

