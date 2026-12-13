# Deployment vault commits

The deployment-level commits that write into the vault stay English and are
outside D9's Persian-commit policy:

- the vault auto-scaffold committed by the container entrypoint, and
- the team-mapping syncs committed by the deployment helpers, from the
  Keycloak directory and from the Mattermost team directory.

## Why this is out of scope

D9 is about **team-facing artifact history**: the commits the task skills make
around a sprint — intake, kickoff, lifecycle, the daily report and the nightly
audit. Those carry the five fixed Persian subjects and every producer composes
its message through `language.vault_commit`.

The excluded commits write deployment material: missing scaffold files and
`00_Agent_System/team-mapping.yaml`, an identity file. The vault is admin-only,
and the readers of these entries are operators repairing a deployment, not
developers reading sprint history. They are engineering metadata in the same
sense as code-repo commits, which the language policy already keeps English.

Routing them through the helper would also mean:

- a sixth subject in a vocabulary that is intentionally fixed per sprint
  artifact, and
- a script-reachable helper entry point used only by deployment, so shell and
  deployment Python could compose vault commits without going through a skill.

Neither buys a team reader anything, and both widen the surface the D9 tests
must trust. The structural test therefore allows exactly these producers by
name: an allowlisted producer may keep its English subject, while an unlisted
producer composing a vault commit fails the test.

## Prior requests

- #87: "v2 gaps found in implementation: merged-MR source and deployment vault
  commits" — gap 2, decided as out of scope during triage. The Mattermost
  team-directory sync was found during implementation and is covered by the
  same ruling.
