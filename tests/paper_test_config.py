"""TEST-ONLY paper configuration folders. paper_safety@3+ has no open values, so the real locked files are usable
as they are; make_folder copies them into a temporary folder and can apply TEST-ONLY overrides (relocked there,
status TEST_ONLY_NOT_APPROVED). Nothing here is written to config/."""
import json
import shutil
from pathlib import Path

from nse_trader.live import thresholds as T

REAL_PAPER = Path(__file__).resolve().parent.parent / "config" / "paper"


def make_folder(dest: Path, values: dict | None = None, *, version: int = 4) -> Path:
    """dest/paper: the real files, plus paper_safety@<version> with `values` ({path tuple: value}) overridden."""
    out = Path(dest) / "paper"
    out.mkdir(parents=True, exist_ok=True)
    for p in REAL_PAPER.glob("*.v*.json"):
        shutil.copy(p, out / p.name)
    shutil.copy(REAL_PAPER / T.LOCK_NAME, out / T.LOCK_NAME)
    if not values:
        return out
    doc = json.loads((REAL_PAPER / f"paper_safety.v{version}.json").read_text(encoding="utf-8"))
    for path, v in values.items():
        x = doc
        for k in path[:-1]:
            x = x[k]
        x[path[-1]] = v
    doc["status"] = "TEST_ONLY_NOT_APPROVED"
    (out / f"paper_safety.v{version}.json").write_text(json.dumps(doc, indent=2), encoding="utf-8")
    lock = json.loads((REAL_PAPER / T.LOCK_NAME).read_text(encoding="utf-8"))
    lock["files"][f"paper_safety@{version}"] = T.spec_hash(doc)
    lock["_note"] = "TEST-ONLY lock (temporary folder)"
    (out / T.LOCK_NAME).write_text(json.dumps(lock, indent=2), encoding="utf-8")
    return out
