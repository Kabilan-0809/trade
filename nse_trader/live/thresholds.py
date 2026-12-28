"""Locked paper-trading configuration (P0): D8 safety limits / objectives and the U1 subscription policy.

Files live in config/paper/<id>.v<N>.json and are immutable: config/paper/paper.lock.json holds the
SHA-256 of each file's canonical JSON. An edited, unlocked or malformed file is refused (fail closed).
Values are never defaulted: a missing key is an error.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from ..strategy.spec import spec_hash

LOCK_NAME = "paper.lock.json"
SAFETY_IDS = tuple(f"S{i}" for i in range(1, 11))
OBJECTIVE_IDS = tuple(f"O{i}" for i in range(1, 13))
_NAME = re.compile(r"^(?P<id>[a-z_]+)\.v(?P<v>[1-9][0-9]*)\.json$")


class PaperConfigError(ValueError):
    """A paper configuration file is missing, malformed or not locked."""


def _num(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _positive(doc: dict, path: str, *, allow_null: bool = False) -> None:
    cur = doc
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            raise PaperConfigError(f"missing {path}")
        cur = cur[part]
    if cur is None and allow_null:
        return
    if not _num(cur) or cur <= 0:
        raise PaperConfigError(f"{path} must be a positive number (got {cur!r})")


def validate_thresholds(doc: dict) -> None:
    if doc.get("kind") != "paper_thresholds":
        raise PaperConfigError("not a paper_thresholds file")
    safety, obj = doc.get("safety"), doc.get("objectives")
    if not isinstance(safety, dict) or set(safety) != set(SAFETY_IDS):
        raise PaperConfigError(f"safety must hold exactly {SAFETY_IDS}")
    if not isinstance(obj, dict) or set(obj) != set(OBJECTIVE_IDS):
        raise PaperConfigError(f"objectives must hold exactly {OBJECTIVE_IDS}")
    for p in ("S1.candle_final_deadline_seconds", "S2.client_ping_interval_seconds", "S2.pong_timeout_seconds",
              "S2.server_ping_stale_multiple", "S2.recovery_healthy_seconds", "S3.quote_max_age_seconds",
              "S3.max_wait_after_order_seconds", "S4.clock_offset_block_seconds", "S4.clock_offset_warn_seconds",
              "S5.signal_validity_seconds", "S6.minute_processing_max_seconds",
              "S8.systemic_unavailable_instruments", "S9.engine_memory_max_gb", "S9.free_ram_min_gb",
              "S9.free_disk_min_gb", "S10.reverify_interval_minutes"):
        _positive(safety, p)
    _positive(safety, "S2.server_ping_interval_seconds", allow_null=True)
    if safety["S2"].get("tick_frequency_is_health_signal") is not False:
        raise PaperConfigError("S2: tick frequency can never be a connection-health signal")
    if safety["S2"]["pong_timeout_seconds"] >= safety["S1"]["candle_final_deadline_seconds"]:
        raise PaperConfigError("S2 pong timeout must be shorter than the S1 candle deadline")
    if safety["S4"]["clock_offset_warn_seconds"] > safety["S4"]["clock_offset_block_seconds"]:
        raise PaperConfigError("S4 warning above the block threshold")
    for flag in ("quote_must_arrive_after_order", "require_valid_book"):
        if safety["S3"].get(flag) is not True:
            raise PaperConfigError(f"S3.{flag} cannot be disabled")
    if not re.fullmatch(r"\d\d:\d\d", str(safety["S10"].get("token_valid_through"))):
        raise PaperConfigError("S10.token_valid_through must be HH:MM")
    if not isinstance(safety["S7"].get("restart_conditions"), list) or len(safety["S7"]["restart_conditions"]) < 4:
        raise PaperConfigError("S7 needs its four restart conditions")
    back = obj["O8"].get("backoff_seconds")
    if not (isinstance(back, list) and back and all(_num(b) and b > 0 for b in back) and back == sorted(back)):
        raise PaperConfigError("O8.backoff_seconds must be an increasing list of positive numbers")
    if obj["O8"].get("max_open_connections") != 1:
        raise PaperConfigError("O8: at most one feed connection (leaves one for the user)")


def validate_subscriptions(doc: dict) -> None:
    if doc.get("kind") != "paper_subscriptions":
        raise PaperConfigError("not a paper_subscriptions file")
    tiers = doc.get("tiers")
    if not isinstance(tiers, dict) or set(tiers) != {"tradable", "watch"}:
        raise PaperConfigError("tiers must be exactly tradable and watch")
    if tiers["tradable"] != {"mode": "full", "tradable": True}:
        raise PaperConfigError("U1: the tradable tier is Full mode")
    if tiers["watch"] != {"mode": "ltpc", "tradable": False}:
        raise PaperConfigError("U1: the watch tier is LTPC and never tradable")
    for p in ("max_full_keys", "max_ltpc_keys", "max_change_requests_per_second", "max_keys_per_request",
              "subscription_confirm_timeout_seconds"):
        _positive(doc, p)
    lim = doc.get("documented_limits_unverified") or {}
    if doc["max_full_keys"] > lim.get("full_keys_per_connection", 0):
        raise PaperConfigError("max_full_keys above the documented Full limit")
    if doc["max_ltpc_keys"] > lim.get("ltpc_keys_per_connection", 0):
        raise PaperConfigError("max_ltpc_keys above the documented LTPC limit")
    if doc.get("priority") != ["held", "tradable", "shortlist", "watch"]:
        raise PaperConfigError("priority must be held > tradable > shortlist > watch")
    if doc.get("promoted_after_open_is_display_only") is not True:
        raise PaperConfigError("D2: a key promoted after the open is display-only for the session")
    idx = doc.get("always_full_indices")
    if not isinstance(idx, list) or not all(isinstance(k, str) and k.startswith("NSE_INDEX|") for k in idx):
        raise PaperConfigError("always_full_indices must be NSE_INDEX keys")
    back = doc.get("resubscribe_backoff_seconds")
    if not (isinstance(back, list) and back and all(_num(b) and b > 0 for b in back)):
        raise PaperConfigError("resubscribe_backoff_seconds must be a list of positive numbers")


def validate_protection(doc: dict) -> None:
    """paper_protection (U5 and S11, 2026-12-20). The approved choices cannot be configured away."""
    if doc.get("kind") != "paper_protection":
        raise PaperConfigError("not a paper_protection file")
    want_ts = {"calculation": "lsrr.update_stop", "bars": "final_1m_volume_gt_0", "entry_minute": "excluded",
               "activation": "on_source_candle_final", "retroactive_trigger_check": False,
               "frozen_after_exit_trigger": True}
    if doc.get("trailing_stop") != want_ts:
        raise PaperConfigError(f"trailing_stop must be exactly the approved U5 rule {want_ts}")
    want_tr = {"stop": "live_ltp_at_or_beyond_stop", "target": "live_ltp_through_target",
               "require_healthy_connection": True, "trigger_price_is_never_a_fill_price": True}
    if doc.get("triggers") != want_tr:
        raise PaperConfigError("triggers must be the approved live LTP crossing rule (D10)")
    ea = doc.get("exit_attempts") or {}
    if ea != {"attempt_window": "paper_thresholds.S3.max_wait_after_order_seconds", "fabricated_fills": False,
              "abandon": False}:
        raise PaperConfigError("exit_attempts: S3 window, no fabricated fills, never abandoned")
    s11 = doc.get("S11") or {}
    n = s11.get("consecutive_expired_exit_attempts")
    if not (isinstance(n, int) and not isinstance(n, bool) and n >= 1):
        raise PaperConfigError("S11.consecutive_expired_exit_attempts must be a positive integer")
    if s11.get("on_breach") != ["urgent_alert", "block_new_entries", "continue_protective_exits"]:
        raise PaperConfigError("S11.on_breach: urgent alert, block new entries, continue protective exits")
    if s11.get("auto_flatten") is not False:
        raise PaperConfigError("S11 never flattens automatically")
    if s11.get("clears") != "never_automatically_rest_of_session":
        raise PaperConfigError("S11 block never clears automatically")
    if doc.get("session_end") != "unresolved":
        raise PaperConfigError("session_end: unfilled exits are UNRESOLVED")
    if "D8" not in str(doc.get("relation_to_D8", "")):
        raise PaperConfigError("relation_to_D8 must document how S11 relates to the D8 limits")


# paper_safety: required sections only (paper_safety@3 has no open values; content is fixed by the lock).
SAFETY_REQUIRED = (("s11_reset", "required_checks"), ("s11_reset", "derived_from_previous_session"),
                   ("restart", "restores"), ("carry_over", "policy"), ("faults", "classes"), ("faults", "marker"),
                   ("controls", "kill_file"), ("controls", "flatten_file"), ("fault_acknowledgement", "records_dir"),
                   ("faults", "health"), ("valuation", "method"))


def _get(doc: dict, path: tuple):
    x = doc
    for k in path:
        if not isinstance(x, dict) or k not in x:
            raise PaperConfigError("paper_safety: missing " + ".".join(path))
        x = x[k]
    return x


def validate_safety(doc: dict) -> None:
    """Shape only. Integrity of the file is the lock's SHA-256 (paper.lock.json); a changed policy needs a new
    version and the user's recorded decision. Every fault class is an emergency (paper_safety@3, B1)."""
    if doc.get("kind") != "paper_safety":
        raise PaperConfigError("not a paper_safety file")
    for path in SAFETY_REQUIRED:
        _get(doc, path)
    if any(c.get("group") != "emergency" for c in doc["faults"]["classes"].values()):
        raise PaperConfigError("paper_safety: every fault class is an emergency (no contained faults)")


