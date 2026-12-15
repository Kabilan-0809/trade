"""Dataset provenance: recorded at download time, immutable, strictly validated,
read by replay instead of config. Offline only (fake live provider, synthetic data)."""

import json
import shutil
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

from nse_trader import synthetic as S
from nse_trader import window as W
from nse_trader.clock import parse_ist
from nse_trader.marketdata import history as H
from nse_trader.marketdata import provenance as P
from nse_trader.marketdata.models import Candle, Quote
from nse_trader.marketdata.provider import ProviderError
from nse_trader.marketdata.replay import ReplayProvider
from nse_trader.scanner import assess as A
from nse_trader.scanner import scan as SC

from tests.test_window import CAL, CFG, KEY, NOW, TODAY, LiveLike, day_bars

KEY2 = "NSE_EQ|INE009A01021"
MEMBERS = [{"symbol": "RELIANCE", "series": "EQ", "instrument_key": KEY}]


def cfg_with(value):
    return dict(CFG, quality=dict(CFG["quality"], provider_emits_zero_volume_bars=value))


def mixed_today():
    """Today's 5-minute bars to 11:00 with every interval kind: traded bars, a flat
    zero-volume bar (09:30), a zero-volume bar with a price range (09:40) and an
    absent bar (09:55)."""
    bars = day_bars(TODAY, n=21)
    flat, ranged = bars[3], bars[5]
    bars[3] = Candle(flat.start, 100.0, 100.0, 100.0, 100.0, 0, 0.0, 5, True)
    bars[5] = Candle(ranged.start, 100.0, 100.5, 100.0, 100.2, 0, 0.0, 5, True)
    del bars[8]
    return bars



def same_rules_view(result: dict) -> dict:
    """Stage 1.3: live and replay apply the same rules, but the series, MIS and
    corporate-action evidence comes from source-specific places (live: instrument
    file; replay: point-in-time reference / dataset manifest), and every check names
    its source. Compare everything else; those three must fail closed on both sides."""
    te = result["trading_eligibility"]
    return {"data_quality": result["data_quality"], "status": te["status"],
            "checks": [{k: v for k, v in c.items() if k not in ("source", "as_of")}
                       for c in te["checks"] if c["check"] not in ("series", "mis", "corporate_actions")],
            "source_specific_failed": sorted(c["check"] for c in te["checks"]
                                             if c["check"] in ("series", "mis", "corporate_actions") and c["status"] != "pass"),
            "candidate_ready": result["candidate_ready"]}

class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def manifest(self, root):
        return json.loads((Path(root) / P.MANIFEST).read_text(encoding="utf-8"))


