# Multi-market paper research

The historical replay uses daily USD instruments. BTC and ETH are spot series.
QQQ and SPY represent US equities, GLD and SLV are metals funds, USO is an oil
fund, IEF holds Treasury bonds, and FXE and FXB are currency funds. Fund
returns reflect fund structure. USO is not a spot-oil series.

From the repository root with scenario research dependencies installed:

    python -m trading.scenarios.fetch_bars bars --symbols BTC-USD ETH-USD QQQ SPY GLD SLV USO IEF FXE FXB
    python -m trading.scenarios.market_rotation bars results.json

The replay averages historical next-session returns separately after positive
and nonpositive five-session moves. Each forecast uses only matured labels.
Each decision compares switching with holding and cash, charges the assumed
one-way friction for each leg and takes effect two common sessions later.
Benchmarks start with the same capital. The mixed portfolio uses overlapping
sessions; the crypto-only portfolio includes weekends. All replay periods
precede the existing project's sealed quarter. Historical estimates use
adjusted closes and illustrative costs; they do not prove executable profit.

## Hourly forward observation

    python3 -m trading.scenarios.forward_rotation rotation.sqlite

Each run takes a new snapshot from public Kraken depth for BTC/USD, ETH/USD,
EUR/USD and GBP/USD. Optional Alpaca IEX read-data credentials in
APCA_API_KEY_ID and APCA_API_SECRET_KEY enable QQQ, SPY, GLD, SLV, USO and IEF.
Equities are restricted to the project's published regular sessions. The
forward experiment tracks quoted prices only: equity distributions, splits,
cash interest and FX carry are unmodelled. Review corporate actions before
interpreting longer holding periods. An ETF provides indirect exposure.

Each simulated account starts with USD 1,000. This hourly experiment uses the
previous hourly move as its trend class. It requires 30 matured returns per
instrument and class before scoring it. Missed hours and stale quotes do not
supply labels. Choices execute on the next adjacent observation subject to
observed spread, size and assumed fees. Missing held marks produce a null
valuation. The SQLite report records the forecast, choice, reason, fill and
next observed value difference against keeping the pre-fill holdings. A failed
switch leaves both legs untouched. Benchmarks buy and hold BTC or equal parts
BTC and ETH. Accounts are independent simulations; one account's fills never
spend another's balance.

The provided systemd timer and service run this command hourly with a separate
state directory. Install the reviewed package under /opt/swayz/multi-market-paper
and the two unit files under /etc/systemd/system. Optional read-data credentials
belong in the root-only /etc/default/swayz-multi-market-paper environment file.
Enable swayz-multi-market-paper.timer after approval for that host. Inspect
journald or the rotation table for actual observations. This experiment cannot
promote a model or place a live order.
