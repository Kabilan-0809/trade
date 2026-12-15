"""Per-session eligibility rules of a versioned 1-minute dataset (one implementation, used by
`acquire status`, the readiness gate and the historical backtest source).

Every stored session of an instrument is classified from its journal summary, the anomaly register
(quarantine, identity, classified events, warm-up, gap rule) and the instrument's official daily closes:

- **excluded** (`codes` non-empty): the data is not used at all (bars withheld everywhere);
- **not tradeable** (`not_tradeable` non-empty, `codes` empty): the data is valid and is served as history
  for later sessions, but the instrument may not be traded in that session;
- **eligible**: neither.

Reason codes are machine-readable. Nothing here adjusts or repairs a price: a classified event only
decides which sessions are excluded or not tradeable.
"""

from __future__ import annotations

import re
from datetime import date

from .history import COMPLETE, EMPTY, INCOMPLETE, INVALID

REASON_CODES = {
    # validation codes (from the stored validation problems of the session)
    "INVALID_OHLC": "a 1-minute bar with open or close outside low-high, low <= 0 or negative volume",
    "OFF_GRID_BAR": "a bar off the 1-minute grid or outside 09:15-15:29",
    "DUPLICATE_BAR": "two bars with the same start",
    "WRONG_INTERVAL": "a bar that is not a 1-minute bar",
    "WRONG_DATE": "a bar dated on another day",
    "NOT_IST": "a bar timestamp not in IST",
    "NON_TRADING_DAY": "bars on a weekend or holiday",
    "SPECIAL_SESSION": "a special (non-regular) session such as Muhurat or a budget-day session",
    "MISSING_SESSION": "no bars for the session",
    # anomaly register
    "QUARANTINED": "inside a quarantine of the anomaly register",
    "UNRESOLVED_CORPORATE_ACTION": "an unresolved corporate action of the anomaly register on that date",
    "BEFORE_IDENTITY_VALIDITY": "before the instrument identity (ISIN) became valid",
    "UNEXPLAINED_GAP": "open vs the validated official previous close beyond the gap rule, not explained by a "
                       "classified event",
    "BASIS_UNVERIFIED": "the instrument's units were retrieved on more than one day (adjustment basis unverified)",
    # classified events (user decisions in the anomaly register)
    "DEMERGER_EX_DATE": "demerger / scheme ex-date (prices not adjusted)",
    "SPECIAL_DIVIDEND_EX_DATE": "special-dividend ex-date (prices not adjusted)",
    "PRICE_BASIS_BREAK": "event date of a price-basis break",
    "DATA_RESUMPTION": "first session after a provider data hole",
    "PRICE_BASIS_QUARANTINE": "before a price-basis break: history quarantined pending verification",
    "PREVIOUS_SESSION_UNVERIFIED": "the previous actual trading session is a special session whose data is missing or "
                                   "invalid or whose official close fails its cross-check: the gap cannot be verified",
}
NOT_TRADEABLE_CODES = {
    "POST_EVENT_WARMUP": "after a basis-breaking event, before the required complete post-event sessions exist "
                         "(served as history only)",
    "PRICE_BAND_SESSION": "a classified price-band move, or an opening-band print without minute evidence of trading "
                          "away from the band before the earliest entry: data kept, no fill is assumed in that session",
    "PREVIOUS_CLOSE_UNVERIFIED": "the previous session gives no usable previous-close reference (daily close outside its "
                                 "last-30-minute range, or neither a daily close nor a valid final 1-minute close, or "
                                 "the previous session is excluded / not stored): entries are rejected, data kept",
}
# what each classified event class does (the register names the class; the behaviour is fixed here)
EVENT_RULES = {
    "DEMERGER_EX_DATE": {"exclude_event": True, "warmup": True, "quarantine_before": False, "not_tradeable": None},
    "SPECIAL_DIVIDEND_EX_DATE": {"exclude_event": True, "warmup": True, "quarantine_before": False,
                                 "not_tradeable": None},
    "PRICE_BASIS_BREAK": {"exclude_event": True, "warmup": True, "quarantine_before": True, "not_tradeable": None},
    "DATA_RESUMPTION": {"exclude_event": True, "warmup": True, "quarantine_before": False, "not_tradeable": None},
    "PRICE_BAND_MOVE": {"exclude_event": False, "warmup": False, "quarantine_before": False,
                        "not_tradeable": "PRICE_BAND_SESSION"},
    "OPENING_BAND_PRINT": {"exclude_event": False, "warmup": False, "quarantine_before": False, "not_tradeable": None},
    "ORDINARY_DIVIDEND": {"exclude_event": False, "warmup": False, "quarantine_before": False, "not_tradeable": None},
}
ANOMALY_CODES = ("QUARANTINED", "UNRESOLVED_CORPORATE_ACTION", "BEFORE_IDENTITY_VALIDITY", "PRICE_BASIS_QUARANTINE",
                 "DEMERGER_EX_DATE", "SPECIAL_DIVIDEND_EX_DATE", "PRICE_BASIS_BREAK", "DATA_RESUMPTION")
