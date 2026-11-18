"""Builders for synthetic samples and transcripts, shared by tests and scripts/make-example.py."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from windowmeter.ledger import Reading, Sample

T0 = 1_800_000_000.0  # an arbitrary fixed epoch
RESET = int(T0 + 5 * 3600)


def sample(ts: float, pct: float, resets_at: int = RESET, window: str = "five_hour",
           resolution: float = 1.0, session: str | None = "s1", source: str = "stream") -> Sample:
    return Sample(ts, source, session, {window: Reading(pct, resets_at, "allowed", resolution)})


def iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def assistant(ts: float, rid: str, model: str = "claude-opus-5-5", session: str = "s1",
              entrypoint: str = "cli", input: int = 0, write_5m: int = 0, write_1h: int = 0,
              read: int = 0, output: int = 0, block: int = 0) -> dict[str, Any]:
    return {
        "type": "assistant", "timestamp": iso(ts), "requestId": rid, "sessionId": session,
        "entrypoint": entrypoint, "uuid": f"{rid}-{block}",
        "message": {"id": f"msg_{rid}", "model": model, "role": "assistant",
                    "content": [{"type": "text", "text": "x"}],
                    "usage": {"input_tokens": input,
                              "cache_creation_input_tokens": write_5m + write_1h,
                              "cache_creation": {"ephemeral_5m_input_tokens": write_5m,
                                                 "ephemeral_1h_input_tokens": write_1h},
                              "cache_read_input_tokens": read, "output_tokens": output}},
    }


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def usd_request(ts: float, rid: str, usd: float, model: str = "claude-opus-5-5",
                **kw: Any) -> dict[str, Any]:
    """A request costing exactly ``usd`` at Opus 5.5 input pricing ($4/MTok) or Haiku 5.5 ($0.10)."""
    per_mtok = {"claude-opus-5-5": 4.0, "claude-haiku-5-5": 0.10, "claude-sonnet-5-5": 2.0}[model]
    return assistant(ts, rid, model=model, input=round(usd / per_mtok * 1_000_000), **kw)
