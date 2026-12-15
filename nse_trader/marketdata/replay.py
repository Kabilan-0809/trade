"""ReplayProvider: serves cached sessions exactly as they were knowable at `now`.

Works over any HistoryCache (real or synthetic). Guarantees, for a given now:
- intraday_candles: today's bars with open + interval <= now only. Forming
  candles are never served (replay has no sub-bar data).
- historical_candles / daily_candles: dates strictly before today only, even
  if a later `to_date` is requested.
- quotes: derived from today's last completed bar (price = its close,
  last_trade_time = its end). net_change uses the previous session's daily
  close when cached. No quote if no bar of today has completed. A key whose
  data cannot be read (corrupt cache file, provider error) gets no quote and
  is listed in `last_quote_errors`; the other keys are unaffected (each quote
  comes from its own file, unlike a live batch call).
Data is served as stored; validation is left to the consumers.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path

from ..clock import IST
from . import provenance as P
from .history import KINDS, CacheError, HistoryCache
from .models import Candle, DailyBar, Health, Quote
from .provider import MarketDataProvider, ProviderError

MANIFEST = P.MANIFEST


def load_manifest(root: Path) -> dict | None:
    return P.read(root)


class ReplayProvider(MarketDataProvider):
    """Requires a dataset manifest with valid provenance (marketdata/provenance.py);
    otherwise ProvenanceError (fail closed). Every served session must come from
    the manifest's provider, else ProviderError for that instrument."""

    def __init__(self, cache: HistoryCache, manifest: dict | None):
        self.provenance = P.validate(manifest, cache.kind)
        self.cache = cache
        self.manifest = manifest
        self.name = f"replay:{cache.kind}"
        self._meta = {i["instrument_key"]: i for i in self.manifest.get("instruments", [])}
        self.last_quote_errors: dict[str, str] = {}
        self.reference = None      # a reference.store.ReferenceStore when --reference is given

    @classmethod
    def open(cls, root: Path) -> "ReplayProvider":
        manifest = load_manifest(root)
        if manifest is None:
            raise P.ProvenanceError(f"{Path(root) / MANIFEST}: no manifest, provenance unknown; replay refused")
        kind = manifest.get("kind") if isinstance(manifest, dict) else None
        if kind not in KINDS:
            raise P.ProvenanceError(f"manifest kind {kind!r} is not supported")
        return cls(HistoryCache(Path(root), kind), manifest)

    def instrument_keys(self) -> list[str]:
        return list(self._meta)

    def symbol(self, key: str) -> str | None:
        return (self._meta.get(key) or {}).get("symbol")

    # ------------------------------------------------------------------

    def health(self, now: datetime) -> Health:
        h = Health(self.name)
        h.add("dataset", True, f"replay of a {self.cache.kind} dataset at {self.cache.root}; "
                               f"provider {self.provenance['provider']}, declarations "
                               f"{self.provenance['declarations']}")
        return h

    def _session(self, key: str, interval: int | None, d: date) -> list:
        bars, sess = self.cache.bars(key, interval, d)
        if sess is not None and not P.source_matches(self.provenance, sess.get("source")):
            raise ProviderError(f"{key} {d}: session source {sess.get('source')!r} does not match "
                                f"the dataset provider {self.provenance['provider']!r}")
        return bars

    def intraday_candles(self, instrument_key: str, interval_minutes: int,
                         now: datetime) -> list[Candle]:
        now = now.astimezone(IST)
        step = timedelta(minutes=interval_minutes)
        return [b for b in self._session(instrument_key, interval_minutes, now.date())
                if b.start + step <= now]

    def historical_candles(self, instrument_key: str, interval_minutes: int,
                           from_date: date, to_date: date, now: datetime) -> list[Candle]:
        if from_date > to_date:
            raise ProviderError("from_date is after to_date")
        last = min(to_date, now.astimezone(IST).date() - timedelta(days=1))
        sessions = self.cache.sessions(instrument_key, interval_minutes)
        out: list[Candle] = []
        for d_text in sorted(sessions):
            d = date.fromisoformat(d_text)
            if from_date <= d <= last:
                out.extend(self._session(instrument_key, interval_minutes, d))
        return out

    def daily_candles(self, instrument_key: str, from_date: date, to_date: date,
                      now: datetime) -> list[DailyBar]:
        if from_date > to_date:
            raise ProviderError("from_date is after to_date")
        last = min(to_date, now.astimezone(IST).date() - timedelta(days=1))
        sessions = self.cache.sessions(instrument_key, None)
        out: list[DailyBar] = []
        for d_text in sorted(sessions):
            d = date.fromisoformat(d_text)
            if from_date <= d <= last:
                out.extend(self._session(instrument_key, None, d))
        return out

    def quotes(self, instrument_keys: list[str], now: datetime) -> dict[str, Quote]:
        now = now.astimezone(IST)
        out: dict[str, Quote] = {}
        self.last_quote_errors = {}
        interval = self.manifest.get("interval_minutes", 5)
        for key in instrument_keys:
            try:
                today = self.intraday_candles(key, interval, now)
                prev = self.daily_candles(key, now.date() - timedelta(days=30),
                                          now.date() - timedelta(days=1), now) if today else []
            except (CacheError, ProviderError) as e:
                self.last_quote_errors[key] = f"{type(e).__name__}: {e}"
                continue
            if not today:
                continue
            last = today[-1]
            prev_close = prev[-1].close if prev else None
            band = (self._meta.get(key) or {}).get("circuit", {}).get(now.date().isoformat(), {})
            out[key] = Quote(
                instrument_key=key, symbol=self.symbol(key), last_price=last.close,
                last_trade_time=last.start + timedelta(minutes=interval),
                volume=sum(b.volume for b in today),
                ohlc={"open": today[0].open, "high": max(b.high for b in today),
                      "low": min(b.low for b in today), "close": last.close},
                net_change=None if prev_close is None else last.close - prev_close,
                lower_circuit=band.get("lower"), upper_circuit=band.get("upper"),
                received_at=now,
            )
        return out
