"""Versioned, machine-readable research specifications (Phase 1).

Files live in config/strategies/:
  common.v<N>.json                   shared research settings (windows, eligibility, policies)
  <strategy_id>.v<N>.json            one strategy (momentum_continuation, vwap_reversal)
  portfolio.v<N>.json                capital, books and risk limits (research defaults)
  execution.v<N>.json                fill rules, costs and slippage scenarios
  baselines.lock.json                SHA-256 of every baseline file: baselines are immutable;
                                     a change needs a new version file and a new lock entry
  experiments/<id>.json              one change to one baseline (sensitivity / variant)

Everything here is pure: load, validate, hash, resolve. No market data, no I/O
beyond reading these files. Values are research parameters, never approvals for
real-money trading and never evidence of profitability.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path

SPEC_FORMAT = 1
LOCK_FILE = "baselines.lock.json"
STRATEGY_IDS = ("momentum_continuation", "vwap_reversal", "lsrr")
# Strategies that run alone with their own execution spec (spec field requires_execution). They are excluded
# from current_refs() unless asked for, so runs of the other strategies resolve exactly as before.
ISOLATED_STRATEGIES = ("lsrr",)
ENTRY_FILLS = {"next_1m_open": 1, "next_1m_open_after_decision": 3}   # entry rule -> first execution version
LSRR_LEVELS = ("PDH", "PDL", "ORH", "ORL")
SIDES = ("long", "short")
SESSION_OPEN, SESSION_CLOSE = "09:15", "15:30"
CLOSING_WINDOW_START = "15:15"           # flagged closing-auction-like bars (Stage 1.5)
HIST_ELIGIBILITY_POLICIES = ("fail_closed", "assumed_eligible_labelled", "longs_assumed_shorts_rejected")
PREV_CLOSE_BASES = ("upstox_daily_close",)
RANKING_KEYS = {
    "momentum_continuation": ("abs_change_pct", "relative_volume", "ema_separation_atr"),
    "vwap_reversal": ("vwap_extension_atr", "relative_volume", "confirmation_strength_atr"),
    "lsrr": ("relative_volume", "signal_candle_rvol", "reclaim_depth_atr"),
}
FILE_RE = re.compile(r"^(?P<id>[a-z_]+)\.v(?P<v>\d+)\.json$")
EXPERIMENT_PURPOSES = ("sensitivity", "variant", "portfolio")


class SpecError(ValueError):
    """A specification file is missing, malformed, out of range or not locked."""


def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def spec_hash(obj) -> str:
    return hashlib.sha256(canonical(obj).encode("utf-8")).hexdigest()


# ------------------------------------------------------------------ validators

def _hhmm(name: str, v) -> int:
    if not isinstance(v, str) or not re.fullmatch(r"\d{2}:\d{2}", v):
        raise SpecError(f"{name}: expected 'HH:MM', got {v!r}")
    h, m = int(v[:2]), int(v[3:])
    if h > 23 or m > 59:
        raise SpecError(f"{name}: invalid time {v!r}")
    return h * 60 + m


def _num(name: str, v, lo=None, hi=None, *, lo_open=False, integer=False):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise SpecError(f"{name}: expected a number, got {v!r}")
    if integer and int(v) != v:
        raise SpecError(f"{name}: expected an integer, got {v!r}")
    if lo is not None and (v <= lo if lo_open else v < lo):
        raise SpecError(f"{name}: {v} must be {'>' if lo_open else '>='} {lo}")
    if hi is not None and v > hi:
        raise SpecError(f"{name}: {v} must be <= {hi}")
    return v


def _bool(name: str, v):
    if not isinstance(v, bool):
        raise SpecError(f"{name}: expected true/false, got {v!r}")
    return v


def _keys(name: str, d, required: set[str], optional: set[str] = frozenset()):
    if not isinstance(d, dict):
        raise SpecError(f"{name}: expected an object")
    missing = required - set(d)
    extra = set(d) - required - set(optional) - {"_note"}
    if missing:
        raise SpecError(f"{name}: missing {sorted(missing)}")
    if extra:
        raise SpecError(f"{name}: unknown {sorted(extra)}")


def _header(doc: dict, kind: str, ident: str | None = None):
    for k in ("format", "kind", "id", "version", "status"):
        if k not in doc:
            raise SpecError(f"{kind}: missing {k!r}")
    if doc["format"] != SPEC_FORMAT:
        raise SpecError(f"{kind}: format {doc['format']!r} not supported (expected {SPEC_FORMAT})")
    if doc["kind"] != kind:
        raise SpecError(f"expected kind {kind!r}, got {doc['kind']!r}")
    if ident is not None and doc["id"] != ident:
        raise SpecError(f"{kind}: id {doc['id']!r} != {ident!r}")
    _num(f"{kind}.version", doc["version"], 1, integer=True)
    if doc["status"] != "research_baseline":
        raise SpecError(f"{kind}: status must be 'research_baseline', got {doc['status']!r}")


HEADER = {"format", "kind", "id", "version", "status", "description"}


def validate_common(doc: dict) -> dict:
    _header(doc, "common", "common")
    keys = {"decision_interval_minutes", "execution_interval_minutes", "universe", "windows",
            "entry_cutoff", "square_off", "exclude_from", "eligibility", "historical_eligibility_policy"}
    keys |= {"previous_close", "missing_circuit_evidence", "tradability_assumption_label"} \
        if doc["version"] >= 2 else {"previous_close_basis"}
    if doc["version"] >= 3:
        keys |= {"circuit_assumption_label"}
    _keys("common", doc, HEADER | keys)
    if doc["decision_interval_minutes"] != 5 or doc["execution_interval_minutes"] != 1:
        raise SpecError("common: decisions on completed 5-minute bars, execution on 1-minute bars (fixed)")
    _keys("common.universe", doc["universe"], {"index", "top_n", "survivorship_note"})
    if doc["universe"]["index"] != "NIFTY500":
        raise SpecError("common.universe.index: only NIFTY500 is supported")
    _num("common.universe.top_n", doc["universe"]["top_n"], 1, 50, integer=True)
    open_, close = _hhmm("open", SESSION_OPEN), _hhmm("close", SESSION_CLOSE)
    cutoff = _hhmm("common.entry_cutoff", doc["entry_cutoff"])
    sq = _hhmm("common.square_off", doc["square_off"])
    excl = _hhmm("common.exclude_from", doc["exclude_from"])
    if not (open_ < cutoff < sq < excl <= close):
        raise SpecError("common: need 09:15 < entry_cutoff < square_off < exclude_from <= 15:30")
    if excl > _hhmm("closing window", CLOSING_WINDOW_START):
        raise SpecError(f"common.exclude_from must be <= {CLOSING_WINDOW_START} (closing-window bars unverified)")
    wins = doc["windows"]
    if not isinstance(wins, dict) or not wins:
        raise SpecError("common.windows: expected a non-empty object")
    spans = []
    for name, w in wins.items():
        if not re.fullmatch(r"[a-z_]+", name):
            raise SpecError(f"common.windows: bad name {name!r}")
        _keys(f"common.windows.{name}", w, {"start", "end"})
        s, e = _hhmm(f"{name}.start", w["start"]), _hhmm(f"{name}.end", w["end"])
        if s % 5 or e % 5:
            raise SpecError(f"common.windows.{name}: bounds must lie on the 5-minute grid")
        if not (open_ + 5 <= s < e <= cutoff):
            raise SpecError(f"common.windows.{name}: need 09:20 <= start < end <= entry_cutoff")
        spans.append((s, e, name))
    spans.sort()
    for (s1, e1, n1), (s2, _e2, n2) in zip(spans, spans[1:]):
        if s2 < e1:
            raise SpecError(f"common.windows: {n1} and {n2} overlap")
    el = doc["eligibility"]
    _keys("common.eligibility", el, {"allowed_series", "min_price", "min_avg_daily_traded_value",
                                     "avg_traded_value_sessions", "require_valid_indicators",
                                     "reject_unknown_short_eligibility", "min_circuit_room_pct"})
    if el["allowed_series"] != ["EQ"]:
        raise SpecError("common.eligibility.allowed_series: only ['EQ'] is supported")
    _num("min_price", el["min_price"], 0, lo_open=True)
    _num("min_avg_daily_traded_value", el["min_avg_daily_traded_value"], 0, lo_open=True)
    _num("avg_traded_value_sessions", el["avg_traded_value_sessions"], 1, 250, integer=True)
    _num("min_circuit_room_pct", el["min_circuit_room_pct"], 0, 20)
    if el["require_valid_indicators"] is not True or el["reject_unknown_short_eligibility"] is not True:
        raise SpecError("common.eligibility: require_valid_indicators and reject_unknown_short_eligibility "
                        "are safety rules and must be true")
    if doc["historical_eligibility_policy"] not in HIST_ELIGIBILITY_POLICIES:
        raise SpecError(f"common.historical_eligibility_policy: one of {HIST_ELIGIBILITY_POLICIES}")
    if doc["version"] < 2:
        if doc["previous_close_basis"] not in PREV_CLOSE_BASES:
            raise SpecError(f"common.previous_close_basis: one of {PREV_CLOSE_BASES}")
        return doc
    pc = doc["previous_close"]
    _keys("common.previous_close", pc, {"basis", "cross_check", "cross_check_from", "tolerance_pct",
                                        "on_disagreement", "when_not_checkable"})
    if pc["basis"] not in PREV_CLOSE_BASES:
        raise SpecError(f"common.previous_close.basis: one of {PREV_CLOSE_BASES}")
    if pc["cross_check"] != "within_last_30min_1m_range":
        raise SpecError("common.previous_close.cross_check: only 'within_last_30min_1m_range'")
    _hhmm("previous_close.cross_check_from", pc["cross_check_from"])
    _num("previous_close.tolerance_pct", pc["tolerance_pct"], 0, 5)
    if pc["on_disagreement"] != "quarantine_observation":
        raise SpecError("common.previous_close.on_disagreement: only 'quarantine_observation' "
                        "(never substitute another value)")
    if pc["when_not_checkable"] != "use_labelled":
        raise SpecError("common.previous_close.when_not_checkable: only 'use_labelled'")
    want = "historical_strict_and_exploratory" if doc["version"] >= 3 else "historical_execution_uncertainty"
    if doc["missing_circuit_evidence"] != want:
        raise SpecError(f"common.missing_circuit_evidence: only {want!r} (paper mode always fails closed)")
    if doc["version"] >= 3 and "UNVERIFIED" not in str(doc["circuit_assumption_label"]):
        raise SpecError("common.circuit_assumption_label must contain 'UNVERIFIED'")
    lab = doc["tradability_assumption_label"]
    if not isinstance(lab, str) or "UNVERIFIED" not in lab:
        raise SpecError("common.tradability_assumption_label must contain 'UNVERIFIED'")
    return doc


def _ranking(sid: str, r):
    allowed = RANKING_KEYS[sid]
    if not isinstance(r, list) or not r or len(set(r)) != len(r) or any(k not in allowed for k in r):
        raise SpecError(f"{sid}.ranking: an ordered, duplicate-free list from {list(allowed)}")


def _sides_windows(sid: str, doc: dict, windows: set[str] | None):
    s = doc["sides"]
    if not isinstance(s, list) or not s or len(set(s)) != len(s) or any(x not in SIDES for x in s):
        raise SpecError(f"{sid}.sides: a non-empty subset of {list(SIDES)}")
    w = doc["windows"]
    if not isinstance(w, list) or not w or len(set(w)) != len(w):
        raise SpecError(f"{sid}.windows: a non-empty list of window names")
    if windows is not None and set(w) - windows:
        raise SpecError(f"{sid}.windows: unknown {sorted(set(w) - windows)}")


def validate_strategy(doc: dict, windows: set[str] | None = None) -> dict:
    sid = doc.get("id")
    if sid not in STRATEGY_IDS:
        raise SpecError(f"strategy id {sid!r} not one of {STRATEGY_IDS}")
    _header(doc, "strategy", sid)
    if sid == "lsrr":
        return _validate_lsrr(doc, windows)
    _keys(sid, doc, HEADER | {"sides", "windows", "indicators", "entry", "exits", "ranking"})
    _sides_windows(sid, doc, windows)
    ind = doc["indicators"]
    _keys(f"{sid}.indicators", ind, {"ema_fast", "ema_slow", "atr_period", "rvol_lookback_sessions",
                                     "er_periods", "er_cross_sessions", "ema_slope_bars", "vwap_cross_lookback"})
    _num("ema_fast", ind["ema_fast"], 2, integer=True)
    _num("ema_slow", ind["ema_slow"], ind["ema_fast"], lo_open=True, integer=True)
    for k in ("atr_period", "rvol_lookback_sessions", "er_periods", "ema_slope_bars", "vwap_cross_lookback"):
        _num(f"{sid}.indicators.{k}", ind[k], 1, 200, integer=True)
    _bool("er_cross_sessions", ind["er_cross_sessions"])
    e, x = doc["entry"], doc["exits"]
    if sid == "momentum_continuation":
        _keys(f"{sid}.entry", e, {"require_top_n", "min_ema_separation_atr", "min_ema_slow_slope",
                                  "min_relative_volume", "min_efficiency_ratio", "max_vwap_crossings",
                                  "require_session_direction", "require_close_vs_vwap"}
              | ({"earliest_decision_time"} if doc["version"] >= 2 else set()))
        if doc["version"] >= 2:
            ed = _hhmm("earliest_decision_time", e["earliest_decision_time"])
            if ed % 5 or not (_hhmm("o", "09:20") <= ed <= _hhmm("c", "14:25")):
                raise SpecError(f"{sid}.entry.earliest_decision_time: on the 5-minute grid, 09:20-14:25")
        _bool("require_top_n", e["require_top_n"])
        _num("min_ema_separation_atr", e["min_ema_separation_atr"], 0)
        _num("min_ema_slow_slope", e["min_ema_slow_slope"], 0)
        _num("min_relative_volume", e["min_relative_volume"], 0, lo_open=True)
        _num("min_efficiency_ratio", e["min_efficiency_ratio"], 0, 1)
        _num("max_vwap_crossings", e["max_vwap_crossings"], 0, integer=True)
        _bool("require_session_direction", e["require_session_direction"])
        _bool("require_close_vs_vwap", e["require_close_vs_vwap"])
        _keys(f"{sid}.exits", x, {"stop_atr", "target_r", "time_exit_bars", "opposite_ema_cross",
                                  "close_cross_ema_fast"})
        _num("stop_atr", x["stop_atr"], 0, 10, lo_open=True)
        _num("target_r", x["target_r"], 0, 20, lo_open=True)
        _num("time_exit_bars", x["time_exit_bars"], 1, 75, integer=True)
        _bool("opposite_ema_cross", x["opposite_ema_cross"])
        _bool("close_cross_ema_fast", x["close_cross_ema_fast"])
    else:
        _keys(f"{sid}.entry", e, {"require_top_n", "min_vwap_extension_atr", "prior_trend_bars",
                                  "confirmation", "require_close_vs_ema_fast", "min_relative_volume"}
              | ({"prior_trend_rule", "pattern_bars_same_session"} if doc["version"] >= 2 else set()))
        if doc["version"] >= 2:
            if e["prior_trend_rule"] != "consecutive_closes":
                raise SpecError(f"{sid}.entry.prior_trend_rule: only 'consecutive_closes' "
                                "(each prior close beyond the close before it; not close vs own open)")
            if e["pattern_bars_same_session"] is not True:
                raise SpecError(f"{sid}.entry.pattern_bars_same_session must be true")
        _bool("require_top_n", e["require_top_n"])
        _num("min_vwap_extension_atr", e["min_vwap_extension_atr"], 0, 10, lo_open=True)
        _num("prior_trend_bars", e["prior_trend_bars"], 1, 10, integer=True)
        if e["confirmation"] != "close_beyond_previous_extreme":
            raise SpecError(f"{sid}.entry.confirmation: only 'close_beyond_previous_extreme'")
        _bool("require_close_vs_ema_fast", e["require_close_vs_ema_fast"])
        _num("min_relative_volume", e["min_relative_volume"], 0, lo_open=True)
        _keys(f"{sid}.exits", x, {"stop", "swing_bars", "stop_buffer_atr", "target_r",
                                  "min_reward_r", "time_exit_bars"}
              | ({"vwap_target"} if doc["version"] >= 2 else set()))
        if doc["version"] >= 2 and x["vwap_target"] != "frozen_at_signal":
            raise SpecError(f"{sid}.exits.vwap_target: only 'frozen_at_signal'")
        if x["stop"] != "swing_extreme_including_signal_bar":
            raise SpecError(f"{sid}.exits.stop: only 'swing_extreme_including_signal_bar'")
        _num("swing_bars", x["swing_bars"], 1, 20, integer=True)
        _num("stop_buffer_atr", x["stop_buffer_atr"], 0, 5)
        # target_r null = target at the signal bar's session VWAP; a number = fixed R-multiple target
        if x["target_r"] is not None:
            _num("target_r", x["target_r"], 0, 20, lo_open=True)
        _num("min_reward_r", x["min_reward_r"], 0, 20)
        _num("time_exit_bars", x["time_exit_bars"], 1, 75, integer=True)
    _ranking(sid, doc["ranking"])
    return doc


def _whole_bp(name: str, v, lo, hi):
    _num(name, v, lo, hi, lo_open=True)
    if abs(v * 100 - round(v * 100)) > 1e-9:
        raise SpecError(f"{name}: whole basis points only (e.g. 0.1 = 10 bp)")


def _validate_lsrr(doc: dict, windows: set[str] | None) -> dict:
    """LSRR: only ATR(14), relative volume and VWAP (context) may be configured; no other indicator.
    v2 (audit M1-M3): signal-candle same-slot RVOL, per-level duplicates with fallback to the nearest
    qualifying non-duplicate level, strict tick-size provenance. v1 stays loadable unchanged."""
    sid = "lsrr"
    v2 = doc.get("version", 0) >= 2
    _keys(sid, doc, HEADER | {"sides", "windows", "indicators", "entry", "exits", "ranking", "tick_size",
                              "requires_execution"})
    _sides_windows(sid, doc, windows)
    need = {1: "execution@3", 2: "execution@3", 3: "execution@4"}.get(doc.get("version"), "execution@5")
    if doc["requires_execution"] != need:
        raise SpecError(f"lsrr.requires_execution: version {doc.get('version')} requires {need!r} "
                        "(v1/v2: historical entry strictly after the decision time; v3: paper quote execution)")
    ind = doc["indicators"]
    _keys(f"{sid}.indicators", ind, {"atr_period", "rvol_lookback_sessions"} | ({"rvol_definition"} if v2 else set()))
    if v2 and ind["rvol_definition"] != "signal_candle_same_slot":
        raise SpecError("lsrr.indicators.rvol_definition: only 'signal_candle_same_slot' is implemented")
    _num("lsrr.indicators.atr_period", ind["atr_period"], 2, 50, integer=True)
    _num("lsrr.indicators.rvol_lookback_sessions", ind["rvol_lookback_sessions"], 1, 60, integer=True)
    e = doc["entry"]
    _keys(f"{sid}.entry", e, {"levels", "zone_atr_mult", "zone_min_ticks", "min_close_location",
                              "min_relative_volume", "earliest_decision_time", "approach_rule", "level_choice",
                              "duplicate_rule"})
    _keys(f"{sid}.entry.levels", e["levels"], set(LSRR_LEVELS))
    for k in LSRR_LEVELS:
        _bool(f"lsrr.entry.levels.{k}", e["levels"][k])
    if not any(e["levels"].values()):
        raise SpecError("lsrr.entry.levels: at least one level")
    _num("lsrr.entry.zone_atr_mult", e["zone_atr_mult"], 0, 2)
    _num("lsrr.entry.zone_min_ticks", e["zone_min_ticks"], 1, 20, integer=True)
    _num("lsrr.entry.min_close_location", e["min_close_location"], 0, 1)
    _num("lsrr.entry.min_relative_volume", e["min_relative_volume"], 0, lo_open=True)
    ed = _hhmm("earliest_decision_time", e["earliest_decision_time"])
    if ed % 5 or not (_hhmm("o", "09:20") <= ed <= _hhmm("c", "14:25")):
        raise SpecError("lsrr.entry.earliest_decision_time: on the 5-minute grid, 09:20-14:25")
    fixed = {"approach_rule": "previous_completed_bar_close_beyond_zone_boundary",
             "level_choice": "nearest_qualifying_non_duplicate" if v2 else "nearest_to_signal_close",
             "duplicate_rule": ("per_level_after_complete_qualifying_signal" if v2
                                else "after_complete_qualifying_signal")}
    for k, v in fixed.items():
        if e[k] != v:
            raise SpecError(f"lsrr.entry.{k}: only {v!r} is implemented")
    x = doc["exits"]
    _keys(f"{sid}.exits", x, {"initial_stop_pct", "target_pct", "trail_step_pct", "reference_price",
                              "rounding", "activation"})
    _whole_bp("lsrr.exits.initial_stop_pct", x["initial_stop_pct"], 0, 5)
    _whole_bp("lsrr.exits.target_pct", x["target_pct"], 0, 20)
    _whole_bp("lsrr.exits.trail_step_pct", x["trail_step_pct"], 0, 5)
    if x["target_pct"] <= x["initial_stop_pct"] or x["trail_step_pct"] > x["initial_stop_pct"]:
        raise SpecError("lsrr.exits: target_pct > initial_stop_pct >= trail_step_pct")
    fixed = {"reference_price": "average_fill_price_including_slippage", "rounding": "conservative_to_tick",
             "activation": "next_1m_bar"}
    for k, v in fixed.items():
        if x[k] != v:
            raise SpecError(f"lsrr.exits.{k}: only {v!r} is implemented")
    ts = doc["tick_size"]
    _keys(f"{sid}.tick_size", ts, {"source_preference", "assumed_value", "on_missing", "note"})
    pref = "verified_point_in_time_reference_then_assumption" if v2 else "validated_reference_then_assumption"
    if ts["source_preference"] != pref:
        raise SpecError(f"lsrr.tick_size.source_preference: only {pref!r}")
    _num("lsrr.tick_size.assumed_value", ts["assumed_value"], 0, 1, lo_open=True)
    if ts["on_missing"] not in ("assume_labelled", "reject"):
        raise SpecError("lsrr.tick_size.on_missing: 'assume_labelled' or 'reject'")
    _ranking(sid, doc["ranking"])
    wrong = "relative_volume" if v2 else "signal_candle_rvol"
    if wrong in doc["ranking"]:
        raise SpecError(f"lsrr.ranking: {wrong!r} is not a ranking value of lsrr version {doc.get('version')}")
    return doc


def validate_portfolio(doc: dict) -> dict:
    _header(doc, "portfolio", "portfolio")
    _keys("portfolio", doc, HEADER | {"initial_capital", "books", "limits", "sizing"}
          | ({"initial_capital_label"} if doc["version"] >= 2 else set()))
    if doc["version"] >= 2 and "PLACEHOLDER" not in str(doc["initial_capital_label"]):
        raise SpecError("portfolio.initial_capital_label must state that it is a PLACEHOLDER")
    _num("initial_capital", doc["initial_capital"], 0, lo_open=True)
    if doc["books"] not in ("separate", "shared"):
        raise SpecError("portfolio.books: 'separate' or 'shared'")
    lim = doc["limits"]
    _keys("portfolio.limits", lim, {"max_open_positions", "max_long_positions", "max_short_positions",
                                    "risk_per_trade_pct", "max_open_risk_pct", "max_daily_loss_pct",
                                    "max_gross_exposure_pct", "pyramiding", "max_positions_per_symbol"})
    n = _num("max_open_positions", lim["max_open_positions"], 1, 50, integer=True)
    _num("max_long_positions", lim["max_long_positions"], 0, n, integer=True)
    _num("max_short_positions", lim["max_short_positions"], 0, n, integer=True)
    r = _num("risk_per_trade_pct", lim["risk_per_trade_pct"], 0, 5, lo_open=True)
    o = _num("max_open_risk_pct", lim["max_open_risk_pct"], 0, 20, lo_open=True)
    if o < r:
        raise SpecError("portfolio.limits: max_open_risk_pct must be >= risk_per_trade_pct")
    _num("max_daily_loss_pct", lim["max_daily_loss_pct"], 0, 20, lo_open=True)
    _num("max_gross_exposure_pct", lim["max_gross_exposure_pct"], 0, 500, lo_open=True)
    if lim["pyramiding"] is not False or lim["max_positions_per_symbol"] != 1:
        raise SpecError("portfolio.limits: pyramiding must be false and max_positions_per_symbol 1")
    sz = doc["sizing"]
    _keys("portfolio.sizing", sz, {"method", "max_participation_pct_of_bar_volume", "quantity_step"}
          | ({"participation_basis", "participation_lookback_bars"} if doc["version"] >= 2 else set()))
    if doc["version"] >= 2:
        if sz["participation_basis"] != "mean_volume_prior_completed_1m_bars":
            raise SpecError("portfolio.sizing.participation_basis: only 'mean_volume_prior_completed_1m_bars' "
                            "(never the execution bar's own volume)")
        _num("participation_lookback_bars", sz["participation_lookback_bars"], 1, 60, integer=True)
    if sz["method"] != "fixed_fractional_risk":
        raise SpecError("portfolio.sizing.method: only 'fixed_fractional_risk'")
    _num("max_participation_pct_of_bar_volume", sz["max_participation_pct_of_bar_volume"], 0, 100, lo_open=True)
    if sz["quantity_step"] != 1:
        raise SpecError("portfolio.sizing.quantity_step: cash equities trade in steps of 1 share")
    return doc


QUOTE_ENTRY_FILL = "quote_after_order"          # execution@4+: paper only (D4, U3, U6)
QUOTE_EXECUTION_MIN_VERSION = 4


def validate_quote_execution(doc: dict) -> dict:
    """execution@4+ (paper only): achievable post-signal fills against live quotes (D4). Buy at the best ask,
    sell at the best bid of an S3-qualifying quote, plus a configured additional adverse slippage per side
    (U6), recorded separately from the spread. Never usable by the bar-based historical simulator."""
    v5 = doc["version"] >= DEPTH_EXECUTION_MIN_VERSION
    _keys("execution", doc, HEADER | {"entry_fill", "exit_fill", "stop_trigger", "target_trigger",
                                      "price_reference", "additional_slippage", "quote_qualification",
                                      "passed_bar_open_never_used", "no_qualifying_quote_no_fill",
                                      "exit_never_abandoned", "tick_size", "slippage_verified", "cost_schedule",
                                      "cost_sensitivity_multipliers", "open_items"}
          | ({"depth_model", "participation", "entry_retry_window", "exit_policy", "charges",
              "protective_stop_policy"} if v5 else set()))
    if v5:
        _validate_depth_execution(doc)
    if doc["entry_fill"] != QUOTE_ENTRY_FILL or doc["exit_fill"] != "quote_after_trigger":
        raise SpecError(f"execution@{doc['version']}: entry_fill must be {QUOTE_ENTRY_FILL!r} and exit_fill "
                        "'quote_after_trigger'")
    if doc["stop_trigger"] != "live_ltp_at_or_beyond_stop" or doc["target_trigger"] != "live_ltp_through_target":
        raise SpecError("execution: stop / target triggers are the D10 live price-crossing rules")
    if doc["price_reference"] != {"buy": "best_ask", "sell": "best_bid"}:
        raise SpecError("execution.price_reference: buy at the best ask, sell at the best bid (D4)")
    s = doc["additional_slippage"]
    _keys("execution.additional_slippage", s, {"bps_per_side", "applies_to", "verified", "source"})
    _num("additional_slippage.bps_per_side", s["bps_per_side"], 0, 500)
    if s["applies_to"] != "every_fill_on_top_of_the_quoted_price":
        raise SpecError("additional_slippage.applies_to: 'every_fill_on_top_of_the_quoted_price'")
    if s["verified"] is not False or doc["slippage_verified"] is not False:
        raise SpecError("execution: the additional slippage is an assumption (verified must be false)")
    if not str(s["source"]).strip():
        raise SpecError("additional_slippage.source: required")
    if doc["quote_qualification"] != "paper_thresholds.S3":
        raise SpecError("execution.quote_qualification: 'paper_thresholds.S3'")
    for k in ("passed_bar_open_never_used", "no_qualifying_quote_no_fill", "exit_never_abandoned"):
        if doc[k] is not True:
            raise SpecError(f"execution.{k} cannot be disabled")
    t = doc["tick_size"]
    _keys("execution.tick_size", t, {"value", "verified", "source"})
    _num("tick_size.value", t["value"], 0, 1, lo_open=True)
    _bool("tick_size.verified", t["verified"])
    m = doc["cost_sensitivity_multipliers"]
    if not isinstance(m, list) or not m or 1.0 not in m or any(
            isinstance(x, bool) or not isinstance(x, (int, float)) or x <= 0 for x in m):
        raise SpecError("execution.cost_sensitivity_multipliers: positive numbers including 1.0")
    _validate_schedule(doc["cost_schedule"])
    if not isinstance(doc["open_items"], list) or not all(isinstance(x, str) for x in doc["open_items"]):
        raise SpecError("execution.open_items: a list of strings")
    return doc


DEPTH_EXECUTION_MIN_VERSION = 5                 # execution@5+: depth-aware quantity rule (Q7) and U5 policy ref


def _validate_depth_execution(doc: dict) -> None:
    d = doc["depth_model"]
    _keys("execution.depth_model", d, {"max_displayed_participation", "entry_levels", "exit_levels",
                                       "slippage_per_level", "snapshot_level_reuse_per_order",
                                       "invalid_level_stops_walk", "total_book_quantities_used", "verified", "source"})
    _num("depth_model.max_displayed_participation", d["max_displayed_participation"], 0, 1, lo_open=True)
    if d["entry_levels"] != 1:
        raise SpecError("depth_model.entry_levels: entries consume the best ask only (Q7)")
    _num("depth_model.exit_levels", d["exit_levels"], 1, 5, integer=True)
    for k, want in (("slippage_per_level", True), ("snapshot_level_reuse_per_order", False),
                    ("invalid_level_stops_walk", True), ("total_book_quantities_used", False), ("verified", False)):
        if d[k] is not want:
            raise SpecError(f"depth_model.{k} must be {want}")
    p = doc["participation"]
    _keys("execution.participation", p, {"cap", "basis", "scope", "no_evidence"})
    if p != {"cap": "portfolio.sizing.max_participation_pct_of_bar_volume",
             "basis": "portfolio.sizing.participation_basis", "scope": "per_stock_per_minute_cumulative",
             "no_evidence": "no_fill"}:
        raise SpecError("execution.participation: the portfolio cap, cumulative per stock per minute, no fill "
                        "without evidence")
    if doc["entry_retry_window"] != "paper_thresholds.S5.signal_validity_seconds":
        raise SpecError("execution.entry_retry_window: 'paper_thresholds.S5.signal_validity_seconds'")
    if doc["exit_policy"] != "pending_until_filled_or_session_end":
        raise SpecError("execution.exit_policy: exits are never abandoned")
    if doc["charges"] != {"basis": "parent_order", "brokerage_minimum": "once_per_parent_order",
                          "turnover_charges": "cumulative_filled_turnover",
                          "entry_and_exit_separate_parent_orders": True}:
        raise SpecError("execution.charges: per parent order (approved 2026-12-20)")
    if not re.fullmatch(r"paper_protection@[1-9][0-9]*", str(doc["protective_stop_policy"])):
        raise SpecError("execution.protective_stop_policy: a 'paper_protection@N' reference")


def has_depth_model(doc: dict) -> bool:
    return is_quote_execution(doc) and "depth_model" in doc


def is_quote_execution(doc: dict) -> bool:
    return doc.get("entry_fill") == QUOTE_ENTRY_FILL


def validate_execution(doc: dict) -> dict:
    _header(doc, "execution", "execution")
    if doc["version"] >= QUOTE_EXECUTION_MIN_VERSION:
        return validate_quote_execution(doc)
    v2 = doc["version"] >= 2
    _keys("execution", doc, HEADER | {"entry_fill", "stop_fill", "target_fill", "same_bar_policy",
                                      "missing_bar_policy", "tick_size", "slippage_scenarios",
                                      "default_scenario"}
          | ({"report_scenarios", "slippage_verified", "cost_schedule", "cost_sensitivity_multipliers"}
             if v2 else {"costs"}))
    if doc.get("entry_fill") not in ENTRY_FILLS or doc["version"] < ENTRY_FILLS[doc["entry_fill"]]:
        raise SpecError(f"execution.entry_fill: {doc.get('entry_fill')!r} is not implemented for version "
                        f"{doc['version']} ({ENTRY_FILLS})")
    if doc["entry_fill"] == "next_1m_open_after_decision" and \
            "not verified live execution" not in str(doc.get("description", "")).lower():
        raise SpecError("execution: the after-decision entry is a historical convention; the description must "
                        "state that it is not verified live execution")
    fixed = {"stop_fill": "stop_or_worse_open_on_gap",
             "target_fill": "limit_on_trade_through", "same_bar_policy": "stop_first",
             "missing_bar_policy": "no_fill"}
    for k, v in fixed.items():
        if doc[k] != v:
            raise SpecError(f"execution.{k}: only {v!r} is implemented")
    t = doc["tick_size"]
    _keys("execution.tick_size", t, {"value", "verified", "source"})
    _num("tick_size.value", t["value"], 0, 1, lo_open=True)
    _bool("tick_size.verified", t["verified"])
    sc = doc["slippage_scenarios"]
    if not isinstance(sc, dict) or not {"base", "conservative", "severe"} <= set(sc):
        raise SpecError("execution.slippage_scenarios: needs base, conservative and severe")
    prev = -1
    for name in ("base", "conservative", "severe"):
        _keys(f"slippage.{name}", sc[name], {"bps_per_side", "stop_extra_bps"})
        b = _num(f"slippage.{name}.bps_per_side", sc[name]["bps_per_side"], 0, 500)
        _num(f"slippage.{name}.stop_extra_bps", sc[name]["stop_extra_bps"], 0, 500)
        if b < prev:
            raise SpecError("execution.slippage_scenarios: base <= conservative <= severe")
        prev = b
    if doc["default_scenario"] not in sc:
        raise SpecError("execution.default_scenario: must name a slippage scenario")
    if v2:
        if sorted(doc["report_scenarios"]) != sorted(sc):
            raise SpecError("execution.report_scenarios must list every slippage scenario")
        if doc["slippage_verified"] is not False:
            raise SpecError("execution.slippage_verified must be false (provisional scenarios)")
        m = doc["cost_sensitivity_multipliers"]
        if not isinstance(m, list) or not m or 1.0 not in m or any(
                isinstance(x, bool) or not isinstance(x, (int, float)) or x <= 0 for x in m):
            raise SpecError("execution.cost_sensitivity_multipliers: positive numbers including 1.0")
        _validate_schedule(doc["cost_schedule"])
        return doc
    c = doc["costs"]
    _keys("execution.costs", c, {"verified", "as_of", "sources_needed", "brokerage", "stt_sell_pct",
                                 "exchange_txn_pct", "sebi_fee_pct", "stamp_duty_buy_pct", "gst_pct"})
    _bool("costs.verified", c["verified"])
    _keys("costs.brokerage", c["brokerage"], {"per_order_flat", "per_order_pct", "rule"})
    if c["brokerage"]["rule"] != "lower_of_flat_and_pct":
        raise SpecError("costs.brokerage.rule: only 'lower_of_flat_and_pct'")
    _num("brokerage.per_order_flat", c["brokerage"]["per_order_flat"], 0)
    _num("brokerage.per_order_pct", c["brokerage"]["per_order_pct"], 0, 5)
    for k in ("stt_sell_pct", "exchange_txn_pct", "sebi_fee_pct", "stamp_duty_buy_pct"):
        _num(f"costs.{k}", c[k], 0, 5)
    _num("costs.gst_pct", c["gst_pct"], 0, 50)
    return doc


COST_RATE_KEYS = ("stt_sell_pct", "stamp_duty_buy_pct", "exchange_txn_pct", "sebi_fee_pct", "ipft_pct")
GST_BASES = ("brokerage", "exchange_txn", "sebi_fee", "ipft")


def _date(name, v):
    from datetime import date
    if v is None:
        return None
    try:
        return date.fromisoformat(v)
    except (TypeError, ValueError):
        raise SpecError(f"{name}: expected YYYY-MM-DD or null, got {v!r}") from None


def _validate_schedule(sched):
    """Date-effective cost entries: sorted, contiguous, non-overlapping; the last is open-ended."""
    from datetime import timedelta
    if not isinstance(sched, list) or not sched:
        raise SpecError("execution.cost_schedule: a non-empty list")
    prev_to = None
    for i, e in enumerate(sched):
        n = f"cost_schedule[{i}]"
        _keys(n, e, {"effective_from", "effective_to", "established_from", "verified", "source",
                     "brokerage", "gst_pct", "gst_on"} | set(COST_RATE_KEYS))
        f, to = _date(f"{n}.effective_from", e["effective_from"]), _date(f"{n}.effective_to", e["effective_to"])
        est = _date(f"{n}.established_from", e["established_from"])
        if i == 0 and f is not None:
            raise SpecError(f"{n}: the first entry must have effective_from null (dates before "
                            "established_from are labelled assumptions)")
        if i > 0 and (f is None or prev_to is None or f != prev_to + timedelta(days=1)):
            raise SpecError(f"{n}: must start the day after the previous entry ends")
        if to is not None and f is not None and to < f:
            raise SpecError(f"{n}: effective_to before effective_from")
        if (to is None) != (i == len(sched) - 1):
            raise SpecError(f"{n}: only the last entry is open-ended")
        if est is not None and (f is not None and est < f or to is not None and est > to):
            raise SpecError(f"{n}: established_from outside the entry")
        if i > 0 and est != f:
            raise SpecError(f"{n}: established_from must equal effective_from for a dated change")
        _bool(f"{n}.verified", e["verified"])
        if not isinstance(e["source"], str) or not e["source"]:
            raise SpecError(f"{n}.source required")
        _keys(f"{n}.brokerage", e["brokerage"], {"per_order_flat", "per_order_pct", "rule"})
        if e["brokerage"]["rule"] != "lower_of_flat_and_pct":
            raise SpecError(f"{n}.brokerage.rule: only 'lower_of_flat_and_pct'")
        _num(f"{n}.brokerage.per_order_flat", e["brokerage"]["per_order_flat"], 0)
        _num(f"{n}.brokerage.per_order_pct", e["brokerage"]["per_order_pct"], 0, 5)
        for k in COST_RATE_KEYS:
            _num(f"{n}.{k}", e[k], 0, 5)
        _num(f"{n}.gst_pct", e["gst_pct"], 0, 50)
        if not isinstance(e["gst_on"], list) or any(x not in GST_BASES for x in e["gst_on"]):
            raise SpecError(f"{n}.gst_on: a subset of {list(GST_BASES)}")
        prev_to = to


def costs_for(execution: dict, day) -> dict:
    """Cost rates in force on `day` with their status. Never silently current-for-all:
    a date before the entry's established_from is an ASSUMPTION and says so."""
    if execution["version"] < 2:
        c = execution["costs"]
        return {"rates": c, "schedule_index": None, "verified": False, "assumed": True,
                "label": "flat unverified costs (execution v1)"}
    for i, e in enumerate(execution["cost_schedule"]):
        f, to = _date("f", e["effective_from"]), _date("t", e["effective_to"])
        if (f is None or day >= f) and (to is None or day <= to):
            est = _date("e", e["established_from"])
            assumed = est is None or day < est
            label = (f"rates of schedule entry {i} ({e['source']}) applied to {day}, before the date from "
                     "which they are established: ASSUMED, run cost sensitivity" if assumed
                     else f"schedule entry {i} ({e['source']})")
            return {"rates": e, "schedule_index": i, "verified": bool(e["verified"]) and not assumed,
                    "assumed": assumed, "label": label}
    raise SpecError(f"no cost schedule entry covers {day}")


