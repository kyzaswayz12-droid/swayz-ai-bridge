"""Replay USD paper orders against local timestamped quotes."""
import argparse
from contextlib import closing
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from heapq import merge
import json
from pathlib import Path

from .engine import Instrument, Market, Order, Quote
from .equity_state import ensure_equity_state
from .kill_switch import initialise_kill_switch
from .locked_execution import submit_locked
from .transactional_ledger import TransactionalPaperLedger
from .valuation import value_portfolio


D = Decimal
QUOTE_COLUMNS = {"timestamp", "bid", "ask"}
ORDER_COLUMNS = {"timestamp", "order_id", "side", "quantity"}


def timestamp(value):
    result = datetime.fromisoformat(value)
    if result.tzinfo is None:
        raise ValueError("timestamp requires a UTC offset")
    return result.astimezone(timezone.utc)


def finite_decimal(value):
    try:
        result = D(value)
    except InvalidOperation as exc:
        raise ValueError("expected a decimal number") from exc
    if not result.is_finite():
        raise ValueError("expected a finite decimal number")
    return result


def parse_quote(row, at):
    bid, ask = finite_decimal(row["bid"]), finite_decimal(row["ask"])
    if bid <= 0 or ask < bid:
        raise ValueError("quote must have positive bid and ask at least as high as bid")
    return Quote(bid, ask, at.timestamp())


def parse_order(row, instrument):
    order_id = row["order_id"].strip()
    side = row["side"].strip().lower()
    quantity = finite_decimal(row["quantity"])
    if not order_id or side not in ("buy", "sell") or quantity <= 0:
        raise ValueError("order requires an ID, buy or sell, and positive quantity")
    return Order(order_id, instrument, side, quantity)


def read_events(stream, columns, parse, name):
    reader = csv.DictReader(stream)
    if not reader.fieldnames or set(reader.fieldnames) != columns or len(reader.fieldnames) != len(columns):
        raise ValueError(f"{name}: expected CSV columns {', '.join(sorted(columns))}")
    previous = None
    for row in reader:
        try:
            if None in row or None in row.values():
                raise ValueError("wrong number of columns")
            at = timestamp(row["timestamp"])
            if previous is not None and at < previous:
                raise ValueError("timestamps must be in ascending order")
            event = parse(row, at)
        except ValueError as error:
            raise ValueError(f"{name} row {reader.line_num}: {error}") from error
        previous = at
        yield at, event


@dataclass(frozen=True)
class OrderObservation:
    at: datetime
    order: Order
    quote: Quote | None
    cash: Decimal
    position: Decimal
    equity: Decimal
    gross_exposure: Decimal
    day_start_equity: Decimal
    peak_equity: Decimal
    filled: bool


def replay(quotes_csv, orders_csv, *, instrument, starting_cash=D("10000"),
           continuous=False, on_order=None):
    if instrument.quote_currency != "USD":
        raise ValueError("This replay supports one USD-quoted instrument")
    quotes = read_events(quotes_csv, QUOTE_COLUMNS, parse_quote, "quotes")
    orders = read_events(orders_csv, ORDER_COLUMNS,
                         lambda row, _: parse_order(row, instrument), "orders")
    quote_currency = {instrument.symbol: "USD"}
    fx_to_base = {"USD": D(1)}
    results = []
    latest_quotes = {}
    latest_quote_at = None
    first_at = last_at = None
    session = None
    quote_count = 0
    equity = peak = day_start_equity = starting_cash
    exposure = max_drawdown = fees = D(0)
    fills = 0

    with closing(TransactionalPaperLedger()) as ledger:
        ledger.deposit_opening_cash("USD", starting_cash)
        ensure_equity_state(ledger, starting_cash)
        initialise_kill_switch(ledger, stopped=False)
        # Both streams are ordered. When timestamps tie, quotes are observed first.
        for at, event in merge(quotes, orders, key=lambda entry: entry[0]):
            if session is None:
                session = at.date()
                first_at = at
            if at.date() != session:
                if not continuous:
                    raise ValueError("Replay requires quotes and orders from a single UTC date")
                # The day starts from the last observed valuation. The first
                # new quote can then register any move across midnight.
                day_start_equity = equity
                ledger.conn.execute("UPDATE paper_equity_state SET day_start_equity=? WHERE id=1",
                                    (str(day_start_equity),))
                session = at.date()
            last_at = at

            if isinstance(event, Quote):
                latest_quotes[instrument.symbol] = event
                latest_quote_at = at
                quote_count += 1
            else:
                if on_order is not None:
                    cash = ledger.balance("USD")
                    position = ledger.position(instrument.symbol)
                result = {
                    "timestamp": at, "order_id": event.order_id, "side": event.side,
                    "quantity": event.quantity, "quote_timestamp": latest_quote_at,
                }
                try:
                    fill = submit_locked(ledger, event, quotes=latest_quotes, quote_currency=quote_currency,
                                         fx_to_base=fx_to_base, now=at.timestamp())
                except ValueError as error:
                    result.update(status="rejected", reason=str(error))
                else:
                    result.update(status="filled", fill_price=fill.price, fee=fill.fee)
                    fills += 1
                    fees += fill.fee
                results.append(result)
                if on_order is not None:
                    on_order(OrderObservation(at, event, latest_quotes.get(instrument.symbol),
                                              cash, position, equity, exposure, day_start_equity,
                                              peak, result["status"] == "filled"))

            equity, exposure = value_portfolio(
                ledger, quotes=latest_quotes, quote_currency=quote_currency, fx_to_base=fx_to_base)
            if equity > peak:
                peak = equity
                ledger.conn.execute("UPDATE paper_equity_state SET peak_equity=? WHERE id=1", (str(peak),))
            max_drawdown = max(max_drawdown, (peak - equity) / peak)

        if not quote_count:
            raise ValueError("At least one quote is required")
        return {
            "instrument": instrument.symbol, "session_utc": first_at.date(), "quotes": quote_count,
            "started_at_utc": first_at, "ended_at_utc": last_at,
            "filled_orders": fills, "rejected_orders": len(results) - fills, "fees_usd": fees,
            "starting_cash_usd": starting_cash, "ending_cash_usd": ledger.balance("USD"),
            "ending_position": ledger.position(instrument.symbol), "ending_equity_usd": equity,
            "net_change_usd": equity - starting_cash, "max_drawdown_fraction": max_drawdown,
            "orders": results,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--quotes", type=Path, required=True, help="CSV with timestamp,bid,ask")
    parser.add_argument("--orders", type=Path, required=True, help="CSV with timestamp,order_id,side,quantity")
    parser.add_argument("--symbol", required=True, help="Label for the single USD-quoted instrument")
    parser.add_argument("--market", type=Market, choices=list(Market), default=Market.EQUITY)
    parser.add_argument("--starting-cash", type=finite_decimal, default=D("10000"))
    parser.add_argument("--continuous", action="store_true", help="Carry the paper ledger through UTC midnight")
    args = parser.parse_args()

    try:
        with args.quotes.open(encoding="utf-8-sig", newline="") as quotes:
            with args.orders.open(encoding="utf-8-sig", newline="") as orders:
                result = replay(quotes, orders, instrument=Instrument(args.symbol, args.market, "USD"),
                                starting_cash=args.starting_cash, continuous=args.continuous)
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print(json.dumps(result, default=str, indent=2))


if __name__ == "__main__":
    main()