IRREGULAR = ("SPECIAL_SESSION", "NON_TRADING_DAY")
# earliest possible entry fill: the 1-minute open at the end of the first completed 5-minute bar of the earliest
# decision window (09:20 in common v1-v3; a test keeps this equal to the specs)
EARLIEST_ENTRY = "09:20"

_PROBLEM_PATTERNS = (
    (re.compile(r"^\d\d:\d\d: invalid OHLC/volume$"), "INVALID_OHLC"),
    (re.compile(r"^\d\d:\d\d: off grid or outside session$"), "OFF_GRID_BAR"),
    (re.compile(r"^\d\d:\d\d: duplicate$"), "DUPLICATE_BAR"),
    (re.compile(r"^\d\d:\d\d: interval \d+$"), "WRONG_INTERVAL"),
    (re.compile(r": wrong date$"), "WRONG_DATE"),
    (re.compile(r": not IST$"), "NOT_IST"),
    (re.compile(r"^bars on a (weekend|holiday)$"), "NON_TRADING_DAY"),
    (re.compile(r"^special session \(not a regular session\)$"), "SPECIAL_SESSION"),
)


def problem_code(text: str) -> str | None:
    """Reason code of one stored validation problem, or None if it cannot be classified."""
    for pat, code in _PROBLEM_PATTERNS:
        if pat.search(text):
            return code
    return None


def is_regular(s: dict) -> bool:
    """A stored session that is a regular trading session with data (not empty, special or non-trading)."""
    return s.get("s") != EMPTY and not any(problem_code(p) in IRREGULAR for p in s.get("p") or [])


def reference_kind(s: dict) -> str | None:
    """Kind of a REFERENCE-INDEX session summary: "regular" (an ordinary strategy session: on-grid bars and no
    special / non-trading flag), "special" (the exchange traded, but as a special session: flagged special or
    non-trading, or every bar outside 09:15-15:29 such as a Muhurat session), or None (no trading)."""
    if s.get("s") == EMPTY or not s.get("b"):
        return None
    irregular = any(problem_code(p) in IRREGULAR for p in s.get("p") or [])
    return "regular" if not irregular and s.get("n", 0) > 0 else "special"


def gap_limit(anomalies: dict) -> float:
    return float(anomalies.get("gap_rule", {}).get("max_unexplained_session_gap_pct", 20.0))


def base_exclusions(symbol: str, d: str, s: dict, anomalies: dict, identity_from: str | None) -> list[str]:
    """Data-quality and register reasons for one session (no gap, no event): human strings."""
    out = []
    if s["s"] not in (COMPLETE, INCOMPLETE):
        out.append(f"session {s['s']}")
    if s.get("p"):
        out.append("validation problems")
    for q in anomalies.get("quarantine", []):
        if q["symbol"] == symbol and "1m" in q["intervals"] and q["from"] <= d <= q["to"]:
            out.append("quarantined")
    for c in anomalies.get("unresolved_corporate_actions", []):
        if c["symbol"] == symbol and c["ex_date"] == d:
            out.append(f"unresolved corporate action ({c['type']})")
    if identity_from and d < identity_from:
        out.append("before identity validity")
    return out


def reason_codes(reasons: list[str], s: dict) -> tuple[set[str], list[str]]:
    """(codes, defects) for base_exclusions reasons. A reason that cannot be turned into a code is a defect."""
    codes, defects = set(), []
    for r in reasons:
        if r in (f"session {INVALID}", "validation problems"):
            ps = s.get("p") or []
            if not ps:
                defects.append(f"'{r}' without a recorded validation problem (missing exclusion reason)")
            for p in ps:
                c = problem_code(p)
                if c is None:
                    defects.append(f"unclassified validation problem {p!r}")
                else:
                    codes.add(c)
        elif r == f"session {EMPTY}":
            codes.add("MISSING_SESSION")
        elif r == "quarantined":
            codes.add("QUARANTINED")
        elif r.startswith("unresolved corporate action"):
            codes.add("UNRESOLVED_CORPORATE_ACTION")
        elif r == "before identity validity":
            codes.add("BEFORE_IDENTITY_VALIDITY")
        else:
            defects.append(f"unknown exclusion reason {r!r}")
    return codes, defects


