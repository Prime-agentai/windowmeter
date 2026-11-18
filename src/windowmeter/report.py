"""Plain-text rendering for the CLI. JSON output lives next to the data classes."""

from __future__ import annotations

import time
from datetime import datetime

from .attribute import Estimate, Pace, Report

LABELS = {"five_hour": "5-hour", "seven_day": "7-day", "spend_limit": "spend limit"}


def dur(seconds: float) -> str:
    s = int(abs(seconds))
    if s < 60:
        return f"{s}s"
    m = s // 60
    if m < 60:
        return f"{m}m"
    h, m = divmod(m, 60)
    if h < 48:
        return f"{h}h{m:02d}m"
    d, h = divmod(h, 24)
    return f"{d}d{h}h"


def clock(epoch: float, now: float | None = None) -> str:
    t = datetime.fromtimestamp(epoch)
    n = datetime.fromtimestamp(now if now is not None else time.time())
    return t.strftime("%H:%M") if t.date() == n.date() else t.strftime("%a %H:%M")


def money(x: float | None) -> str:
    if x is None:
        return "n/a"
    return f"${x:,.2f}" if x < 100 else f"${x:,.0f}"


def window_range(e: Estimate) -> str:
    lo, hi = e.window_usd_range
    if lo is None:
        return "n/a"
    upper = "unbounded" if hi is None else money(hi)
    return f"{money(lo)} – {upper}"


def pace_lines(p: Pace, now: float, est: Estimate | None) -> list[str]:
    label = LABELS.get(p.window, p.window)
    head = f"{label:>11}: {p.pct:5.1f}% used"
    bits = [f"sampled {dur(now - p.sampled_at)} ago"]
    if p.resets_at is not None:
        if p.resets_at > now:
            bits.append(f"resets {clock(p.resets_at, now)} (in {dur(p.resets_at - now)})")
        else:
            bits.append("window has reset since this sample")
    lines = [f"{head}   " + ", ".join(bits)]
    if p.pp_per_hour is not None:
        line = f"{'':>13}pace {p.pp_per_hour:.1f} pp/hour"
        if p.eta is not None:
            line += f" -> limit at {clock(p.eta, now)}, {dur((p.resets_at or p.eta) - p.eta)} before reset"
        elif p.pp_per_hour > 0:
            line += " -> no limit hit before reset at this pace"
        lines.append(line)
    if est is not None and est.window_usd is not None and p.resets_at and p.resets_at > now:
        left = (100 - p.pct) / 100 * est.window_usd
        lines.append(f"{'':>13}about {money(left)} of API-equivalent usage left "
                     f"(a full window is about {money(est.window_usd)}, range {window_range(est)})")
    return lines


def estimate_line(name: str, e: Estimate, width: int = 14) -> str:
    rel = e.relative_error
    conf = "" if rel is None else ("  (rough)" if rel > 0.25 else "")
    if e.pp_per_usd is None:
        return f"  {name:<{width}} no priced spend"
    tpp = f"{e.tokens_per_pp / 1e6:.2f}M" if e.tokens_per_pp else "n/a"
    return (f"  {name:<{width}} {e.pp_per_usd:6.3f} pp/$   full window ≈ {money(e.window_usd):>8}"
            f"   range {window_range(e):<22} {tpp:>7} tok/pp   "
            f"{e.delta:5.1f} pp over {money(e.usd)} in {e.pieces} piece(s){conf}")


def render_rate(rep: Report, show_intervals: bool = False) -> str:
    label = LABELS.get(rep.window, rep.window)
    out = [f"{label} window: {rep.samples} samples, {rep.instances} window instance(s), "
           f"{len(rep.intervals)} intervals, {len(rep.runs)} clean run(s)"]
    if rep.overall.usd <= 0:
        out.append("")
        out.append("Not enough data yet: need at least two samples in the same window with local "
                   "Claude Code spend between them.")
        out.append("Capture samples with `windowmeter run -- claude -p ...`, the status line "
                   "(`windowmeter setup`), or `windowmeter probe`.")
        return "\n".join(out)
    out.append("")
    out.append("Exchange rate (percentage points of the window per $1 of API-equivalent usage):")
    out.append(estimate_line("all local", rep.overall))
    if rep.by_group:
        out.append("")
        out.append(f"By {rep.group_by} (only spend one {rep.group_by} dominates, >= 90 % of the dollars):")
        width = max(14, *(len(k) for k in rep.by_group))
        for name, est in sorted(rep.by_group.items(), key=lambda kv: -kv[1].usd):
            out.append(estimate_line(name, est, width))
    unt = rep.untracked
    if unt:
        moved = sum(i.delta for i in unt)
        out.append("")
        out.append(f"Untracked: the window moved {moved:.0f} pp in {len(unt)} interval(s) with no local "
                   "Claude Code spend (claude.ai, another machine, or a config dir not scanned). "
                   "Excluded from the rate.")
    dec = [i for i in rep.intervals if i.flag == "decrease"]
    if dec:
        out.append(f"Anomalies: {len(dec)} interval(s) where the reading went down; excluded.")
    if rep.unpriced:
        out.append(f"Unpriced models (priced at a $3/MTok fallback): {', '.join(sorted(rep.unpriced))}")
    out.append("")
    out.append("Bounds come from reading quantisation only (+/- one reading resolution per run). "
               "They do not cover usage this machine cannot see.")
    if show_intervals:
        out.append("")
        out.append("intervals:")
        for i in rep.intervals:
            flag = f"  [{i.flag}]" if i.flag else ""
            groups = ", ".join(f"{k} {money(v)}" for k, v in sorted(i.groups.items(), key=lambda kv: -kv[1]))
            out.append(f"  {clock(i.t0)}–{clock(i.t1)}  {i.p0:5.1f} -> {i.p1:5.1f}  "
                       f"{i.delta:+5.1f} pp  {money(i.usd):>8}  {i.requests:4d} req{flag}"
                       + (f"  ({groups})" if groups else ""))
    return "\n".join(out)
