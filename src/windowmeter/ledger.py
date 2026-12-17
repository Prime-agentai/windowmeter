"""Usage-window samples: parse them from Claude Code output and keep them in a JSONL ledger.

Claude Code reports how much of your plan's rolling windows you have used in two places, and
neither is written to the session transcript, so they have to be captured as they happen:

* headless runs (``claude -p --output-format stream-json --verbose``) emit one
  ``rate_limit_event`` per run, with ``unifiedWindows.<window>.utilization`` as a fraction
  (0.12 = 12 %, observed resolution 0.01) and ``resetsAt`` in epoch seconds;
* the interactive status line receives ``rate_limits.<window>.used_percentage`` (0-100) and
  ``resets_at`` on stdin every time it refreshes.

A :class:`Sample` is one such reading. The ledger is append-only JSONL, one sample per line,
written with a single ``O_APPEND`` write so concurrent writers never interleave lines.
"""

from __future__ import annotations

import json
import math
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

JSON = dict[str, Any]

WINDOWS = ("five_hour", "seven_day", "spend_limit")
LEDGER_VERSION = 1


@dataclass(frozen=True)
class Reading:
    """One window's state in one sample."""

    pct: float  # 0-100
    resets_at: int | None  # epoch seconds
    status: str | None = None
    resolution: float = 1.0  # +/- quantisation of pct, in percentage points


@dataclass(frozen=True)
class Sample:
    ts: float  # epoch seconds, when we saw it
    source: str  # "stream" | "statusline" | "probe"
    session_id: str | None
    windows: dict[str, Reading] = field(default_factory=dict)
    using_overage: bool | None = None

    def to_json(self) -> JSON:
        return {
            "v": LEDGER_VERSION,
            "ts": round(self.ts, 3),
            "source": self.source,
            "session_id": self.session_id,
            "windows": {
                name: {"pct": r.pct, "resets_at": r.resets_at, "status": r.status,
                       "resolution": r.resolution}
                for name, r in self.windows.items()
            },
            "using_overage": self.using_overage,
        }

    @classmethod
    def from_json(cls, raw: JSON) -> Sample | None:
        try:
            windows: dict[str, Reading] = {}
            raw_windows = raw.get("windows") or {}
            if not isinstance(raw_windows, dict):
                return None
            for name, w in raw_windows.items():
                if not isinstance(w, dict):
                    continue
                pct = _pct(w.get("pct"))
                if pct is None:
                    continue
                resolution = _num(w.get("resolution"))
                windows[str(name)] = Reading(
                    pct,
                    _epoch(w.get("resets_at")),
                    w.get("status") if isinstance(w.get("status"), str) else None,
                    resolution if resolution is not None and resolution > 0 else 1.0,
                )
            sid = raw.get("session_id")
            overage = raw.get("using_overage")
            ts = _num(raw.get("ts"))
            if ts is None:
                return None
            return cls(ts, str(raw.get("source", "?")),
                       sid if isinstance(sid, str) else None, windows,
                       overage if isinstance(overage, bool) else None)
        except (KeyError, TypeError, ValueError, OverflowError):
            return None