def quarantined(anomalies: dict, symbol: str, interval: str, d: str) -> bool:
    return any(q["symbol"] == symbol and interval in q["intervals"] and q["from"] <= d <= q["to"]
               for q in anomalies.get("quarantine", []))


def previous_close_reference(daily_close: float | None, tail: list[tuple], tolerance_pct: float,
                             cross_check_from: str) -> dict:
    """THE previous-close reference of a regular previous session (one implementation for the readiness gate,
    the historical source's input builder and therefore the strategy engine; decision 2026-12-09).

    `daily_close`: the Upstox daily close of the previous session, or None when it is missing or quarantined by
    the anomaly register (a quarantined daily bar is never passed in). `tail`: that session's valid 1-minute bars
    from `cross_check_from` to the close, in time order, as (HH:MM, high, low, close).

    - daily close available, cross-checked inside the tail's low-high range (+/- tolerance): "ok",
      OFFICIAL_CLOSE_VALIDATED (common@3);
    - daily close available, no tail to check it: "unchecked", OFFICIAL_CLOSE_UNCHECKED (usable, labelled; common@3);
    - daily close available but outside the range: "quarantined" (sources disagree; nothing is substituted;
      common@3 on_disagreement = quarantine_observation);
    - daily close unavailable (missing or quarantined): the validated final 1-minute close (the last valid bar of
      the tail): "ok", LAST_1M_CLOSE;
    - neither: "missing".
    Only "ok" and "unchecked" carry a usable value; entries need one."""
    if daily_close is not None and daily_close > 0:
        if not tail:
            return {"status": "unchecked", "value": daily_close, "source": "OFFICIAL_CLOSE_UNCHECKED",
                    "detail": f"previous close NOT cross-checked: no valid 1-minute bars from {cross_check_from}"}
        lo, hi = min(t[2] for t in tail), max(t[1] for t in tail)
        tol = daily_close * tolerance_pct / 100.0
        detail = (f"daily close {daily_close} vs 1-minute range {lo}..{hi} from {cross_check_from} "
                  f"(+/- {tolerance_pct} %, {len(tail)} bars)")
        if lo - tol <= daily_close <= hi + tol:
            return {"status": "ok", "value": daily_close, "source": "OFFICIAL_CLOSE_VALIDATED", "detail": detail,
                    "range": [lo, hi]}
        return {"status": "quarantined", "value": None, "source": None, "range": [lo, hi],
                "rejected_value": daily_close,
                "detail": "previous close QUARANTINED: daily close outside the last-30-minute range; " + detail}
    if tail:
        return {"status": "ok", "value": tail[-1][3], "source": "LAST_1M_CLOSE",
                "detail": f"daily close missing or quarantined: validated final 1-minute close {tail[-1][3]} "
                          f"({tail[-1][0]} bar)"}
    return {"status": "missing", "value": None, "source": None,
            "detail": "no previous close: daily close missing or quarantined and no valid 1-minute bar from "
                      f"{cross_check_from}"}


def usable_reference(ref: dict) -> bool:
    return ref["status"] in ("ok", "unchecked") and ref.get("value") is not None


def sane_row(r) -> bool:
    """A stored 1-minute row [HH:MM, o, h, l, c, v, ...] with valid OHLC and volume."""
    return r[3] > 0 and r[3] <= min(r[1], r[4]) and max(r[1], r[4]) <= r[2] and r[5] >= 0


def reference_tail(rows: list[list], cross_check_from: str) -> list[tuple]:
    """(HH:MM, high, low, close) of a regular session's valid on-grid 1-minute rows from `cross_check_from`."""
    seen, out = set(), []
    for r in sorted(rows or [], key=lambda x: x[0]):
        if r[0] in seen or not ("09:15" <= r[0] <= "15:29") or not sane_row(r):
            continue
        seen.add(r[0])
        if r[0] >= cross_check_from:
            out.append((r[0], r[2], r[3], r[4]))
    return out


