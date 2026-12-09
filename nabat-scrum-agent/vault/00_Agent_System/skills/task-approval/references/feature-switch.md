# Feature switch

The switch is `01_Sprints/.task-feature.yaml` with `mode: off | dry_run | live`.
It is **fail-closed**: a missing, unreadable, or unknown value reads as `off`,
and every mutating task command then returns `FEATURE_DISABLED` before writing
anything. A fresh deploy is `off` on purpose; that is the inert Stage 0 of the
rollout.

**Two fields, two meanings.** `mode` gates every sprint. `cutover_sprint_number`
names the first sprint number the new task flow owns: a sprint at or above the
cutover belongs to the task flow; below it, the legacy `sprint-kickoff` path
keeps the sprint. The comparison is by the sprint's registry `number`, not its
name. `live` requires a cutover number.

**Ownership decides the Jira write, not only the label.** A sprint below the
cutover is skipped by `tasks write` and by the lifecycle tick with
`below_cutover`, so its approved tasks never reach Jira. That means `live` with
a cutover **above** the active sprint opens intake but leaves that sprint's work
unwritten: tasks can be added and accepted and still not produce an issue. If
the active sprint must work end-to-end, set the cutover to that sprint's number
and record the reason. `dry_run` executes both paths' checks but writes nothing.

**Only this command writes the switch.** Never create or edit
`.task-feature.yaml` by hand, with `echo`, or with a redirect: a hand-written
file skips the actor, reason, and history, and a bare `mode: live` without a
cutover makes the new flow claim every sprint, including completed ones. The
file is runtime-only and uncommitted (D16): it is not restored with
`git checkout`; re-run `feature mode` (or restore a backup) instead. Restarting
a container keeps it because the vault is a volume; a fresh vault clone brings
it back as `off`.

**Relaying a refusal.** When a developer is refused with `FEATURE_DISABLED`,
say the flow is not enabled and nothing was written. If the sender is an admin,
name this exact command and the cutover decision, and ask them to run it or
authorize you to run it. Do not offer shell commands that write the file.
