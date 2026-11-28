from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from windowmeter import ledger as L
from windowmeter.cli import plan_run, plan_setup, _is_print_mode

FAKE = str(Path(__file__).parent / "fixtures" / "fake_claude.py")
SRC = str(Path(__file__).resolve().parents[1] / "src")


def wm(args: list[str], tmp_path: Path, stdin: bytes = b"", env: dict[str, str] | None = None
       ) -> subprocess.CompletedProcess[bytes]:
    e = {**os.environ, "PYTHONPATH": SRC, "WINDOWMETER_HOME": str(tmp_path / "home"),
         "FAKE_ARGV_FILE": str(tmp_path / "argv.json"), **(env or {})}
    e.pop("WINDOWMETER_LEDGER", None)
    return subprocess.run([sys.executable, "-m", "windowmeter", *args], input=stdin,
                          capture_output=True, env=e, timeout=60)


def ledger(tmp_path: Path) -> list[L.Sample]:
    return L.load(tmp_path / "home" / "samples.jsonl")


def test_plan_run_rewrites_output_format() -> None:
    assert plan_run(["claude", "-p", "x"]) == (
        ["claude", "-p", "x", "--output-format", "stream-json", "--verbose"], "text")
    assert plan_run(["claude", "-p", "x", "--output-format", "json"]) == (
        ["claude", "-p", "x", "--output-format", "stream-json", "--verbose"], "json")
    assert plan_run(["claude", "-p", "--output-format=text", "x", "--verbose"]) == (
        ["claude", "-p", "x", "--verbose", "--output-format", "stream-json"], "text")
    cmd = ["claude", "-p", "x", "--output-format", "stream-json", "--verbose"]
    assert plan_run(cmd) == (cmd, "stream")


def test_print_mode_detection() -> None:
    assert _is_print_mode(["claude", "-p", "x"])
    assert _is_print_mode(["claude", "--print", "x"])
    assert not _is_print_mode(["claude", "fix it"])
    assert not _is_print_mode(["claude", "--model", "opus"])


def test_run_text_mode_records_sample_and_keeps_exit_code(tmp_path: Path) -> None:
    p = wm(["run", "--", sys.executable, FAKE, "-p", "hello"], tmp_path, env={"FAKE_RC": "7"})
    assert p.returncode == 7
    assert p.stdout == b"FAKE ANSWER\n"
    argv = json.loads((tmp_path / "argv.json").read_text())
    assert argv[-3:] == ["--output-format", "stream-json", "--verbose"]
    got = ledger(tmp_path)
    assert len(got) == 1 and got[0].session_id == "fake-session-0001"
    assert got[0].windows["five_hour"].pct == 12.0 and got[0].source == "stream"


def test_run_json_and_stream_modes(tmp_path: Path) -> None:
    p = wm(["run", "--", sys.executable, FAKE, "-p", "hi", "--output-format", "json"], tmp_path)
    assert p.returncode == 0
    assert json.loads(p.stdout)["result"] == "FAKE ANSWER"
    p = wm(["run", "--", sys.executable, FAKE, "-p", "hi", "--output-format", "stream-json",
            "--verbose"], tmp_path)
    assert [json.loads(x)["type"] for x in p.stdout.splitlines()] == [
        "system", "assistant", "rate_limit_event", "result"]
    assert len(ledger(tmp_path)) == 2


def test_run_refuses_interactive_and_missing_command(tmp_path: Path) -> None:
    assert wm(["run", "--", "claude", "fix the bug"], tmp_path).returncode == 2
    assert wm(["run"], tmp_path).returncode == 2
    assert wm(["run", "--", "definitely-not-a-binary-xyz", "-p", "x"], tmp_path).returncode == 127


def test_run_survives_unwritable_ledger(tmp_path: Path) -> None:
    (tmp_path / "home").write_text("a file where the ledger dir should be")
    p = wm(["run", "--", sys.executable, FAKE, "-p", "hi"], tmp_path)
    assert p.returncode == 0 and p.stdout == b"FAKE ANSWER\n"
    assert b"could not write the ledger" in p.stderr


def test_tap_is_byte_identical(tmp_path: Path) -> None:
    stream = subprocess.run([sys.executable, FAKE, "-p", "x"], capture_output=True,
                            env={**os.environ, "FAKE_PCT": "33"}).stdout + b"plain line\n"
    p = wm(["tap"], tmp_path, stdin=stream)
    assert p.returncode == 0 and p.stdout == stream
    assert ledger(tmp_path)[0].windows["five_hour"].pct == 33.0


STATUS = {"session_id": "sess", "model": {"display_name": "Opus"}, "rate_limits": {
    "five_hour": {"used_percentage": 42, "resets_at": int(time.time()) + 3600},
    "seven_day": {"used_percentage": 10.5, "resets_at": int(time.time()) + 86400}}}


def test_statusline_default_then_and_throttle(tmp_path: Path) -> None:
    data = json.dumps(STATUS).encode()
    p = wm(["statusline"], tmp_path, stdin=data)
    assert p.returncode == 0 and p.stdout.startswith(b"5h 42% (resets in")
    assert b"7d 10%" in p.stdout or b"7d 11%" in p.stdout
    p = wm(["statusline", "--then", "python3 -c \"import sys,json; print('mine', json.load(sys.stdin)['model']['display_name'])\""],
           tmp_path, stdin=data)
    assert p.stdout == b"mine Opus\n"
    assert len(ledger(tmp_path)) == 1  # second refresh with an unchanged reading is throttled
    p = wm(["statusline"], tmp_path, stdin=b"not json")
    assert p.returncode == 0 and b"no rate-limit data" in p.stdout


