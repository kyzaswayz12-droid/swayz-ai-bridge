"""Extend the existing learner Slack report with read-only connector observations."""
import json
import os
import runpy
import socket
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

BASE = Path("/opt/swayz-health/report.py")
PROGRAM = BASE.with_name("connector_health.py")
UNIT = "swayz-health-report.service"
DROP = Path("/etc/systemd/system") / (UNIT + ".d")
STATE = Path("/var/lib")
SYMBOLS = "AAPL AUD BTC ETH EUR GBP GLD IEF MSFT NVDA QQQ SLV SMH SOL SPY USO XLE XLF XRP".split()


def utc(stamp):
    return datetime.fromtimestamp(stamp, timezone.utc).strftime("%d %b %H:%M UTC")


def bars(db):
    result = []
    for symbol in ("ETH-USD", "QQQ"):
        row = db.execute("SELECT at,received FROM bars WHERE topic=? ORDER BY at DESC LIMIT 1",
                         (symbol + ".hourly",)).fetchone()
        result.append(f"{symbol} closed {utc(row[0])}, received {utc(row[1])}" if row else f"{symbol} awaiting first bar")
    return " | ".join(result)


def rotation(db):
    row = db.execute("SELECT report FROM rotation ORDER BY slot DESC LIMIT 1").fetchone()
    if not row:
        return "awaiting first observation"
    report = json.loads(row[0])
    seen = [s for s in SYMBOLS if s in report["books"]]
    missing = [s for s in SYMBOLS if s not in seen]
    return (f'{utc(report["observed_at"])} | quotes {len(seen)}/{len(SYMBOLS)}: '
            + (", ".join(seen) or "none") + (" | absent: " + ", ".join(missing) if missing else ""))


def yields(db):
    result = []
    for series, label in (("DGS2", "2Y"), ("DGS10", "10Y")):
        row = db.execute("SELECT day,rate,received FROM yields WHERE series=? ORDER BY day DESC, received DESC LIMIT 1",
                         (series,)).fetchone()
        result.append(f"{label} {row[1]:g}% for {row[0]}, first seen {utc(row[2])}" if row else f"{label} awaiting first yield")
    return " | ".join(result)