class LiveReplayParityTests(Case):
    """The same Upstox data classified live and from the downloaded dataset."""

    def build(self):
        today = mixed_today()
        q = Quote(KEY, "RELIANCE", today[-1].close, NOW - timedelta(seconds=20), 1, {}, 1.0, 80.0, 130.0, NOW)

        class Live(LiveLike):
            def quotes(self, keys, n):
                return {KEY: q}

        class Replay(ReplayProvider):
            def quotes(self, keys, n):
                return {KEY: q}

        live_cache = H.HistoryCache(self.tmp / "live", "real")
        W.prepare(Live(today), live_cache, [KEY], NOW, CAL, CFG)
        ds = H.HistoryCache(self.tmp / "dataset", "real")
        out = W.prepare(Live(today), ds, [KEY], NOW, CAL, CFG)
        # after the close, today's session as Upstox returned it is stored too
        ds.merge(KEY, 5, {TODAY: today}, "upstox", parse_ist("2026-11-28 00:00"), CAL)
        return Live(today), live_cache, Replay.open(ds.root), out

    def test_identical_classification(self):
        live_p, live_cache, rp, out = self.build()
        self.assertEqual(out["provenance"]["status"], "created")
        live = A.assess_members(MEMBERS, live_cache, live_p, NOW, CAL, CFG)
        replay = A.assess_members(MEMBERS, rp.cache, rp, NOW, CAL, CFG)
        self.assertEqual((live["declaration_source"], replay["declaration_source"]),
                         ("config:upstox", "manifest"))
        self.assertEqual(live["emits_zero_volume_bars"], replay["emits_zero_volume_bars"])
        lv, rv = same_rules_view(live["results"][0]), same_rules_view(replay["results"][0])
        self.assertEqual(lv, rv)
        self.assertEqual(lv["source_specific_failed"], ["corporate_actions", "mis", "series"])
        iv = replay["results"][0]["data_quality"]["intervals"]["intervals"]
        self.assertEqual(iv, {"no_trade": ["09:30"], "invalid_ohlc": ["09:40"],
                              "missing_provider_data": ["09:55"]})

    def test_replay_unaffected_by_later_config_changes(self):
        live_p, live_cache, rp, _ = self.build()
        before = A.assess_members(MEMBERS, rp.cache, rp, NOW, CAL, CFG)
        for value in ({"upstox": False}, {"upstox": None}, None, {"replay:real": False}):
            after = A.assess_members(MEMBERS, rp.cache, rp, NOW, CAL, cfg_with(value))
            self.assertEqual(before["results"], after["results"], value)
            self.assertEqual(after["declaration_source"], "manifest")
        # the live provider does follow the config: an absent bar becomes no-trade / unknown
        live_false = A.assess_members(MEMBERS, live_cache, live_p, NOW, CAL, cfg_with({"upstox": False}))
        self.assertIn("09:55", live_false["results"][0]["data_quality"]["intervals"]["intervals"]["no_trade"])
        live_none = A.assess_members(MEMBERS, live_cache, live_p, NOW, CAL, cfg_with(None))
        self.assertEqual(live_none["results"][0]["data_quality"]["intervals"]["intervals"]["unknown"], ["09:55"])

    def test_undeclared_dataset_keeps_absent_bars_unknown(self):
        today = mixed_today()
        ds = H.HistoryCache(self.tmp / "undeclared", "real")
        out = W.prepare(LiveLike(today), ds, [KEY], NOW, CAL, cfg_with(None))
        self.assertEqual(out["provenance"]["provenance"]["declarations"], {"emits_zero_volume_bars": None})
        ds.merge(KEY, 5, {TODAY: today}, "upstox", parse_ist("2026-11-28 00:00"), CAL)
        rp = ReplayProvider.open(ds.root)
        r = A.assess_members(MEMBERS, ds, rp, NOW, CAL, CFG)       # config now says true: ignored
        iv = r["results"][0]["data_quality"]["intervals"]
        self.assertEqual(iv["intervals"]["unknown"], ["09:55"])
        self.assertEqual(iv["counts"]["missing_provider_data"], 0)
        self.assertIn("unknown_intervals", r["results"][0]["data_quality"]["failed"])


