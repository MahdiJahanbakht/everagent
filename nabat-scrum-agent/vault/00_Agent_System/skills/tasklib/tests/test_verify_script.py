"""The hardened verify.sh tasks gate, tested at its own seam.

``verify.sh --self-test`` plants a violation in a temp tree and proves the
single-writer scan fails it, while the real writer, transports, fixture, and
tests pass. It skips inside the image build where the script's repo-relative
path is not present.
"""

from __future__ import annotations

import subprocess
import unittest
from pathlib import Path

VERIFY = Path(__file__).resolve().parents[5] / "verify.sh"


@unittest.skipUnless(VERIFY.is_file(), f"verify.sh not present at {VERIFY}")
class VerifyScriptSelfTest(unittest.TestCase):
    def test_the_static_check_catches_a_planted_violation(self):
        result = subprocess.run(
            ["bash", str(VERIFY), "--self-test"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("planted Jira task-write reference", result.stdout)
        self.assertIn("planted Mattermost REST post", result.stdout)
        self.assertIn("0 failed", result.stdout)

    def test_the_usage_text_documents_the_self_test_and_tasks_section(self):
        text = VERIFY.read_text(encoding="utf-8")
        self.assertIn("--self-test", text)
        self.assertIn("templates verify --all --strict", text)
        self.assertIn("single_writer_scan", text)
        self.assertIn("tasks write --all --dry-run", text)
        self.assertIn("--section config", text)
        self.assertIn("--section policy", text)
        self.assertIn("Collaboration Policy v2", text)