def _leaves(doc: dict, prefix: str) -> list[str]:
    return [x for k, v in doc.items() for x in (_leaves(v, f"{prefix}.{k}") if isinstance(v, dict) else [f"{prefix}.{k}"])]


def validate_ai_desk(doc: dict) -> None:
    """ai_desk (D19). Limits must be present and sane; the swing book cannot be enabled before it is built."""
    if doc.get("kind") != "ai_desk" or doc.get("status") != "paper_only":
        raise PaperConfigError("not a paper-only ai_desk file")
    b = _get(doc, ("books", "intraday"))
    for f in ("entry_start", "entry_cutoff", "square_off"):
        if not re.fullmatch(r"\d\d:\d\d", str(b.get(f))):
            raise PaperConfigError(f"books.intraday.{f} must be HH:MM")
    if not "09:15" < b["entry_start"] < b["entry_cutoff"] < b["square_off"] < "15:30":
        raise PaperConfigError("books.intraday: 09:15 < entry_start < entry_cutoff < square_off < 15:30")
    for f in ("max_entries_per_day", "max_entries_per_symbol_per_day", "plan_expiry_max_minutes",
              "evidence_max_age_minutes"):
        _positive(doc, f"books.intraday.{f}")
        if _get(doc, ("books", "intraday", f)) != int(_get(doc, ("books", "intraday", f))):
            raise PaperConfigError(f"books.intraday.{f} must be a whole number")
    _positive(doc, "live_window_minutes")
    if doc["version"] > 1:
        for f in ("eligibility.circuit_room_pct", "eligibility.surveillance.min_universe_coverage_pct",
                  *(p for p in _leaves(doc["radar"], "radar"))):
            _positive(doc, f)
        pid = _get(doc, ("eligibility", "surveillance", "permission_id"))
        if pid is not None and not isinstance(pid, str):
            raise PaperConfigError("eligibility.surveillance.permission_id must be text or null")
        prov = doc.get("provisional")
        want = {f"books.intraday.{f}" for f in ("max_entries_per_day", "max_entries_per_symbol_per_day",
                                               "plan_expiry_max_minutes", "evidence_max_age_minutes")}
        if not isinstance(prov, dict) or not want | set(_leaves(doc["radar"], "radar")) <= set(prov):
            raise PaperConfigError("every provisional value needs its reason in 'provisional'")
    if _get(doc, ("books", "swing", "enabled")) is not False:
        raise PaperConfigError("the swing book is not implemented and cannot be enabled")


