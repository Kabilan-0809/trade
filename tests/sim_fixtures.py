"""SYNTHETIC 1-minute sessions and scripted strategy decisions for simulator tests (not market data)."""

from __future__ import annotations

import dataclasses
from datetime import date, datetime, time, timedelta

from nse_trader.clock import IST
from nse_trader.marketdata.models import Candle
from nse_trader.simulator import engine as E
from nse_trader.simulator.signals import ScriptedSignals
from nse_trader.strategy import spec as S
from tests.strategy_fixtures import TODAY

from pathlib import Path

REAL = Path(__file__).resolve().parent.parent / "config" / "strategies"
BASE = S.load_baselines(REAL)
REFS = S.current_refs(REAL, BASE)
DAY = TODAY
STRATS = ["momentum_continuation", "vwap_reversal"]


def t(hhmm: str, day: date = DAY) -> datetime:
    return datetime.combine(day, time(int(hhmm[:2]), int(hhmm[3:])), IST)


def flat(price: float = 100.0, vol: int = 50_000, spread: float = 0.05, day: date = DAY) -> list[Candle]:
    out, s = [], t("09:15", day)
    while s <= t("15:29", day):
        out.append(Candle(s, price, price + spread, price - spread, price, vol, 0.0, 1, True))
        s += timedelta(minutes=1)
    return out


def setbar(bars: list[Candle], hhmm: str, **kw) -> list[Candle]:
    want = t(hhmm, bars[0].start.date())
    return [dataclasses.replace(b, **kw) if b.start == want else b for b in bars]


def drop(bars: list[Candle], *hhmm: str) -> list[Candle]:
    gone = {t(h, bars[0].start.date()) for h in hhmm}
    return [b for b in bars if b.start not in gone]


def shift(bars: list[Candle], from_hhmm: str, price: float, spread: float = 0.05) -> list[Candle]:
    """From from_hhmm on, every bar is flat at `price`."""
    s0 = t(from_hhmm, bars[0].start.date())
    return [dataclasses.replace(b, open=price, high=price + spread, low=price - spread, close=price)
            if b.start >= s0 else b for b in bars]


def mom_signal(key: str, T: datetime, side: str = "long", close: float = 100.0, atr: float = 1.0, rank: int = 1,
               tradability: str = "ASSUMED", eligible: bool = True, failures=None) -> dict:
    return {"strategy": "momentum_continuation", "version": 2, "symbol": key.split("|")[1], "key": key,
            "decision_time": T, "side": side, "signal": True, "signal_bar_close": close, "rank": rank,
            "tradability": tradability if eligible else None,
            "eligibility": {"side": side, "eligible": eligible, "failures": failures or [],
                            "tradability": tradability if eligible else None},
            "labels": ["SYNTHETIC scripted decision"], "execution_uncertainties": [], "rules": [],
            "exit_plan": {"atr": atr, "stop_atr": 1.2, "target_r": 2.0, "time_exit_bars": 12}}


def rev_signal(key: str, T: datetime, side: str = "long", close: float = 100.0, stop: float = 98.0,
               vwap: float = 103.0, atr: float = 1.0, rank: int = 1, tradability: str = "ASSUMED") -> dict:
    return {"strategy": "vwap_reversal", "version": 2, "symbol": key.split("|")[1], "key": key,
            "decision_time": T, "side": side, "signal": True, "signal_bar_close": close, "rank": rank,
            "tradability": tradability,
            "eligibility": {"side": side, "eligible": True, "failures": [], "tradability": tradability},
            "labels": ["SYNTHETIC scripted decision"], "execution_uncertainties": [], "rules": [],
            "exit_plan": {"atr": atr, "stop": stop, "swing_extreme": stop, "target_vwap_at_signal": vwap,
                          "target_r": None, "min_reward_r": 1.0, "time_exit_bars": 6}}


def sim(bars: dict, signals: list[dict], *, mode: str = "synthetic", kill=lambda x: False, scenario: str = "base",
        run_id: str = "t1", state: dict | None = None, source=None, history_5m: dict | None = None,
        dataset_id: str = "synthetic-fixture-v1", strategies=STRATS, liquidity: str | None = None,
        day: date = DAY) -> E.Simulator:
    data = E.SessionData(day=day, bars_1m=bars, symbols={k: k.split("|")[1] for k in bars},
                         dataset_id=dataset_id, history_5m=history_5m or {})
    return E.Simulator(data=data, baselines=BASE, refs=REFS, source=source or ScriptedSignals(signals),
                       kill_switch=kill, run_id=run_id, mode=mode, slippage_scenario=scenario,
                       circuit_scenario="exploratory" if mode != "paper" else None, strategies=strategies, state=state,
                       liquidity_scenario=liquidity)


def events(st: dict, *types: str, key: str | None = None) -> list[dict]:
    return [e for e in st["events"] if (not types or e["type"] in types) and (key is None or e["key"] == key)]
