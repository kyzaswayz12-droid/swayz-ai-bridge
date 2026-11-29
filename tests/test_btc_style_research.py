from datetime import datetime, timezone
import unittest

from trading.btc_style_research import D, HOUR, candle_outcome, net_result, swing_cases


class BtcStyleResearchTests(unittest.TestCase):
    def test_short_pays_borrow_and_profitable_direction_is_inverted(self):
        long = net_result(D("100000"), D("99000"), D("0.1"), D("0.099"), "long", 24 * HOUR)
        short = net_result(D("100000"), D("99000"), D("0.1"), D("0.099"), "short", 24 * HOUR)
        self.assertLess(long["net_bps"], 0)
        self.assertGreater(short["net_bps"], 0)
        self.assertGreater(D(short["borrow_usd"]), 0)
        self.assertEqual(D(long["borrow_usd"]), 0)

    def test_flat_candle_uses_spread_proxy_and_fees_in_both_directions(self):
        for side in ("long", "short"):
            outcome = candle_outcome(D("100000"), D("100000"), side, 24 * HOUR)
            self.assertLess(outcome["net_bps"], -25)

    def test_swing_does_not_cross_split_or_use_yet_unavailable_close(self):
        start = int(datetime(2026, 6, 27, tzinfo=timezone.utc).timestamp())
        candles = {start + n * HOUR: (D(100 + n), D(100), D(10)) for n in range(120)}
        rows = list(swing_cases(candles))
        fit = [row for row in rows if row["split"] == "fit"]
        self.assertTrue(fit)
        # A later validation entry cannot supply a label for a June decision.
        self.assertFalse(any(row["day"] == "2026-06-30" and row["style"] == "swing_24h" for row in fit))
        self.assertTrue(all(row["features"][0] == 0 for row in rows))
