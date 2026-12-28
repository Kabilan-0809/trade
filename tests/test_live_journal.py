"""P1: append-only hash-chained journal (no network, temporary folders only)."""
import json
import shutil
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

from nse_trader.clock import IST
from nse_trader.live import journal as J

T0 = datetime(2026, 12, 21, 9, 15, 0, tzinfo=IST)


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())
        self.p = self.d / "journal.jsonl"

    def tearDown(self):
        shutil.rmtree(self.d)

    def write(self, n=5):
        j = J.Journal(self.p, run_id="r1", label="LIVE OBSERVATION")
        for i in range(n):
            j.append("candle_final", {"i": i, "bars_sha": "x" * 64}, at=T0, key="NSE_EQ|INE002A01018",
                     t_exch=T0, t_recv=T0)
        return j

    def lines(self):
        return self.p.read_bytes().split(b"\n")[:-1]

    def test_chain_and_reopen(self):
        self.write(5)
        v = J.verify(self.p)
        self.assertTrue(v["ok"])
        self.assertEqual((v["lines"], v["last_seq"]), (5, 5))
        j = J.Journal(self.p, run_id="r1", label="LIVE OBSERVATION")
        r = j.append("session_ended", {}, at=T0)
        self.assertEqual(r["seq"], 6)
        self.assertEqual(r["prev_sha"], v["last_sha"])
        recs = J.read(self.p, since=3)["records"]
        self.assertEqual([x["seq"] for x in recs], [4, 5, 6])
        self.assertEqual([x["seq"] for x in J.read(self.p, events={"session_ended"})["records"]], [6])

    def test_first_line_genesis(self):
        self.write(1)
        self.assertEqual(json.loads(self.lines()[0])["prev_sha"], J.GENESIS)

    def tamper(self, fn):
        ls = self.lines()
        ls = fn(ls)
        self.p.write_bytes(b"\n".join(ls) + b"\n")

    def test_edited_line_detected(self):
        self.write(5)

        def edit(ls):
            r = json.loads(ls[2])
            r["data"]["i"] = 99
            ls[2] = json.dumps(r).encode()
            return ls
        self.tamper(edit)
        v = J.verify(self.p)
        self.assertFalse(v["ok"])
        self.assertEqual((v["bad_line"], v["lines"]), (3, 2))
        self.assertEqual(len(J.read(self.p)["records"]), 2)      # nothing after the break is returned
        with self.assertRaisesRegex(J.JournalError, "chain broken"):
            J.Journal(self.p, run_id="r1", label="LIVE OBSERVATION")

    def test_removed_reordered_inserted_detected(self):
        for fn in (lambda ls: ls[:2] + ls[3:], lambda ls: [ls[0], ls[2], ls[1]] + ls[3:],
                   lambda ls: ls[:2] + [ls[1]] + ls[2:]):
            self.p.unlink(missing_ok=True)
            self.write(5)
            self.tamper(fn)
            self.assertFalse(J.verify(self.p)["ok"])

    def test_torn_last_line(self):
        self.write(3)
        with open(self.p, "ab") as fh:
            fh.write(b'{"seq": 4, "prev')
        v = J.verify(self.p)
        self.assertFalse(v["ok"])
        self.assertIn("torn", v["problem"])
        self.assertEqual(v["lines"], 3)
        with self.assertRaises(J.JournalError):
            J.Journal(self.p, run_id="r1", label="LIVE OBSERVATION")

    def test_validation(self):
        j = J.Journal(self.p, run_id="r1", label="PAPER (simulated)")
        with self.assertRaisesRegex(J.JournalError, "unknown event"):
            j.append("place_order", {}, at=T0)
        with self.assertRaisesRegex(J.JournalError, "timezone"):
            j.append("fault", {}, at=datetime(2026, 12, 21, 9, 15))
        with self.assertRaisesRegex(J.JournalError, "serialisable"):
            j.append("fault", {"x": float("nan")}, at=T0)
        with self.assertRaises(J.JournalError):
            J.Journal(self.p, run_id="../x", label="PAPER (simulated)")
        with self.assertRaises(J.JournalError):
            J.Journal(self.p, run_id="r1", label="LIVE")
        self.assertFalse(self.p.exists())          # nothing was written by refused appends

    def test_failed_write_is_not_recorded(self):
        j = self.write(2)
        with mock.patch("os.fsync", side_effect=OSError("disk gone")):
            with self.assertRaisesRegex(J.JournalError, "write failed"):
                j.append("fault", {"class": "F5"}, at=T0)
        self.assertEqual(j.seq, 2)                 # the in-memory chain did not advance

    def test_read_back_mismatch_is_not_durable(self):
        j = self.write(1)
        real_open = open

        def fake_open(path, mode="r", *a, **k):
            fh = real_open(path, mode, *a, **k)
            if mode == "rb":
                class Wrap:
                    def __enter__(s):
                        return s

                    def __exit__(s, *e):
                        fh.close()

                    def seek(s, n):
                        fh.seek(n)

                    def read(s):
                        return b"garbage"
                return Wrap()
            return fh
        with mock.patch("builtins.open", fake_open):
            with self.assertRaisesRegex(J.JournalError, "not durably recorded"):
                j.append("fault", {}, at=T0)

    def test_every_planned_event_is_known(self):
        self.assertIn("decision", J.EVENTS)
        self.assertIn("agent_note", J.EVENTS)
        self.assertNotIn("order_placed_live", J.EVENTS)


if __name__ == "__main__":
    unittest.main()
