import unittest

from trading.btc_style_research import D, HOUR
from trading.btc_swing_downside import accepts, marked_downside, predict
from trading.btc_swing_single_position import HOLD, LAG


class SwingDownsideTests(unittest.TestCase):
    def test_downside_sees_intrahold_loss_even_if_trade_recovers(self):
        candles = {at: (D(100),) for at in range(LAG, LAG + HOLD + HOUR, HOUR)}
        candles[LAG + 24 * HOUR] = (D(90),)
        candles[LAG + HOLD] = (D(110),)
        candles[LAG + HOLD + HOUR] = (D(1),)
        self.assertAlmostEqual(marked_downside(candles, 0), 1023.3696, places=4)

    def test_heads_are_decoded_independently_and_downside_cannot_be_negative(self):
        artifact = {"center": [0], "scale": [1], "trees": [],
                    "target_centers": [10, 200], "target_scales": [5, 100],
                    "layers": [{"weights": [[2], [-3]], "bias": [0, 0]}]}
        self.assertEqual(predict(artifact, [1]), (20, 0))

    def test_risk_limit_filters_positive_forecasts(self):
        self.assertTrue(accepts({"expected_bps": 10, "risk_bps": 500}))
        self.assertFalse(accepts({"expected_bps": 10, "risk_bps": 501}))
        self.assertFalse(accepts({"expected_bps": 0, "risk_bps": 50}))