class OfficialCloses:
    """Official previous-session closes of one instrument (Upstox daily bars), read-only. A quarantined daily
    bar is never returned. `validated(d)` cross-checks the close against the session's 1-minute bars from
    the register's `official_close_cross_check.from` to the close (+/- tolerance), as common@3 does."""

    def __init__(self, ds, key: str, symbol: str, anomalies: dict):
        cfg = anomalies.get("gap_rule", {}).get("official_close_cross_check", {})
        self.ds, self.key, self.symbol, self.anomalies = ds, key, symbol, anomalies
        self.frm = cfg.get("from", "15:00")
        self.tol = float(cfg.get("tolerance_pct", 0.1))
        self._closes: dict[str, float] | None = None

    def _load(self) -> dict[str, float]:
        if self._closes is None:
            doc = self.ds.cache(None).load(self.key, None)          # fresh copy, checksums verified, not memoised
            self._closes = {d: float(s["bars"][0][3]) for d, s in (doc or {}).get("sessions", {}).items()
                            if s.get("bars")}
        return self._closes

    def raw(self, d: str) -> float | None:
        if quarantined(self.anomalies, self.symbol, "1d", d):
            return None
        return self._load().get(d)

    def _rows(self, d: str) -> list[list] | None:
        """The stored 1-minute rows of one session (any status; off-grid rows included), or None."""
        cache = self.ds.cache(d[:7])
        try:
            doc = cache.load(self.key, 1)
        finally:
            cache.forget(self.key)
        sess = (doc or {}).get("sessions", {}).get(d)
        return sess.get("bars") if sess else None

    def special(self, d: str, end: str) -> dict:
        """Validate the official close of a SPECIAL session: the daily close must lie inside the range of the
        session's own last 30 minutes (1-minute rows starting after `end` - 30 min, `end` = the reference index's
        last bar of that session) +/- tolerance, and every stored row must be a sane bar in time order.
        {"status": "validated" | "unverified", "close", "source", "detail", "window_from", "range"}
        When the daily close is missing or quarantined (never when it disagrees), the session's validated final
        1-minute close is the reference (source LAST_1M_CLOSE), as for regular sessions (decision 2026-12-09)."""
        c = self.raw(d)
        rows = self._rows(d)
        if not rows:
            return {"status": "unverified", "close": None, "detail": "no stored 1-minute data for the special session"
                    + ("" if c is not None else "; official close missing or quarantined (1d)")}
        times = [r[0] for r in rows]
        if times != sorted(set(times)) or any(not sane_row(r) for r in rows):
            return {"status": "unverified", "close": None, "detail": "special-session 1-minute data invalid "
                                                                     "(order, duplicate or OHLC/volume)"}
        h, m = int(end[:2]), int(end[3:5])
        t = h * 60 + m - 29
        frm = f"{t // 60:02d}:{t % 60:02d}"
        tail = [r for r in rows if frm <= r[0] <= end]
        if not tail:
            return {"status": "unverified", "close": None, "window_from": frm,
                    "detail": f"no 1-minute bars in the special session's last 30 minutes ({frm}-{end})"}
        lo, hi = min(r[3] for r in tail), max(r[2] for r in tail)
        if c is None:
            return {"status": "validated", "close": tail[-1][4], "source": "LAST_1M_CLOSE", "window_from": frm,
                    "range": [lo, hi], "detail": f"official close missing or quarantined (1d): validated final "
                                                 f"1-minute close {tail[-1][4]} ({tail[-1][0]} bar)"}
        tol = c * self.tol / 100.0
        if lo - tol <= c <= hi + tol:
            return {"status": "validated", "close": c, "source": "OFFICIAL_CLOSE_VALIDATED", "window_from": frm,
                    "range": [lo, hi],
                    "detail": f"official close {c} inside {lo}-{hi} ({frm}-{end}, +/- {self.tol} %, {len(tail)} bars)"}
        return {"status": "unverified", "close": None, "window_from": frm, "range": [lo, hi],
                "detail": f"official close {c} outside the last-30-minute range {lo}-{hi} ({frm}-{end})"}

    def month_rows(self, month: str) -> dict[str, list] | None:
        """{date: stored 1-minute rows} of one month (read once, then released); None if the shard cannot be
        read or fails its checksum (the caller fails closed and records a defect)."""
        from .history import CacheCorruptError
        cache = self.ds.cache(month)
        try:
            doc = cache.load(self.key, 1)
        except (CacheCorruptError, OSError, ValueError):
            return None
        finally:
            cache.forget(self.key)
        return {d: s.get("bars") or [] for d, s in (doc or {}).get("sessions", {}).items()}

    def opening_release(self, d: str, previous_close: float) -> dict:
        """Minute evidence for an opening-band print: the first bar's open is the print; the session counts as
        released only if a bar starting before EARLIEST_ENTRY trades away from the print (above it after a
        downward print, below it after an upward one)."""
        rows = self._rows(d) or []
        rows = [r for r in rows if "09:15" <= r[0] <= "15:29"]
        if not rows or rows[0][0] != "09:15":
            return {"released": False, "detail": "no 09:15 opening bar stored"}
        op = rows[0][1]
        down = op < previous_close
        for r in rows:
            if r[0] >= EARLIEST_ENTRY:
                break
            if (down and r[2] > op) or (not down and r[3] < op):
                return {"released": True, "print": op, "print_pct": round((op / previous_close - 1) * 100, 2),
                        "detail": f"opening print {op} ({(op / previous_close - 1) * 100:+.2f}% vs {previous_close}); "
                                  f"traded away at {r[0]} ({'high ' + str(r[2]) if down else 'low ' + str(r[3])}), "
                                  f"before the earliest entry {EARLIEST_ENTRY}"}
        return {"released": False, "print": op,
                "detail": f"opening print {op}: no trade away from it before {EARLIEST_ENTRY} (locked; no fill assumed)"}

    def validated(self, d: str) -> tuple[float | None, str]:
        c = self.raw(d)
        if c is None:
            return None, "official close missing or quarantined (1d)"
        cache = self.ds.cache(d[:7])
        try:
            bars, _ = cache.bars(self.key, 1, date.fromisoformat(d))
        finally:
            cache.forget(self.key)
        tail = [b for b in bars if b.start.strftime("%H:%M") >= self.frm and b.complete and b.is_sane()]
        if not tail:
            return None, f"no valid 1-minute bars from {self.frm} to cross-check the official close"
        lo, hi = min(b.low for b in tail), max(b.high for b in tail)
        tol = c * self.tol / 100.0
        if lo - tol <= c <= hi + tol:
            return c, "validated"
        return None, f"official close {c} outside the 1-minute range {lo}-{hi} from {self.frm}"


