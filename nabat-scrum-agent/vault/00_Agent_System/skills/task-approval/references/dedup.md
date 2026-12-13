# Dedup decisions

1. Read the task with `dedup show`. It returns the developer, title, candidates,
   current status, and the log entries. Do not ask the developer to repeat the
   candidates.
2. Choose:
   - **`new`** — the work is different. On a hard collision this is an explicit
     override: pass `--override` and a rationale. The task records
     `dedup_override: true`; without `--override` the helper refuses.
   - **`update --key <KEY>`** — the same work as an existing issue. The key must
     be in the configured project, not linked to another Draft task, and the
     issue must not be Done or in another sprint; otherwise the helper refuses.
     It records `update_existing` and `dedup_resolution_key`; a later writer
     performs the Jira update, never this skill.
   - **`cancel`** — a duplicate. The task is cancelled with reason `duplicate`
     and nothing is written to Jira.
3. **The first valid decision wins.** A later conflicting decision returns
   `ALREADY_DECIDED` with `details.winner`. Do not retry a different choice and
   do not edit the Draft or the dedup log by hand.
4. Relay the outcome to the developer without blame in a private DM. The
   manager decision is private; never post candidates, rationales, or the
   decision in a team channel.

There is no timeout that resolves to `new`. An unresolved task stays escalated,
is never written, and is not carried over.

An admin who is the task's creator or assignee decides their own dedup question
like any other. The task then carries `self_consented: true` and
`consent_source: self_consent`, a distinct `dedup.self_consented` audit entry is
recorded beside `dedup.decided`, and the daily digest gets one line. No second
admin is required; nothing is decided automatically.
