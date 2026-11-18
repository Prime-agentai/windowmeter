from __future__ import annotations

import os
from pathlib import Path

import pytest

from factory import RESET, T0, assistant, sample, usd_request, write_jsonl
from windowmeter.attribute import analyze, pace
from windowmeter.usage import load_spend


def test_load_spend_dedupes_blocks_and_subagents(tmp_path: Path) -> None:
    root = tmp_path / "projects"
    write_jsonl(root / "proj" / "s1.jsonl", [
        assistant(T0 + 1, "r1", input=10, block=0),
        assistant(T0 + 1, "r1", input=10, block=1),  # same request, second content block
        assistant(T0 + 2, "r2", write_5m=5, write_1h=7, read=3, output=4),
        {"type": "assistant", "timestamp": "2027-01-01T00:00:00Z", "isApiErrorMessage": True,
         "message": {"usage": {"input_tokens": 1}, "model": "x"}},
        {"type": "assistant", "timestamp": "2027-01-01T00:00:00Z", "requestId": "syn",
         "message": {"usage": {"input_tokens": 1}, "model": "<synthetic>"}},
        {"type": "user", "message": {"content": "hi"}},
    ])
    (root / "proj" / "s1.jsonl").open("a").write("{broken\n")
    write_jsonl(root / "proj" / "s1" / "subagents" / "agent-a.jsonl", [
        assistant(T0 + 3, "r3", input=1, entrypoint="sdk-cli"),
        assistant(T0 + 1, "r1", input=10),  # duplicate across files
    ])
    got = load_spend(root)
    assert [s.request_id for s in got] == ["r1", "r2", "r3"]
    r2 = got[1].usage
    assert (r2.write_5m, r2.write_1h, r2.read, r2.output, r2.total) == (5, 7, 3, 4, 19)
    assert got[2].entrypoint == "sdk-cli"
    # Files last modified before --since are skipped unread, so give them a realistic mtime.
    for f in root.rglob("*.jsonl"):
        os.utime(f, (T0 + 10, T0 + 10))
    assert [s.request_id for s in load_spend(root, since=T0 + 1.5, until=T0 + 2.5)] == ["r2"]
    assert load_spend(root, since=T0 + 11) == []


def spends_from(rows: list[dict[str, object]], tmp_path: Path) -> list:  # type: ignore[type-arg]
    return load_spend(write_jsonl(tmp_path / "p" / "s.jsonl", rows))  # type: ignore[arg-type]


def test_single_run_telescopes_with_one_reading_of_slack(tmp_path: Path) -> None:
    samples = [sample(T0, 10), sample(T0 + 600, 12), sample(T0 + 1200, 15)]
    spends = spends_from([usd_request(T0 + 100, "a", 1.0), usd_request(T0 + 700, "b", 2.0)], tmp_path)
    rep = analyze(samples, spends)
    assert len(rep.intervals) == 2 and len(rep.runs) == 1
    e = rep.overall
    assert e.delta == pytest.approx(5) and e.usd == pytest.approx(3.0) and e.slack == 1.0
    assert e.pp_per_usd == pytest.approx(5 / 3)
    assert e.pp_per_usd_low == pytest.approx(4 / 3)
    assert e.pp_per_usd_high == pytest.approx(2.0)
    assert e.window_usd == pytest.approx(60.0)
    lo, hi = e.window_usd_range
    assert lo == pytest.approx(50.0) and hi == pytest.approx(75.0)
    assert e.tokens_per_pp == pytest.approx(750_000 / 5)


def test_untracked_interval_is_excluded_and_splits_runs(tmp_path: Path) -> None:
    samples = [sample(T0, 10), sample(T0 + 600, 12), sample(T0 + 1200, 20), sample(T0 + 1800, 21)]
    spends = spends_from([usd_request(T0 + 100, "a", 1.0), usd_request(T0 + 1300, "b", 1.0)], tmp_path)
    rep = analyze(samples, spends)
    assert [i.flag for i in rep.intervals] == [None, "untracked", None]
    assert len(rep.runs) == 2
    assert rep.overall.delta == pytest.approx(3) and rep.overall.slack == 2.0
    assert [i.delta for i in rep.untracked] == [8]


def test_small_moves_without_spend_are_noise_not_untracked(tmp_path: Path) -> None:
    samples = [sample(T0, 10), sample(T0 + 600, 11)]
    rep = analyze(samples, [])
    assert rep.intervals[0].flag is None and rep.overall.usd == 0 and rep.overall.pp_per_usd is None


