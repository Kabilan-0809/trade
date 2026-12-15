"""Stage 1.5: Upstox MIS file facts, freshness and the MIS control (offline)."""

from __future__ import annotations

import gzip
import hashlib
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from nse_trader.brokers.upstox import mis as M
from nse_trader.clock import IST
from nse_trader.scanner.restrictions import mis_from_file

KEY = "NSE_EQ|INE002A01018"
ROWS = [{"segment": "NSE_EQ", "instrument_key": KEY, "exchange_token": "2885", "isin": "INE002A01018",
         "trading_symbol": "RELIANCE", "instrument_type": "EQ", "intraday_margin": 20, "intraday_leverage": 5}]
MEMBER = {"symbol": "RELIANCE", "isin": "INE002A01018", "instrument_key": KEY}
BOD = {"segment": "NSE_EQ", "instrument_key": KEY, "exchange_token": "2885"}


def fake_fetch(last_modified):
    def fetch(url):
        rows = ROWS if "MIS" in url else [{"segment": "NSE_EQ", "instrument_key": KEY, "exchange_token": "9999",
                                           "instrument_type": "BL"}]
        body = gzip.compress(json.dumps(rows).encode())
        return body, {"url": url, "bytes": len(body), "sha256": hashlib.sha256(body).hexdigest(),
                      "last_modified": last_modified, "etag": None}
    return fetch


class MisTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def refresh(self, lm="Thu, 03 Dec 2026 03:00:03 GMT", at=datetime(2026, 12, 3, 9, 0, tzinfo=IST)):
        M.refresh(self.dir, at, fetch=fake_fetch(lm))

    def test_fresh_file_and_present_stock_is_verified_current_day_only(self):
        self.refresh()
        f = M.mis_facts(self.dir, datetime(2026, 12, 3, 10, 0, tzinfo=IST))
        self.assertTrue(f["fresh"])
        c = mis_from_file(MEMBER, BOD, f, live=True)
        self.assertEqual(c["state"], "VERIFIED")
        self.assertIn("not a guarantee", c["detail"])
        self.assertIn("short selling not inferred", c["detail"])

    def test_stale_mis_data_is_unverified(self):
        self.refresh()
        f = M.mis_facts(self.dir, datetime(2026, 12, 4, 10, 0, tzinfo=IST))     # yesterday's file
        self.assertFalse(f["fresh"])
        self.assertEqual(mis_from_file(MEMBER, BOD, f, live=True)["state"], "UNVERIFIED")
        self.refresh(at=datetime(2026, 12, 3, 9, 0, tzinfo=IST), lm="Wed, 02 Dec 2026 03:00:03 GMT")
        f = M.mis_facts(self.dir, datetime(2026, 12, 3, 10, 0, tzinfo=IST))     # fetched today, published yesterday
        self.assertFalse(f["fresh"])
        self.assertIn("not for the session", f["freshness"])

    def test_absence_is_unknown_not_blocked(self):
        self.refresh()
        f = M.mis_facts(self.dir, datetime(2026, 12, 3, 10, 0, tzinfo=IST))
        c = mis_from_file({"symbol": "X", "isin": "INE1", "instrument_key": "NSE_EQ|INE1"}, None, f, live=True)
        self.assertEqual(c["state"], "UNKNOWN")
        self.assertIn("not proof of ineligibility", c["detail"])

    def test_never_applied_to_a_past_session_and_mismatch_is_unverified(self):
        self.refresh()
        f = M.mis_facts(self.dir, datetime(2026, 12, 3, 10, 0, tzinfo=IST))
        self.assertEqual(mis_from_file(MEMBER, BOD, f, live=False)["state"], "UNKNOWN")
        self.assertEqual(mis_from_file(MEMBER, dict(BOD, exchange_token="1"), f, live=True)["state"], "UNVERIFIED")

    def test_missing_or_tampered_file_is_unavailable(self):
        f = M.mis_facts(self.dir, datetime(2026, 12, 3, 10, 0, tzinfo=IST))
        self.assertFalse(f["available"])
        self.assertEqual(mis_from_file(MEMBER, BOD, f, live=True)["state"], "UNKNOWN")
        self.refresh()
        (self.dir / M.MIS_FILE).write_bytes(gzip.compress(b"[]"))
        self.assertFalse(M.mis_facts(self.dir, datetime(2026, 12, 3, 10, 0, tzinfo=IST))["available"])

    def test_suspended_matching_uses_exchange_token_not_key(self):
        susp = [{"segment": "NSE_EQ", "instrument_key": KEY, "exchange_token": "9999", "instrument_type": "BL"}]
        self.assertEqual(M.suspended_by_token(susp, [BOD], [MEMBER]), [])
        susp.append({"segment": "NSE_EQ", "instrument_key": "other", "exchange_token": "2885"})
        self.assertEqual([x["symbol"] for x in M.suspended_by_token(susp, [BOD], [MEMBER])], ["RELIANCE"])


if __name__ == "__main__":
    unittest.main()
