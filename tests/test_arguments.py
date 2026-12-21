"""Awkward command-line values must be one-line usage errors, never a silent pass or a traceback."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

SRC = str(Path(__file__).resolve().parents[1] / "src")
EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
LEDGER = str(EXAMPLES / "ledger.jsonl")
ROOT = str(EXAMPLES / "projects")


def wm(*args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": SRC}
    env.pop("WINDOWMETER_LEDGER", None)
    return subprocess.run([sys.executable, "-m", "windowmeter", "--ledger", LEDGER, *args],
                          capture_output=True, text=True, env=env, timeout=60)


def assert_usage_error(r: subprocess.CompletedProcess[str], needle: str) -> None:
    assert r.returncode == 2, (r.returncode, r.stdout, r.stderr)
    assert "Traceback" not in r.stderr
    assert needle in r.stderr
    assert r.stdout == ""


@pytest.mark.parametrize("value", ["nan", "inf", "-inf", "0", "-5", "150", "101", "abc", ""])
def test_gate_max_must_be_a_real_percentage(value: str) -> None:
    # `--max nan` and `--max inf` made `pct >= max` false forever: a gate that never closes.
    assert_usage_error(wm("gate", "--max", value, "--max-age", "9999d"), "--max")


def test_gate_max_100_is_accepted() -> None:
    assert wm("gate", "--max", "100", "--max-age", "9999d").returncode in (0, 1)


@pytest.mark.parametrize("cmd", [["probe"], ["gate", "--max", "80"]])
@pytest.mark.parametrize("value", ["nan", "inf", "0", "-1"])
def test_probe_timeout_must_be_positive(cmd: list[str], value: str) -> None:
    assert_usage_error(wm(*cmd, "--timeout", value), "--timeout")


@pytest.mark.parametrize("cmd", ["rate", "status"])
@pytest.mark.parametrize("value", ["0", "0s", "0d"])
def test_since_must_not_be_zero(cmd: str, value: str) -> None:
    assert_usage_error(wm(cmd, "--root", ROOT, "--since", value), "--since")


@pytest.mark.parametrize("value", ["0", "-2", "x"])
def test_log_n_must_be_positive(value: str) -> None:
    # `log -n 0` printed the whole ledger and `-n -2` all but the first two samples.
    assert_usage_error(wm("log", "-n", value), "-n")


@pytest.mark.parametrize("cmd", ["rate", "status"])
def test_missing_root_is_an_error_not_an_empty_report(cmd: str, tmp_path: Path) -> None:
    r = wm(cmd, "--root", str(tmp_path / "typo"), "--since", "9999d")
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "not a directory" in r.stderr and "--root" in r.stderr
    assert "Traceback" not in r.stderr


def test_status_missing_root_is_an_error_even_with_an_empty_ledger(tmp_path: Path) -> None:
    # `rate --root <typo>` was rejected but `status --root <typo>` exited 0 "No samples yet" when
    # the ledger was empty, because the early return came before the root was looked at.
    env = {**os.environ, "PYTHONPATH": SRC}
    env.pop("WINDOWMETER_LEDGER", None)
    r = subprocess.run([sys.executable, "-m", "windowmeter", "--ledger", str(tmp_path / "none.jsonl"),
                        "status", "--root", str(tmp_path / "typo")],
                       capture_output=True, text=True, env=env, timeout=60)
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert "not a directory" in r.stderr and "--root" in r.stderr and r.stdout == ""
    assert "Traceback" not in r.stderr


def test_status_no_estimate_ignores_root(tmp_path: Path) -> None:
    r = wm("status", "--no-estimate", "--root", str(tmp_path / "typo"))
    assert r.returncode == 0, r.stderr


def test_valid_values_still_work() -> None:
    assert wm("rate", "--root", ROOT, "--since", "9999d").returncode == 0
    assert wm("log", "-n", "2").returncode == 0
