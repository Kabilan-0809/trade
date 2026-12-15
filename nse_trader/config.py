"""Project paths and settings.

The project root defaults to the folder above this package; tests override it
with the NSE_TRADER_ROOT environment variable.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

ALLOWED_MODES = ("paper",)  # live is deliberately not implemented


@dataclass(frozen=True)
class Paths:
    root: Path

    @property
    def config_dir(self) -> Path:
        return self.root / "config"

    @property
    def settings(self) -> Path:
        return self.config_dir / "settings.json"

    @property
    def settings_example(self) -> Path:
        return self.config_dir / "settings.example.json"

    @property
    def holidays(self) -> Path:
        return self.config_dir / "nse_holidays.json"

    @property
    def runtime(self) -> Path:
        return self.root / "runtime"

    @property
    def kill_switch(self) -> Path:
        return self.runtime / "KILL"

    @property
    def instruments_nse(self) -> Path:
        return self.root / "data" / "instruments" / "NSE.json.gz"

    @property
    def scanner_settings(self) -> Path:
        return self.config_dir / "scanner.json"

    @property
    def scanner_example(self) -> Path:
        return self.config_dir / "scanner.example.json"

    @property
    def universe_dir(self) -> Path:
        return self.root / "data" / "universe"

    @property
    def history_dir(self) -> Path:
        return self.root / "data" / "history"

    @property
    def synthetic_dir(self) -> Path:
        return self.root / "data" / "synthetic"

    @property
    def reference_dir(self) -> Path:
        return self.root / "data" / "reference"

    @property
    def permissions_registry(self) -> Path:
        """User-maintained, gitignored. Code only reads it."""
        return self.config_dir / "data_permissions.json"


MARKET_DATA_DEFAULTS = {
    "provider": "upstox",
    "quote_max_age_seconds": 60,
    "candle_grace_seconds": 90,
}


def market_data_settings(settings: dict) -> dict:
    merged = dict(MARKET_DATA_DEFAULTS)
    merged.update(settings.get("market_data") or {})
    if merged["provider"] != "upstox":
        raise ConfigError(f"market_data.provider {merged['provider']!r} is not implemented")
    return merged


def project_paths() -> Paths:
    override = os.environ.get("NSE_TRADER_ROOT")
    root = Path(override) if override else Path(__file__).resolve().parent.parent
    return Paths(root)


class ConfigError(ValueError):
    pass


UNIVERSE_INT_KEYS = ("expected_count", "min_count", "max_count", "max_unmapped", "max_age_days")


def load_scanner_settings(paths: Paths) -> tuple[dict, list[str]]:
    """Versioned scanner thresholds. Research defaults, not validated strategy values."""
    warnings: list[str] = []
    source = paths.scanner_settings
    if not source.exists():
        source = paths.scanner_example
        warnings.append("config/scanner.json not found; using scanner.example.json")
    if not source.exists():
        raise ConfigError("no scanner settings file in config/")
    try:
        cfg = json.loads(source.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ConfigError(f"{source.name} is not valid JSON: {e}") from e
    if not isinstance(cfg.get("version"), str) or not cfg["version"]:
        raise ConfigError(f"{source.name}: 'version' (string) is required")
    uni = cfg.get("universe")
    if not isinstance(uni, dict) or not isinstance(uni.get("index"), str):
        raise ConfigError(f"{source.name}: 'universe.index' is required")
    for key in UNIVERSE_INT_KEYS:
        value = uni.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ConfigError(f"{source.name}: universe.{key} must be a non-negative integer")
    if not uni["min_count"] <= uni["expected_count"] <= uni["max_count"]:
        raise ConfigError(f"{source.name}: need min_count <= expected_count <= max_count")
    _check_indicator_settings(source.name, cfg.get("indicators"))
    hist = cfg.get("history")
    if not isinstance(hist, dict):
        raise ConfigError(f"{source.name}: 'history' section is required")
    for key in ("lookback_sessions", "daily_lookback_sessions"):
        v = hist.get(key)
        if not isinstance(v, int) or isinstance(v, bool) or v < 2:
            raise ConfigError(f"{source.name}: history.{key} must be an integer >= 2")
    from .window import check_lookback       # local import: window imports config
    check_lookback(cfg)
    _check_quality_settings(source.name, cfg)
    _check_scan_settings(source.name, cfg.get("scan"))
    _check_restriction_settings(source.name, cfg.get("restrictions"))
    return cfg, warnings


def _check_restriction_settings(name: str, r) -> None:
    """Stage 1.3. Required: a config without it would silently use defaults."""
    if not isinstance(r, dict):
        raise ConfigError(f"{name}: 'restrictions' section is required "
                          "(series_master_fresh_after, max_unexplained_gap_pct)")
    t = r.get("series_master_fresh_after")
    try:
        hh, mm = map(int, str(t).split(":"))
        assert 0 <= hh <= 23 and 0 <= mm < 60
    except (ValueError, AssertionError):
        raise ConfigError(f"{name}: restrictions.series_master_fresh_after must be HH:MM") from None
    g = r.get("max_unexplained_gap_pct")
    if not _num(g) or not 0 < g <= 100:
        raise ConfigError(f"{name}: restrictions.max_unexplained_gap_pct must be a number in (0, 100]")


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _check_quality_settings(name: str, cfg: dict) -> None:
    q, e = cfg.get("quality"), cfg.get("eligibility")
    if not isinstance(q, dict) or not isinstance(e, dict):
        raise ConfigError(f"{name}: 'quality' and 'eligibility' sections are required")
    for key in ("quote_max_age_seconds", "max_missing_intervals", "max_unknown_intervals"):
        v = q.get(key)
        if not isinstance(v, int) or isinstance(v, bool) or v < 0:
            raise ConfigError(f"{name}: quality.{key} must be a non-negative integer")
    by_provider = q.get("provider_emits_zero_volume_bars")
    if by_provider is not None and not (
            isinstance(by_provider, dict)
            and all(isinstance(k, str) and k and v in (None, True, False) for k, v in by_provider.items())):
        raise ConfigError(f"{name}: quality.provider_emits_zero_volume_bars must be null or a mapping "
                          "of provider name to true, false or null")
    if not isinstance(e.get("allowed_series"), list) or not all(isinstance(x, str) for x in e["allowed_series"]):
        raise ConfigError(f"{name}: eligibility.allowed_series must be a list of strings")
    for key in ("min_price", "min_avg_daily_traded_value", "min_avg_daily_volume",
                "min_current_traded_value", "max_no_trade_fraction", "circuit_proximity_pct"):
        if not _num(e.get(key)) or e[key] < 0:
            raise ConfigError(f"{name}: eligibility.{key} must be a non-negative number")
    if e["max_no_trade_fraction"] > 1:
        raise ConfigError(f"{name}: eligibility.max_no_trade_fraction must be <= 1")
    n = e.get("daily_lookback_sessions")
    if not isinstance(n, int) or isinstance(n, bool) or n < 1:
        raise ConfigError(f"{name}: eligibility.daily_lookback_sessions must be a positive integer")
    if n > cfg["history"]["daily_lookback_sessions"]:
        raise ConfigError(f"{name}: eligibility.daily_lookback_sessions exceeds history.daily_lookback_sessions")
    if not isinstance(e.get("require_circuit_data"), bool):
        raise ConfigError(f"{name}: eligibility.require_circuit_data must be true or false")
    t = e.get("current_value_check_from")
    try:
        hh, mm = map(int, str(t).split(":"))
        assert 9 <= hh <= 15 and 0 <= mm < 60
    except (ValueError, AssertionError):
        raise ConfigError(f"{name}: eligibility.current_value_check_from must be HH:MM within the session") from None


SCAN_NON_NEGATIVE = ("min_ema_separation_atr", "min_efficiency_ratio", "min_relative_volume",
                     "min_abs_change_pct", "min_ema_slope")


def _check_scan_settings(name: str, sc) -> None:
    if not isinstance(sc, dict):
        raise ConfigError(f"{name}: 'scan' section is required")

    def is_int(v):
        return isinstance(v, int) and not isinstance(v, bool)

    if not is_int(sc.get("top_n")) or sc["top_n"] < 1:
        raise ConfigError(f"{name}: scan.top_n must be a positive integer")
    for key in SCAN_NON_NEGATIVE:
        if not _num(sc.get(key)) or sc[key] < 0:
            raise ConfigError(f"{name}: scan.{key} must be a non-negative number")
    if not is_int(sc.get("max_vwap_crossings")) or sc["max_vwap_crossings"] < 0:
        raise ConfigError(f"{name}: scan.max_vwap_crossings must be a non-negative integer")
    if not _num(sc.get("max_unusable_fraction")) or not 0 <= sc["max_unusable_fraction"] <= 1:
        raise ConfigError(f"{name}: scan.max_unusable_fraction must be between 0 and 1")
    s = sc.get("shortlist_per_side")
    if s is not None and (not is_int(s) or s < 1):
        raise ConfigError(f"{name}: scan.shortlist_per_side must be null or a positive integer")


INDICATOR_POSITIVE_INTS = ("interval_minutes", "ema_fast", "ema_slow", "atr_period",
                           "rvol_lookback_sessions", "er_periods", "ema_slope_bars",
                           "vwap_cross_lookback")


def _check_indicator_settings(name: str, ind) -> None:
    if not isinstance(ind, dict):
        raise ConfigError(f"{name}: 'indicators' section is required")

    def is_int(v):
        return isinstance(v, int) and not isinstance(v, bool)

    for key in INDICATOR_POSITIVE_INTS:
        if not is_int(ind.get(key)) or ind[key] < 1:
            raise ConfigError(f"{name}: indicators.{key} must be a positive integer")
    if not 1 <= ind["interval_minutes"] <= 300:
        raise ConfigError(f"{name}: indicators.interval_minutes must be 1-300")
    for key in ("max_missing_bars", "output_decimals"):
        if not is_int(ind.get(key)) or ind[key] < 0:
            raise ConfigError(f"{name}: indicators.{key} must be a non-negative integer")
    tol = ind.get("seed_weight_tolerance")
    if not isinstance(tol, (int, float)) or isinstance(tol, bool) or not 0 < tol < 1:
        raise ConfigError(f"{name}: indicators.seed_weight_tolerance must be between 0 and 1")
    if not isinstance(ind.get("er_cross_sessions"), bool):
        raise ConfigError(f"{name}: indicators.er_cross_sessions must be true or false")


def load_settings(paths: Paths) -> tuple[dict, list[str]]:
    """Return (settings, warnings). Falls back to the example file, with a warning."""
    warnings: list[str] = []
    source = paths.settings
    if not source.exists():
        source = paths.settings_example
        warnings.append("config/settings.json not found; using settings.example.json")
    if not source.exists():
        raise ConfigError("no settings file in config/")
    try:
        settings = json.loads(source.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise ConfigError(f"{source.name} is not valid JSON: {e}") from e
    mode = settings.get("mode")
    if mode not in ALLOWED_MODES:
        raise ConfigError(f"mode {mode!r} is not allowed; only {ALLOWED_MODES} is implemented")
    return settings, warnings