SIM_EVENT_ORDER = ["validate_bar", "opening_gaps_and_pending_exits", "scheduled_entries_at_open",
                   "intrabar_stop_target", "completed_5m_signals", "schedule_entries_next_open",
                   "completed_bar_time_exits", "update_portfolio_and_audit"]


def validate_simulator(doc: dict) -> dict:
    """Simulator settings. The event order and fill-capacity rule are the implemented ones;
    nothing here can switch off partial-fill accounting, data checks, fail-closed entries, the
    post-fill risk check or unresolved reporting. v1 (Phase 5) stays loadable for the record; v2
    replaces v1's unbounded "fill_remaining_labelled" exit fallback with explicit scenarios."""
    _header(doc, "simulator", "simulator")
    common = {"event_order", "bar_alignment", "entry_window_minutes", "partial_fills", "fill_capacity",
              "zero_volume_bar", "max_stale_minutes", "data_fault_policy", "session_last_bar"}
    if doc["version"] == 1:
        _keys("simulator", doc, HEADER | common | {"exit_capacity_unmeasurable"})
    else:
        _keys("simulator", doc, HEADER | common | {"liquidity_scenarios", "default_liquidity_scenario",
                                                   "pre_trade_reference", "pre_trade_cost_projection",
                                                   "post_fill_risk_check", "session_end",
                                                   "session_continuation_policy"})
    if doc["event_order"] != SIM_EVENT_ORDER:
        raise SpecError(f"simulator.event_order: only the implemented order {SIM_EVENT_ORDER}")
    fixed = {"fill_capacity": "participation_cap_prior_completed_1m_bars", "zero_volume_bar": "no_fill",
             "data_fault_policy": "no_new_entries_for_symbol_after_fault", "partial_fills": True,
             "entry_window_minutes": 5, "session_last_bar": "15:29"}
    if doc["version"] >= 2:
        fixed.update({"default_liquidity_scenario": "strict",
                      "pre_trade_reference": "last_completed_close_moved_against_trade_by_scenario_slippage",
                      "pre_trade_cost_projection": True,
                      "session_end": "unresolved_positions_remain_open_and_reported",
                      "session_continuation_policy": "none"})
    for k, v in fixed.items():
        if doc[k] != v or type(doc[k]) is not type(v):
            raise SpecError(f"simulator.{k}: only {v!r} is implemented")
    if doc["version"] == 1:
        if doc["exit_capacity_unmeasurable"] not in ("fill_remaining_labelled", "hold_pending"):
            raise SpecError("simulator.exit_capacity_unmeasurable: fill_remaining_labelled or hold_pending")
    else:
        ls = doc["liquidity_scenarios"]
        _keys("simulator.liquidity_scenarios", ls, {"strict", "exploratory"})
        _keys("simulator.liquidity_scenarios.strict", ls["strict"], {"insufficient_volume_evidence"})
        if ls["strict"]["insufficient_volume_evidence"] != "no_fill":
            raise SpecError("simulator.liquidity_scenarios.strict: only no_fill (a strict scenario never assumes "
                            "liquidity)")
        ex = ls["exploratory"]
        _keys("simulator.liquidity_scenarios.exploratory", ex, {"insufficient_volume_evidence", "min_evidence_bars"})
        if ex["insufficient_volume_evidence"] != "reduced_lookback":
            raise SpecError("simulator.liquidity_scenarios.exploratory: only reduced_lookback is implemented "
                            "(liquidity is never unlimited)")
        _num("simulator.liquidity_scenarios.exploratory.min_evidence_bars", ex["min_evidence_bars"], 1, 20,
             integer=True)
        pf = doc["post_fill_risk_check"]
        _keys("simulator.post_fill_risk_check", pf, {"limits", "tolerance_pct", "on_breach"})
        if pf["limits"] != ["max_open_risk_pct", "max_gross_exposure_pct", "capital_1x_equity"]:
            raise SpecError("simulator.post_fill_risk_check.limits: all three limits are always checked")
        if pf["tolerance_pct"] != 0 or isinstance(pf["tolerance_pct"], bool):
            raise SpecError("simulator.post_fill_risk_check.tolerance_pct: 0 (a tolerance would raise a safety "
                            "limit; only a separately approved research scenario may change it)")
        if pf["on_breach"] != "halt_new_entries_rest_of_trading_day":
            raise SpecError("simulator.post_fill_risk_check.on_breach: only halt_new_entries_rest_of_trading_day")
    _num("simulator.max_stale_minutes", doc["max_stale_minutes"], 1, 30, integer=True)
    if not isinstance(doc["bar_alignment"], str) or not doc["bar_alignment"]:
        raise SpecError("simulator.bar_alignment: text required")
    return doc


