"""Experiment runner and chronological validation (Phase 6).

Variants: a variant is a BacktestConfig derived from a base configuration by choosing one value on each
dimension below. Strategy-level changes use only the versioned experiment files in
config/strategies/experiments (each changes exactly one parameter of one component and has its own hash);
locked baselines are never modified. Every variant gets its own configuration hash (engine.config_hash).

  strategy : momentum_only | reversal_only | both_separate (baseline books) | both_shared (portfolio_shared_capital)
  side     : all | long_only (mom_long_only + rev_long_only) | short_only (mom_short_only + rev_short_only)
  window   : all | opening | mid_morning | afternoon | late (mom_window_* + rev_window_*)
  slippage : base | conservative | severe        (execution spec scenarios)
  circuit  : strict | exploratory                 (historical / synthetic circuit-limit scenarios)
  liquidity: strict | exploratory                 (simulator@2 exit-liquidity scenarios)

Chronological validation (no shuffling, ever):
- chronological_split: contiguous in-sample -> validation -> out-of-sample blocks of the session list.
- validate: every candidate runs on in-sample and validation; ONE candidate is selected on the validation
  metric only (in-sample is reported, never used to select); the selection is then registered in the
  out-of-sample lock BEFORE the single out-of-sample run. The lock (one per dataset fingerprint and
  out-of-sample range) refuses an out-of-sample evaluation of any other configuration: re-running OOS with
  a different candidate after seeing an OOS result is tuning on OOS.
- walk_forward: rolling (or anchored) train/test folds; each fold selects on its train window only and
  evaluates the selection on the following, unseen test window. Only test windows are aggregated.

Session history before a run's first session is used for indicators, previous close and eligibility
evidence (data before the session only, as in every run); outcomes after a run's last session are never read.
"""

from __future__ import annotations

import hashlib
import itertools
import json
from dataclasses import replace
from pathlib import Path

from ..portfolio import store as ST
from . import engine as BE
from . import metrics as M

STUDY_FORMAT = 1
STRATEGIES = ("momentum_continuation", "vwap_reversal")
DIMENSIONS = {
    "strategy": ("both_separate", "momentum_only", "reversal_only", "both_shared"),
    "side": ("all", "long_only", "short_only"),
    "window": ("all", "opening", "mid_morning", "afternoon", "late"),
    "slippage": ("conservative", "base", "severe"),
    "circuit": ("strict", "exploratory"),
    "liquidity": ("strict", "exploratory"),
}
_CODES = {
    "strategy": {"both_separate": "sep", "momentum_only": "mom", "reversal_only": "rev", "both_shared": "shr"},
    "side": {"all": "ls", "long_only": "lo", "short_only": "so"},
    "window": {"all": "aw", "opening": "op", "mid_morning": "mm", "afternoon": "af", "late": "lt"},
    "slippage": {"base": "s2", "conservative": "s5", "severe": "s15"},
    "circuit": {"strict": "cs", "exploratory": "ce"},
    "liquidity": {"strict": "qs", "exploratory": "qe"},
}
_SIDE_EXP = {"long_only": {"momentum_continuation": "mom_long_only", "vwap_reversal": "rev_long_only"},
             "short_only": {"momentum_continuation": "mom_short_only", "vwap_reversal": "rev_short_only"}}
_WINDOW_PREFIX = {"momentum_continuation": "mom_window_", "vwap_reversal": "rev_window_"}
SELECTION_METRICS = ("net_pnl", "expectancy", "profit_factor", "return_pct")
ROW_FIELDS = ("trades", "net_pnl", "gross_pnl", "transaction_costs", "return_pct", "win_rate_pct",
              "profit_factor", "expectancy", "max_drawdown", "max_drawdown_pct", "sharpe", "sortino",
              "unresolved_positions", "sessions", "trades_per_day")


class StudyError(BE.BacktestError):
    """Refused experiment or validation study."""


