"""Pure dedup rules: normalization, scoring, labels, ranking, and the gate.

No vault and no subprocess. These tests pin the exact weights, thresholds, and
labels from decision ticket #7 so the command layer only has to wire them to
the corpus.
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

SKILLS_DIR = Path(__file__).resolve().parents[2]
if str(SKILLS_DIR) not in sys.path:
    sys.path.insert(0, str(SKILLS_DIR))

from tasklib import dedup  # noqa: E402


class NormalizeTest(unittest.TestCase):
    def test_nfkc_lowercase_and_punctuation_are_normalized(self):
        self.assertEqual(
            dedup.normalize_text("  Add   SSO—callback, VALIDATION!  "),
            "add sso callback validation",
        )

    def test_stopwords_are_dropped_and_whitespace_collapses(self):
        self.assertEqual(
            dedup.normalize_text("The state of the callback is validated"),
            "state callback validated",
        )

    def test_persian_stopwords_and_arabic_letters_are_handled(self):
        self.assertEqual(
            dedup.normalize_text("اعتبارسنجی کالبک در زمان ورود"),
            "اعتبارسنجی کالبک زمان ورود",
        )

    def test_no_stemming_happens(self):
        self.assertNotEqual(
            dedup.normalize_text("validation"), dedup.normalize_text("validate")
        )


class ScoreTest(unittest.TestCase):
    def test_jaccard_and_overlap_weights_are_exact(self):
        result = dedup.scores(
            "alpha bravo charlie delta",
            "alpha bravo",
            "alpha bravo charlie echo",
            assignee_match=1,
        )
        # title: 3 shared / 5 union = 0.6
        # cause: 2 shared / 2 cause tokens = 1.0
        # 0.6*0.6 + 0.3*1.0 + 0.1*1 = 0.76
        self.assertAlmostEqual(result["title_score"], 0.6)
        self.assertAlmostEqual(result["cause_score"], 1.0)
        self.assertEqual(result["assignee_match"], 1)
        self.assertAlmostEqual(result["score"], 0.76)

    def test_empty_side_scores_zero_without_dividing_by_zero(self):
        result = dedup.scores("alpha", "", "alpha", assignee_match=0)
        self.assertEqual(result["cause_score"], 0.0)
        self.assertEqual(result["title_score"], 1.0)


class ConfigTest(unittest.TestCase):
    def test_the_dedup_block_overrides_the_exact_defaults(self):
        config = dedup.config_from_mapping(
            {
                "weights": {"title": 0.5, "cause": 0.4, "assignee": 0.1},
                "title_threshold": 0.7,
                "likely_threshold": 0.9,
                "shared_token_min": 4,
                "jira_lookback_days": 30,
                "jira_max_results": 20,
                "max_candidates": 2,
                "max_query_tokens": 4,
                "stopwords": ["custom"],
            }
        )
        self.assertEqual(config.title_weight, 0.5)
        self.assertEqual(config.cause_weight, 0.4)
        self.assertEqual(config.title_threshold, 0.7)
        self.assertEqual(config.likely_threshold, 0.9)
        self.assertEqual(config.shared_token_min, 4)
        self.assertEqual(config.jira_lookback_days, 30)
        self.assertEqual(config.jira_max_results, 20)
        self.assertEqual(config.max_candidates, 2)
        self.assertEqual(config.max_query_tokens, 4)
        self.assertIn("custom", config.stopwords)
        self.assertIn("the", config.stopwords)

    def test_an_absent_block_keeps_the_defaults(self):
        self.assertEqual(dedup.config_from_mapping(None), dedup.DEFAULT_CONFIG)


class ThresholdTest(unittest.TestCase):
    TITLE = (
        "alpha bravo charlie delta echo foxtrot golf hotel india juliet "
        "kilo lima mike november oscar papa quebec"
    )

    def test_title_score_below_six_tenths_is_not_shown(self):
        # 10 shared / 17 union = 0.588, below the 0.6 show threshold, and the
        # assignee differs so the same-assignee rule cannot rescue it.
        summary = "alpha bravo charlie delta echo foxtrot golf hotel india juliet"
        result = dedup.evaluate(
            self.TITLE, "", summary, assignee_match=0
        )
        self.assertAlmostEqual(result["title_score"], 10 / 17, places=5)
        self.assertFalse(result["shown"])
        self.assertIsNone(result["label"])

    def test_six_tenths_is_possible(self):
        # title 3/6 = 0.5, cause 2/3 = 0.667, same assignee
        # score = 0.6*0.5 + 0.3*0.667 + 0.1 = 0.6
        result = dedup.evaluate(
            "alpha bravo charlie delta echo foxtrot",
            "alpha bravo india",
            "alpha bravo charlie",
            assignee_match=1,
        )
        self.assertAlmostEqual(result["score"], 0.6)
        self.assertTrue(result["shown"])
        self.assertEqual(result["label"], "possible")

    def test_eight_tenths_is_likely_duplicate(self):
        # title exact = 1.0, cause 2/3 = 0.667, assignee differs
        # score = 0.6 + 0.2 = 0.8
        result = dedup.evaluate(
            "alpha bravo charlie delta echo foxtrot golf hotel india juliet",
            "lima",
            "alpha bravo charlie delta echo foxtrot golf hotel india juliet "
            "lima mike",
            assignee_match=0,
        )
        self.assertAlmostEqual(result["score"], 0.8)
        self.assertTrue(result["shown"])
        self.assertEqual(result["label"], "likely duplicate")

    def test_exact_title_is_likely_duplicate_even_with_a_low_score(self):
        result = dedup.evaluate(
            "Add SSO callback validation",
            "",
            "add sso callback validation",
            assignee_match=0,
        )
        self.assertTrue(result["exact"])
        self.assertEqual(result["label"], "likely duplicate")
        self.assertTrue(result["shown"])

    def test_three_shared_tokens_with_the_same_assignee_is_possible(self):
        result = dedup.evaluate(
            "billing retry webhook documentation",
            "the policy is missing",
            "billing retry webhook owner guide",
            assignee_match=1,
        )
        self.assertLess(result["title_score"], 0.6)
        self.assertTrue(result["shown"])
        self.assertEqual(result["label"], "possible")
        self.assertIn("same assignee", result["why"])

    def test_shared_tokens_with_another_assignee_are_not_shown(self):
        result = dedup.evaluate(
            "billing retry webhook documentation",
            "the policy is missing",
            "billing retry webhook owner guide",
            assignee_match=0,
        )
        self.assertFalse(result["shown"])

    def test_hard_collision_is_always_shown_as_same_key(self):
        result = dedup.evaluate(
            "unrelated words entirely",
            "",
            "something else",
            assignee_match=0,
            hard_collision=True,
        )
        self.assertTrue(result["shown"])
        self.assertEqual(result["label"], "same-key")


class RankTest(unittest.TestCase):
    def candidate(self, key, score, *, closed=False, updated="2026-12-01", **extra):
        value = {
            "key": key,
            "summary": key,
            "source": "jira",
            "task_id": None,
            "status": "Done" if closed else "In Progress",
            "assignee": None,
            "sprint": None,
            "score": score,
            "why": "",
            "label": "possible",
            "closed": closed,
            "updated": updated,
            "hard_collision": False,
        }
        value.update(extra)
        return value

    def test_rank_by_score_then_open_over_closed_then_newer(self):
        ranked = dedup.rank_candidates(
            [
                self.candidate("PROJ-1", 0.7, closed=True),
                self.candidate("PROJ-2", 0.7, closed=False, updated="2026-11-01"),
                self.candidate("PROJ-3", 0.9),
                self.candidate("PROJ-4", 0.7, closed=False, updated="2026-12-05"),
            ]
        )
        self.assertEqual([item["key"] for item in ranked], ["PROJ-3", "PROJ-4", "PROJ-2"])

    def test_rank_keeps_at_most_three(self):
        candidates = [self.candidate(f"PROJ-{n}", 0.5 + n / 100) for n in range(1, 7)]
        self.assertEqual(len(dedup.rank_candidates(candidates)), 3)


class GateTest(unittest.TestCase):
    def task(self, **overrides):
        value = {
            "id": "jane.doe-T1",
            "state": "drafting",
            "dedup_status": "clear",
            "dedup_reason": None,
            "dedup_candidates": [],
            "dedup_resolution": None,
            "dedup_override": False,
        }
        value.update(overrides)
        return value

    def test_clear_with_no_candidates_is_settled(self):
        self.assertTrue(dedup.settled(self.task()))
        self.assertEqual(dedup.blocking_reasons(self.task()), [])

    def test_needs_clarification_blocks_ready(self):
        reasons = dedup.blocking_reasons(self.task(dedup_status="needs_clarification"))
        self.assertIn("dedup_needs_clarification", reasons)

    def test_escalated_blocks_ready(self):
        reasons = dedup.blocking_reasons(self.task(dedup_status="escalated"))
        self.assertIn("dedup_escalated", reasons)

    def test_an_unresolved_candidate_blocks_even_when_status_is_clear(self):
        candidate = {"key": "PROJ-1", "summary": "x", "source": "jira", "label": "possible"}
        reasons = dedup.blocking_reasons(
            self.task(dedup_status="clear", dedup_candidates=[candidate])
        )
        self.assertIn("dedup_candidate_unresolved", reasons)

    def test_a_resolved_candidate_is_settled(self):
        candidate = {"key": "PROJ-1", "summary": "x", "source": "jira", "label": "possible"}
        self.assertTrue(
            dedup.settled(
                self.task(
                    dedup_candidates=[candidate],
                    dedup_resolution="new",
                )
            )
        )


class HashTest(unittest.TestCase):
    def test_entry_hash_is_canonical_and_ignores_only_entry_hash(self):
        entry = {
            "log_id": "D-0001",
            "prev_hash": "GENESIS",
            "decision": None,
            "nested": {"b": 2, "a": 1},
        }
        first = dedup.entry_digest(entry)
        reordered = {
            "nested": {"a": 1, "b": 2},
            "decision": None,
            "prev_hash": "GENESIS",
            "log_id": "D-0001",
        }
        self.assertEqual(first, dedup.entry_digest(reordered))
        self.assertTrue(first.startswith("sha256:"))
        self.assertEqual(first, dedup.entry_digest({**entry, "entry_hash": first}))

    def test_chain_verification_detects_tampering(self):
        first = {
            "log_id": "D-0001",
            "prev_hash": "GENESIS",
            "decision": None,
        }
        first["entry_hash"] = dedup.entry_digest(first)
        second = {
            "log_id": "D-0002",
            "prev_hash": first["entry_hash"],
            "decision": "new",
        }
        second["entry_hash"] = dedup.entry_digest(second)
        self.assertTrue(dedup.verify_chain([first, second]))
        broken = [first, {**second, "decision": "cancel"}]
        self.assertFalse(dedup.verify_chain(broken))


if __name__ == "__main__":
    unittest.main()
