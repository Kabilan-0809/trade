"""`python -m nse_trader desk <action>`: the tools Claude and the user share. Every read returns an evidence id; every
decision goes through `act`, which stores the reasoning first and only then asks the engine. See docs/AI_DESK.md."""
from __future__ import annotations

import json
import sys
from datetime import date, datetime
from pathlib import Path

from ..clock import TRADING_DAY, Calendar, now_ist
from ..live import thresholds as T
from . import contract as C
from . import eligibility as EL
from . import engine as E
from . import ipc
from .memory import CAUSES, NOTE_KINDS, Memory, MemoryError_

SNAPSHOT_MAX_AGE = 150.0
PHRASE = "START PAPER TRADING"


def add_parser(sub, argparse) -> None:
    s = sub.add_parser("desk", help="AI paper-trading desk: engine, market reads, decisions, memory (paper only)")
    s.add_argument("--now", default=argparse.SUPPRESS)
    a = s.add_subparsers(dest="action", required=True)

    def cmd(name, text, *opts):
        p = a.add_parser(name, help=text)
        p.add_argument("--now", default=argparse.SUPPRESS)
        for flag, kw in opts:
            p.add_argument(flag, **kw)
    sym, book = ("--symbol", {"required": True}), ("--book", {"choices": C.BOOKS, "default": "intraday"})
    doc = ("--file", {"required": True, "help": "JSON file, or - for standard input"})
    lim, rid = ("--limit", {"type": int, "default": 10}), ("--id", {"required": True})
    cmd("prepare", "today's eligibility evidence and daily history (network, read-only)")
    cmd("surveillance-import", "USER ONLY: import one official REG1_INDddmmyy.csv held under a recorded permission",
        ("--file", {"required": True}))
    cmd("config", "show the desk's limits and why they were chosen; --set is USER ONLY and writes a new version",
        ("--set", {"action": "append", "metavar": "PATH=VALUE"}), ("--reason", {}))
    cmd("start", "USER ONLY for trading: run the engine until after the close",
        ("--observe", {"action": "store_true", "help": "no entries; needs no confirmation"}),
        ("--recover", {"action": "store_true", "help": "continue today's interrupted session (protection only; entries stay blocked)"}),
        ("--drop-at", {"action": "append", "metavar": "HH:MM", "help": "observe: cut the connection on purpose"}),
        ("--minutes", {"type": float}), ("--limit", {"type": int, "help": "observe: first N stocks only"}))
    cmd("stop", "ask the engine to stop once no position is open")
    cmd("status", "engine, feed, blocks and faults")
    cmd("market", "indices, breadth and sectors")
    cmd("radar", "stocks matching a disclosed filter", ("--lens", {}), ("--top", {"type": int, "default": 10}))
    cmd("stock", "one stock in depth", sym)
    cmd("portfolio", "positions, plans, orders, limits, today's results")
    cmd("preview", "check and size an enter decision without sending it", doc)
    cmd("act", "record a decision and, if it needs execution, send it to the engine", doc)
    cmd("result", "what happened to a decision", rid)
    cmd("recall", "earlier notes, decisions and trades for a stock", sym, lim)
    cmd("decisions", "recent decisions with their results", ("--day", {}), lim)
    cmd("trades", "closed trades", book, ("--unreviewed", {"action": "store_true"}), lim)
    cmd("review", "store the post-trade review", rid, doc)
    cmd("note", "store an observation, lesson, proposal or activity", ("--kind", {"choices": NOTE_KINDS, "required": True}),
        ("--text", {"required": True}), ("--symbol", {}), ("--book", {"choices": C.BOOKS}),
        ("--trades", {"help": "reviewed trade ids, comma separated (lesson, proposal)"}))
    cmd("notes", "stored notes", ("--kind", {"choices": NOTE_KINDS}), ("--symbol", {}), lim)
    cmd("performance", "results by setup for one book", book)


