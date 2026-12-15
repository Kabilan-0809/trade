"""Deterministic indicators over completed candles. Pure functions, no I/O.

Every result carries a status; `value` is None unless the status is "valid".
Rules (see SYSTEM_CAPABILITIES.md section 10.2 for the full list of assumptions):

- Lookahead: only candles with `complete` set AND `start + interval <= now`
  are used. The 09:15 five-minute candle is first usable at 09:20:00.
- Bars are identified by their open time, must be IST, strictly increasing,
  one interval, aligned to the 09:15 grid and start inside 09:15-15:30.
  Anything else raises IndicatorInputError (fail closed).
- Sessions are calendar dates present in the data. A holiday is simply a date
  with no bars; it is not a gap. Gaps are missing grid intervals inside a
  session (from 09:15 up to the last expected complete interval).
- Sums use math.fsum; nothing is rounded internally. Rounding (half-up on the
  decimal repr) happens only in to_dict().
- These are measurements, not trading signals.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from .clock import CLOSE, IST, OPEN
from .marketdata.models import Candle

VALID = "valid"
INSUFFICIENT = "insufficient_history"
UNSETTLED = "unsettled"
GAPS = "gaps_in_window"
NO_VOLUME = "no_volume"
ZERO_BASELINE = "zero_baseline"
INVALID_INPUT = "invalid_input"

IST_OFFSET = timedelta(hours=5, minutes=30)

DEFAULTS = {
    "interval_minutes": 5, "ema_fast": 9, "ema_slow": 21, "atr_period": 14,
    "rvol_lookback_sessions": 10, "er_periods": 12, "er_cross_sessions": False,
    "seed_weight_tolerance": 0.01, "max_missing_bars": 0, "output_decimals": 4,
    "ema_slope_bars": 3, "vwap_cross_lookback": 12,
}


class IndicatorInputError(ValueError):
    pass


def round_half_up(x: float | None, places: int) -> float | None:
    """Presentation rounding: half-up on the shortest decimal repr (2.675 -> 2.68)."""
    if x is None:
        return None
    if not math.isfinite(x):
        raise ValueError(f"cannot round non-finite value {x!r}")
    q = Decimal(repr(x)).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    return float(q)


@dataclass(frozen=True)
class Indicator:
    name: str
    status: str
    value: float | None = None
    bars_used: int = 0
    bars_required: int = 0
    as_of_bar: datetime | None = None   # open time of the newest bar used
    detail: str = ""
    extra: dict = field(default_factory=dict)

    @property
    def valid(self) -> bool:
        return self.status == VALID

    def to_dict(self, decimals: int = 4) -> dict:
        return {
            "name": self.name, "status": self.status,
            "value": round_half_up(self.value, decimals),
            "bars_used": self.bars_used, "bars_required": self.bars_required,
            "as_of_bar": self.as_of_bar.isoformat(timespec="minutes") if self.as_of_bar else None,
            "detail": self.detail,
            "extra": {k: round_half_up(v, decimals) if isinstance(v, float) else v
                      for k, v in self.extra.items()},
        }


# ---------------------------------------------------------------- preparation

@dataclass(frozen=True)
class Series:
    """Validated, completed bars as of `now`, plus session bookkeeping."""
    bars: tuple[Candle, ...]
    interval: int
    now: datetime
    today: date
    today_end: datetime          # end of the last interval that must be complete today
    excluded_incomplete: int
    first_idx_of_day: dict = field(default_factory=dict)   # date -> index of its first bar
    today_start: int = 0                                    # index of today's first bar (or len)

    @property
    def step(self) -> timedelta:
        return timedelta(minutes=self.interval)

    def today_bars(self) -> list[Candle]:
        return list(self.bars[self.today_start:])


def _open(d: date) -> datetime:
    return datetime.combine(d, OPEN, IST)


def expected_today_end(now: datetime, interval: int) -> datetime:
    """End of the newest grid interval that is complete at `now` (capped at 15:30)."""
    now = now.astimezone(IST)
    o, c = _open(now.date()), datetime.combine(now.date(), CLOSE, IST)
    step = timedelta(minutes=interval)
    end = o
    while end + step <= min(now, c):
        end += step
    return end


def grid_starts(d: date, interval: int, until_end: datetime) -> list[datetime]:
    """Grid starts on date d whose interval ends at or before `until_end` (time of day)."""
    step = timedelta(minutes=interval)
    limit = datetime.combine(d, until_end.astimezone(IST).time(), IST)
    out, t = [], _open(d)
    while t + step <= limit:
        out.append(t)
        t += step
    return out


def prepare(candles: list[Candle], now: datetime, interval: int) -> Series:
    """Drop incomplete / future candles, then validate. Raises IndicatorInputError."""
    now = now.astimezone(IST)
    used, excluded = [], 0
    for c in candles:
        if c.complete and c.start + timedelta(minutes=c.interval_minutes) <= now:
            used.append(c)
        else:
            excluded += 1
    step = timedelta(minutes=interval)
    prev = None
    bounds: dict = {}
    for c in used:
        if c.interval_minutes != interval:
            raise IndicatorInputError(f"bar {c.start} has interval {c.interval_minutes}, expected {interval}")
        if c.start.utcoffset() != IST_OFFSET:
            raise IndicatorInputError(f"bar {c.start} is not in IST")
        d = c.start.date()
        ob = bounds.get(d)
        if ob is None:
            ob = bounds[d] = (_open(d), datetime.combine(d, CLOSE, IST))
        o = ob[0]
        if c.start < o or c.start >= ob[1]:
            raise IndicatorInputError(f"bar {c.start} starts outside 09:15-15:30")
        if (c.start - o) % step:
            raise IndicatorInputError(f"bar {c.start} is not on the {interval}-minute grid from 09:15")
        if prev is not None and c.start <= prev:
            raise IndicatorInputError(f"bars not strictly increasing at {c.start}")
        prev = c.start
    first: dict = {}
    for i, c in enumerate(used):
        first.setdefault(c.start.date(), i)
    today = now.date()
    # bars are strictly increasing, so today's bars (if any) are the tail
    today_start = first.get(today, len(used))
    if any(d > today for d in first):
        raise IndicatorInputError("bars after today in a completed-bar series")
    return Series(tuple(used), interval, now, today,
                  expected_today_end(now, interval), excluded, first, today_start)


def settle_bars(alpha: float, tolerance: float) -> int:
    """Updates needed after seeding until the seed's weight (1-alpha)^k <= tolerance."""
    return math.ceil(math.log(tolerance) / math.log(1.0 - alpha))


