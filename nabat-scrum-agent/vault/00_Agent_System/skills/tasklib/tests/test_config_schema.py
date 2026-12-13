"""The one config schema, its reader, and the cron reconcile seam.

Config is observed through ``config check`` (the public command), never by
importing the validator. Cron is observed through ``cron reconcile`` against a
scripted ``hermes`` executable on ``PATH`` and a temp ``HERMES_HOME``, the one
new seam the decision ticket calls for.
"""

from __future__ import annotations

import json
import os
import re
import sys
import unittest
from pathlib import Path

import yaml

from .support import CLI, CONFIG, CliTestCase

SKILLS_DIR = Path(__file__).resolve().parents[2]
if str(SKILLS_DIR) not in sys.path:
    sys.path.insert(0, str(SKILLS_DIR))

from tasklib import config_schema  # noqa: E402

SCHEDULES = [
    {"key": schedule.key, "job": schedule.job, "cron": schedule.cron,
     "skill": schedule.skill, "prompt": schedule.prompt}
    for schedule in config_schema.SCHEDULE_DEFAULTS
]

README = CLI.parents[4] / "README.md"
AGENT_ROOT = CLI.parents[4]

REFERENCE_BEGIN = "<!-- BEGIN GENERATED CONFIG REFERENCE -->"
REFERENCE_END = "<!-- END GENERATED CONFIG REFERENCE -->"

FAKE_HERMES = r'''#!/usr/bin/env python3
"""Scripted Hermes cron surface for the reconcile tests."""
import json
import os
import sys
import uuid
from pathlib import Path

home = Path(os.environ["HERMES_HOME"])
jobs_file = home / "cron" / "jobs.json"
log_path = os.environ.get("FAKE_HERMES_LOG")


def load():
    if not jobs_file.is_file():
        return []
    return json.loads(jobs_file.read_text(encoding="utf-8")).get("jobs", [])


def save(jobs):
    jobs_file.parent.mkdir(parents=True, exist_ok=True)
    jobs_file.write_text(json.dumps({"jobs": jobs}, indent=2), encoding="utf-8")


def record(argv):
    if log_path:
        with open(log_path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(argv) + "\n")


def options(args, names):
    values = {}
    positionals = []
    index = 0
    while index < len(args):
        token = args[index]
        if token in names and index + 1 < len(args):
            values[token] = args[index + 1]
            index += 2
        else:
            positionals.append(token)
            index += 1
    return values, positionals


args = sys.argv[1:]
record(args)
if len(args) < 3 or args[0] != "cron":
    print("unsupported invocation", file=sys.stderr)
    sys.exit(2)
command = args[1]
jobs = load()

if command == "create":
    values, positionals = options(args[2:], {"--name", "--skill"})
    if len(positionals) < 2:
        print("create needs schedule and prompt", file=sys.stderr)
        sys.exit(2)
    schedule, prompt = positionals[0], positionals[1]
    job = {
        "id": uuid.uuid4().hex[:12],
        "name": values.get("--name", ""),
        "prompt": prompt,
        "skills": [values["--skill"]] if "--skill" in values else [],
        "schedule": {"kind": "cron", "expr": schedule, "display": schedule},
    }
    jobs.append(job)
    save(jobs)
    print("Created job: " + job["id"])
elif command == "edit":
    if os.environ.get("FAKE_HERMES_FAIL_EDIT"):
        print("edit failed", file=sys.stderr)
        sys.exit(1)
    job_id = args[2]
    values, _ = options(args[3:], {"--schedule", "--prompt", "--skill"})
    for job in jobs:
        if job.get("id") == job_id:
            if "--schedule" in values:
                job["schedule"] = {
                    "kind": "cron", "expr": values["--schedule"],
                    "display": values["--schedule"],
                }
            if "--prompt" in values:
                job["prompt"] = values["--prompt"]
            if "--skill" in values:
                job["skills"] = [values["--skill"]]
            break
    save(jobs)
    print("Updated job: " + job_id)
elif command == "remove":
    job_id = args[2]
    jobs = [job for job in jobs if job.get("id") != job_id]
    save(jobs)
    print("Removed job: " + job_id)
elif command == "list":
    for job in jobs:
        print(job.get("name", "?"), job.get("schedule", {}).get("expr", "?"))
else:
    print("unsupported command", file=sys.stderr)
    sys.exit(2)
'''


