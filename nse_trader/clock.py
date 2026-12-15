"""NSE market clock in IST.

IST is a fixed UTC+05:30 offset with no daylight saving, so no tz database is
needed. Holidays come from config/nse_holidays.json and must be marked
verified per year; an unverified or missing year is reported, never guessed.

Session phases (NSE equity cash market, regular days):
  pre_open    09:00-09:15  (call auction order entry and matching)
  open        09:15-15:30  (continuous trading)
  post_close  15:30-16:00  (closing price and post-close session)
  closed      otherwise, weekends and holidays
Special sessions (e.g. Muhurat trading, special Saturday sessions) are not
modelled yet.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30), "IST")

PRE_OPEN = time(9, 0)
OPEN = time(9, 15)
CLOSE = time(15, 30)
POST_CLOSE_END = time(16, 0)


class ClockError(ValueError):
    pass


def now_ist() -> datetime:
    return datetime.now(IST)


def parse_ist(text: str) -> datetime:
    """Parse 'YYYY-MM-DD HH:MM' (or with seconds / ISO 'T') as IST."""
    text = text.strip().replace("T", " ")
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=IST)
        except ValueError:
            continue
    raise ClockError(f"cannot parse time {text!r}; use 'YYYY-MM-DD HH:MM' (IST)")


# Year status: "verified" = checked against the official NSE circular by a
# person; "provider" = imported automatically from the broker's holiday API
# (usable, not cross-checked); "unverified" = listed but not checked;
# "missing" = no entry for the year.
USABLE_YEAR_STATUSES = ("verified", "provider")

# Day status values (Calendar.day_status).
TRADING_DAY, WEEKEND, HOLIDAY = "trading_day", "weekend", "holiday"
SPECIAL_SESSION, CALENDAR_UNVERIFIED = "special_session", "calendar_unverified"


@dataclass(frozen=True)
class Calendar:
    holidays: dict[date, str] = field(default_factory=dict)
    verified_years: frozenset[int] = frozenset()
    known_years: frozenset[int] = frozenset()
    provider_years: frozenset[int] = frozenset()
    special_sessions: dict[date, dict] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path) -> "Calendar":
        if not path.exists():
            return cls()
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as e:
            raise ClockError(f"{path} is not valid JSON: {e}") from e
        holidays: dict[date, str] = {}
        specials: dict[date, dict] = {}
        verified, known, provider = set(), set(), set()
        for year_text, entry in (doc.get("years") or {}).items():
            year = int(year_text)
            known.add(year)
            status = entry.get("status") or ("verified" if entry.get("verified") is True else "unverified")
            if status not in ("verified", "provider", "unverified"):
                raise ClockError(f"year {year}: unknown status {status!r}")
            if status == "verified":
                verified.add(year)
            elif status == "provider":
                provider.add(year)
            for day_text, name in (entry.get("holidays") or {}).items():
                d = date.fromisoformat(day_text)
                if d.year != year:
                    raise ClockError(f"holiday {day_text} listed under year {year}")
                holidays[d] = name
            for day_text, info in (entry.get("special_sessions") or {}).items():
                d = date.fromisoformat(day_text)
                if d.year != year:
                    raise ClockError(f"special session {day_text} listed under year {year}")
                if d in holidays:
                    raise ClockError(f"{day_text} is both a holiday and a special session")
                specials[d] = dict(info)
        return cls(holidays, frozenset(verified), frozenset(known), frozenset(provider), specials)

    def year_status(self, year: int) -> str:
        if year in self.verified_years:
            return "verified"
        if year in self.provider_years:
            return "provider"
        if year in self.known_years:
            return "unverified"
        return "missing"

    def day_status(self, d: date) -> str:
        """trading_day | weekend | holiday | special_session | calendar_unverified.
        A weekday is only called a trading day when its year's calendar is usable;
        absence of market data never makes a day a holiday."""
        if d in self.special_sessions:
            return SPECIAL_SESSION
        if d in self.holidays:
            return HOLIDAY
        if d.weekday() >= 5:
            return WEEKEND
        if self.year_status(d.year) in USABLE_YEAR_STATUSES:
            return TRADING_DAY
        return CALENDAR_UNVERIFIED

    def regular_sessions_before(self, d: date, count: int, max_scan_days: int = 120) -> tuple[list[date], list[str]]:
        """The `count` most recent dates before d that are (or may be) regular sessions,
        newest first, plus warnings. calendar_unverified weekdays are included as
        candidate sessions and named in the warnings."""
        out, warnings, cur = [], [], d
        for _ in range(max_scan_days):
            if len(out) == count:
                break
            cur -= timedelta(days=1)
            st = self.day_status(cur)
            if st == TRADING_DAY:
                out.append(cur)
            elif st == CALENDAR_UNVERIFIED:
                out.append(cur)
                warnings.append(f"{cur}: calendar_unverified (assumed a session)")
        return out, warnings

    def holiday_name(self, d: date) -> str | None:
        return self.holidays.get(d)

    def is_trading_day(self, d: date) -> bool:
        return d.weekday() < 5 and d not in self.holidays


def _phase(t: time) -> str:
    if PRE_OPEN <= t < OPEN:
        return "pre_open"
    if OPEN <= t < CLOSE:
        return "open"
    if CLOSE <= t < POST_CLOSE_END:
        return "post_close"
    return "closed"


def next_open(now: datetime, cal: Calendar, horizon_days: int = 30) -> datetime | None:
    """The next 09:15 IST open strictly after `now` (today's if still ahead)."""
    now = now.astimezone(IST)
    for offset in range(horizon_days + 1):
        d = now.date() + timedelta(days=offset)
        if not cal.is_trading_day(d):
            continue
        candidate = datetime.combine(d, OPEN, IST)
        if candidate > now:
            return candidate
    return None


def session(now: datetime, cal: Calendar) -> dict:
    """A snapshot of the market clock at `now`, as plain JSON-able data."""
    now = now.astimezone(IST)
    d = now.date()
    trading_day = cal.is_trading_day(d)
    phase = _phase(now.time()) if trading_day else "closed"
    if d.weekday() >= 5:
        reason = "weekend"
    elif not trading_day:
        reason = f"holiday: {cal.holiday_name(d)}"
    else:
        reason = None

    def minutes_until(t: time) -> int:
        return int((datetime.combine(d, t, IST) - now).total_seconds() // 60)

    nxt = next_open(now, cal)
    return {
        "now_ist": now.isoformat(timespec="seconds"),
        "date": d.isoformat(),
        "weekday": now.strftime("%A"),
        "is_trading_day": trading_day,
        "closed_reason": reason,
        "phase": phase,
        "minutes_to_open": minutes_until(OPEN) if trading_day and phase == "pre_open" else None,
        "minutes_to_close": minutes_until(CLOSE) if phase == "open" else None,
        "next_open_ist": nxt.isoformat(timespec="minutes") if nxt else None,
        "calendar_status": cal.year_status(d.year),
        "day_status": cal.day_status(d),
        "special_session": cal.special_sessions.get(d),
    }
