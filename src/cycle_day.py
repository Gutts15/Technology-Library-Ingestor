#!/usr/bin/env python3
"""The day of the daily cycle: the day in Brasília.

GitHub may start a scheduled run hours late. Counted in UTC, a run that ended
after 21:00 in Brasília settled the next day and made its scheduled runs skip.
As a command: reads E123_LAST_RUN.json from stdin and prints "true" when the
run of today already ended OK and nothing waits in DROP_HERE.
"""
from __future__ import annotations

import json
import sys
from datetime import date, datetime, timedelta, timezone

BRASILIA = timezone(timedelta(hours=-3))  # no daylight saving since 2019


def today(now: datetime | None = None) -> date:
    return (now or datetime.now(timezone.utc)).astimezone(BRASILIA).date()


def ended_ok_today(raw: str, now: datetime | None = None) -> bool:
    try:
        last = json.loads(raw)
        day = last.get("day")
        if day is None:  # written before the run told its day
            finished = datetime.fromisoformat(last["finished_at_utc"])
            day = finished.tzinfo and today(finished).isoformat()
        return (day == today(now).isoformat()
                and last["status"] == "OK" and last["counts"]["drop_remaining"] == 0)
    except Exception:
        return False  # when in doubt, the cycle runs


def main() -> None:
    print("true" if ended_ok_today(sys.stdin.read()) else "false")


if __name__ == "__main__":
    main()