def classify_instrument(inst: dict, sessions: dict[str, dict], anomalies: dict, *, basis_unverified: bool = False,
                        official: OfficialCloses | None = None,
                        special_days: dict[str, str] | None = None) -> dict[str, dict]:
    """Classify every stored session of one instrument (journal session summaries by date).
    `special_days`: {date: last bar "HH:MM"} of the reference index's special sessions. A special session is
    never an ordinary strategy session (always excluded), but it IS the previous actual trading session of the
    next session: its official close, validated against its own last 30 minutes, is the gap reference. Missing
    or invalid special-session data makes the next session's gap unverifiable (PREVIOUS_SESSION_UNVERIFIED).
    {date: {"codes", "reasons", "defects", "not_tradeable", "annotations", "gap", "event", "warmup_from",
            "reference"}}."""
    sym = inst["symbol"]
    special_days = special_days or {}
    spec_sorted = sorted(special_days)
    limit = gap_limit(anomalies)
    events = {e["date"]: e for e in anomalies.get("classified_events", []) if e["symbol"] == sym}
    q_before = min((e["date"] for e in events.values()
                    if EVENT_RULES.get(e["class"], {}).get("quarantine_before")), default=None)
    warm_n = int(anomalies.get("post_event_warmup", {}).get("sessions", 0))
    out: dict[str, dict] = {}
    prev: tuple[str, float | None, str] | None = None      # (date, close, kind or reason)
    warm_left, warm_from = 0, None
    for d in sorted(sessions):
        s = sessions[d]
        special = d in special_days
        base = base_exclusions(sym, d, s, anomalies, inst.get("identity_valid_from"))
        codes, defects = reason_codes(base, s)
        reasons = list(base)
        if special and not codes & set(IRREGULAR):
            codes.add("SPECIAL_SESSION")                   # never an ordinary strategy session
            reasons.append("special session of the reference calendar")
        ev = events.get(d)
        rule = EVENT_RULES.get(ev["class"]) if ev else None
        if ev and rule is None:
            defects.append(f"unknown classified event class {ev['class']!r}")
        annotations, not_tr, gap, ref = [], [], None, None
        if not special and prev is not None:
            skipped = [sd for sd in spec_sorted if prev[0] < sd < d]
            if skipped:                                    # the instrument has no stored special session
                prev = (skipped[-1], None, "no stored data for the special session")
        if not special and s.get("o") is not None and prev is not None and s.get("s") != EMPTY:
            if prev[1] is None:
                gap = {"pct": None, "reference": "UNVERIFIED", "previous_session": prev[0], "official_check": prev[2]}
                codes.add("PREVIOUS_SESSION_UNVERIFIED")
                reasons.append(f"previous actual session {prev[0]} (special) unverified: {prev[2]}")
            else:
                if prev[2] == "SPECIAL_CLOSE_VALIDATED":
                    g = (s["o"] / prev[1] - 1) * 100
                    big, ref_l, why, g1, go = abs(g) > limit, prev[2], "validated (special session)", None, round(g, 2)
                else:
                    g1 = (s["o"] / prev[1] - 1) * 100
                    oc = official.raw(prev[0]) if official else None
                    go = (s["o"] / oc - 1) * 100 if oc else None
                    big = abs(g1) > limit or (go is not None and abs(go) > limit)
                    if big:
                        vc, why = official.validated(prev[0]) if official else (None, "no official close source")
                        g, ref_l = ((s["o"] / vc - 1) * 100, "OFFICIAL_CLOSE_VALIDATED") if vc is not None \
                            else (g1, "LAST_1M_CLOSE")
                    g1, go = round(g1, 2), (round(go, 2) if go is not None else None)
                if big:
                    gap = {"pct": round(g, 2), "reference": ref_l, "previous_session": prev[0], "official_check": why,
                           "last_1m_gap_pct": g1, "official_gap_pct": go}
                    if abs(g) > limit:
                        if rule is not None:
                            annotations.append(f"gap {g:+.1f}% ({ref_l}) explained by {ev['class']}")
                        else:
                            codes.add("UNEXPLAINED_GAP")
                            reasons.append(f"unexplained gap {g:+.1f}% (vs {ref_l})")
        if ev and rule:
            annotations.append(f"{ev['class']} (decided {ev.get('decided_at')})")
            if rule["exclude_event"]:
                codes.add(ev["class"])
                reasons.append(f"classified event {ev['class']}")
            if rule["warmup"]:
                warm_left, warm_from = warm_n, d
            if rule["not_tradeable"]:
                not_tr.append(rule["not_tradeable"])
            if ev["class"] == "OPENING_BAND_PRINT":
                pc = None                                  # the validated official previous close
                if official is not None and prev is not None and prev[1] is not None:
                    pc = prev[1] if prev[2] == "SPECIAL_CLOSE_VALIDATED" else official.validated(prev[0])[0]
                rel = official.opening_release(d, pc) if pc else \
                    {"released": False, "detail": "no validated previous close or minute data: release not shown"}
                annotations.append("opening-band release: " + rel["detail"])
                if not rel["released"]:
                    not_tr.append("PRICE_BAND_SESSION")
        if q_before and d < q_before:
            codes.add("PRICE_BASIS_QUARANTINE")
            reasons.append(f"before the price-basis break of {q_before} (quarantined)")
        if basis_unverified:
            codes.add("BASIS_UNVERIFIED")
            reasons.append("adjustment basis spans retrieval dates")
        if warm_left and warm_from is not None and d > warm_from and not codes:
            not_tr.append("POST_EVENT_WARMUP")
            if s.get("s") == COMPLETE:           # only complete post-event sessions count towards the warm-up
                warm_left -= 1
        if special:
            bad = sorted(c for c in codes if c not in IRREGULAR and c != "OFF_GRID_BAR")
            if s.get("s") == EMPTY or not s.get("b"):
                ref = {"status": "unverified", "close": None, "detail": "no stored data for the special session"}
            elif bad:
                ref = {"status": "unverified", "close": None, "detail": f"special session excluded for {bad}"}
            elif official is None:
                ref = None                                   # the index itself: no gap rule
            else:
                ref = official.special(d, special_days[d])
            if ref is not None:
                prev = (d, ref["close"], "SPECIAL_CLOSE_VALIDATED" if ref["status"] == "validated" else ref["detail"])
            elif s.get("s") != EMPTY and s.get("c") is not None:
                prev = (d, s["c"], "INDEX_1M")               # an index: no official close; its own last 1m close
        elif is_regular(s) and s.get("c") is not None:
            prev = (d, s["c"], "REGULAR")
        out[d] = {"codes": sorted(codes), "reasons": reasons, "defects": defects,
                  "not_tradeable": [] if codes else sorted(set(not_tr)), "annotations": annotations, "gap": gap,
                  "event": ev["class"] if ev else None, "warmup_from": warm_from if "POST_EVENT_WARMUP" in not_tr else None,
                  "reference": ref}
    return out


