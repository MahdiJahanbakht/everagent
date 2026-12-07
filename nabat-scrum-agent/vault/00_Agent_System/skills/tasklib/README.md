# tasklib — shared helper runtime

Every task-flow helper is a thin CLI over this package. The model decides
intent and prose; `tasklib` decides truth and writes. Later skill entry points
(`task-intake`, `task-approval`, `task-scheduler`) add commands here, not their
own I/O primitives.

## Run it

```bash
python3 .../skills/tasklib/cli.py feature show --vault /workspace/vault
python3 .../skills/tasklib/cli.py draft init --sprint Sprint-12 --actor jane.doe
python3 .../skills/tasklib/cli.py draft show --sprint Sprint-12 --actor jane.doe
python3 .../skills/tasklib/cli.py draft validate --sprint Sprint-12 --actor jane.doe
python3 -m tasklib feature show            # from the skills directory
```

A skill calls the module and reads the envelope. The default vault is
`--vault`, then `VAULT_PATH`, then the vault this package lives in.

## The Draft

`draft init` creates `01_Sprints/<Sprint>/drafts/<developer>.md` from the
contract in `99_Templates/task-draft-template.md`: canonical YAML frontmatter
plus a generated body. It gates on the feature switch, takes the record lock,
writes atomically, and is idempotent (`--base-revision` is the CAS token). The
caller must be in `00_Agent_System/team-mapping.yaml` or, for another mapped
developer's Draft, an admin in `MM_ADMIN_USERS`.

`draft show` and `draft validate` are lock-free reads. `validate` enforces the
schema, ids, task/request/audit shapes, template version, derived state, planned
hours, consent binding, and the body render; a hand-edited body is a warning
(the next write regenerates it), not canonical data.

## Capacity

`capacity` derives the developer's available hours from the real sprint window:
Saturday–Wednesday by default, 9 hours per working day, the first working day
reserved for ceremony, team holidays from
`01_Sprints/<Sprint>/planning/calendar.yaml`, and personal declarations in the
Draft. The defaults live under `capacity:` in `config.yaml`; an absent block
means the same defaults.

```bash
python3 .../cli.py capacity compute --sprint Sprint-12 --developer jane.doe
python3 .../cli.py capacity declare --sprint Sprint-12 --developer jane.doe --date 2026-12-06 --hours 4.5
python3 .../cli.py capacity remove  --sprint Sprint-12 --developer jane.doe --date 2026-12-06
```

`compute` persists `capacity_hours`, `capacity_status`, `capacity_basis`
(including the full snapshot), `planned_hours`, and `utilization_pct` under the
Draft's record lock and appends `capacity.computed` to the audit. `declare` and
`remove` audit the change and mark the snapshot `stale`; run `compute` again to
refresh it. `draft show` returns a `capacity` view with capacity, planned hours,
utilization, headroom, overload, and status once a snapshot exists.

Warnings are machine codes in the helper result (`zero_capacity`,
`ceremony_exceeds_workdays`, `declared_day_outside_window`,
`declared_day_on_non_working_day`, `duplicate_declaration`,
`team_holiday_on_non_working_day`) with a human message in the envelope.

## The envelope

Exactly one JSON document on stdout, nothing else:

```json
{"ok": true, "code": null, "message": "...", "details": {}, "warnings": [], "data": {}, "dry_run": false}
```

* `code` is `null` on a plain success, a manifest code on a dry run or an error.
* `details` explains a plan or a failure; `data` is the command's payload.
* `warnings` never block a success.
* Logs and tracebacks go to **stderr** only.

Exit codes come from `manifest.json`: `0` success (including `DRY_RUN`), `2` a
handled error, `3` an unexpected exception, `4` a usage error. A command
cannot invent a code or an exit code.

## Feature switch

`01_Sprints/.task-feature.yaml` holds `mode: off | dry_run | live`. Missing,
unreadable, or unknown is **off**: mutations fail closed with
`FEATURE_DISABLED`, and a `dry_run` switch turns every mutation into a
dry run that writes nothing (no file, audit, metric, DM, or Jira call).

The switch is changed only by the admin command:

```bash
python3 .../cli.py feature mode --mode live --actor @admin --reason "stage 2"
```

`MM_ADMIN_USERS` is the sole authority; a change is recorded with its actor,
reason, timestamp, and history inside the switch file.

## Locks and writes

* `tasklib.locking.lock_for(record)` takes an exclusive `fcntl` lock on
  `<record>.lock` with a 10 second timeout (`LOCK_TIMEOUT`). The lock file's
  existence is never the lock, and the kernel releases it on process death.
* `tasklib.atomic.atomic_write_text(path, text)` writes a temp file in the same
  directory, fsyncs it, then `os.replace`s it: readers see a complete old or
  new file.
* One record lock per file. A command that touches two records uses the
  scheduler's global lock, acquired first.

## Add a command

1. Put the logic in a module (`tasklib/<concern>.py`) and the argument wiring in
   a thin entry point.
2. Declare the command, its owning skill, and any new code in `manifest.json`.
3. Add a test under `tasklib/tests/` that drives the CLI as a subprocess against
   a temp vault and asserts the envelope, the exit code, and the files.

## Run the suite

```bash
python3 -m unittest discover -s .../skills/tasklib -p 'test_*.py'
python3 -m unittest discover -s .../skills/sprint-lifecycle -p 'test_*.py'
```

`verify.sh --section tasks` and the Docker build run both.
