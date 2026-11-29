"""Point-in-time source records for macro releases and published expectations."""
from dataclasses import dataclass
from bisect import bisect_right
from datetime import datetime
from decimal import Decimal

from .economic_events import CpiRelease
from .market_replay import timestamp


@dataclass(frozen=True)
class CpiExpectation:
    observation_month: str
    available_at: datetime
    monthly_change_percent_sa: Decimal
    source_url: str


def cpi_surprise(release: CpiRelease, expectations, as_of):
    if release.as_of(as_of) is None:
        return None
    relevant = [
        item for item in expectations
        if item.observation_month == release.observation_month and item.available_at < release.published_at_utc
    ]
    if not relevant:
        return None
    expectation = max(relevant, key=lambda item: item.available_at)
    return {
        "available_at": release.published_at_utc,
        "expectation_available_at": expectation.available_at,
        "source_url": expectation.source_url,
        "expected_monthly_percent": expectation.monthly_change_percent_sa,
        "surprise_percentage_points": release.monthly_change_percent_sa - expectation.monthly_change_percent_sa,
    }


class ContextTimeline:
    def __init__(self, rows):
        self.events = sorted(((timestamp(row["available_at_utc"]), row) for row in rows), key=lambda item: item[0])
        self.times = [at for at, _ in self.events]

    def latest(self, at, kind):
        stop = bisect_right(self.times, at)
        return next((self.events[index][1] for index in range(stop - 1, -1, -1)
                     if self.events[index][1]["kind"] == kind), None)