VALIDATORS = {"common": validate_common, "portfolio": validate_portfolio, "execution": validate_execution,
              "simulator": validate_simulator}


# ------------------------------------------------------------------ files, lock, experiments

def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SpecError(f"{path.name}: not found") from None
    except json.JSONDecodeError as e:
        raise SpecError(f"{path.name}: invalid JSON ({e})") from None


def baseline_files(folder: Path) -> dict[str, Path]:
    """{'<id>@<version>': path} for every baseline file in the folder."""
    out = {}
    for p in sorted(folder.glob("*.v*.json")):
        m = FILE_RE.match(p.name)
        if m:
            out[f"{m['id']}@{int(m['v'])}"] = p
    return out


def load_lock(folder: Path) -> dict:
    lock = _read(folder / LOCK_FILE)
    if lock.get("format") != SPEC_FORMAT or not isinstance(lock.get("baselines"), dict):
        raise SpecError(f"{LOCK_FILE}: malformed")
    return lock["baselines"]


def current_refs(folder: Path, baselines: dict[str, dict] | None = None, *,
                 include_isolated: bool = False) -> dict[str, str]:
    """{'id': 'id@version'} the lock names as current (the version new runs use). Isolated strategies
    (ISOLATED_STRATEGIES) are left out unless include_isolated, so existing runs resolve exactly as before."""
    lock = _read(folder / LOCK_FILE)
    cur = lock.get("current")
    if not isinstance(cur, dict) or not cur:
        raise SpecError(f"{LOCK_FILE}: 'current' must name the current version of every baseline id")
    ids = {r.split("@")[0] for r in lock["baselines"]}
    if set(cur) != ids:
        raise SpecError(f"{LOCK_FILE}: 'current' must cover exactly {sorted(ids)}")
    out = {}
    for ident, ver in cur.items():
        ref = f"{ident}@{ver}"
        if ref not in lock["baselines"] or (baselines is not None and ref not in baselines):
            raise SpecError(f"{LOCK_FILE}: current {ref} is not a locked baseline")
        out[ident] = ref
    if not include_isolated:
        for ident in ISOLATED_STRATEGIES:
            out.pop(ident, None)
    return out


