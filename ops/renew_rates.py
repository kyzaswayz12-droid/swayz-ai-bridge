"""Renew the Swayz worker's three December 1 approvals through December 8, 2026."""

import fcntl
import json
import os
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
import runpy
import shutil
import sys
import tempfile


CONFIG = Path("/etc/swayz-collaboration")
PROVIDER = Path("/opt/swayz/provider-only")
LOCK = Path("/opt/swayz/activation-stage/slack-provider-claims/.dispatch.lock")
REPORTER = Path("/opt/swayz-health/report.py")
VERIFIED = date(2026, 12, 1)
EXPIRES = date(2026, 12, 8)
RATES = {
    "claude-rate.json": ("anthropic", "claude-haiku-4-5-20251001", "1.00", "5.00"),
    "openai-rate.json": ("openai", "gpt-5-mini", "0.25", "2.00"),
}
SOURCES = {
    "fx.json": "https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/index.en.html",
    "claude-rate.json": "https://platform.claude.com/docs/en/models/haiku-4-5/overview",
    "openai-rate.json": "https://developers.openai.com/api/docs/models/gpt-5-mini",
}


def require_protected(path):
    if path.resolve(strict=True) != path:
        raise PermissionError(f"Unexpected link at {path}")
    for part in (path, *path.parents):
        info = part.stat()
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise PermissionError(f"Expected root control of {part}")


def validate(folder, today):
    from agent.fx_approval import load_approved_gbp_per_usd
    from agent.rate_card_loader import load_rate_card
    from agent.reference_rates import reference_rate

    for filename, (provider, model, input_price, output_price) in RATES.items():
        card = load_rate_card(folder / filename, provider, model, today=today)
        if (card != reference_rate(provider, model) or
                (card.input_per_million, card.output_per_million) != (Decimal(input_price), Decimal(output_price))):
            raise ValueError(f"Unapproved model price in {filename}")
    if load_approved_gbp_per_usd(folder / "fx.json", today=today) != Decimal("0.80"):
        raise ValueError("Unapproved GBP per USD")


def renew(config, today):
    if not VERIFIED <= today <= EXPIRES:
        raise ValueError("Outside the approved renewal dates")
    with tempfile.TemporaryDirectory(dir=config) as temp:
        staged = Path(temp)
        changed = []
        for name, source in SOURCES.items():
            live = config / name
            info = live.stat()
            if not live.is_file() or info.st_size > 16384:
                raise ValueError(f"Invalid existing {name}")
            data = json.loads(live.read_text())
            if date.fromisoformat(data["verified_on"]) > VERIFIED or date.fromisoformat(data["expires_on"]) > EXPIRES:
                raise ValueError(f"A later approval already exists for {name}")
            candidate = dict(data, verified_on=VERIFIED.isoformat(), expires_on=EXPIRES.isoformat(), source_url=source)
            path = staged / name
            path.write_text(json.dumps(candidate, indent=2) + "\n")
            os.chown(path, info.st_uid, info.st_gid)
            shutil.copystat(live, path)
            os.utime(path)
            if candidate != data:
                os.link(live, staged / ("previous-" + name))
                changed.append(name)

        validate(staged, today)
        published = []
        try:
            # The dispatcher lock is held and the first mandatory provider check (OpenAI) is replaced last.
            for name in changed:
                os.replace(staged / name, config / name)
                published.append(name)
            validate(config, today)
        except BaseException:
            for name in reversed(published):
                os.replace(staged / ("previous-" + name), config / name)
            raise


def main():
    if os.geteuid() != 0:
        raise SystemExit("Run on the worker as root")
    for path in (PROVIDER / "agent", LOCK, *(CONFIG / name for name in SOURCES)):
        require_protected(path)
    sys.path.insert(0, str(PROVIDER))
    with LOCK.open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        renew(CONFIG, datetime.now(timezone.utc).date())

    receipt = "Swayz worker | RATES VERIFIED through 2026-12-08 UTC | GPT-5 mini, Claude Haiku 4.5, GBP 0.80/USD | offline validation"
    print(receipt, flush=True)
    try:
        require_protected(REPORTER)
        health = runpy.run_path(str(REPORTER))
        health["send"](health["WEBHOOK"].read_text().strip(), receipt)
    except (Exception, SystemExit):
        print("The rates passed validation. Slack receipt delivery is unconfirmed.", file=sys.stderr)


if __name__ == "__main__":
    main()