def test_decrease_flagged_and_instances_never_bridge(tmp_path: Path) -> None:
    samples = [sample(T0, 50), sample(T0 + 60, 40),
               sample(T0 + 120, 1, resets_at=RESET + 18000), sample(T0 + 180, 3, resets_at=RESET + 18000)]
    spends = spends_from([usd_request(T0 + 150, "a", 1.0)], tmp_path)
    rep = analyze(samples, spends)
    assert rep.instances == 2
    assert [i.flag for i in rep.intervals] == ["decrease", None]
    assert rep.overall.delta == pytest.approx(2)


def test_resets_at_jitter_within_a_minute_is_one_instance() -> None:
    rep = analyze([sample(T0, 1, resets_at=RESET), sample(T0 + 60, 2, resets_at=RESET + 20)], [])
    assert rep.instances == 1 and len(rep.intervals) == 1


def test_group_rates_use_only_dominated_spend(tmp_path: Path) -> None:
    samples = [sample(T0, 0), sample(T0 + 600, 4),  # run 1: pure opus
               sample(T0 + 1200, 4, resets_at=RESET + 1), ]
    s2 = [sample(T0 + 2000, 10, resets_at=RESET + 9000), sample(T0 + 2600, 12, resets_at=RESET + 9000),
          sample(T0 + 3200, 13, resets_at=RESET + 9000)]
    rows = [usd_request(T0 + 100, "a", 2.0),
            # second instance: interval 1 pure sonnet, interval 2 mixed 50/50
            usd_request(T0 + 2100, "b", 1.0, model="claude-sonnet-5-5", entrypoint="sdk-cli"),
            usd_request(T0 + 2700, "c", 0.5), usd_request(T0 + 2800, "d", 0.5, model="claude-sonnet-5-5")]
    rep = analyze(samples + s2, spends_from(rows, tmp_path), group_by="model")
    assert set(rep.by_group) == {"opus-5.5", "sonnet-5.5"}
    op, hk = rep.by_group["opus-5.5"], rep.by_group["sonnet-5.5"]
    assert op.delta == pytest.approx(4) and op.usd == pytest.approx(2.0) and op.pieces == 1
    assert hk.delta == pytest.approx(2) and hk.usd == pytest.approx(1.0) and hk.pieces == 1
    rep2 = analyze(samples + s2, spends_from(rows, tmp_path), group_by="entrypoint")
    assert rep2.by_group["sdk-cli"].usd == pytest.approx(1.0)
    assert rep2.by_group["cli"].usd == pytest.approx(3.0)  # run 1 + pure interval B


def test_pace_and_eta() -> None:
    samples = [sample(T0, 10), sample(T0 + 1800, 20), sample(T0 + 3600, 30)]
    p = pace(samples, "five_hour", now=T0 + 3600)
    assert p is not None
    assert p.pct == 30 and p.pp_per_hour == pytest.approx(20)
    assert p.eta == pytest.approx(T0 + 3600 + 3.5 * 3600)  # 70 pp at 20 pp/h, before reset at +5h
    slow = [sample(T0, 10), sample(T0 + 3600, 11)]
    q = pace(slow, "five_hour", now=T0 + 3600)
    assert q is not None and q.eta is None and q.pp_per_hour == pytest.approx(1)
    assert pace([], "five_hour", now=T0) is None
    short = pace([sample(T0, 10), sample(T0 + 60, 11)], "five_hour", now=T0 + 60)
    assert short is not None and short.pp_per_hour is None


def test_stretches_telescope_across_idle_intervals(tmp_path: Path) -> None:
    # opus, opus, idle, sonnet, idle, sonnet, idle(trailing): one run, two stretches.
    pcts = [0, 2, 4, 5, 8, 9, 12, 13]
    samples = [sample(T0 + k * 600, p) for k, p in enumerate(pcts)]
    rows = [usd_request(T0 + 100, "a", 1.0), usd_request(T0 + 700, "b", 1.0),
            usd_request(T0 + 1900, "c", 1.0, model="claude-sonnet-5-5"),
            usd_request(T0 + 3100, "d", 1.0, model="claude-sonnet-5-5")]
    rep = analyze(samples, spends_from(rows, tmp_path), group_by="model")
    assert len(rep.runs) == 1
    op, so = rep.by_group["opus-5.5"], rep.by_group["sonnet-5.5"]
    assert (op.delta, op.slack, op.usd, op.pieces) == (4, 1.0, pytest.approx(2.0), 1)
    # sonnet stretch: 5 -> 12 includes the idle interval between its two intervals, not the trailing one
    assert (so.delta, so.slack, so.usd, so.pieces) == (7, 1.0, pytest.approx(2.0), 1)
