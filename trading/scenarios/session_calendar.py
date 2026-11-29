"""Published NYSE cash-equity sessions, plus London-local clocks used by BTC studies."""

from datetime import datetime, time
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
LONDON = ZoneInfo("Europe/London")
# ICE calendar release dated 2025-12-23. Use the next UTC date as a conservative
# availability bound. The study starts in Dec 2026; unknown years fail closed.
PUBLICATION = 1766534400
CLOSED = {
    2026: "01-01 01-19 02-16 04-03 05-25 06-19 07-03 09-07 11-26 12-25".split(),
    2027: "01-01 01-18 02-15 03-26 05-31 06-18 07-05 09-06 11-25 12-24".split(),
    2028: "01-17 02-21 04-14 05-29 06-19 07-04 09-04 11-23 12-25".split(),
}
SHORT = {"2026-11-27", "2026-12-24", "2027-11-26", "2028-07-03", "2028-11-24"}


def session(day):
    if (
        day.year not in CLOSED
        or day.weekday() >= 5
        or day.strftime("%m-%d") in CLOSED[day.year]
    ):
        return None

    def at(hour, minute, zone):
        return int(datetime.combine(day, time(hour, minute), zone).timestamp())

    return (
        at(8, 0, LONDON),
        at(9, 30, NY),
        at(13 if day.isoformat() in SHORT else 16, 0, NY),
        at(14, 30, LONDON),
    )