def validate_swing_book(doc: dict) -> None:
    """swing_book: separate from the intraday desk. It cannot be enabled before execution is built."""
    if doc.get("kind") != "swing_book" or doc.get("status") != "paper_only" or doc.get("enabled") is not False:
        raise PaperConfigError("swing_book must be paper_only and disabled: its execution is not built")
    for f in ("capital", "max_positions", "risk_per_trade_pct", "max_open_risk_pct", "gap_pct",
              "max_gap_loss_per_stock_pct", "max_gap_loss_total_pct", "max_exposure_pct"):
        _positive(doc, f"limits.{f}", allow_null=True)
    _positive(doc, "close_tolerance_pct")
    if not doc.get("delivery_costs"):
        raise PaperConfigError("swing_book needs delivery costs")
    for r in doc["delivery_costs"]:
        for f in ("brokerage_per_order", "stt_pct", "stamp_duty_buy_pct", "exchange_txn_pct", "ipft_pct", "sebi_fee_pct",
                  "depository_per_stock_per_sell_day", "gst_pct"):
            _positive(r, f)


VALIDATORS = {"ai_desk": validate_ai_desk, "swing_book": validate_swing_book, "paper_thresholds": validate_thresholds, "paper_subscriptions": validate_subscriptions,
              "paper_protection": validate_protection, "paper_safety": validate_safety}


