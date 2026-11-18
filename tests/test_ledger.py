from __future__ import annotations

from pathlib import Path

from factory import T0, sample
from windowmeter import ledger as L

STREAM_EVENT = {
    "type": "rate_limit_event",
    "rate_limit_info": {
        "status": "allowed", "resetsAt": 1795003200, "rateLimitType": "five_hour",
        "overageStatus": "rejected", "isUsingOverage": False,
        "unifiedWindows": {
            "five_hour": {"utilization": 0.12, "resetsAt": 1795003200, "status": "allowed"},
            "seven_day": {"utilization": 0.19, "resetsAt": 1795136400, "status": "allowed"},
        },
    },
    "uuid": "u", "session_id": "abc",
}


def test_stream_event_fraction_becomes_percent() -> None:
    s = L.from_stream_event(STREAM_EVENT, ts=5.0)
    assert s is not None
    assert s.session_id == "abc" and s.ts == 5.0 and s.source == "stream"
    assert s.windows["five_hour"].pct == 12.0
    assert s.windows["five_hour"].resets_at == 1795003200
    assert s.windows["seven_day"].pct == 19.0
    assert s.windows["five_hour"].resolution == 1.0
    assert s.using_overage is False


def test_stream_event_single_window_fallback_and_rejects() -> None:
    legacy = {"type": "rate_limit_event",
              "rate_limit_info": {"rateLimitType": "five_hour", "utilization": 0.5, "resetsAt": 10}}
    s = L.from_stream_event(legacy, ts=1.0, session_id="fromctx")
    assert s is not None and s.windows["five_hour"].pct == 50.0 and s.session_id == "fromctx"
    assert L.from_stream_event({"type": "result"}) is None
    assert L.from_stream_event({"type": "rate_limit_event", "rate_limit_info": {}}) is None
    assert L.from_stream_event({"type": "rate_limit_event"}) is None


def test_statusline_payload() -> None:
    payload = {"session_id": "s", "rate_limits": {
        "five_hour": {"used_percentage": 23.5, "resets_at": 100},
        "seven_day": {"used_percentage": 41, "resets_at": 200},
        "spend_limit": {"resets_at": 5}}}
    s = L.from_statusline(payload, ts=1.0)
    assert s is not None
    assert s.windows["five_hour"].pct == 23.5 and s.windows["five_hour"].resolution == 0.1
    assert s.windows["seven_day"].resolution == 1.0
    assert "spend_limit" not in s.windows
    assert L.from_statusline({"session_id": "s"}) is None


def test_append_load_roundtrip_skips_garbage(tmp_path: Path) -> None:
    path = tmp_path / "x" / "samples.jsonl"
    L.append(sample(T0 + 10, 5), path)
    L.append(sample(T0, 3), path)
    with path.open("a") as fh:
        fh.write("not json\n[1,2]\n{\"ts\": \"bad\"}\n\n")
    got = L.load(path)
    assert [s.ts for s in got] == [T0, T0 + 10]  # sorted
    assert got[1].windows["five_hour"].pct == 5
    assert [s.ts for s in L.load(path, since=T0 + 1)] == [T0 + 10]
    assert L.load(tmp_path / "missing.jsonl") == []


def test_should_record_throttles_unchanged_readings(tmp_path: Path) -> None:
    state = tmp_path / "state.json"
    assert L.should_record(sample(T0, 10), state, 60)
    assert not L.should_record(sample(T0 + 30, 10), state, 60)
    assert L.should_record(sample(T0 + 31, 11), state, 60)  # changed
    assert not L.should_record(sample(T0 + 40, 11), state, 60)
    assert L.should_record(sample(T0 + 92, 11), state, 60)  # interval passed
    assert L.should_record(sample(T0 + 93, 11, session="other"), state, 60)  # other session
    state.write_text("garbage")
    assert L.should_record(sample(T0 + 94, 11), state, 60)


def test_ledger_path_env(monkeypatch: object, tmp_path: Path) -> None:
    import pytest
    mp = pytest.MonkeyPatch()
    try:
        mp.setenv("WINDOWMETER_HOME", str(tmp_path))
        mp.delenv("WINDOWMETER_LEDGER", raising=False)
        assert L.ledger_path() == tmp_path / "samples.jsonl"
        mp.setenv("WINDOWMETER_LEDGER", str(tmp_path / "other.jsonl"))
        assert L.ledger_path() == tmp_path / "other.jsonl"
        assert L.ledger_path(str(tmp_path / "x.jsonl")) == tmp_path / "x.jsonl"
    finally:
        mp.undo()
