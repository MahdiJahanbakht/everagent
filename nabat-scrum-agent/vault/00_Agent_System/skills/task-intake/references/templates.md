# Admin template ingestion

An admin in `MM_ADMIN_USERS` may paste the whole-team template
(`99_Templates/sprint-input-template.md`) into a DM. Only an admin may run
`template ingest` or `template reset`; a mapped developer is refused with
`UNAUTHORIZED`, and an unknown sender is refused once. A registered sprint is
used as-is; an unregistered name is accepted as a provisional Draft so seeding
never blocks on registration. A Kanban sprint is refused.

**Chunk by chunk.** Send the paste in the chunks the sender provides, one
`template ingest --chunk` per message, keeping the original order. Each call
appends to the per-sprint buffer at
`01_Sprints/<Sprint>/planning/template-ingest.yaml` and acknowledges it. Nothing
is parsed while `data.status` is `collecting`: no Draft and no task is created
yet. A repeated chunk is acknowledged with `duplicate_chunk: true` and is not
stored twice. A split chunk is simply the next chunk; the helper joins the
buffer in arrival order.

**Completion is explicit.** Parse only when a chunk contains a line `END OF
PLAN`, a `DONE` reply, or the final `## Notes` section. `data.completion_signal`
names which one arrived. Never parse early and never ask the sender to resend a
half-paste that was already acknowledged.

**Fan-out and reports.** On completion the helper parses every `### Task:`
block. For each block with a title and a mapped assignee it creates or adopts
that assignee's Draft and adds the task as `drafting`, `origin:
manager-assigned`, `self_consented: true`, with `assignee_confirmation.state:
pending`. A block with title but missing fields is still created `drafting` for
the known assignee, and that assignee's Draft gets the first missing-field
question. A block with no title, no assignee, or an unknown assignee is reported
in `data.result.errors` and creates no Draft and no task. Complete blocks are
created even when another block is malformed. Relay `data.result.created`,
`already_present`, and `errors` plainly; never invent a task for a reported
block.

**Idempotency.** Re-sending the same template is safe: a block whose normalized
title already exists for the same assignee is reported in `already_present` and
never duplicated. Do not tell the sender to delete or rename a task to force a
re-create.

**Per-assignee confirmation.** The admin seed is not the assignee's agreement.
Every seeded task stays `drafting` until its assignee runs `task confirm`.
Relay `data.result.confirmations` as the DM list: one message per assignee
naming their tasks and asking them to confirm or request a change. Do not say a
seeded task is ready, and do not run `task confirm` yourself.

**No Jira.** Template ingestion writes no Jira issue, key, or sprint link. The
tasks keep `jira.write_status: pending`; only the later writer writes Jira.

**Reset.** `template reset` discards only a `collecting` buffer. An `ingested`
plan is the record and is refused with `TEMPLATE_NOT_COLLECTING`; do not offer
reset as a way to undo tasks that already fanned out.
