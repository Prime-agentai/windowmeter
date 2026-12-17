"""Readings the host or a hand edit can get wrong must never break a stream, a status line or the gate.

JSON parsers accept ``1e999`` (infinity) and ``NaN``. Before 0.1.3 a non-finite ``resets_at`` was
passed to ``int()``: ``statusline`` and ``tap`` died with an OverflowError (tap dropped every line
after the bad event; the user's own ``--then`` status line never ran), and a single such line in
the ledger made every command that reads it, ``gate`` included, a traceback.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from windowmeter import ledger as L

SRC = str(Path(__file__).resolve().parents[1] / "src")
EVENT = '{"type":"rate_limit_event","rate_limit_info":{"rateLimitType":"five_hour","utilization":%s,"resetsAt":%s}}'
RESULT = '{"type":"result","result":"hello"}'


def wm(ledger: Path, *args: str, stdin: str = "") -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": SRC, "WINDOWMETER_HOME": str(ledger.parent)}
    env.pop("WINDOWMETER_LEDGER", None)
    return subprocess.run([sys.executable, "-m", "windowmeter", "--ledger", str(ledger), *args],
                          input=stdin, capture_output=True, text=True, env=env, timeout=60)


@pytest.mark.parametrize("resets", ["1e999", "-1e999", "NaN", "1e30", "-5"])
def test_tap_keeps_passing_lines_through_after_an_odd_event(tmp_path: Path, resets: str) -> None:
    stdin = EVENT % ("0.4", resets) + "\n" + RESULT + "\n"
    r = wm(tmp_path / "l.jsonl", "tap", stdin=stdin)
    assert r.returncode == 0, r.stderr
    assert "Traceback" not in r.stderr
    assert r.stdout == stdin  # byte-identical passthrough, nothing dropped
    # the 40 % reading is still recorded; only the bad reset time is dropped
    assert "40.0" in (tmp_path / "l.jsonl").read_text()


@pytest.mark.parametrize("pct", ["1e999", "-1e999", "NaN", "-0.2"])
def test_tap_records_nothing_for_a_non_finite_or_negative_utilization(tmp_path: Path, pct: str) -> None:
    stdin = EVENT % (pct, "1800000000") + "\n" + RESULT + "\n"
    r = wm(tmp_path / "l.jsonl", "tap", stdin=stdin)
    assert r.returncode == 0 and r.stdout == stdin
    assert not (tmp_path / "l.jsonl").exists()


@pytest.mark.parametrize("payload", [
    '{"rate_limits":{"five_hour":{"used_percentage":50,"resets_at":1e999}}}',
    '{"rate_limits":{"five_hour":{"used_percentage":1e999,"resets_at":1800000000}}}',
    '{"rate_limits":{"five_hour":{"used_percentage":-5,"resets_at":1800000000}}}',
    '{"rate_limits":{"five_hour":{"used_percentage":50,"resets_at":99999999999999999999}}}',
    "[" * 100000,
    '{"a":' * 100000,
])
def test_statusline_never_breaks_the_users_own_status_line(tmp_path: Path, payload: str) -> None:
    r = wm(tmp_path / "l.jsonl", "statusline", "--then", "echo MY-STATUS", stdin=payload)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "MY-STATUS"
    assert "Traceback" not in r.stderr


def test_statusline_default_line_survives_an_odd_reading(tmp_path: Path) -> None:
    payload = '{"rate_limits":{"five_hour":{"used_percentage":50,"resets_at":1e999}}}'
    r = wm(tmp_path / "l.jsonl", "statusline", stdin=payload)
    assert r.returncode == 0 and "5h 50%" in r.stdout and "Traceback" not in r.stderr


def test_statusline_does_not_write_infinity_to_the_ledger(tmp_path: Path) -> None:
    payload = '{"rate_limits":{"five_hour":{"used_percentage":1e999,"resets_at":1800000000}}}'
    wm(tmp_path / "l.jsonl", "statusline", stdin=payload)
    assert not (tmp_path / "l.jsonl").exists()


def test_a_poisoned_ledger_line_is_skipped_not_fatal(tmp_path: Path) -> None:
    """Ledgers written by 0.1.2 can already hold such lines; every reader must cope."""
    path = tmp_path / "l.jsonl"
    good = {"v": 1, "ts": 1_800_000_100.0, "source": "x",
            "windows": {"five_hour": {"pct": 42, "resets_at": 1_800_010_000}}}
    bad_lines = [
        '{"v":1,"ts":1800000000,"source":"x","windows":{"five_hour":{"pct":40,"resets_at":1e999}}}',
        '{"v":1,"ts":1800000050,"source":"x","windows":{"five_hour":{"pct":Infinity,"resets_at":1}}}',
        '{"v":1,"ts":1800000060,"source":"x","windows":{"five_hour":{"pct":-5,"resets_at":1}}}',
        '{"v":1,"ts":1e999,"source":"x","windows":{"five_hour":{"pct":41,"resets_at":1}}}',
        '{"v":1,"ts":1800000070,"source":"x","windows":[1,2]}',
    ]
    path.write_text("\n".join([*bad_lines, json.dumps(good)]) + "\n")
    samples = L.load(path)
    # the 40 % line survives without its reset time; the others are skipped or empty
    pcts = [r.pct for s in samples for r in s.windows.values()]
    assert pcts == [40.0, 42.0]
    for cmd in (["status"], ["log", "-n", "5"], ["gate", "--max", "80", "--max-age", "9999d"]):
        r = wm(path, *cmd)
        assert "Traceback" not in r.stderr, (cmd, r.stderr)
    assert wm(path, "gate", "--max", "80", "--max-age", "9999d").returncode == 0  # 42 % < 80 %


def test_bad_resolution_in_the_ledger_falls_back_to_one_point() -> None:
    raw = {"ts": 1.0, "windows": {"five_hour": {"pct": 10, "resolution": 0}, "seven_day": {"pct": 5, "resolution": "a"}}}
    s = L.Sample.from_json(raw)
    assert s is not None
    assert {r.resolution for r in s.windows.values()} == {1.0}


def test_run_still_prints_the_answer_after_an_odd_event(tmp_path: Path) -> None:
    fake = tmp_path / "claude"
    fake.write_text("#!/bin/sh\n"
                    f"echo '{EVENT % ('0.4', '1e999')}'\n"
                    f"echo '{RESULT}'\n")
    fake.chmod(0o755)
    r = wm(tmp_path / "l.jsonl", "run", "--", str(fake), "-p", "hi")
    assert r.returncode == 0, r.stderr
    assert r.stdout == "hello\n"
    assert "Traceback" not in r.stderr
