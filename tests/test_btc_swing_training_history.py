import unittest
from unittest.mock import patch

from trading.btc_swing_single_position import D, HOLD, LAG, utc_day
from trading.btc_swing_training_history import predict, replay


class SwingTrainingHistoryTests(unittest.TestCase):
    def test_extra_history_cannot_include_dates_inside_the_baseline(self):
        old_start = utc_day("2024-12-01")
        with self.assertRaisesRegex(ValueError, "must precede"):
            replay({}, {old_start: ()}, {})

    def test_overlapping_histories_are_rejected(self):
        at = utc_day("2024-01-01")
        with self.assertRaisesRegex(ValueError, "must precede"):
            replay({at: ()}, {at: ()}, {})

    def test_action_score_and_large_loss_risk_have_separate_outputs(self):
        model = {"action": {"center": [0], "scale": [1], "trees": [], "classes": [0, 1],
                            "layers": [{"weights": [[1]], "bias": [0]}]},
                 "risk": {"center": [0], "scale": [1], "weights": [-1], "bias": 0}}
        score, risk = predict(model, [2])
        self.assertGreater(score, 0.5)
        self.assertLess(risk, 0.5)

    def test_replay_keeps_candidate_time_for_nonoverlapping_risk_metrics(self):
        at = utc_day("2026-08-01")
        short = {at + LAG: (D(100),), at + LAG + HOLD: (D(110),)}
        extra = {utc_day("2024-01-01"): (D(90),)}
        reference = {"2026-08-01": {"end_exclusive": "2026-09-01", "forecasts": [{"at": at}]}}
        row = {"at": at, "price": [-3, 1], "event": False}
        with patch("trading.btc_swing_training_history.training_rows", return_value=[row]), \
             patch("trading.btc_swing_training_history.fit_policy", return_value={}), \
             patch("trading.btc_swing_training_history.predict", return_value=(0.9, 0.1)):
            period = replay(short, extra, reference)["2026-08-01"]
        self.assertEqual(period["risk_nonoverlapping"]["expanded"]["rows"], 1)
        self.assertEqual(period["policies"]["expanded"]["base"]["closed"], 1)