def _sha(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


# ------------------------------------------------------------------ variants


def variant(base: BE.BacktestConfig, **choices) -> tuple[str, BE.BacktestConfig]:
    """(variant name, configuration) for one choice per dimension. Unspecified scenario dimensions (slippage,
    circuit, liquidity) keep the base configuration's value; other unspecified dimensions take the first value."""
    for k in choices:
        if k not in DIMENSIONS:
            raise StudyError(f"unknown dimension {k!r}; one of {sorted(DIMENSIONS)}")
    inherit = {"slippage": base.slippage, "circuit": base.circuit, "liquidity": base.liquidity}
    ch = {d: choices.get(d, inherit.get(d, vals[0])) for d, vals in DIMENSIONS.items()}
    for d, v in ch.items():
        if v not in DIMENSIONS[d]:
            raise StudyError(f"{d} {v!r}: one of {DIMENSIONS[d]}")
    if base.experiments:
        raise StudyError("the base configuration of a study must not carry experiments; choose dimensions instead")
    strategies = {"momentum_only": ["momentum_continuation"], "reversal_only": ["vwap_reversal"]}.get(
        ch["strategy"], list(STRATEGIES))
    exps = ["portfolio_shared_capital"] if ch["strategy"] == "both_shared" else []
    if ch["side"] != "all":
        exps += [_SIDE_EXP[ch["side"]][s] for s in strategies]
    if ch["window"] != "all":
        exps += [_WINDOW_PREFIX[s] + ch["window"] for s in strategies]
    # an experiment changes exactly one parameter of one component: side and window on the same strategy
    # would be two changes to one spec, which the engine refuses (no combined spec is invented here)
    name = "-".join(_CODES[d][ch[d]] for d in DIMENSIONS)
    if len(base.run_id) + 1 + len(name) > 64:
        raise StudyError("base run id too long for variant ids")
    cfg = replace(base, run_id=f"{base.run_id}-{name}", strategies=strategies, experiments=exps,
                  slippage=ch["slippage"], circuit=ch["circuit"], liquidity=ch["liquidity"],
                  label=f"variant {name}")
    return name, cfg


def matrix(base: BE.BacktestConfig, dims: dict[str, list[str]]) -> list[dict]:
    """Cartesian product over the given dimensions (others at their first value), in a fixed order.
    Combinations the engine would refuse (side AND window on one strategy) are listed as refused."""
    for d in dims:
        if d not in DIMENSIONS:
            raise StudyError(f"unknown dimension {d!r}")
    order = [d for d in DIMENSIONS if d in dims]
    out = []
    for combo in itertools.product(*[dims[d] for d in order]):
        choices = dict(zip(order, combo))
        name, cfg = variant(base, **choices)
        refused = None
        if choices.get("side", "all") != "all" and choices.get("window", "all") != "all":
            refused = "side and window would both change one strategy spec (one parameter per experiment)"
        full = {"strategy": cfg.strategies, "slippage": cfg.slippage, "circuit": cfg.circuit,
                "liquidity": cfg.liquidity}
        out.append({"variant": name, "choices": {d: choices.get(d, full.get(d, DIMENSIONS[d][0]))
                                                 if d != "strategy" else choices.get(d, DIMENSIONS[d][0])
                                                 for d in DIMENSIONS},
                    "config": cfg, "refused": refused})
    return out


def identity(cfg: BE.BacktestConfig, folder: Path, data_fp: str) -> str:
    """Hash of what a variant IS (specs, scenarios, universe, capital, data) independent of run id, label and
    date range: the out-of-sample lock compares identities."""
    res = BE.resolve(cfg, folder)
    specs = {k: {"ref": r, "sha256": res["baselines"][r]["sha256"]} for k, r in sorted(res["refs"].items())}
    d = cfg.to_dict()
    for k in ("run_id", "label", "start", "end"):
        d.pop(k)
    return _sha({"config": d, "specs": specs, "data": data_fp, "backtest_version": BE.BACKTEST_VERSION})


def run_one(cfg: BE.BacktestConfig, source, folder: Path, *, start=None, end=None, suffix: str = "") -> dict:
    """Run one configuration over [start, end] and return a comparison row (full report kept)."""
    c = replace(cfg, start=start or cfg.start, end=end or cfg.end,
                run_id=(cfg.run_id + suffix)[:64] if suffix else cfg.run_id)
    bt = BE.Backtest(c, source, folder=folder)
    st = bt.run()
    rep = M.report(st)
    s = rep["summary"]
    return {"run_id": c.run_id, "config_hash": st["config_hash"], "start": st["metadata"]["date_range"]["first"],
            "end": st["metadata"]["date_range"]["last"], **{k: s.get(k) for k in ROW_FIELDS},
            "by_side": {k: {"trades": v["trades"], "net_pnl": v["net_pnl"]} for k, v in rep["by_side"].items()},
            "by_strategy": {k: {"trades": v["trades"], "net_pnl": v["net_pnl"]} for k, v in rep["by_strategy"].items()},
            "sample_note": rep["sample_note"], "labels": rep["labels"],
            "circuit_dependent_trades": rep["circuit"]["trades_dependent_on_circuit_assumption"],
            "tradability_assumed_trades": rep["tradability_assumed_trades"],
            "liquidity_fallback_trades": rep["liquidity_fallback_trades"], "_state": st}


def _public(row: dict) -> dict:
    return {k: v for k, v in row.items() if not k.startswith("_")}


def compare(base: BE.BacktestConfig, dims: dict[str, list[str]], source, folder: Path) -> dict:
    """Run every variant of the matrix over the base date range; one row per variant (refusals listed)."""
    rows = []
    for v in matrix(base, dims):
        if v["refused"]:
            rows.append({"variant": v["variant"], "choices": v["choices"], "refused": v["refused"]})
            continue
        r = run_one(v["config"], source, folder)
        rows.append({"variant": v["variant"], "choices": v["choices"], "refused": None, **_public(r)})
    return _study("comparison", base, source, {"dimensions": dims, "rows": rows})


# ------------------------------------------------------------------ chronological validation


def chronological_split(sessions: list, fractions=(0.6, 0.2, 0.2), min_each: int = 1) -> dict:
    """Contiguous, ordered blocks: in_sample < validation < out_of_sample. Never shuffled."""
    if len(fractions) != 3 or any(f <= 0 for f in fractions) or abs(sum(fractions) - 1.0) > 1e-9:
        raise StudyError("fractions: three positive values summing to 1")
    ss = sorted(sessions)
    if ss != list(sessions) or len(set(ss)) != len(ss):
        raise StudyError("sessions must be unique and in chronological order")
    n = len(ss)
    a = int(round(n * fractions[0]))
    b = a + int(round(n * fractions[1]))
    parts = {"in_sample": ss[:a], "validation": ss[a:b], "out_of_sample": ss[b:]}
    if any(len(p) < min_each for p in parts.values()):
        raise StudyError(f"{n} sessions cannot give {min_each}+ session(s) in each of in-sample, validation and "
                         "out-of-sample")
    return parts


def _rng(days: list) -> tuple[str, str]:
    return days[0].isoformat(), days[-1].isoformat()


def _score(row: dict, metric: str):
    v = row.get(metric)
    return float("-inf") if v is None else v


def select(rows: list[dict], metric: str) -> dict:
    """Best row by `metric` (higher is better); ties broken by variant name, so the choice is deterministic."""
    if metric not in SELECTION_METRICS:
        raise StudyError(f"selection metric {metric!r}: one of {SELECTION_METRICS}")
    if not rows:
        raise StudyError("nothing to select from")
    return sorted(rows, key=lambda r: (-_score(r, metric), r["variant"]))[0]


def oos_lock_path(root: Path, data_fp: str, oos: tuple[str, str]) -> Path:
    return root / "oos_locks" / f"{data_fp[:16]}_{oos[0]}_{oos[1]}.json"


def register_oos(root: Path, data_fp: str, oos: tuple[str, str], ident: str, variant_name: str,
                 selected_on: dict) -> dict:
    """Record the single configuration allowed to be evaluated on this out-of-sample range. A different
    configuration is refused; the same one may be re-run (deterministic)."""
    p = oos_lock_path(root, data_fp, oos)
    if p.exists():
        lock, _ = ST.read_checked(p, "lock")
        if lock["identity"] != ident:
            raise StudyError(f"out-of-sample {oos[0]}..{oos[1]} of this dataset was already used to evaluate "
                             f"{lock['variant']} ({lock['identity'][:12]}); evaluating another configuration on it "
                             "would be tuning on out-of-sample data. Use a new, later out-of-sample range.")
        return lock
    lock = {"data_fingerprint": data_fp, "out_of_sample": list(oos), "identity": ident, "variant": variant_name,
            "selected_on": selected_on}
    ST.write_checked(p, "lock", lock, {"format": STUDY_FORMAT, "kind": "oos_lock"})
    return lock


def validate(base: BE.BacktestConfig, candidates: list[dict], source, folder: Path, *, lock_root: Path,
             fractions=(0.6, 0.2, 0.2), metric: str = "net_pnl") -> dict:
    """In-sample / validation / out-of-sample study (see the module doc)."""
    days = _sessions(base, source)
    parts = chronological_split(days, fractions)
    is_r, va_r, oos_r = (_rng(parts[k]) for k in ("in_sample", "validation", "out_of_sample"))
    cands = [c for c in candidates if not c.get("refused")]
    if not cands:
        raise StudyError("no runnable candidates")
    ins, val = [], []
    for c in cands:
        ins.append({"variant": c["variant"], **_public(run_one(c["config"], source, folder,
                                                                  start=is_r[0], end=is_r[1], suffix="-is"))})
        val.append({"variant": c["variant"], **_public(run_one(c["config"], source, folder,
                                                                  start=va_r[0], end=va_r[1], suffix="-va"))})
    best = select(val, metric)
    chosen = next(c for c in cands if c["variant"] == best["variant"])
    data_fp = source.fingerprint()
    ident = identity(chosen["config"], folder, data_fp)
    lock = register_oos(lock_root, data_fp, oos_r, ident, chosen["variant"],
                        {"metric": metric, "validation": list(va_r), "value": best.get(metric)})
    oos = {"variant": chosen["variant"], **_public(run_one(chosen["config"], source, folder, start=oos_r[0],
                                                            end=oos_r[1], suffix="-oos"))}
    return _study("validation", base, source, {
        "split": {"in_sample": list(is_r), "validation": list(va_r), "out_of_sample": list(oos_r),
                  "sessions": {k: len(v) for k, v in parts.items()}, "shuffled": False},
        "selection": {"metric": metric, "selected": chosen["variant"], "selected_on": "validation only",
                      "identity": ident, "oos_lock": lock},
        "in_sample": ins, "validation": val, "out_of_sample": oos})


def _sessions(base: BE.BacktestConfig, source) -> list:
    from datetime import date
    lo = date.fromisoformat(base.start) if base.start else None
    hi = date.fromisoformat(base.end) if base.end else None
    return [d for d in source.sessions() if (lo is None or d >= lo) and (hi is None or d <= hi)]


def folds(days: list, train: int, test: int, step: int | None = None, anchored: bool = False) -> list[dict]:
    """Walk-forward folds over ordered sessions: train window then the next `test` sessions (unseen)."""
    if train < 1 or test < 1:
        raise StudyError("train and test must be at least 1 session")
    step = step or test
    out, i = [], 0
    while i + train + test <= len(days):
        tr = days[0 if anchored else i: i + train]
        te = days[i + train: i + train + test]
        out.append({"fold": len(out) + 1, "train": _rng(tr), "test": _rng(te), "train_sessions": len(tr),
                    "test_sessions": len(te)})
        i += step
    if not out:
        raise StudyError(f"{len(days)} sessions are too few for train {train} + test {test}")
    return out


def walk_forward(base: BE.BacktestConfig, candidates: list[dict], source, folder: Path, *, train: int,
                 test: int, step: int | None = None, anchored: bool = False, metric: str = "net_pnl") -> dict:
    cands = [c for c in candidates if not c.get("refused")]
    if not cands:
        raise StudyError("no runnable candidates")
    fs = folds(_sessions(base, source), train, test, step, anchored)
    out = []
    for f in fs:
        tr = [{"variant": c["variant"], **_public(run_one(c["config"], source, folder, start=f["train"][0],
                                                            end=f["train"][1], suffix=f"-wf{f['fold']}tr"))}
              for c in cands]
        best = select(tr, metric)
        chosen = next(c for c in cands if c["variant"] == best["variant"])
        te = _public(run_one(chosen["config"], source, folder, start=f["test"][0], end=f["test"][1],
                             suffix=f"-wf{f['fold']}te"))
        out.append({**f, "selected": chosen["variant"], "selected_on": "train window only",
                    "train_rows": tr, "test_result": te | {"variant": chosen["variant"]}})
    tests = [o["test_result"] for o in out]
    trades = sum(t["trades"] or 0 for t in tests)
    agg = {"folds": len(out), "test_trades": trades, "test_net_pnl": sum(t["net_pnl"] or 0.0 for t in tests),
           "test_costs": sum(t["transaction_costs"] or 0.0 for t in tests),
           "test_unresolved_positions": sum(t["unresolved_positions"] or 0 for t in tests),
           "selection_changes": sum(1 for a, b in zip(out, out[1:]) if a["selected"] != b["selected"]),
           "sample_note": None if trades >= M.MIN_TRADES else
           f"INSUFFICIENT SAMPLE: {trades} out-of-sample trade(s) across folds < {M.MIN_TRADES}"}
    return _study("walk_forward", base, source, {
        "params": {"train": train, "test": test, "step": step or test, "anchored": anchored, "metric": metric},
        "folds": [{k: v for k, v in o.items()} for o in out], "aggregate_test_only": agg})


# ------------------------------------------------------------------ study documents


def _study(kind: str, base: BE.BacktestConfig, source, body: dict) -> dict:
    prov = source.provenance()
    labels = list(prov.get("labels", []))
    if base.mode == "historical":
        from . import data as D
        labels = [D.SURVIVORSHIP_WARNING, D.ELIGIBILITY_WARNING] + labels
    labels.append("Comparisons describe this data only; they are no evidence that any strategy is profitable.")
    return {"format": STUDY_FORMAT, "kind": kind, "study_id": base.run_id, "mode": base.mode,
            "data_label": {"synthetic": "SYNTHETIC", "historical": "HISTORICAL REPLAY",
                           "paper": "PAPER (simulated)"}[base.mode],
            "dataset_id": prov["dataset_id"], "dataset_version": prov["dataset_version"],
            "data_fingerprint": source.fingerprint(), "base_config": base.to_dict(),
            "software": {"backtest": BE.BACKTEST_VERSION, "code_fingerprint": BE.code_fingerprint()},
            "labels": labels, **body}


def study_path(root: Path, mode: str, study_id: str) -> Path:
    if mode not in BE.RUN_MODES or not ST.ID_RE.match(study_id):
        raise StudyError(f"study {mode}/{study_id}")
    return root / mode / "studies" / f"{study_id}.json"


def save_study(study: dict, root: Path) -> Path:
    return ST.write_checked(study_path(root, study["mode"], study["study_id"]), "study", study,
                            {"format": STUDY_FORMAT, "kind": "backtest_study"})


def load_study(path: Path) -> dict:
    s, doc = ST.read_checked(path, "study")
    if doc.get("kind") != "backtest_study":
        raise StudyError(f"{path.name}: not a backtest study")
    return s


def list_studies(root: Path) -> list[tuple[str, Path]]:
    out = []
    for mode in BE.RUN_MODES:
        d = root / mode / "studies"
        if d.is_dir():
            out += [(mode, p) for p in sorted(d.glob("*.json"))]
    return out