def load(folder: Path, ident: str, version: int) -> dict:
    """{'doc', 'sha256', 'ref'} for config/paper/<ident>.v<version>.json, validated and lock-checked."""
    path = Path(folder) / f"{ident}.v{version}.json"
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise PaperConfigError(f"{path.name}: unreadable ({e})") from None
    if not isinstance(doc, dict) or doc.get("id") != ident or doc.get("version") != version:
        raise PaperConfigError(f"{path.name}: id/version do not match the file name")
    validator = VALIDATORS.get(doc.get("kind"))
    if validator is None:
        raise PaperConfigError(f"{path.name}: unknown kind {doc.get('kind')!r}")
    validator(doc)
    try:
        lock = json.loads((Path(folder) / LOCK_NAME).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise PaperConfigError(f"{LOCK_NAME}: unreadable ({e})") from None
    ref = f"{ident}@{version}"
    want = (lock.get("files") or {}).get(ref)
    h = spec_hash(doc)
    if want is None:
        raise PaperConfigError(f"{ref} is not locked")
    if want != h:
        raise PaperConfigError(f"{ref} changed after locking (sha {h[:12]} != lock {want[:12]}); refused")
    return {"doc": doc, "sha256": h, "ref": ref}


def load_current(folder: Path, ident: str) -> dict:
    """The version named under "current" in the lock file (only configurations the user changes routinely have one)."""
    try:
        v = json.loads((Path(folder) / LOCK_NAME).read_text(encoding="utf-8"))["current"][ident]
    except (OSError, ValueError, KeyError, TypeError):
        raise PaperConfigError(f"{LOCK_NAME}: no current version of {ident}") from None
    return load(folder, ident, v)


def new_version(folder: Path, ident: str, changes: dict[str, object], reason: str, at: str) -> dict:
    """Write <ident>.v<N+1>.json with `changes` ({"a.b.c": value}, existing values only), lock it and make it current.
    Old versions stay, so every session's recorded hash remains traceable."""
    folder = Path(folder)
    if not changes or not reason.strip():
        raise PaperConfigError("a change needs at least one PATH=VALUE and a reason")
    doc = json.loads(json.dumps(load_current(folder, ident)["doc"]))
    lock = json.loads((folder / LOCK_NAME).read_text(encoding="utf-8"))
    log = []
    for path, v in changes.items():
        *up, leaf = path.split(".")
        cur = _get(doc, tuple(up)) if up else doc
        if not isinstance(cur, dict) or leaf not in cur or isinstance(cur[leaf], (dict, list)):
            raise PaperConfigError(f"{path} is not a single existing value")
        log.append({"path": path, "from": cur[leaf], "to": v})
        cur[leaf] = v
    doc["version"] = 1 + max(int(k.split("@")[1]) for k in lock["files"] if k.split("@")[0] == ident)
    doc["change"] = {"at": at, "by": "user", "reason": reason, "values": log}
    VALIDATORS[doc["kind"]](doc)
    out = folder / f"{ident}.v{doc['version']}.json"
    with open(out, "x", encoding="utf-8", newline="\n") as fh:
        json.dump(doc, fh, indent=2, ensure_ascii=False)
    lock["files"][f"{ident}@{doc['version']}"] = spec_hash(doc)
    lock.setdefault("current", {})[ident] = doc["version"]
    tmp = folder / (LOCK_NAME + ".tmp")
    tmp.write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")
    tmp.replace(folder / LOCK_NAME)
    return load_current(folder, ident)


def files(folder: Path) -> dict[str, Path]:
    out = {}
    for p in sorted(Path(folder).glob("*.json")):
        m = _NAME.match(p.name)
        if m:
            out[f"{m['id']}@{m['v']}"] = p
    return out