def missing_in_window(s: Series, start_idx: int) -> list[datetime]:
    """Missing grid intervals inside the window bars[start_idx:], plus all of
    today's missing intervals up to today_end (an indicator is always 'as of now')."""
    window = s.bars[start_idx:]
    missing: set[datetime] = set()
    first_idx_of_day = s.first_idx_of_day
    for a, b in zip(window, window[1:]):
        if a.start.date() == b.start.date():
            t = a.start + s.step
            while t < b.start:
                missing.add(t)
                t += s.step
    for d, i in first_idx_of_day.items():
        if i >= start_idx and d != s.today:
            t = _open(d)
            while t < s.bars[i].start:
                missing.add(t)
                t += s.step
    present_today = {b.start for b in s.today_bars()}
    for t in grid_starts(s.today, s.interval, s.today_end):
        if t not in present_today:
            missing.add(t)
    return sorted(missing)


def _insane(bars) -> list[str]:
    return [b.start.strftime("%Y-%m-%d %H:%M") for b in bars if not b.is_sane()]


def _gate(name, s: Series, start_idx: int, required: int, max_missing: int) -> Indicator | None:
    """Common checks on the window bars[start_idx:]. Returns a non-valid result or None."""
    window = s.bars[start_idx:]
    bad = _insane(window)
    if bad:
        return Indicator(name, INVALID_INPUT, bars_used=len(window), bars_required=required,
                         detail=f"invalid OHLC/volume at {', '.join(bad[:5])}")
    gaps = missing_in_window(s, start_idx)
    if len(gaps) > max_missing:
        return Indicator(name, GAPS, bars_used=len(window), bars_required=required,
                         detail=f"{len(gaps)} missing interval(s) (max {max_missing}): "
                                + ", ".join(t.strftime("%m-%d %H:%M") for t in gaps[:5]),
                         extra={"missing_intervals": len(gaps)})
    return None


