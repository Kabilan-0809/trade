"""P0 guard (docs/PAPER_TRADING_DESIGN.md 5.6, 7): the package contains no order endpoint, order method or
broker order route. Scans the engine package and the UI API source as text (no imports, no network)."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCANNED = [ROOT / "nse_trader", ROOT / "ui" / "api" / "trader_api"]

# endpoints and names of real order placement / modification / cancellation / order streams
FORBIDDEN = [
    r"order/place", r"order/modify", r"order/cancel", r"api-hft\.upstox", r"/v[0-9]+/order",
    r"\bplace_?order\b", r"\bmodify_?order\b", r"\bcancel_?order\b", r"\bsubmit_?order\b",
    r"portfolio-stream-feed", r"/gtt/", r"\bexit_?all_?positions\b",
]
PATTERN = re.compile("|".join(FORBIDDEN), re.IGNORECASE)


def scan(paths) -> list[str]:
    hits = []
    for base in paths:
        for f in sorted(Path(base).rglob("*.py")):
            for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
                if PATTERN.search(line):
                    hits.append(f"{f.relative_to(ROOT)}:{n}: {line.strip()}")
    return hits


class NoOrderCodeTests(unittest.TestCase):
    def test_package_has_no_order_code(self):
        self.assertEqual(scan(SCANNED), [])

    def test_scanner_catches_an_injected_order_endpoint(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.py"
            for bad in ('URL = "https://api-hft.upstox.com/v3/order/place"', "def place_order(q): pass",
                        "client.cancel_order(1)", 'requests.post("/v2/order/modify")'):
                p.write_text(bad + "\n", encoding="utf-8")
                hits = []
                for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
                    if PATTERN.search(line):
                        hits.append(line)
                self.assertTrue(hits, bad)

    def test_upstox_adapter_only_issues_get(self):
        """Every transport call in the Upstox adapter uses the literal verb GET; no write verb appears."""
        calls = 0
        for f in sorted((ROOT / "nse_trader" / "brokers" / "upstox").rglob("*.py")):
            src = f.read_text(encoding="utf-8")
            for m in re.finditer(r"transport\(\s*(['\"])(\w+)\1", src):
                calls += 1
                self.assertEqual(m.group(2), "GET", f"{f.name}: {m.group(0)}")
            self.assertNotRegex(src, r"['\"](POST|PUT|DELETE|PATCH)['\"]", f.name)
        self.assertGreater(calls, 0)


if __name__ == "__main__":
    unittest.main()