def run_refs(folder: Path, baselines: dict[str, dict], strategies: list[str]) -> dict[str, str]:
    """The refs a run of `strategies` uses. An isolated strategy runs alone with the execution spec it names
    (requires_execution); mixing it with any other strategy is refused."""
    refs = current_refs(folder, baselines, include_isolated=True)
    iso = [s for s in strategies if s in ISOLATED_STRATEGIES]
    if not iso:
        for ident in ISOLATED_STRATEGIES:
            refs.pop(ident, None)
        return refs
    if len(strategies) != 1:
        raise SpecError(f"mixed execution run refused: {iso[0]} runs alone (strategies {list(strategies)})")
    need = baselines[refs[iso[0]]]["doc"]["requires_execution"]
    if need not in baselines:
        raise SpecError(f"{iso[0]} requires {need}, which is not a locked baseline")
    if is_quote_execution(baselines[need]["doc"]):
        raise SpecError(f"{refs[iso[0]]} requires {need}, quote-based paper execution: not runnable on 1-minute "
                        "bars (historical runs use the lock's current version)")
    refs["execution"] = need
    return refs


def load_baselines(folder: Path) -> dict[str, dict]:
    """Load, validate and lock-check every baseline. Returns {'id@v': {'doc','sha256','file'}}."""
    files = baseline_files(folder)
    if not files:
        raise SpecError(f"no baseline files in {folder}")
    lock = load_lock(folder)
    out = {}
    for ref, path in files.items():
        doc = _read(path)
        ident, ver = ref.split("@")
        if doc.get("id") != ident or doc.get("version") != int(ver):
            raise SpecError(f"{path.name}: id/version in the file ({doc.get('id')}@{doc.get('version')}) "
                            f"do not match the file name")
        h = spec_hash(doc)
        if ref not in lock:
            raise SpecError(f"{path.name}: not in {LOCK_FILE} (a new baseline must be recorded there)")
        if lock[ref] != h:
            raise SpecError(f"{path.name}: content changed after it was locked "
                            f"(baselines are immutable; create version {int(ver) + 1} instead)")
        out[ref] = {"doc": doc, "sha256": h, "file": path.name}
    for ref in set(lock) - set(out):
        raise SpecError(f"{LOCK_FILE}: {ref} is locked but its file is missing")
    commons = [r for r in out if r.startswith("common@")]
    if not commons:
        raise SpecError("no common baseline")
    for ref, rec in out.items():
        kind = rec["doc"].get("kind")
        if kind == "strategy":
            continue
        if kind not in VALIDATORS:
            raise SpecError(f"{rec['file']}: unknown kind {kind!r}")
        VALIDATORS[kind](rec["doc"])
    windows = set(out[max(commons, key=lambda r: int(r.split('@')[1]))]["doc"]["windows"])
    for ref, rec in out.items():
        if rec["doc"].get("kind") == "strategy":
            validate_strategy(rec["doc"], windows)
    current_refs(folder, out)
    return out


