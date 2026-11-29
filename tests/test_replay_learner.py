from datetime import datetime
from decimal import Decimal as D
from io import StringIO
import unittest

from trading.engine import Instrument, Market
from trading.market_replay import replay
from trading.replay_learner import ReplayDataset, train_from_replays


BTC = Instrument("BTC/USD", Market.CRYPTO, "USD")


def dataset(day):
    quotes = StringIO(f"""timestamp,bid,ask
2026-11-{day:02d}T14:30:00Z,99.50,100
2026-11-{day:02d}T14:30:10Z,100,100.50
""")
    orders = StringIO(f"""timestamp,order_id,side,quantity
2026-11-{day:02d}T14:29:59Z,early,buy,1
2026-11-{day:02d}T09:30:01-05:00,fill,buy,2
2026-11-{day:02d}T14:30:11Z,oversize,buy,50
""")
    observations = []
    result = replay(quotes, orders, instrument=BTC, continuous=True, on_order=observations.append)
    return ReplayDataset(result, observations)


class ReplayLearnerTests(unittest.TestCase):
    def test_observation_uses_pre_order_state_and_normalizes_local_timestamp(self):
        result = dataset(17)
        early, fill, oversize = result.observations
        self.assertIsNone(early.quote)
        self.assertEqual(fill.at.isoformat(), "2026-11-17T14:30:01+00:00")
        self.assertEqual(fill.position, D(0))
        self.assertEqual(oversize.position, D(2))
        self.assertEqual([outcome for _, outcome in result.examples()], [True, False])

    def test_training_excludes_missing_quotes_and_reports_in_local_hours(self):
        _, report = train_from_replays(dataset(17), dataset(18))
        self.assertEqual(report["training_examples"], 2)
        self.assertEqual(report["held_out"]["exercises"], 2)
        self.assertEqual(report["orders_with_no_quote_excluded"], {"training": 1, "held_out": 1})
        self.assertEqual(report["held_out_local_hours"]["America/New_York"]["09:00 -0500"]["exercises"], 2)

    def test_cannot_train_and_evaluate_on_overlapping_data(self):
        with self.assertRaisesRegex(ValueError, "end before"):
            train_from_replays(dataset(17), dataset(17))

    def test_midnight_carries_positions_and_updates_the_daily_loss_reference(self):
        quotes = StringIO("""timestamp,bid,ask
2026-11-17T23:59:50Z,99.50,100
2026-11-18T00:00:05Z,100,100.50
""")
        orders = StringIO("""timestamp,order_id,side,quantity
2026-11-17T23:59:55Z,buy,buy,2
2026-11-18T00:00:06Z,sell,sell,2
""")
        observations = []
        report = replay(quotes, orders, instrument=BTC, continuous=True, on_order=observations.append)
        self.assertEqual(report["filled_orders"], 2)
        self.assertEqual(observations[1].position, D(2))
        self.assertEqual(observations[1].day_start_equity, D("9998.80"))
        self.assertEqual(report["ended_at_utc"], datetime.fromisoformat("2026-11-18T00:00:06Z"))
