"""A fake HTTP transport and Upstox payloads for tests.

Shapes follow the official documentation examples (read 2026-12-02); prices and
times are illustrative, not real market data.
"""

import json
from datetime import datetime, timezone

TEN_AM_IST_MS = int(datetime(2026, 12, 2, 4, 30, tzinfo=timezone.utc).timestamp() * 1000)

TOKEN = "test-token-not-real"

PROFILE = {"status": "success", "data": {
    "email": "******", "exchanges": ["NSE"], "products": ["D", "I"], "broker": "UPSTOX",
    "user_id": "******", "user_name": "******", "order_types": ["MARKET", "LIMIT", "SL", "SL-M"],
    "user_type": "individual", "poa": False, "ddpi": False, "is_active": True}}

MARKET_STATUS = {"status": "success", "data": {
    "exchange": "NSE", "status": "NORMAL_OPEN", "last_updated": 1764647100000}}

def full_quote(key="NSE_EQ|INE002A01018", symbol="RELIANCE", ltt_ms=TEN_AM_IST_MS, price=1400.5):
    return {"status": "success", "data": {f"NSE_EQ:{symbol}": {
        "ohlc": {"open": 1390.0, "high": 1405.0, "low": 1388.0, "close": 1400.5},
        "depth": {"buy": [], "sell": []},
        "timestamp": "2026-12-02T10:00:00.100+05:30",
        "instrument_token": key, "symbol": symbol, "last_price": price,
        "volume": 1234567, "average_price": 1398.2, "oi": 0, "net_change": 5.5,
        "total_buy_quantity": 1000, "total_sell_quantity": 900,
        "lower_circuit_limit": 1255.5, "upper_circuit_limit": 1534.5,
        "last_trade_time": str(ltt_ms), "oi_day_high": 0, "oi_day_low": 0}}}


def candles_newest_first(day="2026-12-02", times=("09:25", "09:20", "09:15")):
    rows = []
    for i, t in enumerate(times):
        rows.append([f"{day}T{t}:00+05:30", 100 + i, 101 + i, 99 + i, 100.5 + i, 1000 * (i + 1), 0])
    return {"status": "success", "data": {"candles": rows}}


def error(code, message):
    return {"status": "error", "errors": [{"error_code": code, "message": message,
                                           "property_path": None, "invalid_value": None}]}


# Observed live 2026-12-03 (trimmed): Cloudflare edge block for the default
# Python-urllib User-Agent, and the API's answer to an invalid token.
CLOUDFLARE_1010 = {
    "type": "https://developers.cloudflare.com/support/troubleshooting/http-status-codes/cloudflare-1xxx-errors/error-1010/",
    "title": "Error 1010: Access denied", "status": 403,
    "detail": "The site owner has blocked access based on your browser's signature.",
    "error_code": 1010}

LIVE_INVALID_TOKEN = {"status": "error", "errors": [{
    "errorCode": "UDAPI100050", "message": "Invalid token used to access API",
    "propertyPath": None, "invalidValue": None, "error_code": "UDAPI100050",
    "property_path": None, "invalid_value": None}]}


# Observed live 2026-12-03 on /v2/user/profile for an account with a static-IP rule.
LIVE_STATIC_IP = {"status": "error", "errors": [{
    "errorCode": "UDAPI1221",
    "message": "The API you are trying to access is permitted only when requested from the "
               "static IP configured in your account.",
    "error_code": "UDAPI1221"}]}


class FakeTransport:
    """Routes by URL substring. Each route is a list of (status, payload) used in order;
    the last one repeats. Records every call."""

    def __init__(self, routes):
        self.routes = {k: list(v) for k, v in routes.items()}
        self.calls = []

    def __call__(self, method, url, headers, timeout):
        self.calls.append({"method": method, "url": url, "headers": headers})
        for fragment, responses in self.routes.items():
            if fragment in url:
                status, payload = responses.pop(0) if len(responses) > 1 else responses[0]
                if isinstance(payload, Exception):
                    raise payload
                return status, json.dumps(payload).encode()
        return 404, json.dumps(error("UDAPI404", "no route in fake")).encode()


class NoSleepLimiter:
    def acquire(self):
        return 0.0
