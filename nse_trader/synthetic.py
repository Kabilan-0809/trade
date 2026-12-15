"""Seeded synthetic market data for offline tests and replays.

SYNTHETIC DATA IS NOT NSE MARKET DATA. It is written only to a cache of kind
"synthetic" (the real cache refuses it), instrument keys start with "SYNTH|",
symbols with "SYN-", and every dataset has a manifest saying so.

One instrument per scenario. All sessions before the last are "normal"
(so relative volume has a baseline); the scenario shapes the last session:

  normal, trend_up, trend_down, sideways, gap_up, gap_down, high_volatility,
  low_liquidity (sparse trades: many zero-volume flat bars), missing_bars
  (3 bars absent), stale (no bars after 11:00), upper_circuit, lower_circuit,
  invalid_ohlc (one bar with high < low), illiquid (low price and tiny volume
  in EVERY session), series_be / series_rr (normal data, series BE / RR),
  reversal (steady rise until about 12:35, then a sharper fall).

`size` builds a larger universe: instrument i gets scenario i mod n (n =
number of scenarios) and copy i // n. Copy 0 keeps the plain key/symbol and
seed; copy c > 0 is `SYNTH|<SCENARIO>-<ccc>` / `SYN-<SCENARIO>-<ccc>` with its
own seed, so a bigger dataset contains the smaller one unchanged.

Source behaviour declared in the manifest: synthetic data emits a zero-volume
flat bar for every interval without trades, so an absent bar is missing data.

Restrictions and corporate actions (generator v4) are declared per instrument
by construction: in this synthetic world every EQ stock has MIS and intraday
short selling available, is on no surveillance list and has no corporate
action in the dataset's period (coverage = the dataset's sessions, complete).
The BE and RR scenarios have neither MIS nor short selling. Declarations are
synthetic too; they are not facts about NSE stocks.

Session dates come from the trading calendar, so they never fall on known
holidays. Prices are on a 0.05 tick and clamped to the day's circuit band
(20 % normally, 5 % for the circuit scenarios). Daily bars are aggregates of
the 5-minute bars (so synthetic "close" is the last 5-minute close, unlike
NSE's official close). Same seed + inputs = byte-identical dataset.
"""

from __future__ import annotations

import json
import math
import random
from datetime import date, datetime, time, timedelta
from pathlib import Path

from .clock import IST, Calendar
from .marketdata.history import HistoryCache
from .marketdata.models import Candle, DailyBar
from .marketdata.replay import MANIFEST

GENERATOR_VERSION = 4
SCENARIOS = ("normal", "trend_up", "trend_down", "sideways", "gap_up", "gap_down",
             "high_volatility", "low_liquidity", "missing_bars", "stale",
             "upper_circuit", "lower_circuit", "invalid_ohlc", "illiquid",
             "series_be", "series_rr", "reversal")
SERIES = {"series_be": "BE", "series_rr": "RR"}
ILLIQUID_BASE_VOLUME = 300
BARS = 75
TICK = 0.05
SIGMA = 0.0012          # per-bar return st.dev.
BASE_VOLUME = 50000
REVERSAL_BAR = 40       # bar index (12:35) where the reversal scenario turns


class SyntheticError(ValueError):
    pass


def tick(x: float) -> float:
    return round(round(x / TICK) * TICK, 2)


def key_for(scenario: str, copy: int = 0) -> str:
    return f"SYNTH|{scenario.upper()}" + (f"-{copy:03d}" if copy else "")


def symbol_for(scenario: str, copy: int = 0) -> str:
    return "SYN-" + scenario.upper().replace("_", "-") + (f"-{copy:03d}" if copy else "")


def _volume(rng: random.Random, i: int, base: float) -> int:
    u = 1.0 + 1.5 * ((i - 37) / 37.0) ** 2           # U-shaped intraday profile
    return max(0, int(base * u * math.exp(rng.gauss(0, 0.3))))


