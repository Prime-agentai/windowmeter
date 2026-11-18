"""Read what each API request cost from local Claude Code transcripts.

Only the usage evidence is needed here: every ``assistant`` entry repeats the API ``usage`` of
its request (one entry per content block), so entries are de-duplicated by request id across
all files, including subagent transcripts. Malformed lines and unknown entry types are skipped.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


def _int(value: object) -> int:
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


@dataclass(frozen=True)
class Usage:
    input: int = 0
    write_5m: int = 0
    write_1h: int = 0
    read: int = 0
    output: int = 0

    @property
    def write(self) -> int:
        return self.write_5m + self.write_1h

    @property
    def prompt(self) -> int:
        return self.input + self.write + self.read

    @property
    def total(self) -> int:
        return self.prompt + self.output

    def __add__(self, other: Usage) -> Usage:
        return Usage(self.input + other.input, self.write_5m + other.write_5m,
                     self.write_1h + other.write_1h, self.read + other.read,
                     self.output + other.output)

    @classmethod
    def from_api(cls, raw: object) -> Usage:
        if not isinstance(raw, dict):
            return cls()
        total_write = _int(raw.get("cache_creation_input_tokens"))
        split = raw.get("cache_creation")
        if isinstance(split, dict) and (
            "ephemeral_1h_input_tokens" in split or "ephemeral_5m_input_tokens" in split
        ):
            w1h = _int(split.get("ephemeral_1h_input_tokens"))
            w5m = _int(split.get("ephemeral_5m_input_tokens"))
            if w1h + w5m != total_write:  # trust the total if the split is incomplete
                w5m = max(0, total_write - w1h)
        else:
            w1h, w5m = 0, total_write
        return cls(_int(raw.get("input_tokens")), w5m, w1h,
                   _int(raw.get("cache_read_input_tokens")), _int(raw.get("output_tokens")))


@dataclass(frozen=True)
class Spend:
    """One API request."""

    ts: float  # epoch seconds
    request_id: str
    session_id: str
    model: str | None
    entrypoint: str | None
    usage: Usage


def projects_root(override: str | None = None) -> Path:
    if override:
        return Path(override).expanduser()
    config = os.environ.get("CLAUDE_CONFIG_DIR")
    base = Path(config).expanduser() if config else Path.home() / ".claude"
    return base / "projects"


def transcript_files(root: Path, since: float | None = None) -> list[Path]:
    """Every transcript (sessions and subagents) modified at or after ``since``."""
    if root.is_file():
        return [root]
    if not root.is_dir():
        return []
    out = []
    for p in root.rglob("*.jsonl"):
        try:
            if p.is_file() and (since is None or p.stat().st_mtime >= since):
                out.append(p)
        except OSError:
            continue
    return sorted(out)


def _ts(value: object) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def load_spend(root: Path, since: float | None = None, until: float | None = None) -> list[Spend]:
    """All priced requests between ``since`` and ``until``, oldest first."""
    seen: set[str] = set()
    out: list[Spend] = []
    for path in transcript_files(root, since):
        try:
            fh = path.open(encoding="utf-8", errors="replace")
        except OSError:
            continue
        with fh:
            for line in fh:
                if '"usage"' not in line or '"assistant"' not in line:
                    continue
                try:
                    entry = json.loads(line)
                except json.JSONDecodeError:
                    continue
                spend = _spend(entry, path)
                if spend is None or spend.request_id in seen:
                    continue
                if (since is not None and spend.ts < since) or (until is not None and spend.ts > until):
                    continue
                seen.add(spend.request_id)
                out.append(spend)
    out.sort(key=lambda s: s.ts)
    return out


def _spend(entry: object, path: Path) -> Spend | None:
    if not isinstance(entry, dict) or entry.get("type") != "assistant" or entry.get("isApiErrorMessage"):
        return None
    msg = entry.get("message")
    if not isinstance(msg, dict) or "usage" not in msg:
        return None
    model = msg.get("model")
    if model == "<synthetic>":
        return None
    rid = entry.get("requestId") or msg.get("id")
    ts = _ts(entry.get("timestamp"))
    if not isinstance(rid, str) or ts is None:
        return None
    sid = entry.get("sessionId")
    ep = entry.get("entrypoint")
    return Spend(ts, rid, sid if isinstance(sid, str) else path.stem,
                 model if isinstance(model, str) else None,
                 ep if isinstance(ep, str) else None, Usage.from_api(msg.get("usage")))
