"""Join window samples with transcript spend and estimate the exchange rate.

The question: *how many percentage points of my 5-hour window does $1 of API-equivalent usage
cost?* (and its inverse, how much API-equivalent usage fits in one full window).

Method, chosen so every number has an honest error bound:

1. Samples of one window that share a ``resets_at`` belong to one **window instance**. Within an
   instance the reading only grows, so consecutive samples give **intervals**
   ``(t0, t1]`` with a delta in percentage points (pp).
2. Every transcript request whose timestamp falls in an interval is charged to it, priced at
   API list prices (``pricing.py``).
3. An interval where the window moved by more than its quantisation but no local request was
   made is **untracked**: the usage came from somewhere this machine cannot see (claude.ai,
   another computer, a different config dir). Untracked and decreasing intervals are excluded.
4. Consecutive clean intervals form a **run**. Its delta telescopes to ``last - first``, so its
   error is one reading's resolution (+/-1 pp for headless samples) however many samples it
   holds. The estimate is ``sum(delta) / sum(usd)`` over runs, and the bounds move every run's
   delta by its resolution in each direction.
5. Per-group rates (by model, entrypoint or session) use only spend that one group dominates
   (>= 90 % of the dollars): whole runs when the run is pure, otherwise single pure intervals.
   Mixed spend is never split by assumption.
"""

from __future__ import annotations

import bisect
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Callable

from .ledger import Sample
from .pricing import PriceBook, model_key
from .usage import Spend

PURITY = 0.9
MIN_USD = 0.01  # below this an interval counts as "no local spend"


@dataclass
class Interval:
    window: str
    resets_at: int
    t0: float
    t1: float
    p0: float
    p1: float
    resolution: float
    usd: float = 0.0
    tokens: int = 0
    requests: int = 0
    groups: dict[str, float] = field(default_factory=dict)
    flag: str | None = None  # "untracked" | "decrease"

    @property
    def delta(self) -> float:
        return self.p1 - self.p0


@dataclass
class Run:
    intervals: list[Interval]

    @property
    def delta(self) -> float:
        return self.intervals[-1].p1 - self.intervals[0].p0

    @property
    def resolution(self) -> float:
        return max(self.intervals[0].resolution, self.intervals[-1].resolution)

    @property
    def usd(self) -> float:
        return sum(i.usd for i in self.intervals)

    @property
    def tokens(self) -> int:
        return sum(i.tokens for i in self.intervals)

    def groups(self) -> dict[str, float]:
        out: dict[str, float] = defaultdict(float)
        for i in self.intervals:
            for g, v in i.groups.items():
                out[g] += v
        return dict(out)


@dataclass
class Estimate:
    """Percentage points of the window per API-equivalent dollar, with bounds."""

    delta: float  # pp observed
    slack: float  # +/- pp from quantisation, summed over pieces
    usd: float
    tokens: int
    pieces: int  # runs or intervals that contributed

    @property
    def pp_per_usd(self) -> float | None:
        return self.delta / self.usd if self.usd > 0 else None

    @property
    def pp_per_usd_low(self) -> float | None:
        return max(0.0, self.delta - self.slack) / self.usd if self.usd > 0 else None

    @property
    def pp_per_usd_high(self) -> float | None:
        return (self.delta + self.slack) / self.usd if self.usd > 0 else None

    @property
    def window_usd(self) -> float | None:
        """API-equivalent dollars that fill 100 % of the window."""
        r = self.pp_per_usd
        return 100 / r if r else None

    @property
    def window_usd_range(self) -> tuple[float | None, float | None]:
        hi, lo = self.pp_per_usd_high, self.pp_per_usd_low
        return (100 / hi if hi else None, 100 / lo if lo else None)

    @property
    def tokens_per_pp(self) -> float | None:
        return self.tokens / self.delta if self.delta > 0 else None

    @property
    def relative_error(self) -> float | None:
        return self.slack / self.delta if self.delta > 0 else None

    def to_json(self) -> dict[str, object]:
        lo, hi = self.window_usd_range
        return {"delta_pp": round(self.delta, 4), "slack_pp": round(self.slack, 4),
                "usd": round(self.usd, 4), "tokens": self.tokens, "pieces": self.pieces,
                "pp_per_usd": _r(self.pp_per_usd), "pp_per_usd_low": _r(self.pp_per_usd_low),
                "pp_per_usd_high": _r(self.pp_per_usd_high), "window_usd": _r(self.window_usd),
                "window_usd_low": _r(lo), "window_usd_high": _r(hi),
                "tokens_per_pp": _r(self.tokens_per_pp)}


def _r(x: float | None) -> float | None:
    return round(x, 4) if x is not None else None


@dataclass
class Report:
    window: str
    samples: int
    instances: int
    intervals: list[Interval]
    runs: list[Run]
    overall: Estimate
    by_group: dict[str, Estimate]
    group_by: str | None
    unpriced: set[str]

    @property
    def untracked(self) -> list[Interval]:
        return [i for i in self.intervals if i.flag == "untracked"]


GROUPERS: dict[str, Callable[[Spend], str]] = {
    "model": lambda s: model_key(s.model) or (s.model or "unknown"),
    "entrypoint": lambda s: s.entrypoint or "unknown",
    "session": lambda s: s.session_id[:8],
}


def instances(samples: list[Sample], window: str) -> dict[int, list[tuple[float, float, float]]]:
    """resets_at (rounded to the minute) -> [(ts, pct, resolution)] sorted by time."""
    out: dict[int, list[tuple[float, float, float]]] = defaultdict(list)
    for s in samples:
        r = s.windows.get(window)
        if r is None or r.resets_at is None:
            continue
        out[round(r.resets_at / 60) * 60].append((s.ts, r.pct, r.resolution))
    for v in out.values():
        v.sort()
    return dict(out)


