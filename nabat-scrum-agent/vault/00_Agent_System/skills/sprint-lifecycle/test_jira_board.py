import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from jira_board import parse_aliases, resolve_board

SCRIPT = Path(__file__).with_name("jira_board.py")

BOARDS = [
    {"id": 36, "name": "NAB-Scrum", "type": "scrum"},
    {"id": 35, "name": "Almas", "type": "scrum"},
    {"id": 29, "name": "NAB board", "type": "kanban"},
    {"id": 27, "name": "IN board", "type": "kanban"},
]


class JiraBoardTest(unittest.TestCase):
    def test_alias_resolves_nabat_scrum_to_nab_scrum(self):
        board = resolve_board(
            BOARDS,
            board_name="nabat-scrum",
            aliases_raw="nabat-scrum=NAB-Scrum",
        )
        self.assertIsNotNone(board)
        self.assertEqual(board["id"], 36)
        self.assertEqual(board["name"], "NAB-Scrum")

    def test_direct_nab_scrum_name_resolves(self):
        board = resolve_board(BOARDS, board_name="NAB-Scrum")
        self.assertIsNotNone(board)
        self.assertEqual(board["id"], 36)

    def test_board_id_takes_precedence_over_alias_and_direct_name(self):
        for name in ("nabat-scrum", "NAB-Scrum"):
            board = resolve_board(
                BOARDS,
                board_id="35",
                board_name=name,
                aliases_raw="nabat-scrum=NAB-Scrum",
            )
            self.assertIsNotNone(board, name)
            self.assertEqual(board["id"], 35, name)
            self.assertEqual(board["name"], "Almas", name)

    def test_kanban_board_id_is_not_selected(self):
        board = resolve_board(BOARDS, board_id="29", board_name="NAB-Scrum")
        self.assertIsNotNone(board)
        self.assertEqual(board["id"], 36)

    def test_unset_configuration_returns_none(self):
        self.assertIsNone(resolve_board(BOARDS))

    def test_aliases_parse_whitespace_and_commas(self):
        aliases = parse_aliases(" nabat-scrum = NAB-Scrum , other=Almas ")
        self.assertEqual(aliases["nabatscrum"], "NAB-Scrum")
        self.assertEqual(aliases["other"], "Almas")

    def test_cli_returns_resolved_board(self):
        with tempfile.TemporaryDirectory() as temporary:
            boards_file = Path(temporary) / "boards.json"
            boards_file.write_text(json.dumps(BOARDS))
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--boards",
                    str(boards_file),
                    "--board-name",
                    "nabat-scrum",
                    "--aliases",
                    "nabat-scrum=NAB-Scrum",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            payload = json.loads(result.stdout)
            self.assertEqual(payload["board"]["id"], 36)

    def test_cli_asks_when_no_board_matches(self):
        with tempfile.TemporaryDirectory() as temporary:
            boards_file = Path(temporary) / "boards.json"
            boards_file.write_text(json.dumps(BOARDS))
            result = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    "--boards",
                    str(boards_file),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 2)
            self.assertIn("available scrum boards", result.stderr)
            self.assertIn("36", result.stderr)
            self.assertIn("NAB-Scrum", result.stderr)


if __name__ == "__main__":
    unittest.main()
