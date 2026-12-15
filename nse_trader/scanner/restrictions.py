"""Per-stock trading restrictions and separate long / short eligibility. Pure decisions;
the facts come from the data source attached to the provider.

Display states (every control carries one):
  VERIFIED    the fact is known from a recorded source and allows the trade
  RESTRICTED  a verified restriction applies but the trade is still allowed
  UNVERIFIED  information exists but cannot be trusted (stale, conflicting, or the
              rule that gives it meaning is not verified)            -> fails
  UNKNOWN     no information                                          -> fails
  BLOCKED     the information forbids the trade                       -> fails

Controls:
  series (current)   live only: the Upstox instrument file (fresh fetch record, key,
                     ISIN and symbol mapping, series agreement with the universe).
                     Replays never use it: a real replay needs a point-in-time
                     reference (--reference) and a synthetic replay uses its own
                     manifest, so today's series never reaches a past session.
  mis                broker intraday product available (both sides)
  surveillance       ASM / GSM / ESM classification, interpreted per side through a
                     rule table; a rule that is not verified fails closed
  short_selling      intraday short selling allowed (short side only)

Sources of restriction facts: a synthetic dataset manifest (declared by
construction). No source exists for real NSE data or live data, so those are
UNKNOWN and every intraday side fails.
"""

from __future__ import annotations

from datetime import datetime, time

VERIFIED, RESTRICTED, UNVERIFIED, UNKNOWN, BLOCKED = "VERIFIED", "RESTRICTED", "UNVERIFIED", "UNKNOWN", "BLOCKED"
STATES = (VERIFIED, RESTRICTED, UNVERIFIED, UNKNOWN, BLOCKED)
PASSING = frozenset({VERIFIED, RESTRICTED})
LONG, SHORT = "long", "short"
DEFAULTS = {"series_master_fresh_after": "06:30", "max_unexplained_gap_pct": 20.0}

# Surveillance rules: what each classification means for an intraday trade.
# None of these is verified against a current NSE circular in this project, so
# every listed stock fails closed today. Recording a verified rule needs the
# circular as evidence (a code change with its reference), never a guess.
SURVEILLANCE_RULES = {
    "GSM": {"restriction": "graded surveillance: trade-for-trade settlement (delivery only); higher stages "
                           "add deposits and limit trading frequency",
            "effect": {LONG: "blocked", SHORT: "blocked"}, "verified": False,
            "source": "not verified against a current NSE circular"},
    "ESM": {"restriction": "enhanced surveillance: trade-for-trade settlement (delivery only)",
            "effect": {LONG: "blocked", SHORT: "blocked"}, "verified": False,
            "source": "not verified against a current NSE circular"},
    "ASM-ST": {"restriction": "short-term additional surveillance: higher margins by stage",
               "effect": {LONG: "unknown", SHORT: "unknown"}, "verified": False,
               "source": "not verified against a current NSE circular"},
    "ASM-LT": {"restriction": "long-term additional surveillance: higher margins by stage; trade-for-trade "
                              "at some stages",
               "effect": {LONG: "unknown", SHORT: "unknown"}, "verified": False,
               "source": "not verified against a current NSE circular"},
}


def control(check: str, state: str, detail: str, source: str | None, as_of, value=None) -> dict:
    status = "pass" if state in PASSING else ("unknown" if state == UNKNOWN else "fail")
    return {"check": check, "status": status, "state": state, "detail": detail, "value": value,
            "threshold": None, "source": source, "as_of": as_of}


# ------------------------------------------------------------------ facts

def declared_facts(provider, key: str | None) -> tuple[dict | None, str, str | None]:
    """(facts or None, source, as_of) for MIS, short selling and surveillance."""
    manifest = getattr(provider, "manifest", None) or {}
    meta = getattr(provider, "_meta", {}).get(key) if key else None
    if meta is not None and manifest.get("kind") == "synthetic":
        src = f"synthetic dataset manifest {manifest.get('name')} (generator v{manifest.get('generator_version')})"
        facts = meta.get("restrictions")
        if facts is None:
            return None, src + ": no restriction declaration (older generator)", manifest.get("generated_as_of")
        return facts, src, manifest.get("generated_as_of")
    if getattr(provider, "name", "").startswith("replay"):
        return None, "none: no MIS, surveillance or short-selling source for real NSE data", None
    return None, "none: no MIS, surveillance or short-selling source for live data", None


def mis(facts, source, as_of) -> dict:
    v = (facts or {}).get("mis")
    if v == "allowed":
        return control("mis", VERIFIED, "intraday product (MIS) available", source, as_of, v)
    if v == "not_allowed":
        return control("mis", BLOCKED, "intraday product (MIS) not offered for this stock", source, as_of, v)
    return control("mis", UNKNOWN, f"MIS availability unknown ({source}); intraday blocked until verified",
                   source, as_of, v)