def _walk(doc: dict, path: str):
    parts = path.split(".")
    if not path or any(not p for p in parts):
        raise SpecError(f"bad parameter path {path!r}")
    cur = doc
    for p in parts[:-1]:
        if isinstance(cur, list) and p.isdigit() and int(p) < len(cur):
            cur = cur[int(p)]                      # list entry, e.g. cost_schedule.1.stt_sell_pct
            continue
        if not isinstance(cur, dict) or p not in cur:
            raise SpecError(f"parameter {path!r} does not exist")
        cur = cur[p]
    if not isinstance(cur, dict) or parts[-1] not in cur:
        raise SpecError(f"parameter {path!r} does not exist (a whole list entry cannot be replaced)")
    return cur, parts[-1]


FROZEN_PATHS = ("format", "kind", "id", "version", "status")


def validate_experiment(exp: dict, baselines: dict[str, dict]) -> dict:
    """An experiment changes exactly one parameter of one baseline. Returns the resolved spec."""
    _keys("experiment", exp, {"format", "kind", "id", "base", "purpose", "change", "description"})
    if exp["format"] != SPEC_FORMAT or exp["kind"] != "experiment":
        raise SpecError("experiment: format 1 and kind 'experiment' required")
    if not re.fullmatch(r"[a-z0-9_]+", str(exp["id"])):
        raise SpecError(f"experiment id {exp['id']!r}: lowercase letters, digits and _ only")
    if exp["purpose"] not in EXPERIMENT_PURPOSES:
        raise SpecError(f"experiment {exp['id']}: purpose one of {EXPERIMENT_PURPOSES}")
    if exp["base"] not in baselines:
        raise SpecError(f"experiment {exp['id']}: unknown base {exp['base']!r}")
    ch = exp["change"]
    _keys(f"experiment {exp['id']}.change", ch, {"path", "value"})
    if ch["path"].split(".")[0] in FROZEN_PATHS:
        raise SpecError(f"experiment {exp['id']}: {ch['path']!r} cannot be changed")
    base = baselines[exp["base"]]
    doc = copy.deepcopy(base["doc"])
    parent, leaf = _walk(doc, ch["path"])
    old = parent[leaf]
    if old is not None and ch["value"] is not None and type(old) is not type(ch["value"]) \
            and not (isinstance(old, (int, float)) and isinstance(ch["value"], (int, float))
                     and not isinstance(old, bool) and not isinstance(ch["value"], bool)):
        raise SpecError(f"experiment {exp['id']}: {ch['path']} type {type(ch['value']).__name__} "
                        f"!= baseline {type(old).__name__}")
    same = (type(old) is type(ch["value"]) if isinstance(old, bool) or isinstance(ch["value"], bool)
            else True) and old == ch["value"]
    if same:
        raise SpecError(f"experiment {exp['id']}: value equals the baseline (no change)")
    parent[leaf] = ch["value"]
    kind = doc["kind"]
    try:
        if kind == "strategy":
            commons = sorted((r for r in baselines if r.startswith("common@")), key=lambda r: int(r.split("@")[1]))
            validate_strategy(doc, set(baselines[commons[-1]]["doc"]["windows"]))
        else:
            VALIDATORS[kind](doc)
    except SpecError as e:
        raise SpecError(f"experiment {exp['id']}: result invalid: {e}") from None
    return {"experiment": exp["id"], "base": exp["base"], "base_sha256": base["sha256"],
            "change": {"path": ch["path"], "from": old, "to": ch["value"]},
            "purpose": exp["purpose"], "spec": doc, "sha256": spec_hash(doc)}


def load_experiments(folder: Path, baselines: dict[str, dict]) -> dict[str, dict]:
    out = {}
    d = folder / "experiments"
    if not d.is_dir():
        return out
    for p in sorted(d.glob("*.json")):
        exp = _read(p)
        if p.stem != exp.get("id"):
            raise SpecError(f"{p.name}: file name must equal the experiment id")
        out[exp["id"]] = validate_experiment(exp, baselines)
    hashes = {}
    for eid, r in out.items():
        if r["sha256"] in hashes:
            raise SpecError(f"experiments {hashes[r['sha256']]} and {eid} resolve to the same spec")
        hashes[r["sha256"]] = eid
    return out


def lock_entries(folder: Path) -> dict[str, str]:
    """Hashes the current baseline files (used only to write a lock for a NEW version)."""
    return {ref: spec_hash(_read(p)) for ref, p in baseline_files(folder).items()}