class ConfigCase(CliTestCase):
    def write_config(self, document) -> Path:
        path = self.root / "config.yaml"
        path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")
        return path

    def check(self, *extra, env=None) -> dict:
        return self.ok("config", "check", *extra, env=env)

    def check_json(self, *extra, env=None) -> dict:
        return self.ok("config", "check", "--json", *extra, env=env)


class DefaultsTest(ConfigCase):
    def test_an_absent_block_means_the_documented_defaults(self):
        self.write_config({"config_version": 2, "nabat": {}})
        payload = self.check_json()
        data = payload["data"]
        self.assertEqual(data["version"], 2)
        self.assertEqual(data["warnings"], [])
        values = {row["key"]: row for row in data["values"]}
        self.assertEqual(set(values), {field.path for field in config_schema.FIELDS})
        self.assertEqual(values["capacity.hours_per_day"]["value"], 9)
        self.assertEqual(values["capacity.workdays"]["value"], list(config_schema.DEFAULT_WORKDAYS))
        self.assertEqual(values["sprint.timezone"]["value"], config_schema.DEFAULT_TIMEZONE)
        for row in data["values"]:
            self.assertIn(row["reload"], config_schema.RELOAD_CLASSES)
            self.assertTrue(row["reader"], row)
            self.assertTrue(row["documented"], row)
            self.assertEqual(row["source"], "default", row)

    def test_json_includes_the_raw_nabat_document(self):
        self.write_config({"config_version": 2,
                           "nabat": {"capacity": {"hours_per_day": 8}}})
        payload = self.check_json()
        self.assertIs(payload["data"]["json"], True)
        self.assertEqual(payload["data"]["document"]["config_version"], 2)
        self.assertEqual(payload["data"]["document"]["nabat"]["capacity"]["hours_per_day"], 8)

    def test_every_shipped_key_is_documented_and_typed(self):
        for field in config_schema.FIELDS:
            self.assertIn(field.reload, config_schema.RELOAD_CLASSES, field.path)
            self.assertTrue(field.reader, field.path)
            self.assertTrue(field.doc, field.path)
            self.assertIn(field.kind, {
                "number", "int", "weekdays", "stopwords", "project_keys",
                "cron", "timezone", "text", "nullable_str", "str",
            }, field.path)

    def test_the_reference_names_each_reload_class_and_not_configurable_constant(self):
        reference = config_schema.render_reference()
        for reload_class in config_schema.RELOAD_CLASSES:
            self.assertIn(reload_class, reference)
        self.assertIn("Not configurable", reference)
        for name, _value, _reason in config_schema.NOT_CONFIGURABLE:
            self.assertIn(name, reference)


