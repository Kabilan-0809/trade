"""Minimal Upstox REST client: auth header, rate limit, retry, error mapping.

The access token comes from the UPSTOX_ACCESS_TOKEN environment variable and is
never included in output, errors or logs. Only GET requests exist here.
"""

from __future__ import annotations

import http.client
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable

from ... import USER_AGENT
from ...marketdata.provider import ProviderError
from ...marketdata.ratelimit import Backoff, RateLimiter
from .token import TokenInfo

BASE_URL = "https://api.upstox.com"
TOKEN_ENV = "UPSTOX_ACCESS_TOKEN"
# USER_AGENT (nse_trader/__init__.py): Upstox's Cloudflare front end rejects
# urllib's default "Python-urllib/x.y" with HTTP 403 / error 1010 (verified live
# 2026-12-03) before the API sees the request; a generic client name is accepted.

# transport(method, url, headers, timeout) -> (http_status, body_bytes)
Transport = Callable[[str, str, dict, float], "tuple[int, bytes]"]


class TransportError(ProviderError):
    """Network-level failure (DNS, refused, timeout)."""


class MissingCredentials(ProviderError):
    pass


def urllib_transport(method: str, url: str, headers: dict, timeout: float) -> tuple[int, bytes]:
    req = urllib.request.Request(url, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise TransportError(f"network error: {getattr(e, 'reason', e)}") from None
    except http.client.HTTPException as e:
        # e.g. IncompleteRead: the connection dropped mid-body (seen live 2026-12-03 22:41)
        raise TransportError(f"network error: {type(e).__name__}") from None


def path_key(instrument_key: str) -> str:
    """Encode an instrument key for a URL path segment (| and spaces)."""
    return urllib.parse.quote(instrument_key, safe="")


RETRYABLE = {429, 500, 502, 503, 504}


class UpstoxClient:
    def __init__(self, token: str, transport: Transport = urllib_transport,
                 limiter: RateLimiter | None = None, backoff: Backoff | None = None,
                 sleep: Callable[[float], None] = time.sleep, timeout: float = 15.0,
                 token_info: TokenInfo | None = None):
        if not token:
            raise MissingCredentials(f"{TOKEN_ENV} is not set")
        self._token = token
        self.token_info = token_info or TokenInfo()
        self.transport = transport
        self.limiter = limiter or RateLimiter()
        self.backoff = backoff or Backoff()
        self.sleep = sleep
        self.timeout = timeout
        self.retries_used = 0

    @classmethod
    def from_env(cls, **kwargs) -> "UpstoxClient":
        return cls(os.environ.get(TOKEN_ENV, "").strip(), token_info=TokenInfo.from_env(), **kwargs)

    def get(self, path: str, params: dict | None = None):
        url = BASE_URL + path
        if params:
            url += "?" + urllib.parse.urlencode(params, safe=",")
        headers = {"Accept": "application/json", "User-Agent": USER_AGENT,
                   "Authorization": f"Bearer {self._token}"}
        last_error: ProviderError | None = None
        for attempt in range(1, self.backoff.max_attempts + 1):
            if attempt > 1:
                self.retries_used += 1
                self.sleep(self.backoff.delay(attempt - 1))
            self.limiter.acquire()
            try:
                status, body = self.transport("GET", url, headers, self.timeout)
            except TransportError as e:
                last_error = e
                continue
            if status in RETRYABLE:
                last_error = _error_from(status, body, self.token_info)
                continue
            return _parse(status, body, self.token_info)
        raise last_error or ProviderError("request failed")


def _decode(body: bytes):
    try:
        return json.loads(body.decode("utf-8")) if body else None
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


STATIC_IP_REQUIRED = "UDAPI1221"     # observed live 2026-12-03: API allowed only from the account's static IP
TOKEN_INVALID = "UDAPI100050"


def _error_from(status: int, body: bytes, info: TokenInfo = TokenInfo()) -> ProviderError:
    doc = _decode(body)
    code, message = None, f"HTTP {status}"
    if isinstance(doc, dict) and doc.get("errors"):
        err = doc["errors"][0] or {}
        code = err.get("error_code") or err.get("errorCode")
        message = err.get("message") or message
    elif isinstance(doc, dict) and doc.get("title"):
        # Cloudflare edge error (e.g. 1010 "Access denied"): the API never saw it.
        code = f"cloudflare_{doc.get('error_code')}"
        message = f"HTTP {status}, blocked by Upstox's Cloudflare edge: {doc['title']}"
    if code == STATIC_IP_REQUIRED:
        message += (" (account restriction: this API is accepted only from the static IP registered "
                    "with Upstox; the token itself was not rejected)")
    elif code == TOKEN_INVALID or (status == 401 and code is None):
        message += f" ({info.rejected_hint()})"
    if status == 429:
        message += " (rate limited)"
    return ProviderError(f"Upstox: {message}", code=code, status=status)


def _parse(status: int, body: bytes, info: TokenInfo = TokenInfo()):
    doc = _decode(body)
    if status != 200 or not isinstance(doc, dict) or doc.get("status") != "success":
        raise _error_from(status, body, info)
    return doc.get("data")