# ---------------------------------------------------------------- EMA

def ema_series(values: list[float], period: int) -> list[float | None]:
    """EMA with alpha = 2/(period+1), seeded by the SMA of the first `period` values."""
    if period < 1:
        raise ValueError("period must be >= 1")
    out: list[float | None] = [None] * len(values)
    if len(values) < period:
        return out
    alpha = 2.0 / (period + 1)
    e = math.fsum(values[:period]) / period
    out[period - 1] = e
    for i in range(period, len(values)):
        e = alpha * values[i] + (1.0 - alpha) * e
        out[i] = e
    return out


def ema(s: Series, period: int, tolerance: float, max_missing: int) -> Indicator:
    """EMA of closes over the whole series: carries state across sessions."""
    name = f"ema_{period}"
    alpha = 2.0 / (period + 1)
    required = period + settle_bars(alpha, tolerance)
    n = len(s.bars)
    if n < period:
        return Indicator(name, INSUFFICIENT, bars_used=n, bars_required=required,
                         detail=f"{n} completed bars, seed needs {period}")
    start = max(0, n - required)
    bad = _gate(name, s, start, required, max_missing)
    if bad:
        return bad
    value = ema_series([b.close for b in s.bars], period)[-1]
    seed_weight = (1.0 - alpha) ** (n - period)
    common = dict(bars_used=n, bars_required=required, as_of_bar=s.bars[-1].start,
                  extra={"seed_weight": seed_weight})
    if n < required:
        return Indicator(name, UNSETTLED, detail=f"seed weight {seed_weight:.4f} > {tolerance}",
                         **dict(common, extra={"seed_weight": seed_weight, "raw_value": value}))
    return Indicator(name, VALID, value=value, **common)


def ema_slope(s: Series, period: int, slope_bars: int, tolerance: float, max_missing: int) -> Indicator:
    """EMA(period) now minus EMA(period) `slope_bars` completed bars earlier (price units).
    Both points must be settled; the EMA is carried across sessions like `ema`."""
    name = f"ema_{period}_slope_{slope_bars}"
    alpha = 2.0 / (period + 1)
    required = period + settle_bars(alpha, tolerance) + slope_bars
    n = len(s.bars)
    if n < period + slope_bars:
        return Indicator(name, INSUFFICIENT, bars_used=n, bars_required=required,
                         detail=f"{n} completed bars, need {period + slope_bars}")
    start = max(0, n - required)
    bad = _gate(name, s, start, required, max_missing)
    if bad:
        return bad
    series = ema_series([b.close for b in s.bars], period)
    now_v, before_v = series[-1], series[-1 - slope_bars]
    seed_weight = (1.0 - alpha) ** (n - period - slope_bars)
    extra = {"ema_now": now_v, "ema_before": before_v, "seed_weight": seed_weight,
             "before_bar": s.bars[-1 - slope_bars].start.isoformat(timespec="minutes")}
    common = dict(bars_used=n, bars_required=required, as_of_bar=s.bars[-1].start)
    if n < required:
        return Indicator(name, UNSETTLED, detail=f"seed weight {seed_weight:.4f} > {tolerance}",
                         extra=dict(extra, raw_value=now_v - before_v), **common)
    return Indicator(name, VALID, value=now_v - before_v, extra=extra, **common)


def vwap_crossings(s: Series, lookback: int, max_missing: int) -> Indicator:
    """Number of times the close changed side of the running session VWAP over today's
    last `lookback` completed bars. A close exactly on VWAP keeps the previous side.
    The running VWAP at each bar includes that bar (typical price, from 09:15)."""
    name = f"vwap_crossings_{lookback}"
    today = s.today_bars()
    if len(today) < lookback:
        return Indicator(name, INSUFFICIENT, bars_used=len(today), bars_required=lookback,
                         detail=f"{len(today)} completed bars today, need {lookback}")
    start = len(s.bars) - len(today)
    bad = _gate(name, s, start, lookback, max_missing)
    if bad:
        return bad
    signs = []
    for i in range(len(today)):
        part = today[:i + 1]
        vol = math.fsum(b.volume for b in part)
        if vol <= 0:
            signs.append(0)
            continue
        vw = math.fsum((b.high + b.low + b.close) / 3.0 * b.volume for b in part) / vol
        d = today[i].close - vw
        signs.append((d > 0) - (d < 0))
    window = signs[-lookback:]
    crossings, side = 0, 0
    for sg in window:
        if sg == 0:
            continue
        if side and sg != side:
            crossings += 1
        side = sg
    return Indicator(name, VALID, value=float(crossings), bars_used=lookback, bars_required=lookback,
                     as_of_bar=today[-1].start, extra={"last_side": {1: "above", -1: "below", 0: "on_or_undefined"}[side]})


