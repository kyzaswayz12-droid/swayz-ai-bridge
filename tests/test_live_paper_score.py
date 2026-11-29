from decimal import Decimal
import io
from unittest import TestCase
from unittest.mock import Mock

from trading.depth_replay import Depth, sample_books
from trading.live_paper_score import DECISION_OFFSET, MINUTE, SECOND, estimate


class LivePaperScoreTests(TestCase):
    def setUp(self):
        self.minute = 60 * MINUTE
        self.network = Mock()
        self.network.forward.return_value = ((), (), 0.65)
        times = [self.minute - offset * MINUTE - 1 for offset in range(16)]
        times.append(self.minute + SECOND - 1)
        book = lambda at: Depth(at, ((Decimal("99.99"), Decimal("1")),),
                                ((Decimal("100"), Decimal("1")),))
        self.books = {venue: {at: book(at) for at in times} for venue in ("coinbase", "kraken")}
        self.volumes = {("coinbase", self.minute - 1): Decimal("0.2")}

    def test_future_book_changes_outcome_but_not_model_features(self):
        first = estimate(self.network, "coinbase", self.minute, self.books, self.volumes)
        first_features = self.network.forward.call_args.args
        arrival = self.minute + SECOND - 1
        self.books["coinbase"][arrival] = Depth(arrival, ((Decimal("99.99"), Decimal(1)),),
                                               ((Decimal("100"), Decimal("0.0002")),))
        second = estimate(self.network, "coinbase", self.minute, self.books, self.volumes)
        self.assertEqual(self.network.forward.call_args.args, first_features)
        self.assertEqual((first["paper_fraction"], second["paper_fraction"]), (1.0, 0.2))
        self.assertEqual(second["predicted_fraction"], 0.65)
        self.assertEqual(first_features[0][-2], 0.25)

    def test_missing_trade_coverage_sits_out_before_model_call(self):
        result = estimate(self.network, "coinbase", self.minute, self.books, {})
        self.assertEqual(result["reason"], "missing_trade_coverage")
        self.network.forward.assert_not_called()

    def test_missing_future_coverage_waits_for_finalized_archive(self):
        del self.books["coinbase"][self.minute + SECOND - 1]
        self.assertIsNone(estimate(self.network, "coinbase", self.minute, self.books, self.volumes))
        self.network.forward.assert_not_called()

    def test_book_replay_cannot_extend_beyond_file_boundary(self):
        stream = io.StringIO("exchange,symbol,timestamp,local_timestamp,is_snapshot,side,price,amount\n"
                            "coinbase,BTC-USD,1,1,true,bid,99,1\n"
                            "coinbase,BTC-USD,1,1,true,ask,100,1\n"
                            "coinbase,BTC-USD,3,3,false,ask,100,2\n"
                            "coinbase,BTC-USD,5,5,false,ask,100,3\n")
        books = sample_books(stream, "coinbase", [4, 8], require_following_event=True)
        self.assertEqual(books[4].asks[0][1], Decimal(2))
        self.assertIsNone(books[8])
