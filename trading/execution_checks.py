"""Evaluate a paper market order against observed best-level liquidity."""
from bisect import bisect_right
from dataclasses import dataclass
from decimal import Decimal


D = Decimal
SECOND_US = 1_000_000


@dataclass(frozen=True)
class Book:
    available_at_us: int
    received_at_us: int
    bid: Decimal
    ask: Decimal
    bid_size: Decimal
    ask_size: Decimal

    @property
    def midpoint(self):
        return (self.bid + self.ask) / 2

    @property
    def spread_bps(self):
        return (self.ask - self.bid) / self.midpoint * 10_000


class BookHistory:
    def __init__(self, books):
        self.books = sorted(books, key=lambda book: book.available_at_us)
        self.times = [book.available_at_us for book in self.books]

    def at(self, timestamp_us):
        index = bisect_right(self.times, timestamp_us) - 1
        return self.books[index] if index >= 0 else None


def history_from_snapshots(rows, venue):
    return BookHistory(
        Book(int(row["available_at_us"]), int(row["source_received_at_us"]),
             D(row["bid"]), D(row["ask"]), D(row["bid_size_btc"] or "NaN"),
             D(row["ask_size_btc"] or "NaN"))
        for row in rows if row["venue"] == venue
    )


@dataclass(frozen=True)
class ExecutionPolicy:
    latency_us: int = 250_000
    max_quote_age_us: int = 2 * SECOND_US
    max_spread_bps: Decimal = D("5")
    max_venue_gap_bps: Decimal = D("25")
    fee_rate: Decimal = D("0.001")


def paper_fill(primary, reference, *, at_us, side, quantity, policy=ExecutionPolicy()):
    """Simulate an independent IOC order. Size beyond the best level is cancelled."""
    if side not in ("buy", "sell") or not quantity.is_finite() or quantity <= 0:
        raise ValueError("Expected a buy or sell with positive finite quantity")
    if (policy.latency_us < 0 or policy.max_quote_age_us <= 0
            or any(not value.is_finite() or value < 0 for value in (
                policy.max_spread_bps, policy.max_venue_gap_bps, policy.fee_rate))):
        raise ValueError("Invalid execution policy")
    submitted_book = primary.at(at_us)
    decision_reference = reference.at(at_us)
    arrival = at_us + policy.latency_us
    execution_book = primary.at(arrival)
    reference_book = reference.at(arrival)

    for name, book, moment in (
        ("decision", submitted_book, at_us), ("decision_reference", decision_reference, at_us),
        ("execution", execution_book, arrival),
        ("reference", reference_book, arrival),
    ):
        if book is None:
            return {"status": "sit_out", "reason": f"missing_{name}_quote"}
        if not 0 <= moment - book.received_at_us <= policy.max_quote_age_us:
            return {"status": "sit_out", "reason": f"stale_{name}_quote"}
        if (not all(value.is_finite() for value in (book.bid, book.ask, book.bid_size, book.ask_size))
                or not 0 < book.bid <= book.ask or min(book.bid_size, book.ask_size) < 0):
            return {"status": "sit_out", "reason": f"invalid_{name}_quote"}
    if any(book.spread_bps > policy.max_spread_bps for book in (
            submitted_book, decision_reference, execution_book, reference_book)):
        return {"status": "sit_out", "reason": "wide_spread"}
    if any(abs(venue.midpoint - peer.midpoint) / venue.midpoint * 10_000 > policy.max_venue_gap_bps
           for venue, peer in ((submitted_book, decision_reference), (execution_book, reference_book))):
        return {"status": "sit_out", "reason": "feeds_disagree"}

    buying = side == "buy"
    price = execution_book.ask if buying else execution_book.bid
    depth = execution_book.ask_size if buying else execution_book.bid_size
    filled = min(quantity, depth)
    if filled <= 0:
        return {"status": "sit_out", "reason": "no_displayed_liquidity"}
    decision_price = submitted_book.ask if buying else submitted_book.bid
    return {
        "status": "filled" if filled == quantity else "partial",
        "arrived_at_us": arrival, "price": price, "filled_quantity": filled,
        "cancelled_quantity": quantity - filled, "fee_usd": price * filled * policy.fee_rate,
        "signed_delay_cost_bps": (D(1) if buying else D(-1)) * (price / decision_price - 1) * 10_000,
    }
