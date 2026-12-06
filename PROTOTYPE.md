# PROTOTYPE — Vault file contracts and templates (ticket #14)

> **Throwaway.** This branch exists to react to the file contracts before any implementation.
> Nothing here is production code, and nothing should be merged as-is. Delete the branch once
> the decision is captured on the issue.

Ticket: <https://github.com/MahdiJahanbakht/everagent/issues/14>
Map: <https://github.com/MahdiJahanbakht/everagent/issues/2>
Branch: `prototype/14-vault-file-contracts`

## What is here

| Path | What it is |
|---|---|
| `nabat-scrum-agent/vault/99_Templates/task-draft-template.md` | Contract for one developer's sprint draft |
| `nabat-scrum-agent/vault/99_Templates/manager-plan-review-template.md` | Contract for the manager review record |
| `nabat-scrum-agent/vault/99_Templates/carry-over-review-template.md` | Contract for the carry-over record |
| `nabat-scrum-agent/vault/99_Templates/team-metrics-template.md` | Contract for the per-user log, sprint snapshot, and fault ledger |
| `nabat-scrum-agent/vault/99_Templates/dedup-log-template.md` | **Extra** contract for the live dedup log (the ticket named the live file but no template) |
| `nabat-scrum-agent/vault/01_Sprints/Sprint-12/drafts/jane.doe.md` | Sample draft: 4 approved tasks, 1 peer request, full audit |
| `nabat-scrum-agent/vault/01_Sprints/Sprint-12/planning/manager-review.md` | Sample review: accepted, sent-back, and supplemental batches |
| `nabat-scrum-agent/vault/01_Sprints/Sprint-11/planning/carry-over-review.md` | Sample carry-over: two applied reductions, one blocked item, one unmatched issue, imports |
| `nabat-scrum-agent/vault/01_Sprints/Sprint-12/planning/dedup-log.md` | Sample dedup log: three compact entries, one full entry |

The samples are illustrative. They are not registered sprints and do not touch Jira. Hashes
in the samples were computed with the canonical JSON rules in the contracts, so the examples
are internally consistent; a real helper will recompute them on every write.

## Review verdict

Reviewed with the driver on 2026-12-06. All four recommendations were accepted, so the
prototype stands as the reviewed artifact with no structural change:

| Question | Verdict |
|---|---|
| Q1 template model | **Contract-only for all four.** The helper renders every live file; `sprint-input-template.md` remains the only human fill-in. |
| Q2 sent report copy | **Inside `manager-review.md`.** The append-only `report_log` holds the exact text; no separate snapshot files in v1. |
| Q3 extra contracts | **Keep five.** The extra `dedup-log-template.md` stays, and one `team-metrics-template.md` covers the log, snapshot, and ledger. |
| Q4–Q6 validation | **Keep the full model.** Strict schemas, consent-hash recomputation, heading checks, `template_version` migration, the dedup hash chain, and the generated `## Metrics captured` section all stay. |

The branch remains a throwaway asset; the decision is captured on the issue and the map.

## The design in one page

1. **Templates are artifact contracts, not fill-in forms.** The helper renders every live
   file; humans interact through Mattermost. This is deliberately different from
   `99_Templates/sprint-input-template.md`, which is a human input form that intake parses.
2. **YAML frontmatter is canonical; the Markdown body is generated.** This follows the draft
   decision (#5) and extends it to the review and carry records. Generated bodies are
   regenerated on every write; a hand edit is reported and overwritten.
3. **The exact report sent to Mattermost is preserved.** `report_log` is an append-only list
   of `{at, kind, sha256, text}` entries in the frontmatter; the body renders each text block
   verbatim. Amendments are new entries, never edits. The Mattermost `message_id` stays the
   external source of truth.
4. **Consent is a bundle, not a state name.** A batch stores the plan version, the full
   capacity snapshot, its hash, per-task hashes, and the consent block. The validator
   recomputes all of them; a mismatch is `CONSENT_STALE`.
5. **Dedup is a tamper-evident append-only log.** Each entry carries `prev_hash`/`entry_hash`;
   `log_id` is monotonic and never reused. Compact entries still carry the counts and decision.
6. **Metrics are three YAML artifacts under one contract.** The per-user log is canonical and
   append-only by `event_id`; the snapshot is immutable once written; the ledger is
   manager-only and never pruned. The Markdown template documents; it is not copied.
7. **Validation is layered.** Every contract specifies: strict YAML schema and enums, derived
   invariants (derived draft state, planned hours, consent hashes), heading skeleton, append
   rules, cross-file references (`dedup_log_ref`, review batches, carry imports), and
   `template_version` compatibility. A `templates verify --all --strict` command runs this
   offline and in `verify.sh`; no network, no Jira.
8. **"Metrics captured" is explicit per artifact.** Each template and live sample says which
   event families it feeds and which free text never enters the metrics log.

## React to these

### Q1 — Contract vs fill-in

Should all four templates be contracts the helper renders (as here), or should
`task-draft-template.md` be a human seed that an admin can copy for template ingestion?
The recommendation is contract-only: the admin bulk path already goes through
`sprint-input-template.md`, and two human-facing formats would drift.

### Q2 — Where the sent report lives

Today the exact report text lives in `report_log` inside `manager-review.md`, rendered as a
fenced block. The alternative is one snapshot file per batch at
`planning/reports/<review_id>.md`, with the review record linking it. The single-file version
is simpler and keeps the record self-contained; the split version keeps the review file small
but adds an artifact. Recommendation: keep the single file for v1.

### Q3 — The extra dedup template

The ticket lists `planning/dedup-log.md` as a live artifact but no template for it. This branch
adds `dedup-log-template.md` so the log has the same contract, validation, and metrics section
as the others. Keep it, or fold the dedup contract into the draft template and drop this file?

### Q4 — One metrics template or three

`team-metrics-template.md` covers the per-user log, the snapshot, and the fault ledger because
they share one writer and one event catalogue. Split it into three templates? Recommendation:
keep one contract; the three files are one subsystem.

### Q5 — Literal "Metrics captured" in live files

The live samples end with a generated `## Metrics captured` section, matching the ticket's
"for each" wording. The alternative is template-only documentation plus a `metrics_captured`
frontmatter list. Which is less noise for managers reading the record?

### Q6 — Validation weight

The contracts add hash chains (dedup), full consent-hash recomputation, heading checks, and
`template_version` migration. That is deliberately strict because consent and privacy are at
stake. Is any of it too heavy for v1? The cheapest thing to drop is the dedup hash chain; the
consent hashes are not optional.

## Known simplifications

- Only one sample draft (Jane); Mark and Priya exist only in the review and carry samples.
- The metrics sample values are copied from the metrics contract example, not generated from
  these samples.
- No `00_Sprint_Overview.md` / scaffold sample: the ticket's artifact list does not include
  it, and #15 owns the scaffold.
- The samples do not include a `notifications.yaml`, a review edit, or a round-cap
  escalation; the templates specify them.