class ImmutabilityAndAdoptionTests(Case):
    def test_provenance_is_immutable(self):
        ds = H.HistoryCache(self.tmp / "d", "real")
        W.prepare(LiveLike([]), ds, [KEY], NOW, CAL, CFG)
        first = (ds.root / P.MANIFEST).read_bytes()
        later = NOW + timedelta(days=3)
        self.assertEqual(W.prepare(LiveLike([]), ds, [KEY], later, CAL, CFG)["provenance"]["status"], "existing")
        for value in ({"upstox": False}, {"upstox": None}, None):
            with self.assertRaises(P.ProvenanceError) as ctx:
                W.prepare(LiveLike([]), ds, [KEY2], later, CAL, cfg_with(value))
            self.assertIn("new dataset folder", str(ctx.exception))
        self.assertEqual((ds.root / P.MANIFEST).read_bytes(), first)
        self.assertIsNone(ds.load(KEY2, 5))                   # nothing downloaded after the refusal

    def test_adopts_existing_upstox_cache_with_exact_counts(self):
        ds = H.HistoryCache(self.tmp / "old", "real")
        t1, t2 = parse_ist("2026-11-20 18:00"), parse_ist("2026-11-27 08:30")
        ds.merge(KEY, 5, {d: day_bars(d) for d in (TODAY - timedelta(days=9), TODAY - timedelta(days=8))},
                 "upstox", t1, CAL)
        ds.merge(KEY, 5, {TODAY - timedelta(days=1): day_bars(TODAY - timedelta(days=1))}, "upstox", t2, CAL)
        ds.merge(KEY2, None, {}, "upstox", t2, CAL, [TODAY - timedelta(days=2)])     # one empty session
        out = P.ensure_real(ds, "upstox", {"emits_zero_volume_bars": True}, "test", NOW)
        self.assertEqual(out["status"], "adopted")
        a = out["provenance"]["adopted"]
        self.assertEqual((a["files"], a["instruments"], a["sessions"]), (2, 2, 4))
        self.assertEqual(a["sessions_by_interval"], {"1d": 1, "5m": 3})
        self.assertEqual(a["sources"], ["upstox"])
        # recorded_at is when provenance was written, not when the data was downloaded
        self.assertEqual(a["data_retrieved_at"], {"first": "2026-11-20T18:00:00+05:30",
                                                  "last": "2026-11-27T08:30:00+05:30"})
        self.assertEqual(out["provenance"]["recorded_at"], "2026-11-27T11:00:00+05:30")
        for f in ("5m", "1d"):
            for d, s in json.loads(next((ds.root / f).glob("*.json")).read_text())["sessions"].items():
                self.assertNotEqual(s["retrieved_at"], out["provenance"]["recorded_at"])
        self.assertEqual(P.validate(self.manifest(ds.root), "real")["provider"], "upstox")

    def test_adoption_refused_for_any_foreign_session(self):
        ds = H.HistoryCache(self.tmp / "mixed", "real")
        ds.merge(KEY, 5, {TODAY - timedelta(days=1): day_bars(TODAY - timedelta(days=1))},
                 "upstox", NOW, CAL)
        ds.merge(KEY, 5, {TODAY - timedelta(days=2): day_bars(TODAY - timedelta(days=2))},
                 "other_broker", NOW, CAL)
        with self.assertRaises(P.ProvenanceError) as ctx:
            W.prepare(LiveLike([]), ds, [KEY], NOW, CAL, CFG)
        self.assertIn("other_broker", str(ctx.exception))
        self.assertFalse((ds.root / P.MANIFEST).exists())

    def test_adoption_refused_for_corrupt_cache_file(self):
        ds = H.HistoryCache(self.tmp / "bad", "real")
        ds.merge(KEY, 5, {TODAY - timedelta(days=1): day_bars(TODAY - timedelta(days=1))}, "upstox", NOW, CAL)
        path = ds.path(KEY, 5)
        path.write_text(path.read_text()[:-40], encoding="utf-8")
        with self.assertRaises(P.ProvenanceError):
            W.prepare(LiveLike([]), ds, [KEY], NOW, CAL, CFG)
        self.assertFalse((ds.root / P.MANIFEST).exists())
        self.assertTrue(path.exists())                       # not quarantined behind the user's back

    def test_only_known_real_provider_may_create_a_real_dataset(self):
        class Other(LiveLike):
            name = "other_broker"
        with self.assertRaises(P.ProvenanceError):
            W.prepare(Other([]), H.HistoryCache(self.tmp / "o", "real"), [KEY], NOW, CAL, CFG)
        with self.assertRaises(P.ProvenanceError):
            P.ensure_real(H.HistoryCache(self.tmp / "s", "synthetic"), "upstox", {"emits_zero_volume_bars": True},
                          "x", NOW)


class AtomicWriteTests(Case):
    def test_interrupted_write_leaves_no_manifest_then_recovers(self):
        ds = H.HistoryCache(self.tmp / "d", "real")
        with mock.patch("nse_trader.marketdata.provenance.os.replace", side_effect=OSError("killed")):
            with self.assertRaises(OSError):
                W.prepare(LiveLike([]), ds, [KEY], NOW, CAL, CFG)
        self.assertFalse((ds.root / P.MANIFEST).exists())
        self.assertTrue((ds.root / (P.MANIFEST + ".tmp")).exists())
        with self.assertRaises(P.ProvenanceError):           # the leftover .tmp is never read as provenance
            ReplayProvider.open(ds.root)
        # the interrupted run stopped before any download, so there is nothing to adopt
        self.assertEqual(W.prepare(LiveLike([]), ds, [KEY], NOW, CAL, CFG)["provenance"]["status"], "created")
        self.assertFalse((ds.root / (P.MANIFEST + ".tmp")).exists())
        ReplayProvider.open(ds.root)

    def test_truncated_manifest_fails_closed_and_is_not_overwritten(self):
        ds = H.HistoryCache(self.tmp / "d", "real")
        W.prepare(LiveLike([]), ds, [KEY], NOW, CAL, CFG)
        path = ds.root / P.MANIFEST
        path.write_text(path.read_text()[:30], encoding="utf-8")
        damaged = path.read_bytes()
        with self.assertRaises(P.ProvenanceError):
            ReplayProvider.open(ds.root)
        with self.assertRaises(P.ProvenanceError):
            W.prepare(LiveLike([]), ds, [KEY], NOW, CAL, CFG)
        self.assertEqual(path.read_bytes(), damaged)


