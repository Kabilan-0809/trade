"""Upstox token type and expiry. Declared by the user in environment variables; never inferred from the token.

UPSTOX_TOKEN_TYPE        STANDARD (default when unset) or ANALYTICS
UPSTOX_TOKEN_EXPIRES_ON  ANALYTICS only, optional: the expiry date shown by Upstox, YYYY-MM-DD

This module never reads the token itself, and its errors never repeat a configured value (a token may have been
pasted into the wrong variable).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from ...clock import IST
from ...marketdata.provider import ProviderError

TYPE_ENV = "UPSTOX_TOKEN_TYPE"
EXPIRES_ENV = "UPSTOX_TOKEN_EXPIRES_ON"
STANDARD, ANALYTICS = "STANDARD", "ANALYTICS"
UNKNOWN = "UNKNOWN"
TOKEN_EXPIRY = time(3, 30)
STOP_MARGIN = timedelta(minutes=10)
MAX_VALIDITY_DAYS = 366                 # one year, including a leap day


class TokenConfigError(ProviderError):
    """The declared token type or expiry date is unusable."""


def token_expiry(now: datetime) -> datetime:
    """A STANDARD token valid now expires at the next 03:30 IST (documented rule)."""
    now = now.astimezone(IST)
    t = datetime.combine(now.date(), TOKEN_EXPIRY, IST)
    return t if now < t else t + timedelta(days=1)


@dataclass(frozen=True)
class TokenInfo:
    type: str = STANDARD
    expires_on: date | None = None      # ANALYTICS only; Upstox shows a date, the time of day is not known

    @classmethod
    def from_env(cls) -> "TokenInfo":
        kind = os.environ.get(TYPE_ENV, "").strip().upper() or STANDARD
        raw = os.environ.get(EXPIRES_ENV, "").strip()
        if kind not in (STANDARD, ANALYTICS):
            raise TokenConfigError(f"{TYPE_ENV} must be {STANDARD} or {ANALYTICS} (value not shown)")
        if not raw:
            return cls(kind)
        if kind == STANDARD:
            raise TokenConfigError(f"{EXPIRES_ENV} applies only to {TYPE_ENV}={ANALYTICS}; unset it")
        try:
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", raw):
                raise ValueError
            return cls(kind, date.fromisoformat(raw))
        except ValueError:
            raise TokenConfigError(f"{EXPIRES_ENV} must be a date YYYY-MM-DD (value not shown)") from None

    def expires_at(self, now: datetime) -> datetime | None:
        """Exact expiry time; None when it is not known (always for ANALYTICS)."""
        return token_expiry(now) if self.type == STANDARD else None

    def expiry_text(self, now: datetime) -> str:
        """STANDARD: ISO time. ANALYTICS: the declared date, or UNKNOWN."""
        if self.type == STANDARD:
            return token_expiry(now).isoformat()
        return self.expires_on.isoformat() if self.expires_on else UNKNOWN

    def stop_at(self, now: datetime) -> datetime | None:
        """Default stop time of a long run: 10 minutes before expiry. The declared ANALYTICS date counts from
        00:00 IST (time of day unknown, so the earliest). None: expiry unknown, a rejected token still stops it."""
        if self.type == STANDARD:
            return token_expiry(now) - STOP_MARGIN
        return datetime.combine(self.expires_on, time(0), IST) - STOP_MARGIN if self.expires_on else None

    def problem(self, now: datetime) -> str | None:
        """Why the declared expiry date cannot be right for a usable token, or None."""
        if self.expires_on is None:
            return None
        today = now.astimezone(IST).date()
        if self.expires_on < today:
            return f"declared expiry date {self.expires_on} has passed: renew the token or correct {EXPIRES_ENV}"
        if (self.expires_on - today).days > MAX_VALIDITY_DAYS:
            return f"declared expiry date {self.expires_on} is more than one year ahead: correct {EXPIRES_ENV}"
        return None

    def rejected_hint(self) -> str:
        if self.type == STANDARD:
            return "Upstox access tokens expire daily at 03:30 IST; generate a new one"
        return "Analytics Token not accepted: it may have expired or been revoked; check it on the Upstox Developer Apps page"