class ShippedConfigTest(ConfigCase):
    def test_the_shipped_config_is_valid_and_needs_no_deprecation_warning(self):
        payload = self.check_json("--config", str(CONFIG), env={"SPRINT_TIMEZONE": "Asia/Tehran"})
        data = payload["data"]
        self.assertEqual(data["version"], 2)
        self.assertEqual(data["warnings"], [])
        self.assertEqual(data["timezone"], "Asia/Tehran")
        values = {row["key"]: row for row in data["values"]}
        self.assertEqual(values["capacity.hours_per_day"]["value"], 9)
        self.assertEqual(
            [(schedule["job"], schedule["cron"]) for schedule in
             SCHEDULES],
            [
                ("nightly-audit-and-ping", "0 20 * * *"),
                ("daily-management-report", "0 12 * * *"),
                ("sprint-lifecycle-tick", "5 0 * * *"),
                ("planner-reminder-sweep", "0 9,12,17 * * *"),
            ],
        )

    # The project scope names this deployment's GitLab projects. It is
    # deployment identity like an env reference, not a policy default: the
    # absent-block default stays empty ("no read"), and the shipped config
    # carries the current team projects.
    DEPLOYMENT_IDENTITY_KEYS = {"gitlab.projects"}

    def test_the_shipped_value_of_each_key_equals_its_default(self):
        payload = self.check_json("--config", str(CONFIG), env={"SPRINT_TIMEZONE": "Asia/Tehran"})
        for row in payload["data"]["values"]:
            if row["key"] in self.DEPLOYMENT_IDENTITY_KEYS:
                continue
            if "${" in json.dumps(row["value"]):
                continue  # an env reference is resolved by deploy, not by the schema
            self.assertEqual(row["value"], row["default"],
                             f"{row['key']} drifted from its documented default")


class FailClosedTest(ConfigCase):
    def test_an_unknown_key_inside_nabat_is_refused_with_the_key_named(self):
        self.write_config({"config_version": 2,
                           "nabat": {"capacity": {"hours_per_dya": 9}}})
        payload = self.fail("INVALID_CONFIG", "config", "check")
        self.assertIn("capacity.hours_per_dya", payload["message"])
        self.assertIn("capacity.hours_per_dya", payload["details"]["key"])

    def test_a_mistyped_value_is_refused_with_the_key_named(self):
        self.write_config({"config_version": 2,
                           "nabat": {"capacity": {"task_hours_step": "fast"}}})
        payload = self.fail("INVALID_CONFIG", "config", "check")
        self.assertEqual(payload["details"]["key"], "capacity.task_hours_step")

    def test_an_out_of_range_value_is_refused(self):
        self.write_config({"config_version": 2,
                           "nabat": {"capacity": {"hours_per_day": 25}}})
        self.fail("INVALID_HOURS_PER_DAY", "config", "check")

    def test_hours_per_day_is_unfixed_within_one_to_twenty_four(self):
        self.write_config({"config_version": 2,
                           "nabat": {"capacity": {"hours_per_day": 8}}})
        payload = self.check()
        values = {row["key"]: row for row in payload["data"]["values"]}
        self.assertEqual(values["capacity.hours_per_day"]["value"], 8)

    def test_an_embedded_env_placeholder_is_refused(self):
        self.write_config({"config_version": 2,
                           "nabat": {"sprint": {"timezone": "Asia/${ZONE}"}}})
        payload = self.fail("INVALID_CONFIG", "config", "check")
        self.assertIn("env source", payload["message"])

    def test_a_whole_env_reference_only_names_its_source(self):
        self.write_config({"config_version": 2,
                           "nabat": {"sprint": {"timezone": "${SPRINT_TIMEZONE}"}}})
        payload = self.check(env={"SPRINT_TIMEZONE": "Asia/Tehran"})
        self.assertEqual(payload["data"]["timezone"], "Asia/Tehran")

    def test_a_non_mapping_block_is_invalid_config(self):
        self.write_config({"config_version": 2, "nabat": {"capacity": "not-a-mapping"}})
        self.fail("INVALID_CONFIG", "config", "check")

    def test_an_unknown_config_version_is_refused(self):
        self.write_config({"config_version": 3, "nabat": {}})
        payload = self.fail("INVALID_CONFIG", "config", "check")
        self.assertEqual(payload["details"]["key"], "config_version")