def real_manifest(**prov):
    p = {"format": 1, "provider": "upstox", "declarations": {"emits_zero_volume_bars": True},
         "declared_from": "scanner config 0.6.0", "recorded_at": "2026-12-03T15:40:00+05:30", "adopted": None}
    p.update(prov)
    return {"kind": "real", "note": "x", "provenance": p}


class ValidationTests(unittest.TestCase):
    def test_valid_real_and_synthetic(self):
        self.assertEqual(P.validate(real_manifest(), "real")["declarations"], {"emits_zero_volume_bars": True})
        syn = {"kind": "synthetic", "provenance": dict(real_manifest()["provenance"], provider="synthetic")}
        self.assertEqual(P.validate(syn, "synthetic")["provider"], "synthetic")

    def test_rejections(self):
        good = real_manifest()
        adopted = {"files": 1, "instruments": 1, "sessions": 2, "sessions_by_interval": {"5m": 2},
                   "sources": ["upstox"], "data_retrieved_at": None}
        bad = {
            "no manifest": (None, "real"),
            "not an object": ([], "real"),
            "unknown kind": (dict(good, kind="paper"), "real"),
            "kind vs cache": (good, "synthetic"),
            "real without provenance": ({"kind": "real"}, "real"),
            "extra top-level field": (dict(good, source_behaviour={"emits_zero_volume_bars": True}), "real"),
            "provenance not object": (dict(good, provenance="upstox"), "real"),
            "missing key": ({"kind": "real", "provenance": {k: v for k, v in good["provenance"].items()
                                                            if k != "declared_from"}}, "real"),
            "extra key": (real_manifest(extra=1), "real"),
            "format 2": (real_manifest(format=2), "real"),
            "format true": (real_manifest(format=True), "real"),
            "format text": (real_manifest(format="1"), "real"),
            "unknown provider": (real_manifest(provider="other_broker"), "real"),
            "synthetic provider for real": (real_manifest(provider="synthetic"), "real"),
            "empty provider": (real_manifest(provider=""), "real"),
            "declaration text": (real_manifest(declarations={"emits_zero_volume_bars": "yes"}), "real"),
            "declaration int": (real_manifest(declarations={"emits_zero_volume_bars": 1}), "real"),
            "declaration missing": (real_manifest(declarations={}), "real"),
            "declaration extra": (real_manifest(declarations={"emits_zero_volume_bars": True, "x": True}), "real"),
            "naive recorded_at": (real_manifest(recorded_at="2026-12-03T15:40:00"), "real"),
            "utc recorded_at": (real_manifest(recorded_at="2026-12-03T10:10:00+00:00"), "real"),
            "bad adopted": (real_manifest(adopted={"sessions": 3}), "real"),
            "adopted count mismatch": (real_manifest(adopted=dict(adopted, sessions=5)), "real"),
            "adopted foreign source": (real_manifest(adopted=dict(adopted, sources=["upstox", "x"])), "real"),
            "synthetic claims upstox": ({"kind": "synthetic", "provenance": good["provenance"]}, "synthetic"),
            "synthetic adopts": ({"kind": "synthetic", "provenance": dict(good["provenance"], provider="synthetic",
                                                                          adopted=adopted)}, "synthetic"),
            "synthetic disagreement": ({"kind": "synthetic",
                                        "source_behaviour": {"emits_zero_volume_bars": False},
                                        "provenance": dict(good["provenance"], provider="synthetic")}, "synthetic"),
            "old synthetic without declaration": ({"kind": "synthetic"}, "synthetic"),
            "old synthetic bad declaration": ({"kind": "synthetic",
                                               "source_behaviour": {"emits_zero_volume_bars": "true"}}, "synthetic"),
        }
        for name, (doc, kind) in bad.items():
            with self.assertRaises(P.ProvenanceError, msg=name):
                P.validate(doc, kind)

    def test_open_refuses_unreadable_and_missing(self):
        tmp = Path(tempfile.mkdtemp())
        try:
            with self.assertRaises(P.ProvenanceError):
                ReplayProvider.open(tmp)
            (tmp / P.MANIFEST).write_text("{not json", encoding="utf-8")
            with self.assertRaises(P.ProvenanceError):
                ReplayProvider.open(tmp)
            self.assertTrue(issubclass(P.ProvenanceError, ProviderError))     # CLI exit 2
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class ForeignSessionTests(Case):
    def test_session_from_another_provider_isolated_per_stock(self):
        ds = H.HistoryCache(self.tmp / "d", "real")
        W.prepare(LiveLike(day_bars(TODAY, n=21)), ds, [KEY, KEY2], NOW, CAL, CFG)
        ds.merge(KEY, 5, {TODAY: day_bars(TODAY)}, "upstox", parse_ist("2026-11-28 00:00"), CAL)
        ds.merge(KEY2, 5, {TODAY: day_bars(TODAY)}, "other_broker", parse_ist("2026-11-28 00:00"), CAL)
        rp = ReplayProvider.open(ds.root)
        self.assertTrue(rp.intraday_candles(KEY, 5, NOW))
        with self.assertRaises(ProviderError):
            rp.intraday_candles(KEY2, 5, NOW)
        quotes = rp.quotes([KEY, KEY2], NOW)
        self.assertEqual(list(quotes), [KEY])
        self.assertIn("other_broker", rp.last_quote_errors[KEY2])
        members = MEMBERS + [{"symbol": "INFY", "series": "EQ", "instrument_key": KEY2}]
        report = SC.run_scan(members, ds, rp, NOW, CAL, CFG)
        excluded = {e["symbol"]: e for e in report["excluded"]}
        self.assertIn("INFY", excluded)
        self.assertIn("data_quality", excluded["INFY"]["stages"])
        self.assertTrue(any(r.startswith("data quality source_error") and "other_broker" in r
                            for r in excluded["INFY"]["reasons"]), excluded["INFY"])
        self.assertNotIn("data_quality", excluded["RELIANCE"]["stages"])