def _load(path: str) -> dict:
    d = json.loads(sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(d, dict):
        raise ValueError("the file must hold one JSON object")
    return d


def run(args, now: datetime, paths, emit, interactive) -> int:
    root = paths.runtime / "desk"
    act = args.action.replace("-", "_")

    def out(data, warnings=(), errors=(), code=None):
        return emit("desk " + args.action, now, data, list(warnings), list(errors), exit_code=code)
    if args.action in ("start", "prepare", "surveillance-import") and getattr(args, "now", None):
        return out({}, errors=["this command uses the real clock; --now is not accepted"])
    return globals()["_" + act](args, now, paths, root, out, interactive)


# ---------------------------------------------------------------------- setup and engine (user)

def _policy(paths) -> dict:
    return T.load_current(paths.root / "config" / "paper", "ai_desk")["doc"]


def _rules(paths) -> dict:
    from ..strategy import spec as S
    return S.load_baselines(paths.root / "config" / "strategies")[_policy(paths)["refs"]["eligibility"]]["doc"]["eligibility"]


def _members(paths) -> list[dict]:
    from .. import universe
    return universe.load(paths.universe_dir)["members"]


def _provider(paths):
    from ..config import load_settings, market_data_settings
    from ..marketdata import factory
    return factory.build_provider(market_data_settings(load_settings(paths)[0]))


def _prepare(args, now, paths, root, out, interactive):
    from . import prepare as P
    r = P.run(runtime=paths.runtime, instruments_file=paths.instruments_nse, members=_members(paths),
              provider=_provider(paths), calendar=Calendar.load(paths.holidays), rules=_rules(paths), clock=now_ist)
    try:
        r["surveillance"] = {k: v for k, v in EL.pick_up(paths.runtime, **surveillance_arguments(paths, now)).items()
                             if k != "stages"}
    except (EL.EvidenceError, OSError, ValueError) as e:
        r["problems"].append(f"surveillance: {e}: every entry stays refused")
    bad = r["problems"] or r["daily_failed_count"]
    return out(r, code=1 if bad else 0)


def surveillance_arguments(paths, now: datetime) -> dict:
    from ..reference.permissions import Registry
    c = _policy(paths)["eligibility"]["surveillance"]
    prev, _ = Calendar.load(paths.holidays).regular_sessions_before(now.date(), 1)
    return {"permission_id": c["permission_id"], "columns": c["columns"], "previous_session": prev[0], "now": now,
            "min_coverage_pct": c["min_universe_coverage_pct"], "universe": {m["symbol"] for m in _members(paths)},
            "registry": Registry.load(paths.root / "config" / "data_permissions.json")}


def _surveillance_import(args, now, paths, root, out, interactive):
    if not interactive():
        return out({}, errors=["only the user can import a surveillance file by hand, in an interactive terminal"])
    phrase = f"OFFICIAL FILE FOR {now.date()}"
    if input(f"Type '{phrase}' to confirm this file came unchanged from the exchange or its licensed service: "
             ).strip() != phrase:
        return out({}, errors=["not confirmed"])
    try:
        d = EL.import_surveillance(paths.runtime, Path(args.file), automated=False, **surveillance_arguments(paths, now))
    except (EL.EvidenceError, OSError) as e:
        return out({}, errors=[str(e)])
    return out({k: v for k, v in d.items() if k != "stages"})


def _config(args, now, paths, root, out, interactive):
    folder = paths.root / "config" / "paper"
    cur = T.load_current(folder, "ai_desk")
    if not args.set:
        d = cur["doc"]
        prov = {p: {"value": T._get(d, tuple(p.split("."))), "why": w} for p, w in d["provisional"].items()}
        return out({"version": cur["ref"], "provisional": prov, "fixed_by_user_decisions": {
            "entry_window": [d["books"]["intraday"][k] for k in ("entry_start", "entry_cutoff", "square_off")],
            "risk_and_capital": d["refs"]["portfolio"]}, "last_change": d.get("change")})
    if not interactive():
        return out({}, errors=["only the user can change limits, in an interactive terminal"])
    if E.read_status(root, now)["running"]:
        return out({}, errors=["stop the desk engine first"])
    today = root / "sessions" / now.date().isoformat()
    if (today / "journal.jsonl").exists() and not _ended(today):
        return out({}, errors=["today's session was interrupted: recover or finish it before changing limits"])
    changes = {}
    for x in args.set:
        path, eq, v = x.partition("=")
        if not eq or not path.startswith(("books.intraday.", "radar.", "eligibility.", "live_window_minutes")):
            return out({}, errors=[f"{x}: use PATH=VALUE with a path shown by `desk config` or under eligibility."])
        try:
            changes[path] = json.loads(v)
        except ValueError:
            changes[path] = v
    print(json.dumps({"changes": changes, "reason": args.reason}, indent=1))
    if input("Type 'CHANGE' to write the new version: ").strip() != "CHANGE":
        return out({}, errors=["not changed"])
    r = T.new_version(folder, "ai_desk", changes, args.reason or "", now.isoformat(timespec="seconds"))
    return out({"version": r["ref"], "change": r["doc"]["change"]}, ["used from the next `desk start`"])


def _start(args, now, paths, root, out, interactive):
    from .. import __main__ as main
    from ..brokers.upstox import client as UC
    from ..brokers.upstox import feed as F
    from ..brokers.upstox import instruments as I
    if not args.observe:
        if not interactive():
            return out({}, errors=["only the user can start paper trading, in an interactive terminal; `--observe` needs "
                                   "no confirmation"])
        st = Calendar.load(paths.holidays).day_status(now.date())
        if st != TRADING_DAY:
            return out({}, errors=[f"{now.date()} is {st}: trading needs a confirmed trading day (`calendar refresh`)"])
        if args.limit or args.minutes or args.drop_at:
            return out({}, errors=["--limit, --minutes and --drop-at are for --observe only"])
        if now.time() >= E.CLOSE:
            return out({}, errors=["the market has closed"])
        if input(f"Paper money only, valid for {now.date()}. Type '{PHRASE}' to start: ").strip() != PHRASE:
            return out({}, errors=["not started"])
    held = E.lock(root)
    try:
        conf = paths.root / "config" / "paper"
        safety = T.load(conf, "paper_thresholds", 1)["doc"]["safety"]
        subs = T.load(conf, "paper_subscriptions", 1)["doc"]
        F.messages()
        client = UC.UpstoxClient.from_env()
        end = client.token_info.expires_at(now)
        need = datetime.combine(now.date(), datetime.strptime(safety["S10"]["token_valid_through"], "%H:%M").time(),
                                now.tzinfo)
        if client.token_info.problem(now) or (end is not None and end < need and not args.observe):
            return out({}, errors=[client.token_info.problem(now) or f"the token expires at {end:%H:%M}, before "
                                                                     f"{need:%H:%M}"])
        inst, uni = main.feed_instruments(paths)
        if args.limit:
            keep = sorted(k for k, v in inst.items() if v["kind"] == "equity")[:args.limit]
            inst = {k: v for k, v in inst.items() if v["kind"] == "index" or k in keep}
        ticks = {r["instrument_key"]: r["tick_size"] / 100.0 for r in I.load(paths.instruments_nse)
                 if r.get("instrument_key") in inst and r.get("tick_size")}          # the file gives paise
        kw, warn = session_arguments(paths, root, now, observe=args.observe, recover=args.recover)
        (root / "STOP").unlink(missing_ok=True)
        for box in ("inbox", "outbox"):                  # requests of an earlier run are never executed or re-read
            for p in (root / box).glob("*.json*"):
                p.unlink()
        eng = E.Engine(root=root, feed_dir=paths.runtime / "live" / "feed", instruments=inst, ticks=ticks,
                       sectors={m["symbol"]: m.get("industry") for m in _members(paths)}, rules=_rules(paths),
                       policy=_policy(paths), safety=safety, now=now_ist(), session=kw, observe=args.observe, universe=uni,
                       drop_at=[datetime.combine(now.date(), datetime.strptime(x, "%H:%M").time(), now.tzinfo)
                                for x in args.drop_at or ()],
                       token_problem=client.token_info.problem)
        r = E.run_live(eng, client, subs, now_ist, minutes=args.minutes)
        return out(r, warn + ["paper only: no real order can be sent"],
                   [r["reason"]] if r["outcome"] == "failed" else [])
    finally:
        held.close()


def session_arguments(paths, root: Path, now: datetime, *, observe: bool, recover: bool) -> tuple[dict, list[str]]:
    """Where today's session lives and what it continues from. Refuses to overwrite or silently restart a session."""
    from ..live import fault_ack as FA
    from ..live import session as SS
    base, day = root / "sessions", now.date().isoformat()
    name = f"{day}-observe-{now:%H%M%S}" if observe else day
    if observe and recover:                              # the latest interrupted observation of today
        open_ = [p.name for p in sorted(base.glob(f"{day}-observe-*")) if (p / "checkpoint.json").exists() and not _ended(p)]
        if not open_:
            raise ValueError("there is no interrupted observation today")
        name = open_[-1]
    d = base / name
    kw = {"mode": "C", "strategy_folder": paths.root / "config" / "strategies", "paper_folder": paths.root / "config" /
          "paper", "journal_path": d / "journal.jsonl", "checkpoint_path": d / "checkpoint.json", "run_id": f"desk-{name}",
          "runtime_dir": paths.runtime}
    if observe:
        if (base / day / "journal.jsonl").exists() and not _ended(base / day):
            raise ValueError("today's trading session was interrupted: the user must run `desk start --recover`")
        # an observation keeps its restart fault records to itself: a planned test must not mark the trading runtime
        kw["runtime_dir"] = d / "runtime"
        kw["runtime_dir"].mkdir(parents=True, exist_ok=True)
        if recover:
            kw["resume"] = {"checkpoint": d / "checkpoint.json", "operator_initiated": True}
        return kw, []
    if (d / "journal.jsonl").exists():
        if _ended(d):
            raise ValueError("today's session has already ended")
        if not recover:
            raise ValueError("today's session was interrupted: use --recover (protects open positions; entries stay "
                             "blocked for the rest of the day)")
        return dict(kw, resume={"checkpoint": d / "checkpoint.json", "operator_initiated": True}), [
            "recovered: open positions are protected again; no new entries today (D17)"]
    if recover:
        raise ValueError("there is no interrupted session today")
    prev = sorted(p.name for p in base.glob("????-??-??") if p.name < day and (p / "journal.jsonl").exists()) \
        if base.is_dir() else []
    if not prev:
        return kw, []
    old = base / prev[-1]
    carry = SS.load_carry(old / "checkpoint.json", old / "journal.jsonl")
    pol = T.load(kw["paper_folder"], "paper_safety", SS.SAFETY_VERSION)["doc"]
    ev = (EL.folder(paths.runtime) / f"instruments-{day}.json").exists()
    checks = {"approval_valid": {"ok": True, "reason": "typed by the user for today"},
              "token_valid": {"ok": True, "reason": "declared expiry checked; a rejected token stops the feed"},
              "clock_offset_ok": {"ok": True, "reason": "enforced live: S4 blocks entries until it is measured"},
              "evidence_loaded": {"ok": ev, "reason": "today's instrument evidence" + ("" if ev else " is missing")},
              "exit_processing_verified": {"ok": not carry["emergency"], "reason": "previous session's end state"}}
    prep = SS.prepare_session(carry, checks, policy=pol, day=now.date(),
                              faults=FA.ack_status(paths.runtime, marker=pol["faults"]["marker"]))
    return dict(kw, carry=carry, preparation=prep), [f"continues the book of {prev[-1]}"] + [
        f"entries blocked: {b}" for b in prep["entry_block"]]


def _ended(d: Path) -> bool:
    from ..live import checkpoint as CK
    try:
        return bool(CK.read(d / "checkpoint.json")["body"].get("ended"))
    except CK.CheckpointError:
        return False


def _stop(args, now, paths, root, out, interactive):
    s = E.read_status(root, now)
    if not s["running"]:
        return out(s, code=1)
    (root / "STOP").write_text(now.isoformat(), encoding="utf-8")
    return out({"requested": True, "open_positions": s["open_positions"]},
               ["the engine keeps running until its positions are closed"] if s["open_positions"] else [])


def _status(args, now, paths, root, out, interactive):
    s = E.read_status(root, now)
    s["kill_switch"] = paths.kill_switch.exists()
    s["surveillance_imported_today"] = (EL.folder(paths.runtime) / f"surveillance-{now.date()}.json").exists()
    s["prepared_today"] = (EL.folder(paths.runtime) / f"instruments-{now.date()}.json").exists()
    return out(s, code=0 if s["running"] else 1)


# ---------------------------------------------------------------------- reads

def _snapshot(root, now) -> tuple[dict | None, str | None]:
    s = ipc.read_json(root / "snapshot.json")
    if s is None:
        return None, "no market snapshot yet"
    age = (now - datetime.fromisoformat(s["as_of"])).total_seconds()
    if not -2 <= age <= SNAPSHOT_MAX_AGE:
        return None, f"the last market snapshot is {age:.0f} s old: live data is not available"
    return s, None


def _evidence(root, kind, data, now, *, symbol=None, snap=None, as_of=None) -> dict:
    m = Memory(root / "memory.db")
    try:
        return {"evidence_id": m.add_evidence(kind, data, now=now, symbol=symbol, snapshot_id=snap, data_as_of=as_of),
                **data}
    finally:
        m.close()


def _market(args, now, paths, root, out, interactive):
    s, why = _snapshot(root, now)
    if s is None:
        return out({"available": False, "why": why}, code=1)
    d = {"snapshot_id": s["snapshot_id"], "as_of": s["as_of"], "label": s["label"], "feed": s["feed"],
         "daily_history": s["daily_history"], **s["market"],
         "radar_counts": {k: len(v["matches"]) for k, v in s["radar"].items()}}
    return out(_evidence(root, "market", d, now, snap=s["snapshot_id"], as_of=s["as_of"]))


def _radar(args, now, paths, root, out, interactive):
    s, why = _snapshot(root, now)
    if s is None:
        return out({"available": False, "why": why}, code=1)
    if args.lens and args.lens not in s["radar"]:
        return out({}, errors=[f"--lens: one of {', '.join(s['radar'])}"])
    d = {"snapshot_id": s["snapshot_id"], "as_of": s["as_of"], "label": s["label"], "lenses": {
        k: dict(v, total=len(v["matches"]), matches=v["matches"][:max(1, args.top)])
        for k, v in s["radar"].items() if args.lens in (None, k)}}
    return out(_evidence(root, "radar", d, now, snap=s["snapshot_id"], as_of=s["as_of"]),
               ["a match is a reason to look, not a reason to buy"])


def _engine(root, now, kind, doc, rid=None) -> dict:
    s = E.read_status(root, now)
    if not s["running"]:
        return {"answered": False, "executed": False, "why": "the desk engine is not running: " + s["why"]}
    return ipc.ask(root, rid or f"Q{now_ist():%Y%m%d%H%M%S%f}", kind, doc, now)


def _stock(args, now, paths, root, out, interactive):
    sym = args.symbol.strip().upper()
    r = _engine(root, now, "stock", {"symbol": sym})
    if not r["answered"]:
        return out(r, code=1)
    d = r["data"]
    if d.get("error"):
        return out({}, errors=d["reasons"])
    return out(_evidence(root, "stock", d, now, symbol=sym, as_of=d["as_of"]))


def _portfolio(args, now, paths, root, out, interactive):
    r = _engine(root, now, "portfolio", {})
    if not r["answered"]:
        return out(r, code=1)
    return out(_evidence(root, "portfolio", r["data"], now, as_of=r["data"].get("at")))


# ---------------------------------------------------------------------- decisions

def _check(doc, m, now, paths) -> list[str]:
    why = C.validate(doc)
    if why:
        return why
    b = _policy(paths)["books"]["intraday"]
    return m.evidence_problems(doc["evidence"], symbol=doc.get("symbol"), now=now, need_stock=doc["action"] == "enter",
                               max_age_minutes=b["evidence_max_age_minutes"])


def _preview(args, now, paths, root, out, interactive):
    r = _engine(root, now, "preview", _load(args.file))
    return out(r["data"] if r["answered"] else r, code=0 if r["answered"] and r["data"].get("accepted") else 1)


def _act(args, now, paths, root, out, interactive):
    doc = _load(args.file)
    m = Memory(root / "memory.db")
    try:
        why = _check(doc, m, now, paths)
        if why:                                          # not a decision yet: nothing is stored or sent
            return out({"accepted": False, "recorded": False, "reasons": why}, code=1)
        did = m.add_decision(doc, now=now)               # the reasoning is durable before any outcome exists
        if doc["action"] not in C.ENGINE_ACTIONS:
            m.add_result(did, "recorded", {}, now=now)
            return out({"decision_id": did, "accepted": True, "recorded": True, "state": "recorded; nothing executed"})
        r = _engine(root, now, "act", doc, rid=did)
        if r["answered"]:
            m.add_result(did, "accepted" if r["data"]["accepted"] else "refused", r["data"], now=now_ist())
            return out({"decision_id": did, "recorded": True, **r["data"]}, code=0 if r["data"]["accepted"] else 1)
        status = "not_executed" if r["executed"] is False else "unknown"
        m.add_result(did, status, r, now=now_ist())
        return out({"decision_id": did, "recorded": True, "accepted": False, "status": status, "reasons": [r["why"]]},
                   code=1)
    finally:
        m.close()


def _result(args, now, paths, root, out, interactive):
    m = Memory(root / "memory.db")
    try:
        rows = m._rows("SELECT * FROM decisions WHERE id=?", (args.id,))
        if not rows:
            return out({}, errors=[f"no decision {args.id}"])
        return out({"decision": rows[0], "results": m._rows("SELECT at, status, doc FROM results WHERE decision_id=? "
                                                            "ORDER BY id", (args.id,)),
                    "engine_answer": ipc.read_json(root / "outbox" / f"{args.id}.json"),
                    "trade": next(iter(m._rows("SELECT * FROM trades WHERE id=?", (args.id,))), None),
                    "review": next(iter(m._rows("SELECT * FROM reviews WHERE trade_id=?", (args.id,))), None)})
    finally:
        m.close()


# ---------------------------------------------------------------------- memory

def _with_memory(root, out, fn):
    m = Memory(root / "memory.db")
    try:
        return out(fn(m))
    except MemoryError_ as e:
        return out({}, errors=[str(e)])
    finally:
        m.close()


def _brief(d: dict) -> dict:
    x = d["doc"]
    return {"id": d["id"], "at": d["at"], "symbol": d["symbol"], "action": d["action"], "setup": d["setup"],
            "reason": x["reason"], "change_mind": x["change_mind"], "result": [r["status"] for r in d["results"]]}


def _recall(args, now, paths, root, out, interactive):
    s = args.symbol.strip().upper()
    return _with_memory(root, out, lambda m: {
        "symbol": s, "notes": m.notes(symbol=s, limit=args.limit),
        "decisions": [_brief(d) for d in m.decisions(symbol=s, limit=args.limit)],
        "trades": m.trades(symbol=s, limit=args.limit)})


def _decisions(args, now, paths, root, out, interactive):
    if args.day:
        date.fromisoformat(args.day)
    return _with_memory(root, out, lambda m: {"decisions": [_brief(d) for d in m.decisions(day=args.day,
                                                                                          limit=args.limit)]})


def _trades(args, now, paths, root, out, interactive):
    return _with_memory(root, out, lambda m: {"trades": m.trades(book=args.book, unreviewed=args.unreviewed,
                                                                 limit=args.limit)})


def _review(args, now, paths, root, out, interactive):
    doc = _load(args.file)

    def go(m):
        m.add_review(args.id, doc, now=now)
        return {"trade_id": args.id, "stored": True, "causes": list(CAUSES)}
    return _with_memory(root, out, go)


def _note(args, now, paths, root, out, interactive):
    refs = [x.strip() for x in (args.trades or "").split(",") if x.strip()]
    sym = args.symbol.strip().upper() if args.symbol else None
    return _with_memory(root, out, lambda m: {"note_id": m.add_note(args.kind, args.text, now=now, book=args.book,
                                                                    symbol=sym, refs=refs)})


def _notes(args, now, paths, root, out, interactive):
    sym = args.symbol.strip().upper() if args.symbol else None
    return _with_memory(root, out, lambda m: {"notes": m.notes(kind=args.kind, symbol=sym, limit=args.limit)})


def _performance(args, now, paths, root, out, interactive):
    return _with_memory(root, out, lambda m: m.performance(args.book))
