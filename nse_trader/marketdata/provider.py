"""The interface every market-data provider (broker) implements.

Adding a broker means one new class implementing these methods and returning
the normalised models; nothing above this layer may depend on broker formats.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import date, datetime

from .models import Candle, DailyBar, Health, Quote


class ProviderError(RuntimeError):
    """A provider call failed. `code` is the provider's error code, if any."""

    def __init__(self, message: str, code: str | None = None, status: int | None = None):
        super().__init__(message)
        self.code = code
        self.status = status


class MarketDataProvider(ABC):
    name: str = "abstract"

    @abstractmethod
    def health(self, now: datetime) -> Health:
        """Check credentials and connectivity. Never raises for a failed check."""

    @abstractmethod
    def quotes(self, instrument_keys: list[str], now: datetime) -> dict[str, Quote]:
        """Latest quotes keyed by instrument key. Missing keys are absent."""

    @abstractmethod
    def intraday_candles(self, instrument_key: str, interval_minutes: int,
                         now: datetime) -> list[Candle]:
        """Today's candles, oldest first, partial candle flagged complete=False."""

    @abstractmethod
    def historical_candles(self, instrument_key: str, interval_minutes: int,
                           from_date: date, to_date: date, now: datetime) -> list[Candle]:
        """Past candles (inclusive dates), oldest first."""

    @abstractmethod
    def daily_candles(self, instrument_key: str, from_date: date, to_date: date,
                      now: datetime) -> list[DailyBar]:
        """Daily bars (inclusive dates), oldest first. A bar for now's date (or later)
        is flagged complete=False: its close is not final. Read-only."""
