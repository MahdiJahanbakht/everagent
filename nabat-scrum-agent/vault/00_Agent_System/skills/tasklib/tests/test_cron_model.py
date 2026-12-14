"""The per-job model pin ``cron reconcile`` applies from the deploy environment.

Hermes' spend guard fails an unpinned cron job closed when the global model
changes, so a model switch in ``.env`` must reach the job store at reconcile
time. These tests drive the module directly with a scripted ``hermes`` binary
and a stub pinner; the real pinner (``cron.jobs.update_job``) only exists inside
the image, so it is injected rather than imported here.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

SKILLS_DIR = Path(__file__).resolve().parents[2]
if str(SKILLS_DIR) not in sys.path:
    sys.path.insert(0, str(SKILLS_DIR))

from tasklib import cron  # noqa: E402

MODEL = "qwen3.8-27b"
OLD_MODEL = "qwen4-35b"
PROVIDER = "custom"
OLD_PROVIDER = "openrouter"

SCHEDULES = [{
    "job": "nightly-audit-and-ping",
    "cron": "0 20 * * *",
    "skill": "nightly-audit-and-ping",
    "prompt": "Run the nightly-audit-and-ping skill.",
}]

FAKE_HERMES = r'''#!/usr/bin/env python3
"""Scripted `hermes cron` surface: enough for create/edit/remove."""
import json
import os
import sys
from pathlib import Path

home = Path(os.environ["HERMES_HOME"])
store = home / "cron" / "jobs.json"
calls = Path(os.environ["FAKE_HERMES_LOG"])

def load():
    if not store.is_file():
        return {"jobs": []}
    return json.loads(store.read_text(encoding="utf-8"))

def save(raw):
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text(json.dumps(raw), encoding="utf-8")

command = sys.argv[1:]
calls.write_text(calls.read_text(encoding="utf-8") + " ".join(command) + "\n"
                 if calls.is_file() else " ".join(command) + "\n", encoding="utf-8")
raw = load()
jobs = raw.setdefault("jobs", [])

if command[:2] == ["cron", "create"]:
    name = command[command.index("--name") + 1]
    expr = command[4]
    prompt = command[5]
    skill = command[command.index("--skill") + 1]
    if not any(job.get("name") == name for job in jobs):
        jobs.append({
            "id": "job%s" % (len(jobs) + 1),
            "name": name,
            "prompt": prompt,
            "skill": skill,
            "skills": [skill],
            "model": None,
            "schedule": {"kind": "cron", "expr": expr, "display": expr},
        })
elif command[:2] == ["cron", "edit"]:
    job_id = command[2]
    for job in jobs:
        if job.get("id") == job_id:
            job["schedule"] = {"kind": "cron", "expr": command[4], "display": command[4]}
            job["prompt"] = command[6]
            job["skill"] = command[command.index("--skill") + 1]
elif command[:2] == ["cron", "remove"]:
    jobs[:] = [job for job in jobs if job.get("id") != command[2]]

save(raw)
'''


class CronModelPinTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.home = self.root / "hermes-home"
        self.calls = self.root / "hermes-calls.log"
        self.hermes = self.root / "hermes"
        self.hermes.write_text(FAKE_HERMES, encoding="utf-8")
        self.hermes.chmod(0o755)
        self.env = {
            **os.environ,
            "HERMES_HOME": str(self.home),
            "FAKE_HERMES_LOG": str(self.calls),
        }

    # ── helpers ────────────────────────────────────────────────────────────
    def store(self) -> dict:
        path = cron.jobs_path(self.home)
        return json.loads(path.read_text(encoding="utf-8"))

    def seed(self, *, model: str | None, provider: str | None = None) -> None:
        path = cron.jobs_path(self.home)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"jobs": [{
            "id": "job1",
            "name": SCHEDULES[0]["job"],
            "prompt": SCHEDULES[0]["prompt"],
            "skill": SCHEDULES[0]["skill"],
            "skills": [SCHEDULES[0]["skill"]],
            "model": model,
            "provider": provider,
            "schedule": {
                "kind": "cron",
                "expr": SCHEDULES[0]["cron"],
                "display": SCHEDULES[0]["cron"],
            },
        }]}), encoding="utf-8")

    def pin_into_store(self, job_id: str, *, model: str, provider: str) -> None:
        raw = self.store()
        for job in raw["jobs"]:
            if job.get("id") == job_id:
                job["model"] = model
                job["provider"] = provider
        cron.jobs_path(self.home).write_text(json.dumps(raw), encoding="utf-8")

    def cli_calls(self) -> list[str]:
        if not self.calls.is_file():
            return []
        return [line for line in self.calls.read_text(encoding="utf-8").splitlines() if line]

    # ── tests ──────────────────────────────────────────────────────────────
    def test_a_new_job_is_created_and_pinned(self) -> None:
        result = cron.reconcile(
            SCHEDULES, home=self.home, hermes=str(self.hermes),
            env=self.env, model=MODEL, provider=PROVIDER,
            pin_job=self.pin_into_store,
        )
        self.assertEqual(result["created"], [SCHEDULES[0]["job"]])
        self.assertEqual(result["pinned"], [SCHEDULES[0]["job"]])
        self.assertEqual(self.store()["jobs"][0]["model"], MODEL)
        self.assertEqual(self.store()["jobs"][0]["provider"], PROVIDER)

    def test_a_model_change_repins_without_a_cli_edit(self) -> None:
        self.seed(model=OLD_MODEL, provider=PROVIDER)
        result = cron.reconcile(
            SCHEDULES, home=self.home, hermes=str(self.hermes),
            env=self.env, model=MODEL, provider=PROVIDER,
            pin_job=self.pin_into_store,
        )
        self.assertEqual(result["updated"], [SCHEDULES[0]["job"]])
        self.assertEqual(result["actions"][0]["fields"], ["model"])
        self.assertEqual(self.cli_calls(), [])
        self.assertEqual(self.store()["jobs"][0]["model"], MODEL)
        self.assertEqual(self.store()["jobs"][0]["provider"], PROVIDER)

    def test_a_pin_that_does_not_stick_aborts_the_reconcile(self) -> None:
        self.seed(model=OLD_MODEL)
        with self.assertRaises(cron.CronError):
            cron.reconcile(
                SCHEDULES, home=self.home, hermes=str(self.hermes),
                env=self.env, model=MODEL, provider=PROVIDER,
                pin_job=lambda job_id, **kwargs: None,
            )
        self.assertEqual(self.store()["jobs"][0]["model"], OLD_MODEL)
        self.assertIsNone(self.store()["jobs"][0]["provider"])

    def test_a_provider_change_repins_without_a_cli_edit(self) -> None:
        self.seed(model=MODEL, provider=OLD_PROVIDER)
        result = cron.reconcile(
            SCHEDULES, home=self.home, hermes=str(self.hermes),
            env=self.env, model=MODEL, provider=PROVIDER,
            pin_job=self.pin_into_store,
        )
        self.assertEqual(result["actions"][0]["fields"], ["provider"])
        self.assertEqual(self.cli_calls(), [])
        self.assertEqual(self.store()["jobs"][0]["provider"], PROVIDER)

    def test_the_provider_is_resolved_when_not_named(self) -> None:
        self.seed(model=MODEL, provider=PROVIDER)
        result = cron.reconcile(
            SCHEDULES, home=self.home, hermes=str(self.hermes),
            env=self.env, model=MODEL, resolve_provider=lambda: PROVIDER,
            pin_job=lambda job_id, **kwargs: self.fail("no pin expected"),
        )
        self.assertEqual(result["provider"], PROVIDER)
        self.assertEqual(result["unchanged"], [SCHEDULES[0]["job"]])

    def test_without_a_model_the_pin_lands_in_drift(self) -> None:
        self.seed(model=MODEL)
        result = cron.reconcile(
            SCHEDULES, home=self.home, hermes=str(self.hermes),
            env=self.env, pin_job=lambda job_id, **kwargs: self.fail("no pin expected"),
        )
        self.assertEqual(result["unchanged"], [SCHEDULES[0]["job"]])
        self.assertEqual(result["pinned"], [])
        self.assertIsNone(result["model"])

    def test_a_dry_run_plans_the_repin_and_writes_nothing(self) -> None:
        self.seed(model=OLD_MODEL, provider=PROVIDER)
        result = cron.reconcile(
            SCHEDULES, home=self.home, hermes=str(self.hermes),
            env=self.env, model=MODEL, provider=PROVIDER, dry_run=True,
            pin_job=lambda job_id, **kwargs: self.fail("dry run must not pin"),
        )
        self.assertEqual(result["actions"][0]["fields"], ["model"])
        self.assertEqual(self.store()["jobs"][0]["model"], OLD_MODEL)
        self.assertFalse(cron.managed_path(self.home).exists())


if __name__ == "__main__":
    unittest.main()
