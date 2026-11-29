import unittest

from trading.btc_swing_single_position import D, HOLD, HOUR, LAG, evaluate


class SwingSinglePositionTests(unittest.TestCase):
    def test_higher_costs_reprice_the_same_trade(self):
        candles = {hour * HOUR: (D(100), D(100), D(1)) for hour in range(200)}
        rows = [(0, {})]
        baseline = evaluate(candles, rows, lambda _: True, 0, 200 * HOUR)
        stressed = evaluate(candles, rows, lambda _: True, 0, 200 * HOUR,
                            fee_rate=D("0.002"), slippage=D("0.0006"))
        self.assertEqual(stressed["trades"][0]["exit_utc"], baseline["trades"][0]["exit_utc"])
        self.assertLess(D(stressed["net_closed_usd"]), D(baseline["net_closed_usd"]))

    def test_overlapping_signals_are_skipped(self):
        candles = {hour * HOUR: (D(100 + hour), D(100), D(1)) for hour in range(200)}
        rows = [(hour * HOUR, {}) for hour in (0, 1, 2, 73, 74)]
        result = evaluate(candles, rows, lambda _: True, 0, 200 * HOUR)
        self.assertEqual(result["closed"], 2)
        self.assertEqual(result["skipped_while_position_pending"], 3)
        self.assertGreater(D(result["net_closed_usd"]), 0)

    def test_missing_exit_delays_exit_without_overlapping_positions(self):
        candles = {hour * HOUR: (D(100), D(100), D(1)) for hour in range(160)}
        del candles[HOLD + LAG]
        rows = [(0, {}), (HOLD + LAG, {})]
        result = evaluate(candles, rows, lambda _: True, 0, 160 * HOUR)
        self.assertEqual(result["closed"], 1)
        self.assertEqual(result["delayed_exits"], 1)
        self.assertEqual(result["skipped_while_position_pending"], 1)
        self.assertLess(D(result["net_closed_usd"]), 0)

    def test_unobserved_exit_remains_open(self):
        candles = {hour * HOUR: (D(100), D(100), D(1)) for hour in range(73)}
        result = evaluate(candles, [(0, {})], lambda _: True, 0, 100 * HOUR)
        self.assertEqual(result["closed"], 0)
        self.assertEqual(result["open_at_end"], 1)
        self.assertIsNone(result["trades"][0]["pnl_usd"])