def _num(value: object) -> float | None:
    """A finite JSON number, else None. ``Infinity``/``NaN`` parse as floats and would otherwise
    reach ``int()`` (OverflowError) or be written to the ledger as invalid JSON."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        n = float(value)
    except OverflowError:  # an integer too large for a float
        return None
    return n if math.isfinite(n) else None


def _pct(value: object) -> float | None:
    """A utilization in percent: finite and not negative (overage can legitimately exceed 100)."""
    n = _num(value)
    return n if n is not None and n >= 0 else None


def _fraction_to_pct(value: object) -> float | None:
    """Stream-json reports utilization as a fraction (0.43); the ledger stores percent."""
    frac = _pct(value)
    if frac is None:
        return None
    pct = round(frac * 100, 4)
    return pct if math.isfinite(pct) else None


_MAX_EPOCH = 32_503_680_000  # year 3000; anything beyond is a bad reading, not a reset time


def _epoch(value: object) -> int | None:
    n = _num(value)
    return int(n) if n is not None and 0 <= n <= _MAX_EPOCH else None


def from_stream_event(event: JSON, ts: float | None = None, source: str = "stream",
                      session_id: str | None = None) -> Sample | None:
    """Parse a stream-json ``rate_limit_event``. Returns None for anything else."""
    if event.get("type") != "rate_limit_event":
        return None
    info = event.get("rate_limit_info")
    if not isinstance(info, dict):
        return None
    windows: dict[str, Reading] = {}
    unified = info.get("unifiedWindows")
    if isinstance(unified, dict):
        for name, w in unified.items():
            if not isinstance(w, dict):
                continue
            pct = _fraction_to_pct(w.get("utilization"))
            if pct is None:
                continue
            windows[str(name)] = Reading(pct, _epoch(w.get("resetsAt")),
                                         w.get("status") if isinstance(w.get("status"), str) else None)
    elif isinstance(info.get("rateLimitType"), str):
        pct = _fraction_to_pct(info.get("utilization"))
        if pct is not None:
            windows[info["rateLimitType"]] = Reading(
                pct, _epoch(info.get("resetsAt")),
                info.get("status") if isinstance(info.get("status"), str) else None)
    if not windows:
        return None
    sid = event.get("session_id")
    overage = info.get("isUsingOverage")
    return Sample(time.time() if ts is None else ts, source,
                  sid if isinstance(sid, str) else session_id, windows,
                  overage if isinstance(overage, bool) else None)


def from_statusline(payload: JSON, ts: float | None = None) -> Sample | None:
    """Parse the JSON Claude Code passes to a status line command."""
    limits = payload.get("rate_limits")
    if not isinstance(limits, dict):
        return None
    windows: dict[str, Reading] = {}
    for name in WINDOWS:
        w = limits.get(name)
        if not isinstance(w, dict):
            continue
        pct = _pct(w.get("used_percentage"))
        if pct is None:
            continue
        # A whole-number reading only tells us the value to within a point; a decimal one to 0.1.
        resolution = 1.0 if float(pct).is_integer() else 0.1
        windows[name] = Reading(pct, _epoch(w.get("resets_at")), None, resolution)
    if not windows:
        return None
    sid = payload.get("session_id")
    return Sample(time.time() if ts is None else ts, "statusline",
                  sid if isinstance(sid, str) else None, windows)


# --------------------------------------------------------------------------- storage

def home() -> Path:
    override = os.environ.get("WINDOWMETER_HOME")
    return Path(override).expanduser() if override else Path.home() / ".windowmeter"


def ledger_path(override: str | None = None) -> Path:
    if override:
        return Path(override).expanduser()
    env = os.environ.get("WINDOWMETER_LEDGER")
    return Path(env).expanduser() if env else home() / "samples.jsonl"


def append(sample: Sample, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    line = (json.dumps(sample.to_json(), separators=(",", ":")) + "\n").encode()
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(fd, line)
    finally:
        os.close(fd)


def load(path: Path, since: float | None = None) -> list[Sample]:
    """All samples in the ledger, oldest first. Malformed lines are skipped."""
    if not path.is_file():
        return []
    out: list[Sample] = []
    with path.open(encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                raw = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(raw, dict):
                continue
            s = Sample.from_json(raw)
            if s is not None and (since is None or s.ts >= since):
                out.append(s)
    out.sort(key=lambda s: s.ts)
    return out


def should_record(sample: Sample, state_file: Path, min_interval: float = 60.0) -> bool:
    """Throttle for the status line, which refreshes many times a minute.

    Record when any window's reading changed, or when ``min_interval`` seconds have passed
    since the last recorded sample for this session. The state file is a tiny JSON map and
    a lost race only costs one duplicate sample.
    """
    key = json.dumps({n: [r.pct, r.resets_at] for n, r in sorted(sample.windows.items())})
    sid = sample.session_id or "-"
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            state = {}
    except (OSError, json.JSONDecodeError):
        state = {}
    prev = state.get(sid)
    if isinstance(prev, list) and len(prev) == 2 and prev[1] == key \
            and isinstance(prev[0], (int, float)) and sample.ts - prev[0] < min_interval:
        return False
    state[sid] = [sample.ts, key]
    # Keep the map small: drop sessions not seen for a day.
    state = {k: v for k, v in state.items()
             if isinstance(v, list) and v and isinstance(v[0], (int, float)) and sample.ts - v[0] < 86400}
    try:
        state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp = state_file.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(state), encoding="utf-8")
        os.replace(tmp, state_file)
    except OSError:
        pass
    return True
