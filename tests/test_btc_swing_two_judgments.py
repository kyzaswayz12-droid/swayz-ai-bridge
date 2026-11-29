import unittest

from trading.btc_swing_single_position import HOLD, HOUR, LAG
from trading.btc_swing_two_judgments import WAIT, accept, target_rows, wait_target


class SwingTwoJudgmentsTests(unittest.TestCase):
    def test_wait_label_uses_first_dip_even_if_a_later_dip_earns_more(self):
        first = {"at": HOUR, "price": [-1, 1], "net_usd": -2}
        second = {"at": 2 * HOUR, "price": [-1, 1], "net_usd": 5}
        current = {"at": 0, "price": [1, 1], "net_usd": 1}
        self.assertEqual(wait_target({HOUR: first, 2 * HOUR: second}, 0), (-2, HOUR + LAG + HOLD))
        self.assertEqual(target_rows([current, first, second])[0], (1, -2, HOUR + LAG + HOLD))

    def test_wait_label_is_missing_if_future_observations_are_missing(self):
        no_dips = {at: {"price": [1, 1]} for at in range(HOUR, WAIT + HOUR, HOUR)}
        self.assertEqual(wait_target(no_dips, 0), (0.0, WAIT))
        del no_dips[HOUR]
        self.assertIsNone(wait_target(no_dips, 0))

    def test_same_risk_limit_applies_with_or_without_wait_comparison(self):
        row = {"buy_forecast_usd": 2, "wait_forecast_usd": 3, "risk": 0.1}
        self.assertTrue(accept(row, False))
        self.assertFalse(accept(row, True))
        row["buy_forecast_usd"] = 4
        self.assertTrue(accept(row, True))
        row["risk"] = 0.25
        self.assertFalse(accept(row, False))
        self.assertFalse(accept(row, True))
