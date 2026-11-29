from random import Random
import unittest

from trading.btc_swing_entry_placebo import cost, sample_schedule
from trading.btc_swing_single_position import HOLD, HOUR, LAG


class SwingEntryPlaceboTests(unittest.TestCase):
    def test_placebos_match_strata_and_do_not_overlap_positions(self):
        pools = {"early": [0, HOUR, 2 * HOUR], "late": [HOLD + LAG, HOLD + LAG + 2 * HOUR]}
        draws = list(sample_schedule([0, HOLD + LAG], ["early", "late"], pools, 40, Random(4)))
        self.assertEqual(len(draws), 40)
        self.assertGreater(len(set(draws)), 1)
        for first, second in draws:
            self.assertIn(first, pools["early"])
            self.assertIn(second, pools["late"])
            self.assertGreaterEqual(second - first, HOLD + LAG)

    def test_fee_and_slippage_ladder_deducts_both_sides(self):
        self.assertAlmostEqual(cost(100000, 101000, 0, 0)[1], 100)
        self.assertAlmostEqual(cost(100000, 101000, 10, 0)[0], 0.799)
        self.assertLess(cost(100000, 101000, 10, 3)[0], cost(100000, 101000, 10, 0)[0])