class V1CompatibilityTest(ConfigCase):
    def test_a_v1_config_is_read_with_a_deprecation_warning(self):
        self.write_config({"capacity": {"hours_per_day": 8},
                           "sprint": {"timezone": "Asia/Tehran"}})
        payload = self.check()
        self.assertTrue(any("v1" in warning for warning in payload["warnings"]),
                        payload["warnings"])
        values = {row["key"]: row for row in payload["data"]["values"]}
        self.assertEqual(values["capacity.hours_per_day"]["value"], 8)
        self.assertEqual(values["capacity.hours_per_day"]["source"], "v1")

    def test_an_agreeing_twin_is_read_and_warned(self):
        self.write_config({"config_version": 2,
                           "nabat": {"capacity": {"hours_per_day": 8}},
                           "capacity": {"hours_per_day": 8}})
        payload = self.check()
        self.assertTrue(any("duplicates" in warning for warning in payload["warnings"]),
                        payload["warnings"])

    def test_a_disagreeing_twin_is_refused(self):
        self.write_config({"config_version": 2,
                           "nabat": {"capacity": {"hours_per_day": 8}},
                           "capacity": {"hours_per_day": 9}})
        payload = self.fail("INVALID_CONFIG", "config", "check")
        self.assertIn("different values", payload["message"])


class GeneratedReferenceTest(unittest.TestCase):
    @unittest.skipUnless(README.is_file(), f"README not present at {README}")
    def test_the_readme_reference_section_matches_the_schema(self):
        text = README.read_text(encoding="utf-8")
        self.assertIn(REFERENCE_BEGIN, text)
        self.assertIn(REFERENCE_END, text)
        section = text.split(REFERENCE_BEGIN, 1)[1].split(REFERENCE_END, 1)[0].strip()
        self.assertEqual(section, config_schema.render_reference().strip())

    def test_the_regenerator_replaces_only_the_marked_section(self):
        text = (
            "before\n"
            f"{config_schema.REFERENCE_BEGIN}\nstale\n{config_schema.REFERENCE_END}\n"
            "after\n"
        )
        updated = config_schema.replace_reference(text)
        self.assertTrue(updated.startswith("before\n"))
        self.assertTrue(updated.endswith("\nafter\n"))
        self.assertIn(config_schema.render_reference().strip(), updated)
        self.assertNotIn("stale", updated)

    def test_a_readme_without_the_markers_is_refused(self):
        with self.assertRaises(ValueError):
            config_schema.replace_reference("no markers here\n")


class CronCase(ConfigCase):
    def setUp(self):
        super().setUp()
        self.bin_dir = self.root / "fake-bin"
        self.bin_dir.mkdir()
        executable = self.bin_dir / "hermes"
        executable.write_text(FAKE_HERMES, encoding="utf-8")
        executable.chmod(0o755)
        self.home = self.root / "hermes-home"
        self.home.mkdir()
        self.log = self.root / "hermes-calls.log"
        self.write_config({"config_version": 2, "nabat": {}})

    def env(self, **extra) -> dict:
        env = {
            "PATH": f"{self.bin_dir}:{os.environ.get('PATH', '')}",
            "HERMES_HOME": str(self.home),
            "FAKE_HERMES_LOG": str(self.log),
        }
        env.update(extra)
        return env

    def seed_jobs(self, jobs) -> Path:
        path = self.home / "cron" / "jobs.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"jobs": jobs}, indent=2), encoding="utf-8")
        return path

    def job(self, schedule, *, cron=None, prompt=None, skill=None) -> dict:
        expr = cron or schedule["cron"]
        return {
            "id": f"id-{schedule['job']}",
            "name": schedule["job"],
            "prompt": prompt or schedule["prompt"],
            "skills": [skill or schedule["skill"]],
            "schedule": {"kind": "cron", "expr": expr, "display": expr},
        }

    def all_jobs(self):
        return [self.job(schedule) for schedule in SCHEDULES]

    def schedules_mapping(self, keys=None) -> dict:
        return {
            schedule["key"]: {
                field: schedule[field]
                for field in ("job", "cron", "skill", "prompt")
            }
            for schedule in SCHEDULES
            if keys is None or schedule["key"] in keys
        }

    def calls(self) -> list[list[str]]:
        if not self.log.is_file():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def managed(self) -> list[str]:
        path = self.home / "nabat" / "managed-crons.json"
        return json.loads(path.read_text(encoding="utf-8"))["jobs"]


