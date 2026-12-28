"""Paper run identity (P4 input; 2026-12-20). Every live-paper run record names the exact versions and SHA-256s
of everything that decides its behaviour: strategy, execution, protective-stop policy, thresholds and the
subscription policy. Pure apart from reading the locked config files.

Mode A (replay of a recorded or synthetic feed with paper fills; nothing live): like Mode C, but U4 does not apply
because nothing is traded or observed live.
Mode B (observation, no fills): any locked strategy ref; the execution spec is recorded as 'none (no fills)'.
Mode C (paper fills): the strategy must require a depth-aware quote execution spec (execution@5+), whose
protective_stop_policy must name the loaded paper_protection version. Under U4, LSRR (lsrr@2 rules, including
lsrr@3 and lsrr@4) has no Mode C approval, so a Mode C identity for it is refused.
"""
from __future__ import annotations

from pathlib import Path

from ..strategy import spec as S
from . import thresholds as T

PAPER_FILES = (("paper_thresholds", 1), ("paper_subscriptions", 1), ("paper_protection", 1), ("paper_safety", 4))
NO_MODE_C = {"lsrr": "U4 (2026-12-20): LSRR is approved for Mode B observation only; no Mode C exception"}


class RunRecordError(ValueError):
    pass


def identity(*, mode: str, strategy_ref: str, strategy_folder: Path, paper_folder: Path) -> dict:
    if mode not in ("A", "B", "C"):
        raise RunRecordError("mode must be A, B or C")
    base = S.load_baselines(Path(strategy_folder))
    if strategy_ref not in base:
        raise RunRecordError(f"{strategy_ref} is not a locked baseline")
    sid = strategy_ref.split("@")[0]
    paper = {}
    for ident, ver in PAPER_FILES:
        r = T.load(Path(paper_folder), ident, ver)
        paper[ident] = {"ref": r["ref"], "sha256": r["sha256"]}
    ex = None
    if mode in ("A", "C"):
        if mode == "C" and sid in NO_MODE_C:
            raise RunRecordError(f"Mode C refused for {strategy_ref}: {NO_MODE_C[sid]}")
        need = base[strategy_ref]["doc"].get("requires_execution")
        if need not in base or not S.has_depth_model(base[need]["doc"]):
            raise RunRecordError(f"{strategy_ref}: Mode C needs a depth-aware quote execution spec (execution@5+), "
                                 f"got {need!r}")
        pol = base[need]["doc"]["protective_stop_policy"]
        if pol != paper["paper_protection"]["ref"]:
            raise RunRecordError(f"{need} names {pol}, loaded {paper['paper_protection']['ref']}")
        ex = {"ref": need, "sha256": base[need]["sha256"]}
    return {"mode": mode, "strategy": {"ref": strategy_ref, "sha256": base[strategy_ref]["sha256"]},
            "execution": ex if ex else "none (Mode B: no fills)",
            "label": {"A": "SYNTHETIC / RECORDED REPLAY (paper fills, nothing live)", "B": "LIVE OBSERVATION",
                      "C": "PAPER (simulated)"}[mode],
            "protective_stop_policy": paper["paper_protection"],
            "paper_thresholds": paper["paper_thresholds"], "paper_subscriptions": paper["paper_subscriptions"],
            "paper_safety": paper["paper_safety"]}