def mis_from_file(member: dict, bod_row: dict | None, facts: dict | None, live: bool) -> dict:
    """MIS control from the Upstox MIS instruments file (Stage 1.5 fact source).

    VERIFIED only for a live session, with a file published and fetched today,
    and the stock present under the same instrument key, exchange token and
    ISIN as the BOD instrument file. Absence is UNKNOWN (not proof of
    ineligibility); a stale or unmatched file is UNVERIFIED. The file is never
    applied to a past session. Its margin/leverage fields are reported as
    broker terms of the day, not a guarantee, and short selling is not
    inferred from it (the short_selling control is separate and unchanged).
    Not yet consumed by the scan: this milestone does not change live-scan
    restrictions."""
    src = (facts or {}).get("source", "Upstox MIS file")
    as_of = (facts or {}).get("last_modified_ist")
    if not live:
        return control("mis", UNKNOWN, "the current MIS file is never applied to a past session; no "
                       "point-in-time MIS source exists", src, as_of)
    if not facts or not facts.get("available"):
        return control("mis", UNKNOWN, f"MIS file unavailable ({(facts or {}).get('problem')})", src, as_of)
    if not facts.get("fresh"):
        return control("mis", UNVERIFIED, f"MIS file stale: {facts.get('freshness')}", src, as_of)
    row = facts["by_key"].get(member.get("instrument_key"))
    if row is None:
        return control("mis", UNKNOWN, "not in today's MIS file: availability unknown (absence is not "
                       "proof of ineligibility)", src, as_of)
    if not bod_row or str(bod_row.get("exchange_token")) != row["exchange_token"] or             (row.get("isin") or "").upper() != (member.get("isin") or "").upper():
        return control("mis", UNVERIFIED, "MIS row does not match the BOD exchange token / ISIN mapping",
                       src, as_of, row)
    return control("mis", VERIFIED, f"in Upstox's MIS file for {facts['session_date']} (current day only); "
                   f"intraday_margin {row.get('intraday_margin')} / intraday_leverage "
                   f"{row.get('intraday_leverage')} are broker terms, not a guarantee; short selling not "
                   "inferred", src, as_of, {k: row.get(k) for k in ("intraday_margin", "intraday_leverage")})


def short_selling(facts, source, as_of) -> dict:
    v = (facts or {}).get("short_selling")
    if v == "allowed":
        return control("short_selling", VERIFIED, "intraday short selling allowed", source, as_of, v)
    if v == "not_allowed":
        return control("short_selling", BLOCKED, "intraday short selling not allowed", source, as_of, v)
    return control("short_selling", UNKNOWN, f"short-selling permission unknown ({source}); shorts blocked",
                   source, as_of, v)


def surveillance(facts, source, as_of, rules: dict | None = None) -> dict[str, dict]:
    """Per-side surveillance controls. `rules` defaults to SURVEILLANCE_RULES."""
    rules = SURVEILLANCE_RULES if rules is None else rules
    s = (facts or {}).get("surveillance")
    if not isinstance(s, dict) or s.get("status") not in ("none", "listed"):
        c = control("surveillance", UNKNOWN, f"ASM/GSM status unknown ({source})", source, as_of, None)
        return {LONG: c, SHORT: dict(c)}
    if s["status"] == "none":
        c = control("surveillance", VERIFIED, "not on any surveillance list", source, as_of, "none")
        return {LONG: c, SHORT: dict(c)}
    name = f"{s.get('list')} stage {s.get('stage')}" if s.get("stage") is not None else str(s.get("list"))
    rule = rules.get(f"{s.get('list')}:{s.get('stage')}") or rules.get(str(s.get("list")))
    out = {}
    for side in (LONG, SHORT):
        if rule is None:
            out[side] = control("surveillance", UNKNOWN, f"{name}: no rule for this classification",
                                source, as_of, name)
        elif not rule["verified"]:
            out[side] = control("surveillance", UNVERIFIED,
                                f"{name}: {rule['restriction']} (rule not verified: {rule['source']}); "
                                "fails closed", source, as_of, name)
        else:
            eff = rule["effect"].get(side, "unknown")
            state = RESTRICTED if eff == "allowed" else BLOCKED if eff == "blocked" else UNKNOWN
            out[side] = control("surveillance", state,
                                f"{name}: {rule['restriction']}; {side} intraday {eff} ({rule['source']})",
                                source, as_of, name)
        out[side]["rule"] = rule
    return out


# ------------------------------------------------------------------ series

def series_info(provider, member: dict, now: datetime, cfg: dict, allowed: list[str]) -> dict | None:
    """The series check for this stock, or None when a point-in-time reference supplies it."""
    if getattr(provider, "reference", None) is not None:
        return None
    manifest = getattr(provider, "manifest", None) or {}
    series = (member.get("series") or "").upper() or None
    if getattr(provider, "name", "").startswith("replay"):
        if manifest.get("kind") == "synthetic":
            src = f"synthetic dataset manifest {manifest.get('name')} (the dataset's own series)"
            return _series_state(series, allowed, src, manifest.get("generated_as_of"))
        return control("series", UNKNOWN,
                       f"series for {now.date()} unknown: a real replay needs a point-in-time reference "
                       "(--reference); today's classification is never applied to a past session",
                       "none", None, None)
    return verify_current_series(getattr(provider, "series_master", None), member, now, cfg, allowed)