class SyntheticIsolationTests(Case):
    def gen(self, name):
        root = self.tmp / name
        S.generate(root, name, 7, TODAY, CAL, scenarios=["normal", "missing_bars", "low_liquidity"])
        return root

    def test_new_synthetic_manifest_has_synthetic_provenance(self):
        rp = ReplayProvider.open(self.gen("new"))
        self.assertEqual(rp.provenance["provider"], "synthetic")
        self.assertFalse(rp.provenance["legacy"])
        self.assertEqual(A.declaration(rp, cfg_with({"upstox": False})), (True, "manifest"))

    def test_old_synthetic_dataset_replays_identically(self):
        new, old = self.gen("same"), self.tmp / "old"
        shutil.copytree(new, old)
        man = self.manifest(old)
        del man["provenance"]                                 # the pre-provenance manifest format
        (old / P.MANIFEST).write_text(json.dumps(man), encoding="utf-8")
        rn, ro = ReplayProvider.open(new), ReplayProvider.open(old)
        self.assertTrue(ro.provenance["legacy"])
        members = [{"symbol": i["symbol"], "series": i["series"], "instrument_key": i["instrument_key"]}
                   for i in man["instruments"]]
        now = parse_ist(f"{TODAY.isoformat()} 12:00")
        a = A.assess_members(members, rn.cache, rn, now, CAL, CFG)
        b = A.assess_members(members, ro.cache, ro, now, CAL, cfg_with({"upstox": False}))
        self.assertEqual(a["results"], b["results"])
        self.assertEqual(b["declaration_source"], "manifest (old synthetic format)")
        sa, sb = SC.run_scan(members, rn.cache, rn, now, CAL, CFG), SC.run_scan(members, ro.cache, ro, now, CAL, CFG)
        self.assertEqual([x["symbol"] for x in sa["excluded"]], [x["symbol"] for x in sb["excluded"]])
        self.assertEqual(sa["long_candidates"], sb["long_candidates"])

    def test_synthetic_never_takes_upstox_or_real_provenance(self):
        root = self.gen("iso")
        man = self.manifest(root)
        man["provenance"]["provider"] = "upstox"
        (root / P.MANIFEST).write_text(json.dumps(man), encoding="utf-8")
        with self.assertRaises(P.ProvenanceError):
            ReplayProvider.open(root)
        man["kind"] = "real"                                  # a synthetic cache relabelled as real
        man.pop("source_behaviour")
        man = {k: man[k] for k in ("kind", "provenance")}
        (root / P.MANIFEST).write_text(json.dumps(man), encoding="utf-8")
        rp = ReplayProvider.open(root)                        # manifest is valid on its own ...
        key = S.key_for("normal")
        with self.assertRaises((H.CacheError, ProviderError)):   # ... but the data is not real/upstox
            rp.intraday_candles(key, 5, parse_ist(f"{TODAY.isoformat()} 12:00"))


if __name__ == "__main__":
    unittest.main()
