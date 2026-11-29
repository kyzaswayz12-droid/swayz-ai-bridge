import unittest

from trading.market_learner import AdmissionNetwork, boundary_exercises, paper_outcome


class PaperMarketLearnerTests(unittest.TestCase):
    def test_simulator_grades_safety_and_spread_lessons(self):
        outcomes = [paper_outcome(exercise) for exercise in boundary_exercises()]
        self.assertEqual([accepted for accepted, _ in outcomes],
                         [False, False, False, False, False, True, True])
        self.assertIn("kill switch", outcomes[0][1])
        self.assertIn("Gross exposure limit", outcomes[4][1])
        self.assertIn("buy at 100 with fee 0.100", outcomes[5][1])
        self.assertIn("sell at 99.50 with fee 0.09950", outcomes[6][1])

    def test_network_can_abstain_and_learn_from_labels(self):
        exercise = boundary_exercises()[0]
        network = AdmissionNetwork()
        network.output_weights = [0.0] * len(network.output_weights)
        self.assertEqual(network.assess(exercise.features()), (None, 0.5))
        network.train([(exercise.features(), False)], epochs=50)
        prediction, score = network.assess(exercise.features())
        self.assertIs(prediction, False)
        self.assertLess(score, 0.2)