# ---------------------------------------------------------------- VWAP

def session_vwap(s: Series, max_missing: int) -> Indicator:
    """VWAP of today's completed bars from 09:15; typical price (H+L+C)/3. Resets daily."""
    name = "vwap"
    today = s.today_bars()
    expected = len(grid_starts(s.today, s.interval, s.today_end))
    if expected == 0:
        return Indicator(name, INSUFFICIENT, bars_required=1,
                         detail="no interval of today's session is complete yet")
    start = len(s.bars) - len(today)
    bad = _gate(name, s, start, expected, max_missing)
    if bad:
        return bad
    if not today:
        return Indicator(name, INSUFFICIENT, bars_required=expected,
                         detail="no completed bar today")
    vol = math.fsum(b.volume for b in today)
    if vol <= 0:
        return Indicator(name, NO_VOLUME, bars_used=len(today), bars_required=expected,
                         as_of_bar=today[-1].start, detail="zero volume so far today")
    pv = math.fsum((b.high + b.low + b.close) / 3.0 * b.volume for b in today)
    return Indicator(name, VALID, value=pv / vol, bars_used=len(today), bars_required=expected,
                     as_of_bar=today[-1].start, extra={"volume": int(vol)})


# ---------------------------------------------------------------- ATR

def true_ranges(bars: list[Candle]) -> list[float]:
    """TR for bars[1:], using the previous bar's close (including across sessions)."""
    return [max(b.high - b.low, abs(b.high - p.close), abs(b.low - p.close))
            for p, b in zip(bars, bars[1:])]


def wilder_atr(s: Series, period: int, tolerance: float, max_missing: int) -> Indicator:
    """Wilder ATR: seed = mean of the first `period` TRs, then (prev*(n-1)+TR)/n."""
    name = f"atr_{period}"
    alpha = 1.0 / period
    required = period + 1 + settle_bars(alpha, tolerance)
    n = len(s.bars)
    if n < period + 1:
        return Indicator(name, INSUFFICIENT, bars_used=n, bars_required=required,
                         detail=f"{n} completed bars, seed needs {period + 1}")
    start = max(0, n - required)
    bad = _gate(name, s, start, required, max_missing)
    if bad:
        return bad
    trs = true_ranges(list(s.bars))
    atr = math.fsum(trs[:period]) / period
    for tr in trs[period:]:
        atr = (atr * (period - 1) + tr) / period
    seed_weight = (1.0 - alpha) ** (len(trs) - period)
    common = dict(bars_used=n, bars_required=required, as_of_bar=s.bars[-1].start)
    if n < required:
        return Indicator(name, UNSETTLED, detail=f"seed weight {seed_weight:.4f} > {tolerance}",
                         extra={"seed_weight": seed_weight, "raw_value": atr}, **common)
    return Indicator(name, VALID, value=atr, extra={"seed_weight": seed_weight}, **common)


# ---------------------------------------------------------------- relative volume