def apply_previous_close_rule(cls: dict[str, dict], sessions: dict[str, dict], calendar: list[str],
                              special_days: dict[str, str], official: OfficialCloses) -> dict:
    """Mark every otherwise usable regular session of one equity NOT TRADEABLE (PREVIOUS_CLOSE_UNVERIFIED) when
    its previous actual session gives no usable previous-close reference under `previous_close_reference` - the
    same rule and the same inputs the historical input builder gives the strategy (previous session = the
    previous session of the dataset calendar, regular or special; an excluded or unstored previous session
    has neither a daily close nor bars). A special previous session is handled by classify_instrument
    (validated special close or PREVIOUS_SESSION_UNVERIFIED). Reads every month of 1-minute data once.
    Mutates `cls`; returns {"sources": {source or status: count}, "defects": [unreadable shards]}."""
    import bisect
    frm, tol = official.frm, official.tol
    months: dict[str, dict | None] = {}
    counts: dict[str, int] = {}
    defects: list[str] = []
    for d in sorted(sessions):
        rec = cls[d]
        if rec["codes"] or d in special_days:
            continue
        i = bisect.bisect_left(calendar, d)
        p = calendar[i - 1] if i else None
        if p is not None and p in special_days:
            counts["SPECIAL_CLOSE"] = counts.get("SPECIAL_CLOSE", 0) + 1
            continue
        if p is None:
            ref = {"status": "missing", "value": None, "detail": "no previous session in the dataset"}
        elif p not in sessions or cls[p]["codes"]:
            ref = {"status": "missing", "value": None,
                   "detail": f"previous session {p} " + ("not stored" if p not in sessions else
                                                         f"excluded ({', '.join(cls[p]['codes'])})")}
        else:
            m = p[:7]
            if m not in months:
                months.clear()                               # sessions are visited in order: one month at a time
                months[m] = official.month_rows(m)
                if months[m] is None:
                    defects.append(f"{official.key} {m}: 1-minute shard unreadable or corrupt (previous-close "
                                   "reference not derivable)")
            if months[m] is None:
                ref = {"status": "missing", "value": None, "detail": f"1-minute shard of {m} unreadable"}
            else:
                ref = previous_close_reference(official.raw(p), reference_tail(months[m].get(p), frm), tol, frm)
        key = ref.get("source") or ref["status"].upper()
        counts[key] = counts.get(key, 0) + 1
        if not usable_reference(ref):
            rec["not_tradeable"] = sorted(set(rec["not_tradeable"]) | {"PREVIOUS_CLOSE_UNVERIFIED"})
            rec["reasons"].append(f"previous close unverified ({ref['status']}): {ref['detail']}")
    return {"sources": counts, "defects": defects}


def special_reference_days(ds, reference_key: str, summaries: dict[str, dict]) -> dict[str, str]:
    """{date: last bar "HH:MM"} of the reference index's special sessions (reads those few index shards)."""
    out = {}
    for d, s in sorted(summaries.items()):
        if reference_kind(s) != "special":
            continue
        cache = ds.cache(d[:7])
        try:
            doc = cache.load(reference_key, 1)
        finally:
            cache.forget(reference_key)
        rows = ((doc or {}).get("sessions", {}).get(d) or {}).get("bars") or []
        if rows:
            out[d] = max(r[0] for r in rows)
    return out


__all__ = ["REASON_CODES", "NOT_TRADEABLE_CODES", "EVENT_RULES", "ANOMALY_CODES", "problem_code", "is_regular",
           "gap_limit", "base_exclusions", "reason_codes", "quarantined", "OfficialCloses", "classify_instrument",
           "reference_kind", "special_reference_days", "EARLIEST_ENTRY", "previous_close_reference", "usable_reference",
           "reference_tail", "sane_row", "apply_previous_close_rule"]
