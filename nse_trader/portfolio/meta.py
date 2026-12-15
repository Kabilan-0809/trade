"""Run / book metadata: what a result was produced with (specs, hashes, cost model,
applied cost schedule, scenarios, assumption labels, software version)."""

from __future__ import annotations

from datetime import datetime

from .. import __version__


def run_metadata(baselines: dict, refs: dict[str, str], *, mode: str, created_at: datetime,
                 slippage_scenario: str | None, circuit_scenario: str | None) -> dict:
    """refs: {'common': 'common@3', 'portfolio': ..., 'execution': ..., '<strategy>': ...}."""
    for k in ("common", "portfolio", "execution"):
        if k not in refs:
            raise ValueError(f"run metadata needs a {k} reference")
    ex = baselines[refs["execution"]]["doc"]
    common = baselines[refs["common"]]["doc"]
    labels = []
    if mode == "historical":
        if common["historical_eligibility_policy"] != "fail_closed":
            labels.append(common.get("tradability_assumption_label", "UNVERIFIED HISTORICAL TRADABILITY ASSUMPTION"))
        if circuit_scenario == "exploratory":
            labels.append(common.get("circuit_assumption_label", "UNVERIFIED CIRCUIT-LIMIT ASSUMPTION"))
    if mode == "synthetic":
        labels.append("SYNTHETIC: not market data, not evidence of anything")
    schedule = ex.get("cost_schedule") or [ex.get("costs")]
    if not all(e.get("verified") for e in schedule):
        labels.append("transaction costs UNVERIFIED")
    if not ex.get("tick_size", {}).get("verified"):
        labels.append("tick size UNVERIFIED")
    if ex.get("slippage_verified") is False:
        labels.append("slippage scenarios PROVISIONAL and UNVERIFIED")
    return {"software_version": __version__, "created_at": created_at.isoformat(timespec="seconds"),
            "mode": mode,
            "specs": {k: {"ref": r, "sha256": baselines[r]["sha256"]} for k, r in sorted(refs.items())},
            "cost_model": {"ref": refs["execution"], "sha256": baselines[refs["execution"]]["sha256"],
                           "schedule": schedule,
                           "sensitivity_multipliers": ex.get("cost_sensitivity_multipliers", [1.0])},
            "slippage_scenario": slippage_scenario, "circuit_scenario": circuit_scenario, "labels": labels}