def relative_volume(s: Series, lookback: int, max_missing: int) -> Indicator:
    """Today's cumulative volume up to the last complete interval, divided by the mean
    cumulative volume up to the same time of day over the previous `lookback` sessions.
    Each of those sessions must itself pass the gap and OHLC checks."""
    name = "relative_volume"
    expected = grid_starts(s.today, s.interval, s.today_end)
    if not expected:
        return Indicator(name, INSUFFICIENT, bars_required=lookback,
                         detail="no interval of today's session is complete yet")
    today = s.today_bars()
    start = len(s.bars) - len(today)
    bad = _gate(name, s, start, lookback, max_missing)
    if bad:
        return bad
    if not today:
        return Indicator(name, INSUFFICIENT, bars_required=lookback,
                         detail="no completed bar today")
    cutoff_tod = s.today_end.time()
    ordered = sorted(s.first_idx_of_day.items(), key=lambda kv: kv[1])
    ends = {d: (ordered[i + 1][1] if i + 1 < len(ordered) else len(s.bars))
            for i, (d, _) in enumerate(ordered)}
    prior_dates = sorted((d for d in s.first_idx_of_day if d < s.today), reverse=True)
    candidates = prior_dates[:lookback]
    sums, skipped = [], []
    step = s.step
    for d in candidates:
        day = [b for b in s.bars[s.first_idx_of_day[d]:ends[d]]
               if (b.start + step).time() <= cutoff_tod]
        want = grid_starts(d, s.interval, s.today_end)
        miss = len(set(want) - {b.start for b in day})
        if _insane(day):
            skipped.append(f"{d}: invalid OHLC")
        elif miss > max_missing:
            skipped.append(f"{d}: {miss} missing interval(s)")
        else:
            sums.append(math.fsum(b.volume for b in day))
    if len(sums) < lookback:
        why = "; ".join(skipped) if skipped else ""
        return Indicator(name, INSUFFICIENT, bars_used=len(sums), bars_required=lookback,
                         detail=f"{len(sums)} usable prior session(s), need {lookback}"
                                + (f" ({why})" if why else ""))
    baseline = math.fsum(sums) / lookback
    today_vol = math.fsum(b.volume for b in today)
    common = dict(bars_used=lookback, bars_required=lookback, as_of_bar=today[-1].start,
                  extra={"today_volume": int(today_vol), "baseline_volume": baseline,
                         "through": cutoff_tod.strftime("%H:%M"),
                         "sessions": [d.isoformat() for d in candidates]})
    if baseline <= 0:
        return Indicator(name, ZERO_BASELINE, detail="prior sessions had zero volume by this time",
                         **common)
    return Indicator(name, VALID, value=today_vol / baseline, **common)


# ---------------------------------------------------------------- efficiency ratio

def efficiency_ratio(s: Series, periods: int, cross_sessions: bool, max_missing: int) -> Indicator:
    """Kaufman ER over `periods` changes (periods+1 closes): |net change| / sum |changes|.
    By default the window must lie inside today's session (no overnight gap)."""
    name = f"efficiency_ratio_{periods}"
    pool = list(s.bars) if cross_sessions else s.today_bars()
    need = periods + 1
    if len(pool) < need:
        scope = "completed bars" if cross_sessions else "completed bars today"
        return Indicator(name, INSUFFICIENT, bars_used=len(pool), bars_required=need,
                         detail=f"{len(pool)} {scope}, need {need}")
    start = len(s.bars) - need
    bad = _gate(name, s, start, need, max_missing)
    if bad:
        return bad
    closes = [b.close for b in s.bars[start:]]
    path = math.fsum(abs(b - a) for a, b in zip(closes, closes[1:]))
    common = dict(bars_used=need, bars_required=need, as_of_bar=s.bars[-1].start)
    if path == 0:
        return Indicator(name, VALID, value=0.0, detail="no price change in window", **common)
    return Indicator(name, VALID, value=abs(closes[-1] - closes[0]) / path, **common)


# ---------------------------------------------------------------- all together

def compute(candles: list[Candle], now: datetime, cfg: dict | None = None) -> dict:
    """All indicators for one instrument as of `now`. Pure and deterministic."""
    c = dict(DEFAULTS, **(cfg or {}))
    s = prepare(candles, now, c["interval_minutes"])
    tol, mm = c["seed_weight_tolerance"], c["max_missing_bars"]
    results = [
        ema(s, c["ema_fast"], tol, mm),
        ema(s, c["ema_slow"], tol, mm),
        session_vwap(s, mm),
        wilder_atr(s, c["atr_period"], tol, mm),
        relative_volume(s, c["rvol_lookback_sessions"], mm),
        efficiency_ratio(s, c["er_periods"], c["er_cross_sessions"], mm),
        ema_slope(s, c["ema_slow"], c["ema_slope_bars"], tol, mm),
        vwap_crossings(s, c["vwap_cross_lookback"], mm),
    ]
    last = s.bars[-1].start if s.bars else None
    expected_last = s.today_end - s.step if s.today_end > _open(s.today) else None
    return {
        "as_of": s.now,
        "interval_minutes": s.interval,
        "last_completed_bar": last,
        "expected_last_bar_today": expected_last,
        "excluded_incomplete_or_future": s.excluded_incomplete,
        "indicators": {r.name: r for r in results},
    }


