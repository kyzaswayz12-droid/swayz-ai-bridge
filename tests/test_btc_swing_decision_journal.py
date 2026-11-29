import unittest

from trading.btc_swing_decision_journal import decision_reason, journal_rows, selected
from trading.btc_swing_single_position import D, HOLD, HOUR, LAG, iso


class SwingDecisionJournalTests(unittest.TestCase):
    def test_minimum_edge_is_checked_against_the_known_forecast(self):
        row = {"expected": 25, "context": 0.10}
        self.assertTrue(selected(row, 0.25))
        self.assertFalse(selected(row, 0.25, 25))

    def test_risk_limit_and_position_conflict_have_distinct_reasons(self):
        self.assertEqual(decision_reason({"expected": 10, "context": 0.5}, 0.25, False, True),
                         "risk_above_limit")
        self.assertEqual(decision_reason({"expected": 10, "context": 0.1}, 0.25, False, True),
                         "position_pending_or_open")

    def test_skipped_winner_gets_an_outcome_with_a_later_availability_time(self):
        decision = HOUR
        candles = {decision + LAG: (D(100),), decision + LAG + HOLD: (D(110),)}
        row = {"at": decision, "expected": -1, "context": 0.10, "event": False}
        context = {decision: {"price": [1], "macro": [2], "positioning": [3]}}
        model = {"features": ["price", "macro", "positioning"], "trees": [], "threshold": 0.25}
        note, = journal_rows(candles, [row], context, model, [])
        self.assertEqual(note["action"], "sit_out")
        self.assertEqual(note["review_after_close"]["available_at_utc"], iso(decision + LAG + HOLD))
        self.assertEqual(note["review_after_close"]["hindsight_preferred_action_on_setup"], "take")
        self.assertTrue(note["review_after_close"]["better_alternative_executable"])
