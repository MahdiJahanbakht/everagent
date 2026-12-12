# Assignee confirmation of seeded and manager-assigned tasks

A task created by an admin (`origin: manager-assigned`,
`assignee_confirmation.state: pending`) belongs to its assignee, not the admin.
Only the assignee may confirm, request a change, or decline; an admin who is not
the assignee gets `UNAUTHORIZED` with `details.reason: not_the_assignee`, and an
unmapped sender gets the usual one refusal. Before confirmation the assignee
cannot edit the content (`TASK_NOT_EDITABLE`, `details.reason:
assignee_confirmation_pending`): they ask for a change instead.

- `task confirm` validates the content. When every required field is present it
  records `task.assignee_confirmed`, sets `assignee_confirmation.state:
  confirmed`, and checkpoints the vault.
- `task request-change --note "<what should change>"` records the request,
  sets `assignee_confirmation.state: change_requested`, and leaves the task
  `drafting` (reopening it from `ready` if needed). Every request is audited and
  the manager is notified; there is no refinement cap on this path. The manager
  corrects the content, then the assignee confirms.
- `task decline --reason "<why>"` is terminal. It sets
  `assignee_confirmation.state: declined`, cancels the task with the
  `assignee_declined` reason in the audit, notifies the manager privately, and
  writes the refusal to the sprint's one refusal ledger (`planning/refusals.yaml`).
  The same content then cannot come back through either door: `task assign`
  returns `ASSIGNMENT_DECLINED` and a peer `request create` returns
  `REQUEST_DECLINED_BEFORE`.

**Two confirmation outcomes.** A task seeded from an admin template that already
carries `manager_consent: approved` reaches `ready` on confirm and still goes
through the normal review batch. A task created with `task assign`
(`manager_consent: pending`, `self_consented: true`) is approved by the
assignee's confirmation alone: `task confirm` completes the manager's
self-consent (`manager_consent: approved`, `consent_source: self_consent`),
moves it to `approved`, and asks the writer to write immediately when the sprint
is active and has a Jira sprint. If the plan is over capacity without consent
for the current plan version, the task stays approved but gated on
`overload_consent_required`; the developer may `consent overload` or the manager
may reduce hours. Never say a gated task is in Jira or on the board.