def _series_state(series, allowed, source, as_of, extra="") -> dict:
    from .eligibility import SERIES_REASONS
    if not series:
        return control("series", UNKNOWN, "series unknown" + extra, source, as_of, None)
    if series not in allowed:
        return control("series", BLOCKED, SERIES_REASONS.get(series, f"series {series} not allowed") + extra,
                       source, as_of, series)
    return control("series", VERIFIED, f"series {series}" + extra, source, as_of, series)


def master_freshness(meta: dict | None, problem: str, now: datetime, fresh_after: str) -> dict:
    """fresh only when fetched on the session date at or after `fresh_after` IST and not after now."""
    if meta is None:
        return {"status": "unknown", "fetched_at": None, "detail": problem}
    fetched = meta["fetched_at"]
    hh, mm = map(int, fresh_after.split(":"))
    iso = fetched.isoformat(timespec="seconds")
    if fetched > now:
        return {"status": "invalid", "fetched_at": iso, "detail": f"fetched {iso}, after the evaluation time"}
    local = fetched.astimezone(now.tzinfo)
    if local.date() != now.date() or local.time() < time(hh, mm):
        return {"status": "stale", "fetched_at": iso,
                "detail": f"fetched {iso}; a current file must be fetched on {now.date()} at or after "
                          f"{fresh_after} IST (Upstox refreshes it around 06:00 IST)"}
    return {"status": "fresh", "fetched_at": iso, "detail": f"fetched {iso}"}


def verify_current_series(master, member: dict, now: datetime, cfg: dict, allowed: list[str]) -> dict:
    """Live series from the Upstox instrument file, cross-checked; anything doubtful fails."""
    if master is None:
        return control("series", UNKNOWN, "instrument file not loaded for this run", "none", None)
    c = dict(DEFAULTS, **(cfg or {}))
    fr = master_freshness(master["meta"], master["problem"], now, c["series_master_fresh_after"])
    src = "Upstox instrument file (NSE.json.gz)"
    if fr["status"] != "fresh":
        state = UNKNOWN if fr["status"] == "unknown" else UNVERIFIED
        return control("series", state, f"instrument file {fr['status']}: {fr['detail']}", src, fr["fetched_at"])
    rec = master["index"].get(member.get("instrument_key") or "")
    if rec is None:
        return control("series", UNKNOWN, f"{member.get('instrument_key')} not in the instrument file",
                       src, fr["fetched_at"])
    isin = (member.get("isin") or "").upper()
    sym = (member.get("symbol") or "").upper()
    conflicts = []
    if isin and rec["isin"] and isin != rec["isin"]:
        conflicts.append(f"ISIN {isin} in the universe vs {rec['isin']} in the instrument file")
    if sym and rec["symbol"] and sym != rec["symbol"]:
        conflicts.append(f"symbol {sym} in the universe vs {rec['symbol']} in the instrument file")
    uni = (member.get("series") or "").upper()
    if uni and rec["series"] and uni != rec["series"]:
        conflicts.append(f"series {rec['series']} in the instrument file vs {uni} in the universe snapshot")
    if conflicts:
        return control("series", UNVERIFIED, "mapping or series conflict: " + "; ".join(conflicts),
                       src, fr["fetched_at"], rec["series"])
    extra = "" if uni else " (no universe series to compare)"
    return _series_state(rec["series"], [a.upper() for a in allowed], src + f", {fr['detail']}",
                         fr["fetched_at"], extra)


def load_master(path) -> dict:
    """Instrument file + fetch record, for live runs. Never raises: problems become UNKNOWN."""
    from ..brokers.upstox import instruments
    try:
        rows = instruments.load(path)
    except instruments.InstrumentError as e:
        return {"index": {}, "meta": None, "problem": str(e)}
    meta, problem = instruments.read_meta(path)
    return {"index": instruments.series_index(rows), "meta": meta, "problem": problem}


# ------------------------------------------------------------------ sides

def label_of(check: dict) -> str:
    """Display state for any eligibility check (older checks have no `state`)."""
    if check.get("state"):
        return check["state"]
    return {"pass": VERIFIED, "not_required": UNVERIFIED, "unknown": UNKNOWN}.get(check["status"], BLOCKED)


def _failure(c: dict) -> dict:
    return {"check": c["check"], "state": label_of(c), "status": c["status"], "reason": c["detail"],
            "source": c.get("source"), "as_of": c.get("as_of"), "value": c.get("value"),
            "threshold": c.get("threshold")}


def sides(common: dict, side_controls: dict[str, list[dict]]) -> dict:
    """Long and short decisions: each needs every common check plus its own controls."""
    out = {}
    common_failed = [_failure(c) for c in common["checks"] if c["status"] not in ("pass", "not_required")]
    for side in (LONG, SHORT):
        own = side_controls.get(side, [])
        failed = common_failed + [_failure(c) for c in own if c["status"] != "pass"]
        out[side] = {"status": "eligible" if not failed else "ineligible",
                     "failed": failed, "controls": own}
    return out
