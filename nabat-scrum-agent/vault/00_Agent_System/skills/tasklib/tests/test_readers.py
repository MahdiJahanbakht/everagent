"""Every failure declares the reader it is for (ADR 0004).

Structural, not behavioural: the runtime envelope is covered by
``test_envelope.py``; this module proves the declarations cannot drift.

  * every concrete :class:`TaskError` subclass declares a reader — an unmarked
    class fails here, so a new failure cannot silently default;
  * a class that owns a code declares the reader the manifest gives that code;
  * every declared manifest code carries a reader, and only the ``ok`` code is
    ``null``;
  * the serialiser resolves a failure envelope's reader from its code.
"""

from __future__ import annotations

import unittest

from .support import ENVELOPE_FIELDS, CliTestCase

# Import every module that declares a TaskError subclass so the class walk sees
# the whole tree. ``cli`` imports most of the command layer already.
from tasklib import capacity, configfile, envelope  # noqa: E402
from tasklib import faults, manifest as manifest_module, metrics  # noqa: E402
from tasklib import notify, plan, writer  # noqa: E402
from tasklib import commands  # noqa: E402
from tasklib.commands import faults as fault_commands  # noqa: E402
from tasklib.commands import metrics as metric_commands  # noqa: E402
from tasklib.errors import READERS, TaskError  # noqa: E402
from tasklib.transports import jira, jira_write  # noqa: E402


def _tree(root: type[TaskError]) -> list[type[TaskError]]:
    found: list[type[TaskError]] = []
    for child in root.__subclasses__():
        found.append(child)
        found.extend(_tree(child))
    return found


def _unmarked(classes) -> list[type[TaskError]]:
    return [cls for cls in classes if getattr(cls, "reader", None) not in READERS]


class ReaderDeclarationTest(unittest.TestCase):
    def setUp(self):
        self.registry = manifest_module.api()

    def test_every_concrete_error_class_declares_a_reader(self):
        self.assertEqual(_unmarked(_tree(TaskError)), [])

    def test_the_base_class_has_no_silent_default_reader(self):
        # A subclass that declares nothing inherits this ``None`` and fails the
        # check above; the value is the guard, not documentation.
        self.assertIsNone(TaskError.reader)

    def test_the_structural_check_rejects_a_class_without_a_reader(self):
        class Unmarked:
            code = "INTERNAL_ERROR"

        self.assertEqual(_unmarked([Unmarked]), [Unmarked])

    def test_every_class_that_owns_a_code_matches_the_manifest_reader(self):
        codes = self.registry.codes
        for cls in _tree(TaskError):
            owned = cls.__dict__.get("code")
            if owned is None or owned not in codes:
                continue
            self.assertEqual(cls.reader, codes[owned]["reader"], cls.__name__)

    def test_the_reader_vocabulary_is_the_three_readers(self):
        self.assertEqual(self.registry.readers(), READERS)
        self.assertEqual(READERS, ("person", "operator", "agent"))


class ManifestReaderTest(CliTestCase):
    def setUp(self):
        super().setUp()
        self.registry = manifest_module.api()
        self.codes = self.registry.codes

    def test_every_declared_code_carries_a_reader(self):
        for name, entry in self.codes.items():
            self.assertIn("reader", entry, name)
            if entry["ok"]:
                self.assertIsNone(entry["reader"], name)
            else:
                self.assertIn(entry["reader"], READERS, name)

    def test_only_the_ok_code_has_no_reader(self):
        self.assertEqual(
            [name for name, entry in self.codes.items() if entry["reader"] is None],
            ["DRY_RUN"],
        )

    def test_a_failure_envelope_takes_its_reader_from_the_code(self):
        for name, entry in self.codes.items():
            if entry["ok"]:
                continue
            built = envelope.failure(name, "a diagnostic")
            self.assertEqual(built.reader, entry["reader"], name)
            envelope.validate(built, self.registry)

    def test_a_success_envelope_carries_no_reader(self):
        built = envelope.ok("done")
        self.assertIsNone(built.reader)
        envelope.validate(built, self.registry)

    def test_the_validator_refuses_an_unreader_failure_and_a_readered_success(self):
        unmarked = envelope.Envelope(
            ok=False, code="TASK_NOT_FOUND", reader=None, message="no task"
        )
        with self.assertRaises(ValueError):
            envelope.validate(unmarked, self.registry)
        marked_success = envelope.Envelope(ok=True, code=None, reader="person", message="ok")
        with self.assertRaises(ValueError):
            envelope.validate(marked_success, self.registry)

    def test_the_serialiser_keeps_reader_beside_code(self):
        self.assertEqual(envelope.FIELDS, tuple(ENVELOPE_FIELDS))
