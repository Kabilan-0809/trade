"""Data-permission registry: strict validation, separate uses, expiry handled by
the recorded licence terms, read-only code, per-source universe pause."""

import hashlib
import json
import shutil
import tempfile
import unittest
from datetime import date
from pathlib import Path

from nse_trader import universe as U
from nse_trader.clock import parse_ist
from nse_trader.reference import permissions as PM

from tests import reference_fixtures as F
from tests.test_cli import ROOT, run

NOW = parse_ist("2026-12-03 10:00")


def reg(*records, base=None):
    return PM.Registry.from_records(list(records), base or Path("."))


class ValidationTests(unittest.TestCase):
    def test_valid_record_loads(self):
        r = reg(F.permission())
        self.assertEqual((list(r.records), r.problems), (["fixture-licence"], []))

    def test_invalid_records_are_unusable_and_reported(self):
        cases = {
            "uses missing redistribution": F.permission(uses={"automated_retrieval": False,
                                                              "local_storage": True,
                                                              "personal_backtesting": True}),
            "use not boolean": F.permission(uses={"automated_retrieval": "yes", "local_storage": True,
                                                  "personal_backtesting": True, "redistribution": False}),
            "post-expiry bad value": F.permission(post_expiry_use={"local_storage": "maybe",
                                                                   "personal_backtesting": None,
                                                                   "redistribution": None}),
            "not recorded by user": F.permission(recorded_by="claude"),
            "bad basis": F.permission(basis="verbal"),
            "no evidence hash": F.permission(evidence=F.evidence(sha256="")),
            "expiry before start": F.permission(valid_from="2026-06-01", expires_on="2026-01-01"),
            "no IST offset": F.permission(recorded_at="2026-12-01T10:00:00"),
            "unexpected key": dict(F.permission(), extra=1),
            "bad id": F.permission(pid="Bad ID"),
            "empty datasets": F.permission(datasets=()),
        }
        for name, rec in cases.items():
            r = reg(rec)
            self.assertEqual(r.records, {}, name)
            self.assertEqual(len(r.problems), 1, name)
            ok, why = r.permits(rec.get("permission_id"), "personal_backtesting", "ref-licensed", NOW)
            self.assertFalse(ok, name)

    def test_duplicate_ids_make_every_copy_unusable(self):
        r = reg(F.permission(), F.permission(), F.permission(pid="other"))
        self.assertEqual(list(r.records), ["other"])
        self.assertIn("duplicate", r.problems[0])

    def test_evidence_file_hash_is_verified(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            (tmp / "grant.txt").write_bytes(F.EVIDENCE_BYTES)
            good = reg(F.permission(evidence=F.evidence(file="grant.txt")), base=tmp)
            self.assertIn("fixture-licence", good.records)
            (tmp / "grant.txt").write_bytes(b"altered")
            bad = reg(F.permission(evidence=F.evidence(file="grant.txt")), base=tmp)
            self.assertEqual(bad.records, {})
            self.assertIn("sha256", bad.problems[0])
            missing = reg(F.permission(evidence=F.evidence(file="nowhere.txt")), base=tmp)
            self.assertEqual(missing.records, {})
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_missing_file_is_empty_and_bad_file_is_an_error(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            r = PM.Registry.load(tmp / "data_permissions.json")
            self.assertEqual((r.present, r.records), (False, {}))
            self.assertFalse(r.permits("x", "local_storage", "d", NOW)[0])
            (tmp / "data_permissions.json").write_text("{not json")
            with self.assertRaises(PM.RegistryError):
                PM.Registry.load(tmp / "data_permissions.json")
            (tmp / "data_permissions.json").write_text(json.dumps({"format": 2, "permissions": []}))
            with self.assertRaises(PM.RegistryError):
                PM.Registry.load(tmp / "data_permissions.json")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_code_never_writes_the_registry(self):
        names = [n for n in dir(PM) if any(w in n.lower() for w in ("write", "save", "add", "create"))]
        self.assertEqual(names, [])


class DecisionTests(unittest.TestCase):
    def test_each_use_is_separate(self):
        r = reg(F.permission(uses={"automated_retrieval": False, "local_storage": True,
                                   "personal_backtesting": False, "redistribution": False}))
        got = {u: r.permits("fixture-licence", u, "ref-licensed", NOW)[0] for u in PM.USES}
        self.assertEqual(got, {"automated_retrieval": False, "local_storage": True,
                               "personal_backtesting": False, "redistribution": False})

    def test_scope_dataset_coverage_validity_revocation(self):
        r = reg(F.permission(coverage_from="2025-01-01", coverage_to="2025-12-31",
                             valid_from="2026-01-01"))
        p = lambda **k: r.permits("fixture-licence", "local_storage", k.pop("ds", "ref-licensed"),
                                  k.pop("now", NOW), **k)[0]
        self.assertTrue(p(data_date=date(2025, 6, 2)))
        self.assertFalse(p(data_date=date(2024, 12, 31)))
        self.assertFalse(p(data_date=date(2026, 1, 2)))
        self.assertFalse(p(ds="another-dataset"))
        self.assertFalse(p(now=parse_ist("2025-12-31 10:00")))           # not yet valid
        self.assertFalse(r.permits("unknown-id", "local_storage", "ref-licensed", NOW)[0])
        self.assertFalse(r.permits(None, "local_storage", "ref-licensed", NOW)[0])
        rv = reg(F.permission(revoked={"on": "2026-12-03", "evidence": F.evidence()}))
        self.assertFalse(rv.permits("fixture-licence", "local_storage", "ref-licensed", NOW)[0])
        self.assertTrue(rv.permits("fixture-licence", "local_storage", "ref-licensed",
                                   parse_ist("2026-12-02 10:00"))[0])

    def test_expiry_follows_recorded_terms(self):
        acquired = parse_ist("2026-03-01 10:00")
        after = parse_ist("2027-01-05 10:00")

        def rec(term):
            return reg(F.permission(expires_on="2026-12-31",
                                    uses={"automated_retrieval": True, "local_storage": True,
                                          "personal_backtesting": True, "redistribution": False},
                                    post_expiry_use={"local_storage": term, "personal_backtesting": term,
                                                     "redistribution": None}))
        # before expiry: the uses decide
        self.assertTrue(rec(None).permits("fixture-licence", "automated_retrieval", "ref-licensed", NOW)[0])
        # after expiry: retrieval never
        self.assertFalse(rec(True).permits("fixture-licence", "automated_retrieval", "ref-licensed",
                                           after)[0])
        # continued use of data acquired while valid: as the licence says
        ok, why = rec(True).permits("fixture-licence", "personal_backtesting", "ref-licensed", after,
                                    acquired_at=acquired)
        self.assertTrue(ok, why)
        ok, why = rec(False).permits("fixture-licence", "personal_backtesting", "ref-licensed", after,
                                     acquired_at=acquired)
        self.assertFalse(ok)
        self.assertIn("prohibit", why)
        ok, why = rec(None).permits("fixture-licence", "local_storage", "ref-licensed", after,
                                    acquired_at=acquired)
        self.assertFalse(ok)
        self.assertIn("not recorded", why)
        # post-expiry permission never covers data acquired after expiry, or of unknown age
        self.assertFalse(rec(True).permits("fixture-licence", "local_storage", "ref-licensed", after,
                                           acquired_at=parse_ist("2027-01-02 10:00"))[0])
        self.assertFalse(rec(True).permits("fixture-licence", "local_storage", "ref-licensed", after)[0])
        # and never grants a use the licence did not give in the first place
        r = reg(F.permission(expires_on="2026-12-31",
                             post_expiry_use={"local_storage": True, "personal_backtesting": True,
                                              "redistribution": True}))
        self.assertFalse(r.permits("fixture-licence", "redistribution", "ref-licensed", after,
                                   acquired_at=acquired)[0])


class UniverseSourceTests(unittest.TestCase):
    def test_every_source_is_paused_without_permission(self):
        status = U.source_status(reg(), NOW)
        self.assertEqual([s["automated_retrieval"] for s in status], ["paused", "paused"])
        calls = []
        with self.assertRaisesRegex(U.UniverseError, "paused for every source"):
            U.fetch(status, lambda url: calls.append(url) or b"x")
        self.assertEqual(calls, [])                       # nothing contacted

    def test_sources_are_assessed_separately(self):
        self.assertEqual(len({s["dataset"] for s in U.SOURCES}), len(U.SOURCES))
        self.assertEqual(len({s["operator"] for s in U.SOURCES}), len(U.SOURCES))
        one = reg(F.permission(datasets=["nifty500_constituents@niftyindices.com"],
                               uses={"automated_retrieval": True, "local_storage": True,
                                     "personal_backtesting": True, "redistribution": False}))
        status = U.source_status(one, NOW)
        self.assertEqual({s["id"]: s["automated_retrieval"] for s in status},
                         {"nse_archives": "paused", "niftyindices": "permitted"})
        calls = []
        raw, url = U.fetch(status, lambda u: calls.append(u) or b"data")
        self.assertEqual((raw, url, calls), (b"data", U.SOURCES[1]["url"], [U.SOURCES[1]["url"]]))

    def test_storage_only_permission_does_not_allow_download(self):
        r = reg(F.permission(datasets=["nifty500_constituents@archives.nseindia.com"]))
        status = U.source_status(r, NOW)
        self.assertEqual(status[0]["automated_retrieval"], "paused")
        self.assertIn("does not allow automated_retrieval", status[0]["detail"])

    def test_fallback_between_permitted_sources(self):
        both = reg(F.permission(datasets=[s["dataset"] for s in U.SOURCES],
                                uses={"automated_retrieval": True, "local_storage": True,
                                      "personal_backtesting": True, "redistribution": False}))

        def get(url):
            if url == U.SOURCES[0]["url"]:
                raise TimeoutError("timed out")
            return b"data"
        self.assertEqual(U.fetch(U.source_status(both, NOW), get), (b"data", U.SOURCES[1]["url"]))
        with self.assertRaisesRegex(U.UniverseError, "universe import"):
            U.fetch(U.source_status(both, NOW), lambda u: (_ for _ in ()).throw(OSError("refused")))


class CliTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        shutil.copytree(ROOT / "config", self.root / "config")
        (self.root / "config" / "data_permissions.json").unlink(missing_ok=True)

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_universe_refresh_paused_and_sources_listed(self):
        code, out = run("universe", "refresh", "--now", "2026-12-03 10:00", root=self.root)
        self.assertEqual(code, 2)
        self.assertIn("paused for every source", out["errors"][0])
        code, out = run("reference", "sources", "--now", "2026-12-03 10:00", root=self.root)
        self.assertEqual((code, out["data"]["paused"]), (0, ["nse_archives", "niftyindices"]))

    def test_permissions_command_is_read_only(self):
        code, out = run("reference", "permissions", "--now", "2026-12-03 10:00", root=self.root)
        self.assertEqual((code, out["data"]["present"], out["data"]["records"]), (0, False, []))
        path = self.root / "config" / "data_permissions.json"
        path.write_text(json.dumps({"format": 1, "permissions": [
            F.permission(), F.permission(pid="broken", recorded_by="assistant")]}))
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        code, out = run("reference", "permissions", "--now", "2026-12-03 10:00", root=self.root)
        self.assertEqual(code, 1)
        self.assertEqual([r["permission_id"] for r in out["data"]["records"]], ["fixture-licence"])
        self.assertEqual(out["data"]["records"][0]["state"], "valid")
        self.assertIn("broken", out["data"]["invalid"][0])
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)


if __name__ == "__main__":
    unittest.main()
