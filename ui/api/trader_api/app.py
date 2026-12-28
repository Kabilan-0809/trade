"""Read-only HTTP API for the Trader UI (FastAPI).

Every route is GET. Market data and system state come from the existing
`python -m nse_trader` CLI (see bridge.py) or from JSON files the Python engine
already wrote (saved scan audits, the history-cache manifest, config files,
the last test run). No trading calculation happens here: values are passed
through unchanged. There is no order, broker-write or download route.

Run: python -m trader_api (from ui/api), which binds to 127.0.0.1 only.
Defence in depth: requests are refused unless they come from a loopback
address with a localhost Host header (DNS-rebinding protection), any method
other than GET/HEAD/OPTIONS gets 405, the interactive docs are disabled, file
reads are size-bounded and confined to their folders.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from . import bridge as B

API_VERSION = "0.2.0"
LOOPBACK_CLIENTS = frozenset({"127.0.0.1", "::1"})
LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost"})
READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
MAX_FILE_BYTES = 32 * 1024 * 1024
MAX_SCANS_LISTED = 200
HEALTH_MAX_AGE_SECONDS = 120
SECURITY_HEADERS = {"X-Content-Type-Options": "nosniff", "Cache-Control": "no-store",
                    "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer"}
SCAN_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SCAN_FILE_RE = re.compile(r"^[A-Za-z0-9._-]{1,120}\.json$")


def _host_name(host_header: str) -> str:
    h = (host_header or "").strip().lower()
    if h.startswith("["):
        return h[: h.find("]") + 1] if "]" in h else h
    return h.split(":", 1)[0]


def create_app(bridge: B.Bridge | None = None, root: Path | None = None, *,
               allowed_clients: frozenset = LOOPBACK_CLIENTS, allowed_hosts: frozenset = LOCAL_HOSTS,
               now_fn: Callable[[], datetime] | None = None) -> FastAPI:
    base = Path(root or B.ROOT)
    br = bridge or B.Bridge(root=base)
    now_utc = now_fn or (lambda: datetime.now(timezone.utc))
    app = FastAPI(title="Trader UI API (read-only)", version=API_VERSION,
                  docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(CORSMiddleware,
                       allow_origins=["http://127.0.0.1:5173", "http://localhost:5173",
                                      "http://127.0.0.1:4173", "http://localhost:4173"],
                       allow_methods=["GET"], allow_headers=["Accept"])

    @app.middleware("http")
    async def guard(request: Request, call_next):
        client = request.client.host if request.client else ""
        if client not in allowed_clients:
            return JSONResponse({"detail": "local access only"}, status_code=403, headers=SECURITY_HEADERS)
        if _host_name(request.headers.get("host", "")) not in allowed_hosts:
            return JSONResponse({"detail": "host not allowed"}, status_code=403, headers=SECURITY_HEADERS)
        if request.method not in READ_METHODS:
            return JSONResponse({"detail": "read-only API: method not allowed"}, status_code=405,
                                headers={**SECURITY_HEADERS, "Allow": "GET"})
        response = await call_next(request)
        for k, v in SECURITY_HEADERS.items():
            response.headers.setdefault(k, v)
        return response

    @app.exception_handler(Exception)
    async def unexpected(_request: Request, _exc: Exception):
        return JSONResponse({"detail": "internal error (details are not exposed)"}, status_code=500)

    def cli(args, **kw):
        try:
            return br.run(args, **kw).to_dict()
        except B.BridgeError as e:
            raise HTTPException(status_code=400, detail=str(e)) from None

    def read_json(path: Path):
        try:
            if path.stat().st_size > MAX_FILE_BYTES:
                return {"unreadable": "file too large"}
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as e:
            return {"unreadable": f"{type(e).__name__}"}

    # ------------------------------------------------------------ system
    @app.get("/api/health")
    def health():
        return {"ok": True, "api_version": API_VERSION, "read_only": True}

    @app.get("/api/system/status")
    def status():
        return cli(["status"], ttl=5)

    @app.get("/api/system/clock")
    def clock():
        return cli(["clock"], ttl=5)

    @app.get("/api/system/md-health")
    def md_health():
        return cli(["md-health"], market_data=True, ttl=30)

    last_ok: dict = {}

    @app.get("/api/system/market-data")
    def market_data_status():
        """Current health (md-health now, cached <= 30 s) kept apart from the recorded,
        historical live verification. A past verification never makes the state healthy."""
        st = br.run(["status"], ttl=5)
        md = ((st.envelope.get("data") or {}).get("market_data") or {})
        verification = md.get("live_verification")
        h = br.run(["md-health"], market_data=True, ttl=30)
        data = h.envelope.get("data") or {}
        checked_at = h.envelope.get("as_of")
        age = age_seconds(checked_at, now_utc())
        if h.exit_code == 2 or "healthy" not in data:
            current = "check_failed"
        elif data.get("healthy") is True:
            current = "healthy" if age is not None and 0 <= age <= HEALTH_MAX_AGE_SECONDS else "stale"
        else:
            current = "unhealthy"
        if current == "healthy":
            last_ok["at"] = checked_at
        if not verification:
            state = "unverified"
        elif current == "healthy":
            state = "healthy"
        elif current == "stale":
            state = "stale"
        else:
            state = "degraded"
        return {
            "label": B.MOCK if br.mock else B.LIVE, "state": state,
            "provider": md.get("provider"), "token_present": md.get("token_present"),
            "current_check": {"status": current, "checked_at": checked_at, "age_seconds": age,
                              "max_age_seconds": HEALTH_MAX_AGE_SECONDS, "cached": h.cached,
                              "healthy": data.get("healthy"), "checks": data.get("checks") or [],
                              "token_expires_at": data.get("token_expires_at"),
                              "token_type": data.get("token_type"), "token_expiry": data.get("token_expiry"),
                              "errors": h.envelope.get("errors") or [],
                              "warnings": h.envelope.get("warnings") or []},
            "last_successful_check_at": last_ok.get("at"),
            "historical_verification": verification,
            "note": ("historical_verification is a past, dated result (SYSTEM_CAPABILITIES 9.2); "
                     "only current_check reflects the provider now. Live scanning stays blocked."),
        }

    @app.get("/api/system/calendar")
    def calendar(days: int = Query(7, ge=1, le=31)):
        return cli(["calendar", "show", "--days", str(days)], ttl=60)

    @app.get("/api/system/universe")
    def universe():
        return cli(["universe", "show"], ttl=60)

    @app.get("/api/system/permissions")
    def permissions():
        return cli(["reference", "permissions"], ttl=30)

    @app.get("/api/system/sources")
    def sources():
        return cli(["reference", "sources"], ttl=30)

    @app.get("/api/system/readiness")
    def readiness():
        # the cash-equity readiness audit, computed in Python; exit 1 = NOT READY (a valid answer)
        return cli(["readiness"], ttl=30)

    @app.get("/api/system/historical-coverage")
    def historical_coverage():
        # the saved Upstox V3 qualification pilot report (Stage 1.4); exit 1 = no report yet
        return cli(["qualify", "show"], ttl=30)

    @app.get("/api/system/acquisition")
    def acquisition():
        # Stage 1.5 dataset acquisition status from the journal (no download); exit 1 = no version yet
        return cli(["acquire", "status"], ttl=30, timeout=90)

    @app.get("/api/system/mis")
    def mis_file():
        # Upstox MIS file freshness (no download); exit 1 = not fresh for today
        return cli(["mis", "show"], ttl=30)

    @app.get("/api/live/feed")
    def live_feed():
        # the live observation feed's last snapshot (written by `feed run`); exit 1 = not running or not UP
        return cli(["feed", "status"], market_data=True, ttl=2)

    @app.get("/api/portfolio/books")
    def portfolio_books():
        # virtual historical / paper / SYNTHETIC books (read-only); exit 1 = no books yet
        return cli(["portfolio", "show"], ttl=15)

    @app.get("/api/simulator/runs")
    def simulator_runs():
        # saved execution-simulator runs (SYNTHETIC / HISTORICAL REPLAY / PAPER), read-only; exit 1 = none
        return cli(["simulator", "show"], ttl=15)

    @app.get("/api/backtest/runs")
    def backtest_runs():
        # saved backtest runs and studies (summaries; SYNTHETIC / HISTORICAL REPLAY / PAPER), read-only;
        # exit 1 = none. Never starts a run or a study.
        return cli(["backtest", "show"], ttl=15)

    @app.get("/api/backtest/runs/{run_id}")
    def backtest_run(run_id: str):
        # one saved run's full report (or one study), read-only; the id is validated by the bridge
        return cli(["backtest", "show", "--run", run_id], ttl=15)

    @app.get("/api/backtest/experiments")
    def backtest_experiments():
        # variant dimensions, versioned experiment files and synthetic presets (read-only)
        return cli(["backtest", "experiments"], ttl=60)

    @app.get("/api/risk/limits")
    def risk_limits():
        # deterministic risk limits, safety rules, kill-switch state and per-book usage (read-only)
        return cli(["risk", "show"], ttl=15)

    @app.get("/api/system/history-cache")
    def history_cache():
        manifest = read_json(base / "data" / "history" / "manifest.json")
        symbols = []
        if isinstance(manifest, dict):
            for folder in ("1d", "5m"):
                d = base / "data" / "history" / folder
                if d.is_dir():
                    symbols += [p.stem for p in d.glob("*.json")]
        out = {"label": B.SYSTEM, "manifest": manifest, "files": sorted(set(symbols))}
        if manifest is None:
            out["unavailable"] = "no history cache manifest (run history prepare)"
        return out

    @app.get("/api/system/tests")
    def tests():
        doc = read_json(base / "runtime" / "test_status.json")
        if doc is None:
            return {"label": B.SYSTEM, "unavailable": "no recorded test run; run: python tools/run_tests.py"}
        return {"label": B.SYSTEM, **doc}

    @app.get("/api/settings")
    def settings():
        cfg_dir = base / "config"
        scanner = read_json(cfg_dir / "scanner.json")
        scanner_file = "scanner.json"
        if scanner is None:
            scanner, scanner_file = read_json(cfg_dir / "scanner.example.json"), "scanner.example.json"
        settings_doc = read_json(cfg_dir / "settings.json")
        settings_file = "settings.json"
        if settings_doc is None:
            settings_doc, settings_file = read_json(cfg_dir / "settings.example.json"), "settings.example.json"
        return {"label": B.SYSTEM, "read_only": True, "scanner": scanner, "scanner_file": scanner_file,
                "settings": settings_doc, "settings_file": settings_file,
                "permissions_registry_present": (cfg_dir / "data_permissions.json").exists()}

    # ------------------------------------------------------------ market
    @app.get("/api/market/indices")
    def indices():
        return cli(["quote", "--keys", ",".join(B.INDEX_KEYS)], market_data=True, ttl=15)

    def stock_source(source: str, date: str | None, dataset: str | None) -> list[str]:
        """Extra CLI arguments for a data source. Paths are built here, never taken from the request."""
        if source == "live":
            if date or dataset:
                raise HTTPException(status_code=400, detail="live data takes no date or dataset")
            return []
        if not date:
            raise HTTPException(status_code=400, detail=f"{source} needs date")
        if source == "replay":
            folder = base / "data" / "history"
        else:
            if not dataset:
                raise HTTPException(status_code=400, detail="synthetic needs dataset")
            folder = base / "data" / "synthetic" / dataset
        if not folder.is_dir():
            raise HTTPException(status_code=404, detail="dataset not found")
        return ["--replay", str(folder), "--now", f"{date} 15:30"]

    SOURCE = Query("live", pattern="^(live|replay|synthetic)$")
    DATE = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    DATASET = Query(None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")

    @app.get("/api/stock/candles")
    def candles(symbol: str, interval: int = Query(5, ge=1, le=300), source: str = SOURCE,
                date: str | None = DATE, dataset: str | None = DATASET):
        args = ["candles", "--symbols", symbol_or_400(symbol), "--interval", str(interval), "--last", "0"]
        return cli(args + stock_source(source, date, dataset), market_data=True, ttl=20)

    @app.get("/api/stock/indicators")
    def stock_indicators(symbol: str, source: str = SOURCE, date: str | None = DATE,
                         dataset: str | None = DATASET):
        args = ["indicators", "--symbols", symbol_or_400(symbol)]
        return cli(args + stock_source(source, date, dataset), market_data=True, ttl=20)

    @app.get("/api/stock/indicator-series")
    def stock_indicator_series(symbol: str, source: str = SOURCE, date: str | None = DATE,
                               dataset: str | None = DATASET):
        """EMA fast/slow and VWAP as of each completed bar of the session (Python output, unchanged)."""
        args = ["indicators", "--symbols", symbol_or_400(symbol), "--series"]
        return cli(args + stock_source(source, date, dataset), market_data=True, ttl=20)

    # ------------------------------------------------------------ scanner (saved scans only)
    scans_dir = base / "runtime" / "scans"

    @app.get("/api/scanner/scans")
    def scans():
        items = []
        files = []
        if scans_dir.is_dir():
            for day in sorted((d for d in scans_dir.iterdir() if d.is_dir() and SCAN_DATE_RE.match(d.name)),
                              reverse=True):
                files += [(day, f) for f in sorted(day.glob("*.json"), reverse=True)
                          if SCAN_FILE_RE.match(f.name)]
        for day, f in files[:MAX_SCANS_LISTED]:
            doc = read_json(f)
            doc = doc if isinstance(doc, dict) else {}
            ds = doc.get("dataset") or {}
            items.append({"date": day.name, "file": f.name, "as_of": doc.get("as_of"),
                          "source": doc.get("source"), "status": doc.get("status"),
                          "data_label": doc.get("data_label"),
                          "label": scan_label(ds), "dataset": ds.get("name"),
                          "summary": doc.get("summary"), "unreadable": doc.get("unreadable")})
        return {"label": B.SYSTEM, "scans": items, "total_files": len(files),
                "truncated": len(files) > MAX_SCANS_LISTED,
                "note": "saved scan audits only; the UI never runs a scan. Live scanning is blocked."}

    @app.get("/api/scanner/scans/{date}/{file}")
    def scan_detail(date: str, file: str):
        if not SCAN_DATE_RE.match(date) or not SCAN_FILE_RE.match(file):
            raise HTTPException(status_code=400, detail="invalid scan reference")
        path = scans_dir / date / file
        try:
            path.resolve().relative_to(scans_dir.resolve())
        except (ValueError, OSError):
            raise HTTPException(status_code=400, detail="invalid scan reference") from None
        doc = read_json(path)
        if not isinstance(doc, dict) or "summary" not in doc:
            raise HTTPException(status_code=404, detail="scan not found or unreadable")
        ds = doc.get("dataset") or {}
        keep = ("as_of", "source", "data_label", "status", "entries_allowed", "problems", "phase",
                "day_status", "config_version", "code_version", "summary", "top_gainers", "top_losers",
                "excluded", "declaration_source", "reference_dataset")
        out = {k: doc.get(k) for k in keep}
        out["label"] = scan_label(ds)
        out["dataset"] = ds
        out["long_candidates"] = [candidate_view(c) for c in doc.get("long_candidates") or []]
        out["short_candidates"] = [candidate_view(c) for c in doc.get("short_candidates") or []]
        return out

    return app


def age_seconds(iso: str | None, now: datetime) -> int | None:
    """Seconds since an ISO time with offset (bookkeeping for health freshness only)."""
    try:
        t = datetime.fromisoformat(str(iso))
    except (TypeError, ValueError):
        return None
    if t.tzinfo is None:
        return None
    return int((now - t).total_seconds())


def symbol_or_400(symbol: str) -> str:
    try:
        return B.check_symbol(symbol)
    except B.BridgeError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None


def scan_label(dataset: dict) -> str:
    kind = (dataset or {}).get("kind")
    return B.SYNTHETIC if kind == "synthetic" else B.REPLAY


def candidate_view(c: dict) -> dict:
    """Pass-through subset of a candidate record (no recomputation)."""
    ind = c.get("indicators") or {}
    return {"symbol": c.get("symbol"), "instrument_key": c.get("instrument_key"), "series": c.get("series"),
            "candidate": c.get("candidate"), "price": c.get("price"),
            "classification": (c.get("classification") or {}).get("classification"),
            "classification_reasons": (c.get("classification") or {}).get("reasons"),
            "momentum_reasons": (c.get("momentum") or {}).get("reasons"),
            "indicators": {k: {"value": v.get("value"), "status": v.get("status")} for k, v in ind.items()},
            "data_quality": (c.get("data_quality") or {}).get("status"),
            "trading_eligibility": (c.get("trading_eligibility") or {}).get("status"),
            "restrictions": c.get("restrictions"), "short_selling": c.get("short_selling"),
            "long_eligibility": _side_view(c, "long"), "short_eligibility": _side_view(c, "short"),
            "corporate_actions": {k: (c.get("corporate_actions") or {}).get(k)
                                  for k in ("status", "detail", "price_basis", "source")}
            if c.get("corporate_actions") else None}


def _side_view(c: dict, side: str) -> dict | None:
    """Status and failed controls of one side, as the engine recorded them (None in older audits)."""
    s = (c.get("side_eligibility") or {}).get(side)
    return {"status": s.get("status"), "failed": s.get("failed") or []} if s else None


app = create_app()
