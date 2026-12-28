"""Read-only bridge from the UI API to the existing `python -m nse_trader` CLI.

Design rules:
- The CLI is run as a separate subprocess with a timeout, bounded output and a
  cap on concurrent processes. The API never imports trading code, so an API
  or frontend failure cannot disturb any engine process, and every number
  shown comes from Python, unchanged.
- Only an explicit allowlist of read-only command shapes can run: each command
  has its own allowed actions and flags, and every flag value must match a
  strict pattern. Values can never start with "-", so user input cannot add
  arguments. `--replay` must point inside the project's `data/` folder.
- Commands that download, write datasets or would touch orders are not
  reachable. There is no shell; arguments are passed as a list.
- Errors and timeouts become a CLI-shaped error envelope. stderr is discarded
  and the token value is redacted from anything returned.
- Each result keeps the CLI's JSON envelope and gets a data label:
  LIVE, HISTORICAL REPLAY, SYNTHETIC, MOCK (tests only) or SYSTEM.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

ROOT = Path(os.environ.get("TRADER_ROOT") or Path(__file__).resolve().parents[3])

LIVE, REPLAY, SYNTHETIC, MOCK, SYSTEM = "LIVE", "HISTORICAL REPLAY", "SYNTHETIC", "MOCK", "SYSTEM"
SYMBOL_RE = re.compile(r"^[A-Z0-9][A-Z0-9&\-]{0,19}$")
INDEX_KEYS = ("NSE_INDEX|Nifty 50", "NSE_INDEX|Nifty Bank", "NSE_INDEX|Nifty 500")

MAX_OUTPUT_BYTES = 16 * 1024 * 1024   # a full 501-stock CLI answer is far below this
MAX_CONCURRENT = 4                    # CLI subprocesses at once
DEFAULT_TIMEOUT = 45.0
MAX_TIMEOUT = 120.0

_DATE = r"\d{4}-\d{2}-\d{2}"
_VALUE = {
    "--days": re.compile(r"^(?:[1-9]|[12]\d|3[01])$"),
    "--date": re.compile(rf"^{_DATE}$"),
    "--symbols": re.compile(r"^[A-Z0-9][A-Z0-9&\-]{0,19}(?:,[A-Z0-9][A-Z0-9&\-]{0,19}){0,9}$"),
    "--keys": re.compile(r"^NSE_(?:EQ|INDEX)\|[A-Za-z0-9 &\-]{1,40}(?:,NSE_(?:EQ|INDEX)\|[A-Za-z0-9 &\-]{1,40}){0,9}$"),
    "--interval": re.compile(r"^(?:[1-9]|[1-9]\d|[12]\d\d|300)$"),
    "--last": re.compile(r"^\d{1,3}$"),
    "--from": re.compile(rf"^{_DATE}$"),
    "--to": re.compile(rf"^{_DATE}$"),
    "--now": re.compile(rf"^{_DATE} (?:[01]\d|2[0-3]):[0-5]\d$"),
    "--replay": None,  # checked as a path, see _check_replay
    "--run": re.compile(r"^[a-z0-9][a-z0-9_\-]{0,63}$"),   # a saved backtest run / study id
}
BOOL_FLAGS = frozenset({"--series"})   # flags without a value
_MARKET_FLAGS = {"--symbols", "--keys", "--replay", "--now"}

# command -> (allowed actions or None, allowed flags)
ALLOWED: dict[str, tuple[frozenset | None, frozenset]] = {
    "status": (None, frozenset({"--now"})),
    "clock": (None, frozenset({"--now"})),
    "md-health": (None, frozenset({"--now"})),
    "calendar": (frozenset({"show"}), frozenset({"--days", "--date", "--now"})),
    "universe": (frozenset({"show"}), frozenset({"--symbols", "--now"})),
    "history": (frozenset({"show"}), frozenset({"--symbols", "--replay", "--now"})),
    "reference": (frozenset({"permissions", "sources"}), frozenset({"--now"})),
    "readiness": (None, frozenset({"--now"})),
    "qualify": (frozenset({"show"}), frozenset({"--now"})),   # the saved pilot report only; never run
    "acquire": (frozenset({"status"}), frozenset()),          # dataset progress only; never plan/init/run/verify
    "mis": (frozenset({"show"}), frozenset()),                # MIS file freshness only; never refresh
    "feed": (frozenset({"status"}), frozenset()),             # live feed snapshot only; never run (P3)
    "portfolio": (frozenset({"show"}), frozenset()),          # virtual books, read-only
    "risk": (frozenset({"show"}), frozenset()),               # risk limits / kill switch / usage, read-only
    "simulator": (frozenset({"show"}), frozenset()),          # saved simulator runs, read-only (never runs one)
    "backtest": (frozenset({"show", "experiments"}), frozenset({"--run"})),  # saved runs / studies, read-only
    "quote": (None, frozenset(_MARKET_FLAGS)),
    "candles": (None, frozenset(_MARKET_FLAGS | {"--interval", "--last", "--from", "--to"})),
    "indicators": (None, frozenset(_MARKET_FLAGS | {"--series"})),
}
ALLOWED_FLAGS = frozenset(_VALUE) | BOOL_FLAGS


class BridgeError(ValueError):
    pass


@dataclass
class Result:
    label: str
    exit_code: int
    envelope: dict
    elapsed_ms: int
    cached: bool = False

    def to_dict(self) -> dict:
        return {"label": self.label, "exit_code": self.exit_code, "elapsed_ms": self.elapsed_ms,
                "cached": self.cached, **self.envelope}


def _check_replay(value: str, root: Path) -> None:
    try:
        target = Path(value).resolve()
        target.relative_to((root / "data").resolve())
    except (ValueError, OSError):
        raise BridgeError("--replay must be a dataset folder inside the project's data/ folder") from None


def validate(args: list[str], root: Path | None = None) -> None:
    if not isinstance(args, list) or not args or not all(isinstance(a, str) for a in args):
        raise BridgeError("command not allowed")
    if any(("\x00" in a or "\n" in a or "\r" in a) for a in args):
        raise BridgeError("control characters are not allowed")
    if args[0] not in ALLOWED:
        raise BridgeError(f"command not allowed: {args[0][:40]}")
    actions, flags = ALLOWED[args[0]]
    rest = args[1:]
    if actions is not None:
        if not rest or rest[0] not in actions:
            raise BridgeError(f"{args[0]}: action not allowed")
        rest = rest[1:]
    seen = set()
    i = 0
    while i < len(rest):
        flag = rest[i]
        if flag not in flags or flag in seen:
            raise BridgeError(f"flag not allowed: {flag[:40]}")
        if flag in BOOL_FLAGS:
            seen.add(flag)
            i += 1
            continue
        if i + 1 >= len(rest):
            raise BridgeError(f"flag needs a value: {flag}")
        value = rest[i + 1]
        if value.startswith("-"):
            raise BridgeError(f"invalid value for {flag}")
        pattern = _VALUE[flag]
        if pattern is None:
            _check_replay(value, root or ROOT)
        elif not pattern.match(value):
            raise BridgeError(f"invalid value for {flag}")
        seen.add(flag)
        i += 2


def label_for(envelope: dict, replay: bool) -> str:
    data = envelope.get("data") or {}
    provider = str(data.get("provider") or "")
    warnings = " ".join(str(w) for w in envelope.get("warnings") or [])
    if "SYNTHETIC" in warnings or provider == "replay:synthetic":
        return SYNTHETIC
    if replay or provider.startswith("replay"):
        return REPLAY
    return LIVE


class OutputTooLarge(Exception):
    pass


def default_runner(args: list[str], timeout: float) -> tuple[int, str, str]:
    """Run the CLI without a shell; stdout bounded, stderr discarded, killed on timeout."""
    env = dict(os.environ, NSE_TRADER_ROOT=str(ROOT), PYTHONIOENCODING="utf-8")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen([sys.executable, "-m", "nse_trader", *args], cwd=str(ROOT), env=env,
                            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            shell=False, creationflags=flags)
    chunks: list[bytes] = []
    state = {"size": 0, "too_large": False}

    def reader():
        while True:
            block = proc.stdout.read(65536)
            if not block:
                return
            state["size"] += len(block)
            if state["size"] > MAX_OUTPUT_BYTES:
                state["too_large"] = True
                proc.kill()
                return
            chunks.append(block)

    t = threading.Thread(target=reader, daemon=True)
    t.start()
    try:
        proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        t.join(1)
        raise
    t.join(5)
    proc.stdout.close()
    if state["too_large"]:
        raise OutputTooLarge()
    return proc.returncode, b"".join(chunks).decode("utf-8", errors="replace"), ""


def _secrets() -> list[str]:
    out = []
    for name in ("UPSTOX_ACCESS_TOKEN",):
        v = os.environ.get(name, "").strip()
        if len(v) >= 8:
            out.append(v)
    return out


def redact(obj, secrets: list[str]):
    """Replace any secret value found in strings (defence in depth; the CLI never prints it)."""
    if not secrets:
        return obj
    if isinstance(obj, str):
        for s in secrets:
            if s in obj:
                obj = obj.replace(s, "[redacted]")
        return obj
    if isinstance(obj, list):
        return [redact(x, secrets) for x in obj]
    if isinstance(obj, dict):
        return {k: redact(v, secrets) for k, v in obj.items()}
    return obj


def _error(command: str, message: str) -> dict:
    return {"ok": False, "command": command, "data": {}, "warnings": [], "errors": [message]}


class Bridge:
    def __init__(self, runner: Callable[[list[str], float], tuple[int, str, str]] = default_runner,
                 mock: bool = False, root: Path | None = None, max_concurrent: int = MAX_CONCURRENT):
        self.runner = runner
        self.mock = mock
        self.root = Path(root or ROOT)
        self._cache: dict[tuple, tuple[float, Result]] = {}
        self._lock = threading.Lock()
        self._slots = threading.BoundedSemaphore(max_concurrent)

    def run(self, args: list[str], *, market_data: bool = False, ttl: float = 0.0,
            timeout: float = DEFAULT_TIMEOUT) -> Result:
        validate(args, self.root)
        timeout = max(1.0, min(float(timeout), MAX_TIMEOUT))
        key = tuple(args)
        now = time.monotonic()
        if ttl > 0:
            with self._lock:
                hit = self._cache.get(key)
            if hit and now - hit[0] < ttl:
                r = hit[1]
                return Result(r.label, r.exit_code, r.envelope, r.elapsed_ms, cached=True)
        t0 = time.monotonic()
        if not self._slots.acquire(timeout=timeout):
            code, envelope = 2, _error(args[0], "busy: too many engine commands running; try again")
        else:
            try:
                code, out, _err = self.runner(args, timeout)
                envelope = json.loads(out)
                if not isinstance(envelope, dict) or "ok" not in envelope:
                    raise ValueError("not a CLI envelope")
                if not isinstance(code, int):
                    code = 2
            except subprocess.TimeoutExpired:
                code, envelope = 2, _error(args[0], f"timed out after {timeout:.0f} s")
            except OutputTooLarge:
                code, envelope = 2, _error(args[0], "CLI output too large")
            except (ValueError, OSError) as e:
                code, envelope = 2, _error(args[0], f"CLI output unreadable: {type(e).__name__}")
            finally:
                self._slots.release()
        envelope = redact(envelope, _secrets())
        elapsed = int((time.monotonic() - t0) * 1000)
        if self.mock:
            label = MOCK
        elif market_data:
            label = label_for(envelope, "--replay" in args)
        else:
            label = SYSTEM
        result = Result(label, code, envelope, elapsed)
        if ttl > 0 and code != 2:
            with self._lock:
                self._cache[key] = (now, result)
        return result


def check_symbol(symbol: str) -> str:
    s = (symbol or "").strip().upper()
    if not SYMBOL_RE.match(s):
        raise BridgeError("invalid symbol")
    return s
