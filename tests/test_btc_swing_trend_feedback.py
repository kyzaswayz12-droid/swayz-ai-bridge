import unittest

from trading.btc_style_research import D, HOUR
from trading.btc_swing_trend_feedback import (
    TREND_HOURS, broader_trend, cautious_shift, corrections_before, error_summary,
)


class SwingTrendFeedbackTests(unittest.TestCase):
    def test_cautious_correction_halves_small_errors_and_caps_large_errors(self):
        for bias, expected in ((0, 0), (10, 5), (-10, -5), (140, 25), (-80, -25)):
            self.assertEqual(cautious_shift(bias), expected)

    def test_trend_uses_completed_bars_and_rejects_gaps(self):
        decision_hour = TREND_HOURS + 1
        candles = {hour * HOUR: (D(100), D(100), D(1)) for hour in range(decision_hour + 1)}
        candles[TREND_HOURS * HOUR] = (D(100), D(105), D(1))
        candles[decision_hour * HOUR] = (D(100), D(1), D(1))
        self.assertEqual(broader_trend(candles, decision_hour * HOUR), 500)
        del candles[HOUR]
        self.assertIsNone(broader_trend(candles, decision_hour * HOUR))

    def test_feedback_uses_only_outcomes_available_before_fold(self):
        rows = [
            {"regime": "up", "outcome_at": 1, "actual_bps": 20, "predicted_bps": 10},
            {"regime": "up", "outcome_at": 2, "actual_bps": -20, "predicted_bps": 10},
            {"regime": "up", "outcome_at": 3, "actual_bps": 1000, "predicted_bps": 0},
            {"regime": "flat_or_down", "outcome_at": 1, "actual_bps": -10, "predicted_bps": 5},
        ]
        self.assertEqual(corrections_before(rows, 2), {
            "up": {"examples": 1, "shift_bps": 10},
            "flat_or_down": {"examples": 1, "shift_bps": -15},
        })

    def test_error_counts_skip_unknown_outcomes(self):
        rows = [
            {"actual_bps": -10, "predicted_bps": 5},
            {"actual_bps": 10, "predicted_bps": 0},
            {"actual_bps": None, "predicted_bps": 10},
        ]
        self.assertEqual(error_summary(rows, "predicted_bps"), {
            "completed": 2, "false_buy": 1, "missed_positive": 1, "mean_absolute_error_bps": 12.5,
        })
