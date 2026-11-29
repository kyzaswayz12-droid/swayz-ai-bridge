# BTC/USD live market capture

The collector subscribes to public Kraken and Coinbase order books and trades. It requires Python 3.10 or later and the dependency in `requirements-market-capture.txt`. Start in the repository root.

```sh
python -m pip install -r requirements-market-capture.txt
python -m trading.live_market_capture capture --output ./captures --seconds 30 --rotate-seconds 10
```

Each connection writes separate book and trade gzip archives. The collector publishes files after the connection closes. A new connection starts a new archive and waits for a fresh book snapshot. Use the session messages in the journal to check reconnections and row counts. The book archive has the same columns as the historical incremental L2 replay. WebSocket capture gaps remain gaps, and trade archives are not backfilled. Coinbase uses the 50 ms batch feed. Kraken subscribes to ten levels and validates book checksums.

Run a paper probe using two finalized book files that cover both the decision and the simulated arrival timestamp. `--decision-us` is UTC epoch microseconds. The probe uses a hypothetical 0.001 BTC buy and an assumed 250 ms delay. It reports a fill or the reason to sit out.

```sh
python -m trading.live_market_capture paper-check \
  --coinbase "$COINBASE_BOOK" --kraken "$KRAKEN_BOOK" --decision-us "$DECISION_US"
```

The service unit expects a checkout and virtual environment at `/opt/swayz/market-capture`. It writes under `/var/lib/swayz-market-capture` and starts fresh sessions every five minutes. The service caps compressed book and trade archives at 512 MiB combined, including active recordings. At the cap it removes the oldest completed capture session. Export any recordings you want to retain before they age out. The collector holds an exclusive lock on its archive directory when the cap is enabled. Recordings are intended for replay and research. The collector has no exchange credentials or order endpoints.