def build_intervals(samples: list[Sample], spends: list[Spend], window: str,
                    prices: PriceBook, group_by: str | None) -> tuple[list[Interval], int]:
    times = [s.ts for s in spends]
    grouper = GROUPERS.get(group_by) if group_by else None
    insts = instances(samples, window)
    out: list[Interval] = []
    for resets_at, pts in sorted(insts.items()):
        for (t0, p0, r0), (t1, p1, r1) in zip(pts, pts[1:]):
            if t1 <= t0:
                continue
            iv = Interval(window, resets_at, t0, t1, p0, p1, max(r0, r1))
            lo, hi = bisect.bisect_right(times, t0), bisect.bisect_right(times, t1)
            groups: dict[str, float] = defaultdict(float)
            for sp in spends[lo:hi]:
                usd = prices.rates(sp.model, sp.usage.prompt).cost(sp.usage)
                iv.usd += usd
                iv.tokens += sp.usage.total
                iv.requests += 1
                if grouper:
                    groups[grouper(sp)] += usd
            iv.groups = dict(groups)
            if iv.delta < -iv.resolution:
                iv.flag = "decrease"
            elif iv.delta > iv.resolution and iv.usd < MIN_USD:
                iv.flag = "untracked"
            out.append(iv)
    return out, len(insts)


def build_runs(intervals: list[Interval]) -> list[Run]:
    runs: list[Run] = []
    current: list[Interval] = []
    for iv in intervals:
        joins = (current and iv.flag is None and current[-1].resets_at == iv.resets_at
                 and current[-1].t1 == iv.t0)
        if joins:
            current.append(iv)
            continue
        if current:
            runs.append(Run(current))
        current = [iv] if iv.flag is None else []
    if current:
        runs.append(Run(current))
    return runs


def _dominant(groups: dict[str, float]) -> str | None:
    total = sum(groups.values())
    if total < MIN_USD:
        return None
    name, usd = max(groups.items(), key=lambda kv: kv[1])
    return name if usd / total >= PURITY else None


def stretches(run: Run) -> list[tuple[str, float, float, float, int]]:
    """Maximal stretches of a run that one group dominates: (group, delta, slack, usd, tokens).

    An interval is labelled with its dominant group, as *idle* when it has no priced spend, or
    as *mixed*. A stretch runs from the first to the last interval of one group and may contain
    idle intervals; a mixed interval or another group's interval ends it. Because a stretch is
    contiguous its delta telescopes, so its error is one reading's resolution, as for a run.
    """
    out: list[tuple[str, float, float, float, int]] = []
    group: str | None = None
    members: list[Interval] = []
    last_owned = -1  # index into members of the last interval the group dominated

    def close() -> None:
        if group is not None and last_owned >= 0:
            span = members[:last_owned + 1]
            out.append((group, span[-1].p1 - span[0].p0,
                        max(span[0].resolution, span[-1].resolution),
                        sum(i.usd for i in span), sum(i.tokens for i in span)))

    for iv in run.intervals:
        idle = iv.usd < MIN_USD
        g = None if idle else _dominant(iv.groups)
        if idle:
            if group is not None:
                members.append(iv)
            continue
        if g is not None and g == group:
            members.append(iv)
            last_owned = len(members) - 1
            continue
        close()
        group, members, last_owned = (g, [iv], 0) if g is not None else (None, [], -1)
    close()
    return out


def analyze(samples: list[Sample], spends: list[Spend], window: str = "five_hour",
            prices: PriceBook | None = None, group_by: str | None = None) -> Report:
    prices = prices or PriceBook()
    intervals, n_inst = build_intervals(samples, spends, window, prices, group_by)
    runs = build_runs(intervals)
    priced = [r for r in runs if r.usd >= MIN_USD]
    overall = Estimate(sum(r.delta for r in priced), sum(r.resolution for r in priced),
                       sum(r.usd for r in priced), sum(r.tokens for r in priced), len(priced))
    by_group: dict[str, Estimate] = {}
    if group_by:
        acc: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0, 0.0, 0.0, 0.0])
        for run in priced:
            for name, d, slack, usd, tok in stretches(run):
                a = acc[name]
                a[0] += d
                a[1] += slack
                a[2] += usd
                a[3] += tok
                a[4] += 1
        by_group = {k: Estimate(v[0], v[1], v[2], int(v[3]), int(v[4])) for k, v in acc.items()}
    return Report(window, sum(len(v) for v in instances(samples, window).values()), n_inst,
                  intervals, runs, overall, by_group, group_by, set(prices.unpriced))


# --------------------------------------------------------------------------- live status

@dataclass
class Pace:
    window: str
    pct: float
    resets_at: int | None
    sampled_at: float
    pp_per_hour: float | None  # over the recent part of the current instance
    eta: float | None  # epoch seconds when 100 % is reached at that pace, if before reset


def pace(samples: list[Sample], window: str, now: float, lookback: float = 3600.0,
         min_span: float = 600.0) -> Pace | None:
    have = [s for s in samples if window in s.windows]
    if not have:
        return None
    last = have[-1]
    r = last.windows[window]
    rate: float | None = None
    eta: float | None = None
    if r.resets_at is not None:
        same = [s for s in have if s.windows[window].resets_at == r.resets_at
                and s.ts >= last.ts - lookback]
        if len(same) >= 2 and last.ts - same[0].ts >= min_span:
            rate = (r.pct - same[0].windows[window].pct) / ((last.ts - same[0].ts) / 3600)
            if rate > 0:
                t = last.ts + (100 - r.pct) / rate * 3600
                if t < r.resets_at:
                    eta = t
    return Pace(window, r.pct, r.resets_at, last.ts, rate, eta)
