"""Build the configured market-data provider. Tests patch build_provider."""

from __future__ import annotations

from .provider import MarketDataProvider


def build_provider(md_settings: dict, limits=None, backoff: dict | None = None) -> MarketDataProvider:
    """`limits`: optional stricter client-side rate limits ((seconds, requests), ...).
    `backoff`: optional retry backoff (base, factor, cap, max_attempts)."""
    if md_settings["provider"] == "upstox":
        from ..brokers.upstox.client import UpstoxClient
        from ..brokers.upstox.marketdata import UpstoxMarketData
        from .ratelimit import RateLimiter
        from .ratelimit import Backoff
        kw = {"limiter": RateLimiter(limits)} if limits else {}
        if backoff:
            kw["backoff"] = Backoff(**backoff)
        return UpstoxMarketData(UpstoxClient.from_env(**kw))
    raise ValueError(f"unknown provider {md_settings['provider']!r}")
