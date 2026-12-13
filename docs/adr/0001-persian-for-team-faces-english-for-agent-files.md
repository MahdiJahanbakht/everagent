# Persian for team-facing surfaces, English for the agent's own files

**Status:** accepted (2026-12-08)

The team is Persian-speaking, but every agent message, generated artifact and
Jira description was English. We decided that all team-facing output — speech,
sprint documents, reports and Jira prose — is Persian, while the agent's own
files (persona, skills, code, tests, glossary, engineering docs) stay English,
and stored dates stay Gregorian ISO with a Jalali parenthetical for people.

## Considered options

- **Bilingual output** (Persian plus an English duplicate) — rejected: two
  copies of every report drift, and the team only reads one.
- **A gettext-style message catalog** — rejected: roughly 800 speech strings
  exist once each, so a catalog adds a jump and a key per sentence without a
  second locale to justify it.
- **Jalali as the stored date** — rejected: the sprint registry, Jira fields
  and machine envelopes are Gregorian, and mixed storage invites off-by-one
  conversion bugs.
- **Letting the model convert dates** — rejected: model arithmetic is not
  reproducible; the deterministic helper parses both calendars.
- **Translating the history** — rejected: closed-sprint records, consent
  records and snapshots are audit evidence and some are explicitly immutable.

## Consequences

- The deterministic helpers hold most of the speech, so the work is staged:
  policy and date plumbing, then artifact headings and templates, then Python
  message bodies, then the literal replies inside skills. A surface stays
  English until its stage ships.
- About 800 Python literals and 18 test files become language-aware; the
  heading validators and renderers must change in the same commit.
- `jdatetime` joins `requirements.txt`; a hand-rolled conversion was rejected
  in favour of a maintained library.
- `SOUL.md` is a locked core path, so the persona rule needs the admin-MR gate,
  and every stage carries a deployment-sync cycle.
- English error and diagnostic text stays English and is framed by Persian
  prose, so an operator still sees exact provider messages.
- The vault-commit rule covers sprint artifacts. Deployment commits that write
  vault scaffold or deployment identity — the entrypoint's auto-scaffold and
  the Keycloak and Mattermost team-mapping syncs — stay English as operator
  metadata, and the structural test allowlists those three producers by name
  so the exception is asserted rather than silently missed
  (`.out-of-scope/deployment-vault-commits.md`).
