import unittest

import numpy as np

from trading.btc_swing_horizon_sweep import one_position, percentile_thresholds
from trading.btc_swing_single_position import D, HOUR, LAG


class SwingHorizonSweepTests(unittest.TestCase):
    def test_same_entries_are_filtered_only_in_portfolio_view(self):
        horizon = 6 * HOUR
        proposed = [0, HOUR, LAG + horizon]
        available = {at + offset: (D(100),) for at in proposed for offset in (LAG, LAG + horizon)}
        self.assertEqual(one_position(proposed, available, horizon), [0, LAG + horizon])

    def test_max_adjustment_uses_joint_draws_across_horizons(self):
        placebo = np.array([[1., 2.], [3., 4.], [5., 0.]])
        summary = percentile_thresholds([1.5, 3.5], placebo)
        self.assertEqual(summary["centered_placebo_max_bps"], [0, 2, 2])
        self.assertEqual(summary["adjusted_upper_tail_fraction"], [0.75, 0.25])