class CronNoopTest(CronCase):
    def test_the_first_reconcile_of_the_shipped_jobs_is_a_noop(self):
        self.seed_jobs(self.all_jobs())
        payload = self.ok("cron", "reconcile", env=self.env())
        self.assertEqual(payload["data"]["created"], [])
        self.assertEqual(payload["data"]["updated"], [])
        self.assertEqual(payload["data"]["removed"], [])
        self.assertEqual(len(payload["data"]["unchanged"]), 4)
        self.assertEqual(self.calls(), [])
        self.assertEqual(sorted(self.managed()),
                         sorted(schedule["job"] for schedule in SCHEDULES))

    def test_a_second_reconcile_is_still_a_noop(self):
        self.seed_jobs(self.all_jobs())
        self.ok("cron", "reconcile", env=self.env())
        payload = self.ok("cron", "reconcile", env=self.env())
        self.assertEqual(len(payload["data"]["unchanged"]), 4)
        self.assertEqual(self.calls(), [])


class CronCreateTest(CronCase):
    def test_a_missing_job_is_created_with_its_name_cron_and_prompt(self):
        self.seed_jobs(self.all_jobs()[:1])
        payload = self.ok("cron", "reconcile", env=self.env())
        self.assertEqual(len(payload["data"]["created"]), 3)
        creates = [call for call in self.calls() if call[1] == "create"]
        self.assertEqual(len(creates), 3)
        created = {call[call.index("--name") + 1] for call in creates}
        self.assertEqual(created, {"daily-management-report", "sprint-lifecycle-tick",
                                   "planner-reminder-sweep"})
        jobs = json.loads((self.home / "cron" / "jobs.json").read_text(encoding="utf-8"))["jobs"]
        self.assertEqual(len(jobs), 4)


class CronEditTest(CronCase):
    def test_drift_is_edited_in_place_and_keeps_the_job_id(self):
        jobs = self.all_jobs()
        jobs[0] = self.job(SCHEDULES[0], cron="0 21 * * *")
        self.seed_jobs(jobs)
        payload = self.ok("cron", "reconcile", env=self.env())
        self.assertEqual(payload["data"]["updated"], ["nightly-audit-and-ping"])
        self.assertEqual(payload["data"]["created"], [])
        edits = [call for call in self.calls() if call[1] == "edit"]
        self.assertEqual(len(edits), 1)
        self.assertEqual(edits[0][2], "id-nightly-audit-and-ping")
        self.assertIn("0 20 * * *", edits[0])
        stored = json.loads((self.home / "cron" / "jobs.json").read_text(encoding="utf-8"))["jobs"]
        self.assertEqual(stored[0]["schedule"]["expr"], "0 20 * * *")

    def test_a_failed_edit_leaves_the_old_job_intact(self):
        jobs = self.all_jobs()
        jobs[0] = self.job(SCHEDULES[0], cron="0 21 * * *")
        self.seed_jobs(jobs)
        payload = self.fail("CRON_RECONCILE_FAILED", "cron", "reconcile",
                            env=self.env(FAKE_HERMES_FAIL_EDIT="1"))
        self.assertEqual(payload["details"]["job"], "nightly-audit-and-ping")
        stored = json.loads((self.home / "cron" / "jobs.json").read_text(encoding="utf-8"))["jobs"]
        self.assertEqual(stored[0]["schedule"]["expr"], "0 21 * * *")
        self.assertFalse((self.home / "nabat" / "managed-crons.json").exists())


