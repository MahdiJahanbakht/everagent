"""Manager-assigned tasks, assignee decisions, and non-review writer consent.

Every test drives ``tasklib/cli.py`` as a subprocess against a throwaway vault.
Mattermost and Jira are the JSON fixtures selected by
``TASK_MATTERMOST_FIXTURE`` and ``TASK_JIRA_FIXTURE``. The assertions are the
JSON envelope, the Draft, the audit trail, and the ordered fixture calls.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import yaml

from .support import CliTestCase, ready_task

SKILLS_DIR = Path(__file__).resolve().parents[2]
if str(SKILLS_DIR) not in sys.path:
    sys.path.insert(0, str(SKILLS_DIR))

from tasklib import model, plan as plan_engine  # noqa: E402

DEVELOPER = "jane.doe"
OTHER = "john.smith"
ADMIN = "alice.admin"
OTHER_ADMIN = "bob.admin"
SPRINT = "Sprint-12"
START = "2026-12-01"
END = "2026-12-10"
NOW = "2026-12-02T10:00:00+03:30"
BEFORE_START = "2026-11-30T10:00:00+03:30"


def content(**overrides):
    value = {
        "title": "Wire the billing webhook",
        "cause": "Payments are not reconciled in the vault.",
        "proposed_solution": "Parse the webhook and reconcile the ledger.",
        "criteria": ["A paid invoice reconciles within one minute."],
        "hours": "6",
    }
    value.update(overrides)
    return value


class ManagerAssignedHarness(CliTestCase):
    def setUp(self):
        super().setUp()
        self.write_team_mapping()
        self.registry()
        self.write_root_config()
        self.make_live()
        self.mattermost_fixture = self.root / "mattermost-fixture.json"
        self.mattermost()
        self.jira_fixture = self.root / "jira-fixture.json"
        self.jira()

    # ── Fixtures ────────────────────────────────────────────────────────────

    def sprint(self, **overrides):
        value = {
            "number": 12,
            "name": SPRINT,
            "goal": "Ship the draft artifact",
            "start_date": START,
            "end_date": END,
            "status": "planned",
            "method": "scrum",
        }
        value.update(overrides)
        return value

    def registry(self, **overrides):
        return self.write_registry([self.sprint(**overrides)])

    def write_root_config(self, project_keys=("PROJ",), service="nabat-service", board="42"):
        jira = {"project_keys": list(project_keys), "base_url": "https://jira.example"}
        if service is not None:
            jira["service_username"] = service
        if board is not None:
            jira["board_id"] = board
        (self.root / "config.yaml").write_text(
            yaml.safe_dump(
                {
                    "config_version": 2,
                    "nabat": {"sprint": {"timezone": "Asia/Tehran"}, "jira": jira},
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )

    def mattermost(self, *, unavailable=False):
        self.mattermost_fixture.write_text(
            json.dumps(
                {
                    "unavailable": unavailable,
                    "post_id": "post-assignment",
                    "permalink": "https://mattermost.example/nabat/pl/post-assignment",
                    "channel_id": "channel-management",
                    "channel_name": "management",
                }
            ),
            encoding="utf-8",
        )

    def jira(self, issues=None, sprints=None, **overrides):
        document = {
            "issues": list(issues or []),
            "sprints": sprints
            if sprints is not None
            else [{"id": "7", "name": SPRINT, "state": "active"}],
            "next_key": 201,
            "calls": [],
        }
        document.update(overrides)
        self.jira_fixture.write_text(json.dumps(document), encoding="utf-8")

    def calls(self, tool=None):
        document = json.loads(self.jira_fixture.read_text(encoding="utf-8"))
        calls = document.get("calls") or []
        if tool is None:
            return calls
        return [call for call in calls if call.get("tool") == tool]

    def sent(self):
        path = self.mattermost_fixture.with_suffix(".sent.json")
        if not path.exists():
            return []
        return json.loads(path.read_text(encoding="utf-8"))

    def dms(self, recipient):
        return [post for post in self.sent() if post.get("recipient") == recipient]

    def env(self, **overrides):
        values = {
            "TASK_MATTERMOST_FIXTURE": str(self.mattermost_fixture),
            "TASK_JIRA_FIXTURE": str(self.jira_fixture),
            "MM_ADMIN_USERS": ADMIN,
        }
        values.update(overrides)
        return values

    # ── Invocations ─────────────────────────────────────────────────────────

    def assign(self, *extra, admin=ADMIN, assignee=DEVELOPER, now=NOW, env=None, values=None):
        values = dict(content()) if values is None else dict(values)
        args = [
            "task",
            "assign",
            "--sprint",
            SPRINT,
            "--admin",
            admin,
            "--assignee",
            assignee,
            "--title",
            str(values.pop("title")),
            "--cause",
            str(values.pop("cause")),
            "--proposed-solution",
            str(values.pop("proposed_solution")),
        ]
        for criterion in values.pop("criteria"):
            args.extend(["--criterion", str(criterion)])
        args.extend(["--hours", str(values.pop("hours"))])
        for key, value in values.items():
            args.extend([f"--{key.replace('_', '-')}", str(value)])
        if now is not None:
            args.extend(["--now", now])
        args.extend(extra)
        return self.vault_cli(*args, env=env or self.env())

    def assign_ok(self, *extra, **kwargs):
        payload = self.payload(self.assign(*extra, **kwargs), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    def assign_fail(self, code, *extra, exit_code=2, **kwargs):
        payload = self.payload(self.assign(*extra, **kwargs), exit_code)
        self.assertIs(payload["ok"], False, payload)
        self.assertEqual(payload["code"], code, payload)
        return payload

    def confirm(self, task_id, *, developer=DEVELOPER, actor=None, env=None):
        return self.vault_cli(
            "task",
            "confirm",
            "--sprint",
            SPRINT,
            "--developer",
            developer,
            "--task-id",
            task_id,
            "--actor",
            actor or developer,
            env=env or self.env(),
        )

    def confirm_ok(self, task_id, **kwargs):
        payload = self.payload(self.confirm(task_id, **kwargs), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    def decline(self, task_id, reason="Not enough context", *, developer=DEVELOPER, actor=None, env=None):
        return self.vault_cli(
            "task",
            "decline",
            "--sprint",
            SPRINT,
            "--developer",
            developer,
            "--task-id",
            task_id,
            "--reason",
            reason,
            "--actor",
            actor or developer,
            env=env or self.env(),
        )

    def request_change(self, task_id, note="Cut this to 4h", *, developer=DEVELOPER, actor=None, env=None):
        return self.vault_cli(
            "task",
            "request-change",
            "--sprint",
            SPRINT,
            "--developer",
            developer,
            "--task-id",
            task_id,
            "--note",
            note,
            "--actor",
            actor or developer,
            env=env or self.env(),
        )

    # ── Reading ─────────────────────────────────────────────────────────────

    def metadata(self, developer=DEVELOPER):
        return self.read_draft(SPRINT, developer)[0]

    def task(self, task_id=f"{DEVELOPER}-T1", developer=DEVELOPER):
        return next(
            item for item in self.metadata(developer)["tasks"] if item["id"] == task_id
        )

    def actions(self, developer=DEVELOPER):
        return [entry["action"] for entry in self.metadata(developer).get("audit") or []]


class AssignmentTest(ManagerAssignedHarness):
    def test_an_assignment_creates_a_drafting_task_with_pending_confirmation(self):
        payload = self.assign_ok()

        task = self.task()
        self.assertEqual(task["origin"], "manager-assigned")
        self.assertEqual(task["state"], "drafting")
        self.assertEqual(task["creator"], ADMIN)
        self.assertEqual(task["assignee"], DEVELOPER)
        self.assertIs(task["self_consented"], True)
        self.assertEqual(task["manager_consent"], "pending")
        self.assertEqual(task["consent_source"], "self_consent")
        self.assertEqual(
            task["assignee_confirmation"], {"state": "pending", "at": None, "note": None}
        )
        self.assertEqual(payload["data"]["task_id"], task["id"])
        self.assertEqual(self.metadata()["capacity_status"], "computed")

        sent = self.dms(DEVELOPER)
        self.assertEqual(len(sent), 1)
        message = sent[0]["message"]
        self.assertIn("Wire the billing webhook", message)
        self.assertIn("6h", message)
        self.assertIn("task confirm", message)
        self.assertIn("task request-change", message)
        self.assertIn("task decline", message)
        self.assertIn("ظرفیت", message)

        manager = self.dms(ADMIN)
        self.assertEqual(len(manager), 1)
        self.assertIn("Wire the billing webhook", manager[0]["message"])

    def test_no_write_happens_before_the_assignee_confirms(self):
        self.registry(status="active", jira_sprint_id="7")
        self.assign_ok()

        self.assertEqual(self.task()["state"], "drafting")
        self.assertEqual(self.task()["jira"]["write_status"], "pending")
        self.assertEqual(self.calls(), [])

    def test_confirm_approves_and_writes_immediately_when_the_sprint_is_active(self):
        self.registry(status="active", jira_sprint_id="7")
        self.assign_ok()

        payload = self.confirm_ok(f"{DEVELOPER}-T1")

        task = self.task()
        self.assertEqual(task["state"], "written")
        self.assertEqual(task["manager_consent"], "approved")
        self.assertEqual(task["consent_source"], "self_consent")
        self.assertEqual(task["assignee_confirmation"]["state"], "confirmed")
        self.assertIsNotNone(task["consent_hash"])
        self.assertEqual(task["jira"]["write_status"], "written")
        self.assertEqual(task["jira"]["key"], "PROJ-201")
        self.assertEqual(payload["data"]["state"], "written")
        self.assertEqual(len(self.calls("jira_create_issue")), 1)

    def test_confirm_approves_but_waits_when_the_sprint_is_not_active(self):
        self.assign_ok()

        self.confirm_ok(f"{DEVELOPER}-T1")

        task = self.task()
        self.assertEqual(task["state"], "approved")
        self.assertEqual(task["jira"]["write_status"], "pending")
        self.assertEqual(self.calls(), [])

    def test_confirm_keeps_the_overload_gate_without_consent(self):
        self.registry(status="active", jira_sprint_id="7")
        self.assign_ok(values=content(hours="200"))

        self.confirm_ok(f"{DEVELOPER}-T1")

        task = self.task()
        self.assertEqual(task["state"], "approved")
        self.assertEqual(task["manager_consent"], "approved")
        self.assertEqual(task["jira"]["write_status"], "gated")
        self.assertEqual(task["jira"]["gate_reason"], "overload_consent_required")
        self.assertEqual(self.calls("jira_create_issue"), [])

        write = self.payload(
            self.vault_cli("tasks", "write", "--sprint", SPRINT, env=self.env()), 0
        )
        self.assertEqual(write["data"]["results"][0]["gate_reason"], "overload_consent_required")
        self.assertEqual(self.calls("jira_create_issue"), [])

    def test_a_manager_assigning_themselves_needs_no_confirmation(self):
        payload = self.assign_ok(assignee=ADMIN)

        task = self.task(f"{ADMIN}-T1", developer=ADMIN)
        self.assertEqual(task["state"], "approved")
        self.assertEqual(task["assignee_confirmation"]["state"], "confirmed")
        self.assertEqual(task["manager_consent"], "approved")
        self.assertEqual(task["consent_source"], "self_consent")
        self.assertEqual(payload["data"]["confirmation"]["state"], "confirmed")
        self.assertEqual(self.dms(ADMIN), [])

    def test_only_an_admin_may_assign(self):
        payload = self.assign_fail("UNAUTHORIZED", admin=DEVELOPER, env=self.env())
        self.assertEqual(payload["details"]["authority"], "MM_ADMIN_USERS")
        self.assertFalse(self.draft_path(SPRINT, DEVELOPER).exists())

    def test_an_unmapped_assignee_is_refused(self):
        self.assign_fail("UNKNOWN_ASSIGNEE", assignee="stranger")
        self.assertFalse(self.draft_path(SPRINT, "stranger").exists())

    def test_assignment_dry_run_writes_and_sends_nothing(self):
        payload = self.assign_ok("--dry-run")

        self.assertEqual(payload["code"], "DRY_RUN")
        self.assertFalse(self.draft_path(SPRINT, DEVELOPER).exists())
        self.assertEqual(self.sent(), [])

    def test_the_assignee_cannot_edit_content_before_confirmation(self):
        self.assign_ok()

        refused = self.payload(
            self.vault_cli(
                "task",
                "edit",
                "--sprint",
                SPRINT,
                "--developer",
                DEVELOPER,
                "--task-id",
                f"{DEVELOPER}-T1",
                "--field",
                "hours_needed",
                "--value",
                "4",
                "--actor",
                DEVELOPER,
                env=self.env(),
            ),
            2,
        )
        self.assertEqual(refused["code"], "TASK_NOT_EDITABLE")
        self.assertEqual(refused["details"]["reason"], "assignee_confirmation_pending")
        self.assertEqual(self.task()["hours_needed"], 6)

    def test_only_the_creating_admin_may_edit_content_before_confirmation(self):
        self.assign_ok(env=self.env(MM_ADMIN_USERS=f"{ADMIN},{OTHER_ADMIN}"))

        refused = self.payload(
            self.vault_cli(
                "task",
                "edit",
                "--sprint",
                SPRINT,
                "--developer",
                DEVELOPER,
                "--task-id",
                f"{DEVELOPER}-T1",
                "--field",
                "hours_needed",
                "--value",
                "4",
                "--actor",
                OTHER_ADMIN,
                env=self.env(MM_ADMIN_USERS=f"{ADMIN},{OTHER_ADMIN}"),
            ),
            2,
        )
        self.assertEqual(refused["code"], "UNAUTHORIZED")
        self.assertEqual(refused["details"]["reason"], "not_assigning_admin")

        edited = self.payload(
            self.vault_cli(
                "task",
                "edit",
                "--sprint",
                SPRINT,
                "--developer",
                DEVELOPER,
                "--task-id",
                f"{DEVELOPER}-T1",
                "--field",
                "hours_needed",
                "--value",
                "4",
                "--actor",
                ADMIN,
                env=self.env(),
            ),
            0,
        )
        self.assertIs(edited["ok"], True, edited)
        self.assertEqual(self.task()["hours_needed"], 4)


class AssignmentExpiryTest(ManagerAssignedHarness):
    def expire(self, now="2026-12-11T09:00:00+03:30"):
        return self.vault_cli(
            "review", "expire", "--sprint", SPRINT, "--now", now, env=self.env()
        )

    def test_an_unconfirmed_assignment_expires_at_close_without_a_review_record(self):
        self.assign_ok()
        self.assertFalse(
            (self.sprint_root / SPRINT / "planning" / "manager-review.md").exists()
        )
        revision = self.metadata()["revision"]

        payload = self.payload(self.expire(), 0)

        self.assertIs(payload["ok"], True, payload)
        self.assertEqual(payload["data"]["expired"], [])
        self.assertEqual(payload["data"]["tasks"], [f"{DEVELOPER}-T1"])
        task = self.task()
        self.assertEqual(task["state"], "cancelled")
        self.assertEqual(task["assignee_confirmation"]["state"], "pending")
        self.assertEqual(
            [entry for entry in self.metadata()["audit"] if entry.get("task_id") == f"{DEVELOPER}-T1"][
                -1
            ]["action"],
            "review.expired",
        )
        self.assertIn(
            "consent_expired",
            [entry for entry in self.metadata()["audit"] if entry.get("task_id") == f"{DEVELOPER}-T1"][
                -1
            ]["detail"],
        )

        after = self.payload(self.expire("2026-12-11T10:00:00+03:30"), 0)
        self.assertEqual(after["data"]["tasks"], [])
        self.assertEqual(self.metadata()["revision"], revision + 1)

    def test_a_confirmed_assignment_is_not_expired(self):
        self.assign_ok()
        self.confirm_ok(f"{DEVELOPER}-T1")

        payload = self.payload(self.expire(), 0)

        self.assertEqual(payload["data"]["tasks"], [])
        self.assertEqual(self.task()["state"], "approved")


class AssigneeDecisionTest(ManagerAssignedHarness):
    def test_only_the_named_assignee_may_confirm_or_decline(self):
        self.assign_ok()

        for command in (self.confirm, self.decline):
            payload = self.payload(
                command(f"{DEVELOPER}-T1", developer=DEVELOPER, actor=ADMIN, env=self.env()),
                2,
            )
            self.assertEqual(payload["code"], "UNAUTHORIZED")
            self.assertEqual(payload["details"]["reason"], "not_the_assignee")

        self.assertEqual(self.task()["state"], "drafting")

    def test_request_change_returns_the_task_to_the_manager_and_is_audited(self):
        self.assign_ok()

        payload = self.payload(
            self.request_change(f"{DEVELOPER}-T1", "Please cut this to 4h"), 0
        )
        self.assertIs(payload["ok"], True, payload)
        task = self.task()
        self.assertEqual(task["state"], "drafting")
        self.assertEqual(task["assignee_confirmation"]["state"], "change_requested")
        self.assertEqual(task["assignee_confirmation"]["note"], "Please cut this to 4h")
        self.assertIn("task.change_requested", self.actions())
        manager = self.dms(ADMIN)
        self.assertTrue(any("تغییر" in post["message"] for post in manager))

        again = self.payload(
            self.request_change(f"{DEVELOPER}-T1", "And trim the criteria"), 0
        )
        self.assertIs(again["ok"], True, again)
        self.assertEqual(self.task()["assignee_confirmation"]["note"], "And trim the criteria")
        self.assertEqual(self.actions().count("task.change_requested"), 2)

    def test_decline_cancels_with_assignee_declined(self):
        self.assign_ok()

        payload = self.payload(self.decline(f"{DEVELOPER}-T1", "Conflicts with my leave"), 0)

        self.assertIs(payload["ok"], True, payload)
        task = self.task()
        self.assertEqual(task["state"], "cancelled")
        self.assertEqual(task["assignee_confirmation"]["state"], "declined")
        self.assertEqual(task["assignee_confirmation"]["note"], "Conflicts with my leave")
        self.assertIn("assignee_declined", " ".join(
            str(entry.get("detail") or "") for entry in self.metadata()["audit"]
        ))
        self.assertTrue(
            any("رد کرد" in post["message"] for post in self.dms(ADMIN))
        )

    def test_the_same_content_cannot_be_recreated_for_the_same_assignee(self):
        self.assign_ok()
        self.payload(self.decline(f"{DEVELOPER}-T1", "No"), 0)

        payload = self.assign_fail(
            "ASSIGNMENT_DECLINED", values=content(title="Wire the billing webhook")
        )
        self.assertEqual(payload["details"]["declined_task_id"], f"{DEVELOPER}-T1")
        self.assertEqual(len(self.metadata()["tasks"]), 1)

        changed = self.assign_ok(
            values=content(title="Wire the invoicing webhook")
        )
        self.assertEqual(changed["data"]["task"]["state"], "drafting")
        self.assertEqual(len(self.metadata()["tasks"]), 2)


class WriterConsentSourceTest(ManagerAssignedHarness):
    """The writer accepts the non-review consent sources, never stale content."""

    def seed(self, task):
        self.ok("draft", "init", "--sprint", SPRINT, "--actor", DEVELOPER, env=self.env())
        metadata, _body = self.read_draft(SPRINT, DEVELOPER)
        metadata["tasks"] = [task]
        metadata["planned_hours"] = task["hours_needed"]
        metadata["state"], metadata["state_reason"] = model.derive_state([task])
        self.write_draft(SPRINT, DEVELOPER, metadata)
        self.ok(
            "capacity",
            "compute",
            "--sprint",
            SPRINT,
            "--developer",
            DEVELOPER,
            "--actor",
            DEVELOPER,
            env=self.env(),
        )
        self.registry(status="active", jira_sprint_id="7")

    def consented(self, **overrides):
        task = ready_task(
            DEVELOPER,
            hours=6,
            state="approved",
            manager_consent="approved",
            manager_consent_by=ADMIN,
            manager_consent_at=NOW,
            **overrides,
        )
        task["consent_hash"] = plan_engine.task_hash(task)
        return task

    def write(self):
        return self.payload(
            self.vault_cli("tasks", "write", "--sprint", SPRINT, env=self.env()), 0
        )

    def test_self_consent_is_accepted(self):
        self.seed(
            self.consented(
                origin="manager-assigned",
                consent_source="self_consent",
                self_consented=True,
                assignee_confirmation={"state": "confirmed", "at": NOW, "note": None},
            )
        )

        payload = self.write()

        self.assertEqual(payload["data"]["results"][0]["status"], "written")
        self.assertEqual(len(self.calls("jira_create_issue")), 1)

    def test_peer_override_is_accepted(self):
        self.seed(
            self.consented(
                origin="peer-assigned",
                consent_source="peer_override",
                peer_override=True,
                override_by=ADMIN,
            )
        )

        payload = self.write()

        self.assertEqual(payload["data"]["results"][0]["status"], "written")
        self.assertEqual(len(self.calls("jira_create_issue")), 1)

    def test_previous_sprint_is_accepted(self):
        self.seed(
            self.consented(
                origin="carried",
                phase="carryover",
                consent_source="previous_sprint",
            )
        )

        payload = self.write()

        self.assertEqual(payload["data"]["results"][0]["status"], "written")

    def test_a_non_review_source_with_changed_content_is_stale(self):
        task = self.consented(
            origin="manager-assigned",
            consent_source="self_consent",
            self_consented=True,
            assignee_confirmation={"state": "confirmed", "at": NOW, "note": None},
        )
        self.seed(task)
        metadata = self.metadata()
        metadata["tasks"][0]["title"] = "A materially different title"
        self.write_draft(SPRINT, DEVELOPER, metadata)

        payload = self.write()

        self.assertEqual(payload["data"]["results"][0]["status"], "blocked")
        self.assertEqual(payload["data"]["results"][0]["gate_reason"], "consent_stale")
        self.assertEqual(self.calls(), [])

    def test_a_review_source_without_an_accepted_batch_is_still_refused(self):
        self.seed(self.consented(consent_source="review"))

        payload = self.write()

        self.assertEqual(payload["data"]["results"][0]["status"], "blocked")
        self.assertEqual(payload["data"]["results"][0]["gate_reason"], "consent_missing")
        self.assertEqual(self.calls(), [])


class RefusalLedgerTest(ManagerAssignedHarness):
    """One refusal ledger per person per sprint across both decline paths."""

    def request_create(self, *, values=None, creator=OTHER, now=NOW):
        values = dict(content()) if values is None else dict(values)
        args = [
            "request", "create",
            "--sprint", SPRINT,
            "--developer", creator,
            "--target", DEVELOPER,
            "--title", str(values.pop("title")),
            "--cause", str(values.pop("cause")),
            "--proposed-solution", str(values.pop("proposed_solution")),
        ]
        for criterion in values.pop("criteria"):
            args.extend(["--criterion", str(criterion)])
        args.extend(["--hours", str(values.pop("hours"))])
        args.extend(["--actor", creator, "--now", now])
        return self.vault_cli(*args, env=self.env())

    def test_a_peer_refusal_blocks_the_same_content_as_an_assigned_task(self):
        self.ok("draft", "init", "--sprint", SPRINT, "--actor", OTHER, env=self.env())
        created = self.payload(self.request_create(), 0)
        self.assertIs(created["ok"], True, created)
        request_id = created["data"]["request"]["id"]

        declined = self.payload(
            self.vault_cli(
                "request", "decline", "--sprint", SPRINT, "--request-id", request_id,
                "--reason-code", "conflict", "--actor", DEVELOPER, "--now", NOW,
                env=self.env(),
            ),
            0,
        )
        self.assertIs(declined["ok"], True, declined)

        blocked = self.assign_fail("ASSIGNMENT_DECLINED", values=content())
        self.assertEqual(blocked["details"]["refused_source"], "peer_request")
        self.assertEqual(blocked["details"]["declined_request_id"], request_id)
        self.assertEqual(len(self.metadata()["tasks"]), 0)

        changed = self.assign_ok(values=content(title="Wire the invoicing webhook"))
        self.assertEqual(changed["data"]["task"]["state"], "drafting")

    def test_a_task_refusal_blocks_the_same_content_as_a_peer_request(self):
        self.assign_ok()
        payload = self.payload(self.decline(f"{DEVELOPER}-T1", "Conflicts with my leave"), 0)
        self.assertIs(payload["ok"], True, payload)
        self.ok("draft", "init", "--sprint", SPRINT, "--actor", OTHER, env=self.env())

        blocked = self.payload(self.request_create(), 2)
        self.assertIs(blocked["ok"], False, blocked)
        self.assertEqual(blocked["code"], "REQUEST_DECLINED_BEFORE")
        self.assertEqual(blocked["details"]["refused_source"], "task_assign")
        self.assertEqual(blocked["details"]["previous"], f"{DEVELOPER}-T1")

        changed = self.payload(
            self.request_create(values=content(title="Wire the invoicing webhook")), 0
        )
        self.assertIs(changed["ok"], True, changed)
