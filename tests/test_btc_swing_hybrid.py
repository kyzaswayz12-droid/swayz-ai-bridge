import unittest
from math import tanh

from trading.btc_style_research import D, HOUR
from trading.btc_swing_hybrid import example_features, forecast, neural_inputs


class SwingHybridTests(unittest.TestCase):
    def test_tree_leaf_changes_the_neural_forecast(self):
        artifact = {
            "center": [0], "scale": [1], "target_center": 3, "target_scale": 5,
            "trees": [{"nodes": [{"left": 1, "right": 2, "feature": 0, "threshold": 1},
                                 {"left": -1}, {"left": -1}], "leaves": [1, 2]}],
            "layers": [{"weights": [[0, 1, -1]], "bias": [0]}, {"weights": [[2]], "bias": [0]}],
        }
        self.assertEqual(neural_inputs(artifact, [1]), [1, 1, 0])
        self.assertEqual(neural_inputs(artifact, [2]), [2, 0, 1])
        self.assertAlmostEqual(forecast(artifact, [1]), 3 + 10 * tanh(1))
        self.assertAlmostEqual(forecast(artifact, [2]), 3 - 10 * tanh(1))

    def test_features_ignore_the_candle_that_has_not_closed(self):
        decision = 721 * HOUR
        candles = {hour * HOUR: (D(100), D(100), D(1)) for hour in range(722)}
        candles[720 * HOUR] = (D(100), D(105), D(1))
        candles[decision] = (D(100), D(1), D(1))
        self.assertEqual(example_features(candles, decision, (-55, 47, 0, 3, 0, 1)),
                         (-55, 500, 500, 47, 3, 0))