def connector_lines(root=STATE):
    result = []
    for label, path, read in (
        ("Accepted hourly bars", "swayz-continuous-learning/paper.sqlite3", bars),
        ("Expanded paper portfolio", "swayz-expanded-paper/rotation.sqlite", rotation),
        ("Treasury yields", "swayz-yields/observations.sqlite", yields),
    ):
        try:
            with closing(sqlite3.connect((root / path).as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
                db.execute("BEGIN")
                detail = read(db)
        except (sqlite3.Error, OSError, ValueError, TypeError, KeyError, OverflowError):
            detail = "data unavailable"
        result.append(f"{label}: {detail}")
    return result


def trade_lesson_lines(lessons):
    lines = [f"Trade lessons: {lessons['recorded']} settled comparisons; {lessons['cost_reversed']} immediate entries lost after a positive midpoint move."]
    reasons = sorted(lessons["incomplete_reasons"].items(), key=lambda item:-item[1])
    if reasons:
        lines.append("Main learner incomplete outcomes (largest groups): " +
                     ", ".join(f"{reason} {count}" for reason,count in reasons[:3]))
    latest = lessons["latest"]
    if not latest:
        return lines
    trade = latest["actions"]["enter"]
    lines.append(f"Latest lesson #{latest['sid']} {latest['size']} BTC at {latest['venue']}, {utc(latest['entry'])}. Entry {trade['evidence']['entry']}, exit {trade['evidence']['exit']}.")
    if "attribution_bps" in trade:
        costs = trade["attribution_bps"]
        lines.append(f"Basis points: market {costs['midpoint_move']:+.2f}, spread cost {costs['spread_cost']:.2f}, size cost {costs['size_cost']:.2f}, fee cost {costs['fee_cost']:.2f}, net {trade['net_bps']:+.2f}.")
    path = trade.get("observed_path", {})
    if path.get("priced_minutes"):
        lines.append(f"Observed minute exits: best {path['best']['net_bps']:+.2f} bp, worst {path['worst']['net_bps']:+.2f} bp; priced {path['priced_minutes']}/{path['expected_minutes']}.")
    forecasts = latest["forecasts"]
    if forecasts:
        for role, pred in forecasts.items():
            lines.append(f"{role} at issue: expected advantage {pred['advantage_bps']:+.2f} bp, downside {pred['downside_bps']:.2f} bp against its registered target.")
    else:
        lines.append("Scenario forecast at issue: no fitted model.")
    return lines


def research_lines(data):
    lines = []
    if "stage_inputs" in data:
        diagnostics = data["stage_inputs"]
        counts = diagnostics["outcomes"]
        lines.append("Stage failures by outcome: " + (", ".join(f"{k} {n}" for k,n in sorted(counts.items())) or "none"))
        r = diagnostics["latest"]
        if r:
            lines.append(f"Stage #{r['sid']} decision {r['seq']} | {r['venue']} {utc(r['at'])} | {r['input']} {r['cause']} ({r['origin']})")
        preview = data["block_preview"]
        lines.append(f"Monthly screen preview at {utc(preview['as_of'])}: 14-day blocks exclude {preview['excluded']} otherwise matchable signal windows; {preview['retained']} retained across specifications.")
    duel = data.get("duel")
    if duel:
        lines.append("Hourly paper comparison: " + duel["state"])
        if "existing" in duel:
            for name in ("existing", "cautious"):
                arm = duel[name]
                net = "unpriced" if arm["net"] is None else f"${arm['net']:+.2f}"
                lines.append(f"{name}: net {net} | fees ${arm['fees']:.2f} | worst marked drawdown {arm['max_drawdown_pct']:.2f}% | {arm['fills']} fills, {arm['unmarked']} unpriced marks")
            first = duel.get("first_pair")
            if first:
                labels = " / ".join(first[k]["target"] for k in ("existing","cautious"))
                stage = "valuation recorded" if "valuation" in first else "fill recorded" if "fill" in first else "awaiting fill"
                if "valuation" in first and (None in first["valuation"].values() or "unavailable" in first["valuation"]):
                    stage = "valuation unavailable"
                lines.append(f"First joint-market choice {utc(first['observed_at'])}: existing / cautious {labels}, {stage}.")
            skips = duel["skips"]
            lines.append(f"{duel['paired_marks']} paired hours, {duel['missed_slots']} missed, {duel['joint_market_forecasts']} hours with both market groups eligible. Skipped switches: {skips['missed_winners']} winners, {skips['avoided_losses']} losers, {skips['ties']} flat, {skips['unpriced']} unpriced.")
    return lines


def economic_lines(data):
    if not data:
        return ["Economics: awaiting first snapshot"]
    lines = [f"Economics at {utc(data['observed_at'])}: {data['state']} (descriptive only; not training)."]
    if data["state"] != "available":
        return lines
    lines.append(f"Immediate entries: {data['priced']}/{data['settled']} priced, {data['excluded']} excluded, {data['cost_reversed']} cost-reversed.")
    lines.append("Hypothetical round-trip fees | mean net bp / reversed losses recovered: " +
                 " | ".join(f"{fee}: {data['cases'][fee]['mean_net_bps']:+.2f} / {data['cases'][fee]['recovered']}" for fee in ("26","40","100")))
    best = data.get("strongest")
    if best:
        lines.append(f"Exploratory best at 40 bp: #{best['scenario']} {best['venue']} {best['quantity']} BTC {best['registered_duration_seconds']}s {best['action']} | {best['mean_net_bps']:+.2f} bp, n={best['priced']} (overlap possible).")
    return lines


def intelligence_lines(root=STATE, now=None):
    """Optional independent report; never start workers or write evidence.

    The installed reporter runs standalone under system Python. Invoke the
    pinned research checkout using its approved interpreter rather than
    importing trading modules into that reporter.
    """
    import time
    path = root / "swayz-intelligence/research.sqlite"
    if not path.is_file():
        return ["Independent intelligence: research ledger unavailable (not evidence of zero activity)."]
    checkout = Path("/opt/swayz/intelligence-research")
    python = Path("/opt/swayz/continuous-learning/.venv/bin/python")
    try:
        result = subprocess.run([str(python), "-B", "-m",
            "trading.scenarios.intelligence_health", str(path)],
            cwd=checkout, env={"PATH": "/usr/bin:/bin", "PYTHONPATH": str(checkout),
                "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"},
            capture_output=True, text=True, timeout=5, check=True)
        data = json.loads(result.stdout)
        if data["state"] != "research_ledger_snapshot":
            raise ValueError("incompatible research ledger")
        current = int(time.time()) if now is None else now
        if not 0 <= current-data["as_of"] <= 60:
            raise ValueError("stale or future snapshot")
        fraction = data["capture_fraction"]
        rate = "no supported admissions" if fraction is None else f"{fraction:.1%}"
        lines = [
            f"Independent intelligence at {utc(data['as_of'])}: {data['captured']} captured / {data['attempted_supported']} supported admissions ({rate}); {data['settled']} settled, {data['pending']} pending.",
            f"Research models: {data['published_models']} published; {data['prospective_receipts']} prospective receipts. Allocated ledger {data['database_allocated_bytes']/1048576:.2f} MiB.",
            "Research only: service liveness, host resources and promotion eligibility not established by this snapshot."
        ]
        if data.get("capture_settlement_training_blocked"):
            lines.insert(0, "Independent intelligence SUSPENDED: source continuity fault; capture, settlement and model publication blocked. Operator investigation required.")
        return lines
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError, OverflowError):
        return ["Independent intelligence: diagnostic unavailable (not evidence of zero activity)."]


def evidence_lines(path=STATE / "swayz-paper-evidence/coverage.json"):
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return ["Training coverage: awaiting evidence report"]
    lines = [f"Training coverage at {utc(data['at'])} | {len(data['catalogue'])} named scenarios | {data['trials']} paper comparisons | {data['shadow_models']} comparison model versions"]
    lines.extend(research_lines(data))
    lines.extend(economic_lines(data.get("economics")))
    if "lessons" in data:
        lines.extend(trade_lesson_lines(data["lessons"]))
    for r in data["leaders"]:
        screen = "passed" if r["monthly_screen"] else "pending"
        lines.append(f"#{r['id']} {r['name']}: {r['windows']}/120 windows, {r['dates']}/28 dates, monthly screen {screen}")
    # Rotate the complete roster over four regular reports to keep it readable on a phone.
    import time
    page = int(time.time())//900 % 4
    lines.append(f"Coverage page {page+1}/4 (decisions, incomplete, best-scope windows/dates)")
    for r in data["catalogue"][page*25:(page+1)*25]:
        score = max(r["scopes"], key=lambda s:min(1,s["windows"]/120)+min(1,s["dates"]/28), default={"windows":0,"dates":0})
        missing = " " + ",".join(r["missing"]) if r["missing"] else ""
        lines.append(f"#{r['id']} {r['name']} — {r['status']}{missing} ({r['decisions']}, {r['incomplete']}, {score['windows']}/{score['dates']})")
    switch = data["switch_comparison"]
    lines.append(f"Switch/hold/cash: {switch['paired']} comparable hourly observations, {switch['unavailable']} unpriced")
    return lines


KRAKEN = {"AUD", "BTC", "ETH", "EUR", "GBP", "SOL", "XRP"}
US_LISTED = set(SYMBOLS) - KRAKEN


def switch_receipt(root=STATE):
    try:
        with closing(sqlite3.connect((root/"swayz-expanded-paper/rotation.sqlite").as_uri() + "?mode=ro", uri=True, timeout=2)) as rotation_db, closing(sqlite3.connect((root/"swayz-paper-evidence/evidence.sqlite").as_uri() + "?mode=ro", uri=True, timeout=2)) as audit:
            return switch_details(rotation_db, audit)
    except (sqlite3.Error, ValueError, TypeError, KeyError, OSError):
        return ["Cross-market decision: records unavailable"]


def switch_details(rotation_db, audit):
    audit.execute("BEGIN")
    rotation_db.execute("BEGIN")
    armed = audit.execute("SELECT value FROM settings WHERE key='armed'").fetchone()
    latest = rotation_db.execute("SELECT report FROM rotation ORDER BY slot DESC LIMIT 1").fetchone()
    if not armed or not latest:
        return ["Cross-market decision: awaiting portfolio observations"]
    report = json.loads(latest[0])
    forecast = set(report["forecast"])
    us_n = max((n for key, (n, _) in report["training"].items() if key.split("/")[0] in US_LISTED), default=0)
    lines = [f"Decision readiness at {utc(report['observed_at'])}: {len(US_LISTED & forecast)} US-listed and {len(KRAKEN & forecast)} Kraken forecasts; most US-listed examples in one trend class {us_n} (30 needed)."]
    # The result for hour H prices the target selected at H-2 and applied at H-1.
    # Use the reason recorded at selection. The fill snapshot also contains a newer target.
    rows = rotation_db.execute("""
        SELECT d.slot,d.report,f.report,v.report FROM rotation d
        LEFT JOIN rotation f ON f.slot=d.slot+1 LEFT JOIN rotation v ON v.slot=d.slot+2
        WHERE d.slot>=? AND json_extract(d.report,'$.accounts.all.decision_reason')='highest_expected_return_after_switch_costs'
        ORDER BY d.slot""",(armed[0]//3600,))
    pending = None
    for slot, decision, fill, valuation in rows:
        d = json.loads(decision)
        candidates = set(d["forecast"]) & set(d["books"])
        if d["observed_at"] < armed[0] or not (candidates & US_LISTED and candidates & KRAKEN):
            continue
        account = d["accounts"]["all"]
        target, = account["next_target"]
        held, = account["positions"]
        prefix = f"{utc(d['observed_at'])} | held {held}, chose {target}"
        if not fill or not valuation:
            pending = prefix + " | waiting for consecutive fill and valuation hours"
            continue
        f, v = json.loads(fill), json.loads(valuation)
        if any(abs(b["observed_at"]-a["observed_at"]-3600)>300 for a,b in ((d,f),(f,v))):
            continue
        applied = f["accounts"]["all"]
        scored = audit.execute("SELECT result FROM switches WHERE slot=?", (slot+2,)).fetchone()
        if not scored:
            pending = prefix + " | awaiting comparison observer"
            continue
        result = json.loads(scored[0])
        if any(result[k] is None for k in ("chosen","held","cash")):
            pending = prefix + " | unavailable benchmark price or size"
            continue
        lines.append(f"First scored cross-market choice: {prefix} | {utc(f['observed_at'])} {applied['fill']} | valued {utc(v['observed_at'])} | versus hold USD {result['chosen']-result['held']:+.2f} | versus cash USD {result['chosen']-result['cash']:+.2f}.")
        return lines
    lines.append("Cross-market decision: " + (pending or "awaiting an eligible US-listed and Kraken forecast at the same decision time"))
    return lines


def main():
    if socket.gethostname().split(".")[0] != "ubuntu-s-2vcpu-4gb-lon1":
        raise SystemExit("Run on the learner droplet.")
    health = runpy.run_path(str(BASE))
    if sys.argv[1:] == ["install"]:
        if os.geteuid() != 0:
            raise SystemExit("Run as the learner administrator.")
        health["write"](PROGRAM, Path(__file__).read_bytes(), 0o644)
        DROP.mkdir(mode=0o755, exist_ok=True)
        health["write"](DROP / "connector-health.conf",
                        f"[Service]\nExecStart=\nExecStart=/usr/bin/python3 -IB {PROGRAM} publish\n".encode(), 0o644)
        subprocess.run(["systemctl", "daemon-reload"], check=True)
        subprocess.run(["systemctl", "start", UNIT], check=True)
        print("Learner report updated. Check #swayz-health.")
    elif sys.argv[1:] == ["publish"]:
        message = "\n".join([health["report"]("learner"), *connector_lines(), *evidence_lines(), *switch_receipt(), *intelligence_lines()])
        health["send"](health["WEBHOOK"].read_text().strip(), message)
    else:
        raise SystemExit("Use install or publish.")


if __name__ == "__main__":
    main()