def test_probe_records_and_reports_missing_data(tmp_path: Path) -> None:
    p = wm(["probe", "--claude", FAKE], tmp_path)
    assert p.returncode == 0 and p.stdout.startswith(b"5h 12%")
    assert ledger(tmp_path)[-1].source == "probe"
    p = wm(["probe", "--claude", FAKE], tmp_path, env={"FAKE_NO_RATE": "1"})
    assert p.returncode == 1 and b"no rate-limit data" in p.stderr


def _seed(tmp_path: Path, pct: float, age: float = 0, resets_in: float = 3600) -> None:
    now = time.time()
    L.append(L.Sample(now - age, "stream", "s", {"five_hour": L.Reading(pct, int(now + resets_in))}),
             tmp_path / "home" / "samples.jsonl")


def test_gate_exit_codes(tmp_path: Path) -> None:
    assert wm(["gate", "--max", "80"], tmp_path).returncode == 3  # no data
    _seed(tmp_path, 50)
    assert wm(["gate", "--max", "80"], tmp_path).returncode == 0
    _seed(tmp_path, 85)
    p = wm(["gate", "--max", "80"], tmp_path)
    assert p.returncode == 1 and b"85% >= 80%" in p.stderr


def test_gate_stale_and_reset(tmp_path: Path) -> None:
    _seed(tmp_path, 99, age=3600)
    assert wm(["gate", "--max", "80"], tmp_path).returncode == 3
    assert wm(["gate", "--max", "80", "--max-age", "2h"], tmp_path).returncode == 1
    _seed(tmp_path, 99, resets_in=-5)
    assert wm(["gate", "--max", "80"], tmp_path).returncode == 0  # window already reset


def test_gate_probe_when_stale(tmp_path: Path) -> None:
    p = wm(["gate", "--max", "50", "--probe", "--claude", FAKE], tmp_path, env={"FAKE_PCT": "60"})
    assert p.returncode == 1, p.stderr
    p = wm(["gate", "--max", "70", "--probe", "--claude", FAKE], tmp_path, env={"FAKE_PCT": "99"})
    assert p.returncode == 0, p.stderr  # fresh sample from the first probe (60%) is reused


def test_status_and_log(tmp_path: Path) -> None:
    p = wm(["status", "--no-estimate"], tmp_path)
    assert p.returncode == 0 and b"No samples yet" in p.stdout
    _seed(tmp_path, 20, age=1200)
    _seed(tmp_path, 30)
    p = wm(["status", "--no-estimate"], tmp_path)
    assert b"30.0% used" in p.stdout and b"pace 30.0 pp/hour" in p.stdout
    p = wm(["status", "--no-estimate", "--json"], tmp_path)
    w = json.loads(p.stdout)["windows"][0]
    assert w["window"] == "five_hour" and w["pp_per_hour"] == pytest.approx(30, rel=0.01)
    p = wm(["log", "-n", "1"], tmp_path)
    assert p.stdout.count(b"\n") == 1 and b"30.0%" in p.stdout


def test_setup_plans_and_writes(tmp_path: Path) -> None:
    new, _ = plan_setup({"statusLine": {"type": "command", "command": "bash ~/my line.sh", "padding": 1}},
                        "windowmeter")
    assert new == {"type": "command", "padding": 1,
                   "command": "windowmeter statusline --then 'bash ~/my line.sh'"}
    again, why = plan_setup({"statusLine": new}, "windowmeter")
    assert again is None and "already" in why
    fresh, _ = plan_setup({}, "windowmeter")
    assert fresh == {"type": "command", "command": "windowmeter statusline"}

    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"model": "opus", "statusLine": {"type": "command", "command": "echo hi"}}))
    p = wm(["setup", "--settings", str(settings)], tmp_path)
    assert b"Dry run" in p.stdout and json.loads(settings.read_text())["statusLine"]["command"] == "echo hi"
    p = wm(["setup", "--settings", str(settings), "--write"], tmp_path)
    data = json.loads(settings.read_text())
    assert data["model"] == "opus" and "statusline --then 'echo hi'" in data["statusLine"]["command"]
    assert len(list(tmp_path.glob("settings.json.windowmeter-*.bak"))) == 1
    p = wm(["setup", "--settings", str(settings), "--write"], tmp_path)
    assert b"Nothing to do" in p.stdout


def test_cli_misc(tmp_path: Path) -> None:
    assert wm(["--version"], tmp_path).stdout.startswith(b"windowmeter 0.")
    assert wm([], tmp_path).returncode == 0
    assert wm(["rate", "--since", "banana"], tmp_path).returncode == 2


def test_run_forwards_sigterm_to_the_wrapped_command(tmp_path: Path) -> None:
    import signal
    marker = tmp_path / "got"
    e = {**os.environ, "PYTHONPATH": SRC, "WINDOWMETER_HOME": str(tmp_path / "home"),
         "FAKE_SLEEP": str(marker)}
    proc = subprocess.Popen([sys.executable, "-m", "windowmeter", "run", "--", sys.executable, FAKE,
                             "-p", "x"], env=e, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    time.sleep(1.5)  # let the child install its SIGTERM handler
    proc.send_signal(signal.SIGTERM)
    rc = proc.wait(timeout=20)
    assert marker.read_text() == "SIGTERM"
    assert rc == 143


def test_bad_prices_file_is_a_clean_error(tmp_path: Path) -> None:
    prices = tmp_path / "prices.json"
    prices.write_text('{"m": {"input": 1, "read": null}}', encoding="utf-8")
    r = wm(["rate", "--root", str(tmp_path), "--since", "9999d", "--prices", str(prices)], tmp_path)
    assert r.returncode == 1
    err = r.stderr.decode()
    assert err.count("--prices:") == 1 and "'m' read must be a number" in err
    assert "Traceback" not in err
