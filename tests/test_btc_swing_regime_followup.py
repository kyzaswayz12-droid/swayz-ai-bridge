from types import SimpleNamespace
import unittest

import numpy as np

from trading.btc_swing_horizon_sweep import HORIZONS, pooled_intervals
from trading.btc_swing_regime_followup import HOUR, LAG, WAIT, wait_order


class RegimeFollowupTests(unittest.TestCase):
    def test_resting_limit_requires_trade_through_and_recognizes_at_close(self):
        signal = HOUR
        submit = signal + LAG
        candles = {signal - HOUR: (100, 100), submit: (100, 100)}
        bars = {submit: SimpleNamespace(low=99), submit + HOUR: SimpleNamespace(low=98.9)}
        self.assertEqual(
            wait_order(candles, bars, signal, 0.02, False),
            (submit + 2 * HOUR, 99, "hypothetical_passive", 0),
        )

    def test_timeout_variants_include_skip_or_market_at_expiry(self):
        signal = HOUR
        submit = signal + LAG
        expires = submit + WAIT
        candles = {signal - HOUR: (100, 100), submit: (100, 100), expires: (102, 102)}
        bars = {at: SimpleNamespace(low=99) for at in range(submit, expires, HOUR)}
        self.assertEqual(wait_order(candles, bars, signal, 0.02, False), (expires, None, "timeout_skip", 0))
        self.assertEqual(wait_order(candles, bars, signal, 0.02, True), (expires, 102, "market", 3))

    def test_shape_passes_for_consistent_positive_linear_excess(self):
        curve = 4 + 0.5 * np.asarray(HORIZONS)
        _, _, shape = pooled_intervals([[(curve, 1), (curve, 1)]], np.random.default_rng(42), curve)
        self.assertAlmostEqual(shape["slope_bps_per_hour"], 0.5)
        self.assertAlmostEqual(shape["r_squared"], 1)
        self.assertTrue(shape["consistent_with_protocol"])