def _session(rng: random.Random, d: date, prev_close: float, scenario: str,
             base_volume: float = BASE_VOLUME) -> tuple[list[Candle], dict]:
    band_pct = 0.05 if scenario in ("upper_circuit", "lower_circuit") else 0.20
    lower, upper = tick(prev_close * (1 - band_pct)), tick(prev_close * (1 + band_pct))
    lower = max(lower, TICK)
    drift, sigma, vol_mult, gap = 0.0, SIGMA, 1.0, rng.gauss(0, 0.003)
    if scenario == "trend_up":
        drift, sigma, vol_mult = 0.0008, SIGMA * 0.6, 2.0
    elif scenario == "trend_down":
        drift, sigma, vol_mult = -0.0008, SIGMA * 0.6, 2.0
    elif scenario == "gap_up":
        gap, drift, vol_mult = 0.04, 0.0002, 1.8
    elif scenario == "gap_down":
        gap, drift, vol_mult = -0.04, -0.0002, 1.8
    elif scenario == "high_volatility":
        sigma = SIGMA * 4
    elif scenario == "upper_circuit":
        drift, vol_mult = 0.0025, 2.5
    elif scenario == "lower_circuit":
        drift, vol_mult = -0.0025, 2.5
    elif scenario == "reversal":
        sigma, vol_mult = SIGMA * 0.6, 2.0
    base_vol = 50 if scenario == "low_liquidity" else base_volume * vol_mult
    day_open = min(max(tick(prev_close * (1 + gap)), lower), upper)
    bars, price = [], day_open
    t0 = datetime.combine(d, time(9, 15), IST)
    for i in range(BARS):
        start = t0 + timedelta(minutes=5 * i)
        o = price
        if scenario == "low_liquidity" and rng.random() < 0.4:
            bars.append(Candle(start, o, o, o, o, 0, 0.0, 5, True))     # no trades this interval
            continue
        if scenario == "reversal":
            drift = 0.0010 if i < REVERSAL_BAR else -0.0018
        r = drift + sigma * rng.gauss(0, 1)
        if scenario == "sideways":
            r = -0.3 * (o / day_open - 1.0) + 0.8 * sigma * rng.gauss(0, 1)
        c = min(max(tick(o * (1 + r)), lower), upper)
        wick = abs(rng.gauss(0, sigma / 2))
        h = min(tick(max(o, c) * (1 + wick)), upper)
        lo = max(tick(min(o, c) * (1 - wick)), lower)
        h, lo = max(h, o, c), min(lo, o, c)
        v = _volume(rng, i, base_vol)
        if (h == lo == upper or h == lo == lower) and scenario.endswith("circuit"):
            v = max(1, v // 20)                    # frozen at the band: little trades
        bars.append(Candle(start, o, h, lo, c, v, 0.0, 5, True))
        price = c
    if scenario == "missing_bars":
        for idx in sorted(rng.sample(range(10, 60), 3), reverse=True):
            del bars[idx]
    if scenario == "stale":
        bars = [b for b in bars if b.start.time() < time(11, 0)]
    if scenario == "invalid_ohlc":
        b = bars[30]
        bars[30] = Candle(b.start, b.open, tick(b.low - 0.5), b.low, b.close, b.volume, 0.0, 5, True)
    return bars, {"lower": lower, "upper": upper}


def _daily_from(d: date, bars: list[Candle]) -> DailyBar:
    return DailyBar(d, bars[0].open, max(b.high for b in bars), min(b.low for b in bars),
                    bars[-1].close, sum(b.volume for b in bars), 0.0, True)


def generate(root: Path, name: str, seed: int, end_date: date, cal: Calendar,
             sessions: int = 12, daily_sessions: int = 40,
             scenarios: tuple[str, ...] = SCENARIOS, size: int | None = None) -> dict:
    """Write a synthetic dataset to `root` and return its manifest."""
    unknown = [s for s in scenarios if s not in SCENARIOS]
    if unknown:
        raise SyntheticError(f"unknown scenario(s): {', '.join(unknown)}")
    if size is not None and size < 1:
        raise SyntheticError("size must be a positive integer")
    if daily_sessions < sessions:
        raise SyntheticError("daily_sessions must be >= sessions")
    if cal.day_status(end_date) not in ("trading_day", "calendar_unverified"):
        raise SyntheticError(f"{end_date} is a {cal.day_status(end_date)}, not a regular session")
    days, cal_warnings = cal.regular_sessions_before(end_date + timedelta(days=1), daily_sessions)
    days = list(reversed(days))
    if len(days) < daily_sessions:
        raise SyntheticError("calendar did not yield enough sessions")
    intraday_days = days[-sessions:]
    retrieved_at = datetime.combine(end_date + timedelta(days=1), time(0, 0), IST)
    cache = HistoryCache(Path(root), "synthetic")
    source = f"synthetic:{name}:seed={seed}:v{GENERATOR_VERSION}"
    instruments = []
    for idx in range(size or len(scenarios)):
        scenario, copy = scenarios[idx % len(scenarios)], idx // len(scenarios)
        rng = random.Random(f"{seed}:{scenario}" + (f":{copy}" if copy else ""))
        illiquid = scenario == "illiquid"
        price = tick(rng.uniform(20, 40) if illiquid else rng.uniform(100, 2000))
        base_volume = ILLIQUID_BASE_VOLUME if illiquid else BASE_VOLUME
        daily: dict[date, list[DailyBar]] = {}
        intraday: dict[date, list[Candle]] = {}
        circuit = {}
        for d in days:
            if d in intraday_days:
                bars, band = _session(rng, d, price, scenario if d == end_date else "normal",
                                      base_volume)
                intraday[d] = bars
                circuit[d.isoformat()] = band
                daily[d] = [_daily_from(d, bars)]
                price = bars[-1].close
            else:
                c = tick(price * (1 + rng.gauss(0, 0.012)))
                o = tick(price * (1 + rng.gauss(0, 0.004)))
                h, lo = tick(max(o, c) * 1.006), tick(min(o, c) * 0.994)
                vol = int(base_volume * 75 * 1.5 * math.exp(rng.gauss(0, 0.3)))
                daily[d] = [DailyBar(d, o, h, lo, c, vol, 0.0, True)]
                price = c
        key = key_for(scenario, copy)
        cache.merge(key, 5, intraday, source, retrieved_at, cal)
        cache.merge(key, None, daily, source, retrieved_at, cal)
        intraday_ok = scenario not in SERIES
        instruments.append({"instrument_key": key, "symbol": symbol_for(scenario, copy),
                            "scenario": scenario, "series": SERIES.get(scenario, "EQ"),
                            "circuit": circuit,
                            "restrictions": {"mis": "allowed" if intraday_ok else "not_allowed",
                                             "short_selling": "allowed" if intraday_ok else "not_allowed",
                                             "surveillance": {"status": "none"}},
                            "corporate_actions": {"complete": True,
                                                  "coverage": [days[0].isoformat(), end_date.isoformat()],
                                                  "events": []}})
    manifest = {
        "kind": "synthetic",
        "note": "SYNTHETIC DATA - not NSE market data. For offline tests and replays only.",
        "name": name, "seed": seed, "generator_version": GENERATOR_VERSION,
        "end_date": end_date.isoformat(), "interval_minutes": 5, "size": len(instruments),
        "source_behaviour": {"emits_zero_volume_bars": True},
        "provenance": {"format": 1, "provider": "synthetic",
                       "declarations": {"emits_zero_volume_bars": True},
                       "declared_from": f"synthetic generator v{GENERATOR_VERSION} (by construction)",
                       "recorded_at": retrieved_at.isoformat(timespec="seconds"), "adopted": None},
        "generated_as_of": retrieved_at.isoformat(timespec="seconds"),
        "intraday_sessions": [d.isoformat() for d in intraday_days],
        "daily_sessions": [d.isoformat() for d in days],
        "calendar_warnings": cal_warnings,
        "instruments": instruments,
    }
    path = Path(root) / MANIFEST
    tmp = path.with_name(MANIFEST + ".tmp")
    tmp.write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)
    return manifest
