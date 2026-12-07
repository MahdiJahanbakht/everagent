"""Shared harness for the tasklib CLI suite.

Every test drives the public CLI as a subprocess against a throwaway vault and
asserts the JSON envelope, the exit code, and the files on disk — never a
private function.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CLI = Path(__file__).resolve().parents[1] / "cli.py"

ENVELOPE_FIELDS = [
    "ok",
    "code",
    "message",
    "details",
    "warnings",
    "data",
    "dry_run",
]

CLEAN_ENV_KEYS = ("MM_ADMIN_USERS", "VAULT_PATH", "SPRINT_REGISTRY")


class CliTestCase(unittest.TestCase):
    """Base test: a temp vault plus helpers to invoke and unpack the CLI."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.vault = self.root / "vault"
        (self.vault / "01_Sprints").mkdir(parents=True)
        self.sprint_root = self.vault / "01_Sprints"

    def environment(self, env=None) -> dict[str, str]:
        base = {key: value for key, value in os.environ.items() if key not in CLEAN_ENV_KEYS}
        base.update(env or {})
        return base

    def cli(self, *args, env=None, cwd=None):
        base = self.environment(env)
        return subprocess.run(
            [sys.executable, str(CLI), *args],
            capture_output=True,
            text=True,
            env=base,
            cwd=str(cwd or self.root),
        )

    def vault_cli(self, *args, env=None):
        """Invoke the CLI with this test's vault as the target."""
        return self.cli(*args, "--vault", str(self.vault), env=env)

    def payload(self, result, expected_exit=0) -> dict:
        self.assertEqual(result.returncode, expected_exit, result.stderr)
        lines = [line for line in result.stdout.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, f"expected exactly one envelope, got: {result.stdout!r}")
        payload = json.loads(lines[0])
        self.assertEqual(list(payload), ENVELOPE_FIELDS, payload)
        self.assertIsInstance(payload["message"], str)
        self.assertIsInstance(payload["details"], dict)
        self.assertIsInstance(payload["warnings"], list)
        self.assertIsInstance(payload["data"], dict)
        self.assertIsInstance(payload["dry_run"], bool)
        return payload

    def ok(self, *args, env=None) -> dict:
        payload = self.payload(self.vault_cli(*args, env=env), 0)
        self.assertIs(payload["ok"], True, payload)
        return payload

    def fail(self, code, *args, env=None, exit_code=2) -> dict:
        payload = self.payload(self.vault_cli(*args, env=env), exit_code)
        self.assertIs(payload["ok"], False, payload)
        self.assertEqual(payload["code"], code, payload)
        return payload

    # ── Fixtures ────────────────────────────────────────────────────────────

    def admin_env(self, *admins: str) -> dict:
        return {"MM_ADMIN_USERS": ",".join(admins or ("admin",))}

    def write_feature(self, text: str) -> Path:
        path = self.sprint_root / ".task-feature.yaml"
        path.write_text(text, encoding="utf-8")
        return path

    def feature_mode(self, mode="live", actor="admin") -> dict:
        return self.ok(
            "feature",
            "mode",
            "--mode",
            mode,
            "--actor",
            actor,
            env=self.admin_env(actor),
        )

    def make_live(self) -> None:
        self.feature_mode("live")

    def record(self) -> Path:
        return self.sprint_root / ".task-sample.json"

    def read_record(self) -> dict:
        return json.loads(self.record().read_text(encoding="utf-8"))

    def assert_no_temp_files(self, directory: Path | None = None) -> None:
        directory = directory or self.sprint_root
        leftovers = [p.name for p in directory.iterdir() if p.name.endswith(".tmp")]
        self.assertEqual(leftovers, [], f"temp files left behind in {directory}")