class CronRemoveTest(CronCase):
    def test_only_managed_jobs_are_removed(self):
        jobs = self.all_jobs() + [{
            "id": "id-legacy",
            "name": "legacy-job",
            "prompt": "old",
            "skills": ["old-skill"],
            "schedule": {"kind": "cron", "expr": "0 3 * * *", "display": "0 3 * * *"},
        }]
        self.seed_jobs(jobs)
        (self.home / "nabat").mkdir(parents=True)
        (self.home / "nabat" / "managed-crons.json").write_text(
            json.dumps({"schema_version": 1, "jobs": ["legacy-job", "nightly-audit-and-ping"]}),
            encoding="utf-8",
        )
        payload = self.ok("cron", "reconcile", env=self.env())
        self.assertEqual(payload["data"]["removed"], ["legacy-job"])
        removes = [call for call in self.calls() if call[1] == "remove"]
        self.assertEqual(len(removes), 1)
        self.assertEqual(removes[0][2], "id-legacy")
        names = {job["name"] for job in
                 json.loads((self.home / "cron" / "jobs.json").read_text(encoding="utf-8"))["jobs"]}
        self.assertNotIn("legacy-job", names)
        self.assertEqual(names, {schedule["job"] for schedule in SCHEDULES})


    def test_a_schedule_key_removed_from_config_removes_its_managed_job(self):
        self.write_config({
            "config_version": 2,
            "nabat": {"schedules": self.schedules_mapping(
                {"nightly-audit", "daily-report", "sprint-lifecycle-tick"})},
        })
        self.seed_jobs(self.all_jobs())
        (self.home / "nabat").mkdir(parents=True)
        (self.home / "nabat" / "managed-crons.json").write_text(
            json.dumps({"schema_version": 1,
                        "jobs": [schedule["job"] for schedule in SCHEDULES]}),
            encoding="utf-8",
        )
        payload = self.ok("cron", "reconcile", env=self.env())
        self.assertEqual(payload["data"]["removed"], ["planner-reminder-sweep"])
        names = {job["name"] for job in
                 json.loads((self.home / "cron" / "jobs.json").read_text(encoding="utf-8"))["jobs"]}
        self.assertNotIn("planner-reminder-sweep", names)


class CronDryRunTest(CronCase):
    def test_a_dry_run_changes_nothing(self):
        payload = self.ok("cron", "reconcile", "--dry-run", env=self.env())
        self.assertIs(payload["dry_run"], True)
        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertEqual(len(payload["data"]["created"]), 4)
        self.assertEqual(self.calls(), [])
        self.assertFalse((self.home / "cron" / "jobs.json").exists())
        self.assertFalse((self.home / "nabat" / "managed-crons.json").exists())


class SkillFrontmatterTest(unittest.TestCase):
    def test_cron_skills_point_at_config_and_never_carry_an_expression(self):
        pairs = {
            "nightly-audit-and-ping": "nightly-audit",
            "daily-management-report": "daily-report",
            "sprint-lifecycle": "sprint-lifecycle-tick",
            "task-scheduler": "task-sweep",
        }
        for skill, key in pairs.items():
            text = (SKILLS_DIR / skill / "SKILL.md").read_text(encoding="utf-8")
            front = text.split("---", 2)[1]
            self.assertIn("schedule: config", front, skill)
            self.assertIn(f"nabat.schedules.{key}", front, skill)
            self.assertNotRegex(front, r"\d+\s+\d+", skill)


class VerifyScriptTest(unittest.TestCase):
    def test_verify_diffs_cron_and_proves_tz_equality(self):
        verify = AGENT_ROOT / "verify.sh"
        if not verify.is_file():
            self.skipTest(f"verify.sh not present at {verify}")
        text = verify.read_text(encoding="utf-8")
        self.assertIn("cron reconcile", text)
        self.assertIn("--dry-run", text)
        self.assertIn("config check", text)
        self.assertIn("TZ", text)


if __name__ == "__main__":
    unittest.main()