SERIES_MISSING = "missing_bar"


def session_series(candles: list[Candle], now: datetime, cfg: dict | None = None) -> dict:
    """EMA fast/slow and session VWAP as they were at the close of each completed bar
    of the session of `now` (for charts). No second calculation path: every point is
    `ema()` / `session_vwap()` evaluated on the bars completed at that bar's end, with
    the same preparation, warm-up, gap and validity rules as `compute()`. When the newest
    grid interval has a bar, the last point equals `compute(candles, now)` for these
    indicators; when it has none, that point is `missing_bar` (compute() reports the gap
    as `gaps_in_window`).

    One point per grid interval of the session up to the last complete one. A grid
    interval without a bar is `missing_bar` with no values (nothing is forward-filled);
    forming and future candles are never used. Earlier sessions only warm the EMAs up.
    Raises IndicatorInputError on invalid input (unsorted, duplicate, off-grid bars)."""
    c = dict(DEFAULTS, **(cfg or {}))
    interval = c["interval_minutes"]
    tol, mm = c["seed_weight_tolerance"], c["max_missing_bars"]
    s = prepare(candles, now, interval)
    names = (f"ema_{c['ema_fast']}", f"ema_{c['ema_slow']}", "vwap")
    index = {b.start: i for i, b in enumerate(s.bars)}
    points = []
    for t in grid_starts(s.today, interval, s.today_end):
        i = index.get(t)
        if i is None:
            points.append({"time": t, "bar": "missing",
                           "indicators": {n: Indicator(n, SERIES_MISSING, detail="no bar for this interval")
                                          for n in names}})
            continue
        at = t + s.step
        sub = prepare(list(s.bars[:i + 1]), at, interval)
        res = (ema(sub, c["ema_fast"], tol, mm), ema(sub, c["ema_slow"], tol, mm), session_vwap(sub, mm))
        points.append({"time": t, "bar": "present", "indicators": dict(zip(names, res))})
    return {"as_of": s.now, "session": s.today, "interval_minutes": interval,
            "indicator_names": list(names),
            "warmup_bars_before_session": s.today_start,
            "excluded_incomplete_or_future": s.excluded_incomplete,
            "points": points}


def series_to_dict(result: dict, decimals: int = 4) -> dict:
    """Presentation form of session_series: values rounded exactly like to_dict()."""
    iso = lambda d: d.isoformat(timespec="minutes") if d else None  # noqa: E731
    pts = []
    for p in result["points"]:
        ind = {}
        for n, r in p["indicators"].items():
            item = {"status": r.status, "value": round_half_up(r.value, decimals)}
            if r.status != VALID:
                item["detail"] = r.detail
            ind[n] = item
        pts.append({"time": iso(p["time"]), "bar": p["bar"], **ind})
    counts = {n: sum(1 for p in result["points"] if p["indicators"][n].status == VALID)
              for n in result["indicator_names"]}
    return {"as_of": iso(result["as_of"]), "session": result["session"].isoformat(),
            "interval_minutes": result["interval_minutes"], "indicator_names": result["indicator_names"],
            "warmup_bars_before_session": result["warmup_bars_before_session"],
            "excluded_incomplete_or_future": result["excluded_incomplete_or_future"],
            "points_total": len(pts), "points_missing_bar": sum(1 for p in pts if p["bar"] == "missing"),
            "valid_points": counts, "points": pts}


def to_dict(result: dict, decimals: int = 4) -> dict:
    iso = lambda d: d.isoformat(timespec="minutes") if d else None  # noqa: E731
    return {
        "as_of": iso(result["as_of"]),
        "interval_minutes": result["interval_minutes"],
        "last_completed_bar": iso(result["last_completed_bar"]),
        "expected_last_bar_today": iso(result["expected_last_bar_today"]),
        "excluded_incomplete_or_future": result["excluded_incomplete_or_future"],
        "indicators": {k: v.to_dict(decimals) for k, v in result["indicators"].items()},
    }
