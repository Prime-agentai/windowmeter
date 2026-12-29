"""windowmeter command line."""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path
from types import FrameType
from typing import Any, Sequence

from . import __version__
from . import ledger as L
from .attribute import GROUPERS, analyze, pace
from .pricing import PriceBook
from .report import LABELS, dur, pace_lines, render_rate
from .usage import load_spend, projects_root

EXIT_OVER = 1
EXIT_STALE = 3

_DUR_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([smhd]?)\s*$")


def parse_duration(text: str) -> float:
    m = _DUR_RE.match(text)
    if not m:
        raise argparse.ArgumentTypeError(f"not a duration: {text!r} (try 90s, 15m, 2h, 7d)")
    n, unit = float(m.group(1)), m.group(2) or "s"
    return n * {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]


def positive_duration(text: str) -> float:
    """A lookback window: a zero-length one reads as 'no data' and hides a typo."""
    n = parse_duration(text)
    if n <= 0:
        raise argparse.ArgumentTypeError(f"must be longer than zero: {text!r} (try 90s, 15m, 2h, 7d)")
    return n


def percent(text: str) -> float:
    """A gate threshold. NaN, infinity or a value above 100 would keep the gate open forever."""
    try:
        n = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None
    if not math.isfinite(n) or not 0 < n <= 100:
        raise argparse.ArgumentTypeError(f"must be a percentage above 0 and at most 100, got {text!r}")
    return n


def positive_seconds(text: str) -> float:
    try:
        n = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number of seconds: {text!r}") from None
    if not math.isfinite(n) or n <= 0:
        raise argparse.ArgumentTypeError(f"must be a positive number of seconds, got {text!r}")
    return n


def positive_int(text: str) -> int:
    try:
        n = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a whole number: {text!r}") from None
    if n < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {text!r}")
    return n


def _root(path: str | None) -> Path:
    """The projects dir; one named on the command line must exist (a typo is not 'no spend')."""
    if path and not Path(path).expanduser().is_dir():
        raise SystemExit(f"windowmeter: --root: not a directory: {path}")
    return projects_root(path)


def _warn(msg: str) -> None:
    print(f"windowmeter: {msg}", file=sys.stderr)


class Recorder:
    """Writes samples to the ledger; a failing ledger never breaks the wrapped command."""

    def __init__(self, path: Path, source: str) -> None:
        self.path = path
        self.source = source
        self.session_id: str | None = None
        self.recorded = 0
        self._failed = False

    def feed(self, line: bytes) -> dict[str, Any] | None:
        text = line.strip()
        if not text.startswith(b"{"):
            return None
        try:
            event = json.loads(text)
        except (json.JSONDecodeError, UnicodeDecodeError, RecursionError):
            return None
        if not isinstance(event, dict):
            return None
        sid = event.get("session_id")
        if isinstance(sid, str):
            self.session_id = sid
        try:
            sample = L.from_stream_event(event, source=self.source, session_id=self.session_id)
        except (ValueError, TypeError, OverflowError):
            sample = None  # recording is best effort: an odd event must never break the stream
        if sample is not None:
            self._write(sample)
        return event

    def _write(self, sample: L.Sample) -> None:
        try:
            L.append(sample, self.path)
            self.recorded += 1
        except OSError as e:
            if not self._failed:
                _warn(f"could not write the ledger {self.path}: {e}")
                self._failed = True


# --------------------------------------------------------------------------- run / tap

def _option_value(args: list[str], name: str) -> tuple[str | None, int, int]:
    """(value, index, width) of ``--name value`` / ``--name=value``; index -1 if absent."""
    for i, a in enumerate(args):
        if a == name and i + 1 < len(args):
            return args[i + 1], i, 2
        if a.startswith(name + "="):
            return a.split("=", 1)[1], i, 1
    return None, -1, 0


def plan_run(command: list[str]) -> tuple[list[str], str]:
    """Rewrite a ``claude -p`` command to emit stream-json; return (argv, emulate).

    emulate is "text" or "json" when we changed the output format and must print what the
    user asked for, or "stream" when the command already streams and is passed through.
    """
    fmt, idx, width = _option_value(command, "--output-format")
    if fmt == "stream-json":
        return command, "stream"
    argv = list(command)
    if idx >= 0:
        del argv[idx:idx + width]
    argv += ["--output-format", "stream-json"]
    if "--verbose" not in argv:
        argv.append("--verbose")
    return argv, ("json" if fmt == "json" else "text")


def _is_print_mode(command: Sequence[str]) -> bool:
    return any(a in ("-p", "--print") or (a.startswith("-") and not a.startswith("--") and "p" in a[1:]
                                          and a[1:].isalpha()) for a in command)


def _strip_dashdash(cmd: list[str]) -> list[str]:
    return cmd[1:] if cmd and cmd[0] == "--" else cmd


def cmd_run(ns: argparse.Namespace) -> int:
    command = _strip_dashdash(list(ns.command))
    if not command:
        _warn("give the command after --, for example: windowmeter run -- claude -p \"fix the tests\"")
        return 2
    if not _is_print_mode(command):
        _warn("`run` wraps headless runs (claude -p). For interactive sessions use the status "
              "line instead: windowmeter setup")
        return 2
    argv, emulate = plan_run(command)
    rec = Recorder(L.ledger_path(ns.ledger), "stream")
    try:
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE)
    except FileNotFoundError:
        _warn(f"command not found: {argv[0]}")
        return 127

    def forward(signum: int, _frame: FrameType | None) -> None:
        if proc.poll() is None:
            proc.send_signal(signum)

    old = {s: signal.signal(s, forward) for s in (signal.SIGINT, signal.SIGTERM)}
    result: dict[str, Any] | None = None
    out = sys.stdout.buffer
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            if emulate == "stream":
                out.write(line)
                out.flush()
            event = rec.feed(line)
            if event is not None and event.get("type") == "result":
                result = event
        rc = proc.wait()
    finally:
        for s, h in old.items():
            signal.signal(s, h)
    if emulate == "text" and result is not None:
        text = result.get("result")
        if isinstance(text, str):
            out.write(text.encode() + (b"" if text.endswith("\n") else b"\n"))
    elif emulate == "json" and result is not None:
        out.write(json.dumps(result).encode() + b"\n")
    out.flush()
    return 128 - rc if rc < 0 else rc


def cmd_tap(ns: argparse.Namespace) -> int:
    rec = Recorder(L.ledger_path(ns.ledger), "stream")
    out = sys.stdout.buffer
    for line in sys.stdin.buffer:
        out.write(line)
        out.flush()
        rec.feed(line)
    return 0


# --------------------------------------------------------------------------- statusline

def default_statusline(sample: L.Sample | None, now: float) -> str:
    if sample is None:
        return "windowmeter: no rate-limit data yet"
    parts = []
    for name in L.WINDOWS:
        r = sample.windows.get(name)
        if r is None:
            continue
        label = {"five_hour": "5h", "seven_day": "7d", "spend_limit": "spend"}[name]
        part = f"{label} {r.pct:.0f}%"
        if name == "five_hour" and r.resets_at and r.resets_at > now:
            part += f" (resets in {dur(r.resets_at - now)})"
        parts.append(part)
    return " · ".join(parts)


def cmd_statusline(ns: argparse.Namespace) -> int:
    data = sys.stdin.buffer.read()
    sample: L.Sample | None = None
    try:
        payload = json.loads(data or b"{}")
        if isinstance(payload, dict):
            sample = L.from_statusline(payload)
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError, ValueError, TypeError, OverflowError):
        sample = None  # never break the status line over a reading we cannot parse
    if sample is not None:
        try:
            if L.should_record(sample, L.home() / "statusline-state.json", ns.min_interval):
                L.append(sample, L.ledger_path(ns.ledger))
        except OSError:
            pass  # never break the status line
    if ns.then:
        proc = subprocess.run(ns.then, shell=True, input=data)
        return proc.returncode
    print(default_statusline(sample, time.time()))
    return 0


# --------------------------------------------------------------------------- probe

PROBE_PROMPT = "Reply with the single word OK."


def take_probe(ledger: Path, model: str, claude: str, timeout: float) -> L.Sample | None:
    argv = [claude, "-p", PROBE_PROMPT, "--model", model, "--strict-mcp-config",
            "--output-format", "stream-json", "--verbose"]
    rec = Recorder(ledger, "probe")
    try:
        proc = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, timeout=timeout)
    except FileNotFoundError:
        _warn(f"command not found: {claude}")
        return None
    except subprocess.TimeoutExpired:
        _warn(f"probe timed out after {timeout:.0f}s")
        return None
    before = rec.recorded
    for line in proc.stdout.splitlines():
        rec.feed(line)
    if rec.recorded == before:
        _warn("the probe ran but Claude Code reported no rate-limit data "
              "(API-key billing has no usage windows; subscriptions do)")
        return None
    samples = L.load(ledger)
    return samples[-1] if samples else None


def cmd_probe(ns: argparse.Namespace) -> int:
    path = L.ledger_path(ns.ledger)
    sample = take_probe(path, ns.model, ns.claude, ns.timeout)
    if sample is None:
        return 1
    print(default_statusline(sample, time.time()))
    return 0


# --------------------------------------------------------------------------- status / rate / gate

def _prices(path: str | None) -> PriceBook:
    try:
        return PriceBook.from_file(path)
    except (OSError, ValueError) as e:
        raise SystemExit(f"windowmeter: --prices: {e}")


def cmd_status(ns: argparse.Namespace) -> int:
    now = time.time()
    # Check --root before the "no samples" early return: a typo'd root must fail the same way
    # whether or not the ledger has data yet (it used to exit 0 on an empty ledger).
    root = None if ns.no_estimate else _root(ns.root)
    samples = L.load(L.ledger_path(ns.ledger), since=now - 8 * 86400)
    if not samples:
        print("No samples yet. Take one now with `windowmeter probe`, or capture them as you work:\n"
              "  windowmeter run -- claude -p \"...\"     (headless runs)\n"
              "  windowmeter setup --write              (interactive sessions, via the status line)")
        return 0
    est = {}
    if root is not None:
        spends = load_spend(root, since=now - ns.since)
        for w in ("five_hour", "seven_day"):
            rep = analyze([s for s in samples if s.ts >= now - ns.since], spends, w, _prices(ns.prices))
            if rep.overall.usd > 0:
                est[w] = rep.overall
    paces = [p for p in (pace(samples, w, now) for w in L.WINDOWS) if p is not None]
    if ns.json:
        print(json.dumps({"now": now, "windows": [
            {"window": p.window, "pct": p.pct, "resets_at": p.resets_at, "sampled_at": p.sampled_at,
             "pp_per_hour": p.pp_per_hour, "limit_eta": p.eta,
             "estimate": est[p.window].to_json() if p.window in est else None} for p in paces]},
            indent=2))
        return 0
    for p in paces:
        print("\n".join(pace_lines(p, now, est.get(p.window))))
    return 0


def cmd_rate(ns: argparse.Namespace) -> int:
    now = time.time()
    since = now - ns.since
    samples = L.load(L.ledger_path(ns.ledger), since=since)
    spends = load_spend(_root(ns.root), since=since)
    group_by = None if ns.by == "none" else ns.by
    rep = analyze(samples, spends, ns.window, _prices(ns.prices), group_by)
    if ns.json:
        print(json.dumps({
            "window": rep.window, "samples": rep.samples, "instances": rep.instances,
            "intervals": len(rep.intervals), "runs": len(rep.runs),
            "overall": rep.overall.to_json(),
            "group_by": rep.group_by,
            "groups": {k: v.to_json() for k, v in rep.by_group.items()},
            "untracked": [{"t0": i.t0, "t1": i.t1, "delta_pp": i.delta} for i in rep.untracked],
            "unpriced_models": sorted(rep.unpriced),
        }, indent=2))
        return 0
    print(render_rate(rep, ns.intervals))
    return 0


def cmd_gate(ns: argparse.Namespace) -> int:
    path = L.ledger_path(ns.ledger)
    now = time.time()
    samples = [s for s in L.load(path, since=now - 8 * 86400) if ns.window in s.windows]
    latest = samples[-1] if samples else None
    if (latest is None or now - latest.ts > ns.max_age) and ns.probe:
        latest = take_probe(path, ns.model, ns.claude, ns.timeout)
        if latest is not None and ns.window not in latest.windows:
            latest = None
    label = LABELS.get(ns.window, ns.window)
    if latest is None or now - latest.ts > ns.max_age:
        age = "no sample" if latest is None else f"last sample {dur(now - latest.ts)} old"
        print(f"windowmeter gate: {label} window unknown ({age}; --max-age {dur(ns.max_age)})",
              file=sys.stderr)
        return EXIT_STALE
    r = latest.windows[ns.window]
    if r.resets_at is not None and r.resets_at <= now:
        print(f"windowmeter gate: {label} window has reset since the last sample; open",
              file=sys.stderr)
        return 0
    if r.pct >= ns.max:
        when = f", resets in {dur(r.resets_at - now)}" if r.resets_at else ""
        print(f"windowmeter gate: {label} window at {r.pct:.0f}% >= {ns.max:g}%{when}", file=sys.stderr)
        return EXIT_OVER
    if not ns.quiet:
        print(f"windowmeter gate: {label} window at {r.pct:.0f}% < {ns.max:g}%", file=sys.stderr)
    return 0


def cmd_log(ns: argparse.Namespace) -> int:
    samples = L.load(L.ledger_path(ns.ledger))[-ns.n:]
    now = time.time()
    for s in samples:
        ws = "  ".join(f"{n} {r.pct:5.1f}%" for n, r in s.windows.items())
        sid = (s.session_id or "-")[:8]
        print(f"{dur(now - s.ts):>7} ago  {s.source:<10} {sid:<8}  {ws}")
    if not samples:
        print(f"(ledger empty: {L.ledger_path(ns.ledger)})")
    return 0


# --------------------------------------------------------------------------- setup

def _self_command() -> str:
    exe = shutil.which("windowmeter")
    return "windowmeter" if exe else f"{shlex.quote(sys.executable)} -m windowmeter"


def plan_setup(settings: dict[str, Any], me: str) -> tuple[dict[str, Any] | None, str]:
    """Return (new statusLine value or None if unchanged, explanation)."""
    current = settings.get("statusLine")
    cmd = current.get("command") if isinstance(current, dict) else None
    if isinstance(cmd, str) and "windowmeter statusline" in cmd:
        return None, "the status line already goes through windowmeter"
    if isinstance(cmd, str) and cmd.strip():
        new_cmd = f"{me} statusline --then {shlex.quote(cmd)}"
        why = "your existing status line keeps working; windowmeter records the sample and runs it"
    else:
        new_cmd = f"{me} statusline"
        why = "no status line configured; windowmeter shows a compact usage line"
    new: dict[str, Any] = dict(current) if isinstance(current, dict) else {}
    new["type"] = "command"
    new["command"] = new_cmd
    return new, why


def _write_replacing(path: Path, text: str) -> None:
    """Replace ``path`` atomically, keeping its permission bits (a settings file often holds tokens in ``env``)."""
    tmp = path.with_suffix(".windowmeter.tmp")
    try:
        mode: int | None = stat.S_IMODE(path.stat().st_mode) if path.exists() else None
    except OSError:
        mode = None
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)  # never wider than the original, even briefly
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def cmd_setup(ns: argparse.Namespace) -> int:
    base = os.environ.get("CLAUDE_CONFIG_DIR")
    path = Path(ns.settings).expanduser() if ns.settings else \
        (Path(base).expanduser() if base else Path.home() / ".claude") / "settings.json"
    path = path.resolve()  # a symlinked settings file (dotfile managers) must stay a symlink
    try:
        settings = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (OSError, ValueError) as e:  # ValueError: bad JSON and non-UTF-8 bytes
        _warn(f"cannot read {path}: {e}")
        return 1
    if not isinstance(settings, dict):
        _warn(f"{path} is not a JSON object")
        return 1
    new, why = plan_setup(settings, _self_command())
    if new is None:
        print(f"{path}: {why}. Nothing to do.")
        return 0
    print(f"{path}:")
    print(f"  statusLine before: {json.dumps(settings.get('statusLine'))}")
    print(f"  statusLine after:  {json.dumps(new)}")
    print(f"  ({why})")
    if not ns.write:
        print("Dry run. Re-run with --write to apply (a timestamped backup is kept).")
        return 0
    settings["statusLine"] = new
    try:
        if path.exists():
            backup = path.with_name(f"{path.name}.windowmeter-{time.strftime('%Y%m%d-%H%M%S')}.bak")
            shutil.copy2(path, backup)
            print(f"  backup: {backup}")
        path.parent.mkdir(parents=True, exist_ok=True)
        _write_replacing(path, json.dumps(settings, indent=2, ensure_ascii=False) + "\n")
    except OSError as e:
        _warn(f"cannot write {path}: {e}; nothing was changed")
        return 1
    print("Written. New Claude Code sessions will record a sample whenever the status line refreshes.")
    return 0


# --------------------------------------------------------------------------- parser

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="windowmeter",
        description="Measure what share of your Claude usage window each session, model and "
                    "entrypoint really costs.")
    p.add_argument("--version", action="version", version=f"windowmeter {__version__}")
    p.add_argument("--ledger", help="sample ledger (default ~/.windowmeter/samples.jsonl, "
                                    "or $WINDOWMETER_LEDGER)")
    sub = p.add_subparsers(dest="cmd")

    r = sub.add_parser("run", help="run `claude -p ...` and record its usage-window sample")
    r.add_argument("command", nargs=argparse.REMAINDER, help="-- claude -p ...")
    r.set_defaults(func=cmd_run)

    t = sub.add_parser("tap", help="pass stream-json through stdin->stdout, recording samples")
    t.set_defaults(func=cmd_tap)

    s = sub.add_parser("statusline", help="status line command: record a sample, then show a line")
    s.add_argument("--then", help="your own status line command; gets the same stdin")
    s.add_argument("--min-interval", type=parse_duration, default=60.0,
                   help="record an unchanged reading at most this often per session (default 60s)")
    s.set_defaults(func=cmd_statusline)

    def probe_args(x: argparse.ArgumentParser) -> None:
        x.add_argument("--model", default="haiku", help="model for the probe request (default haiku)")
        x.add_argument("--claude", default="claude", help="Claude Code executable")
        x.add_argument("--timeout", type=positive_seconds, default=120.0)

    pr = sub.add_parser("probe", help="take a sample now with one tiny `claude -p` request")
    probe_args(pr)
    pr.set_defaults(func=cmd_probe)

    def data_args(x: argparse.ArgumentParser, default_since: str) -> None:
        x.add_argument("--since", type=positive_duration, default=parse_duration(default_since),
                       help=f"look back this far (default {default_since})")
        x.add_argument("--root", help="Claude Code projects dir (default ~/.claude/projects)")
        x.add_argument("--prices", help="JSON file overriding API prices per model")
        x.add_argument("--json", action="store_true", help="machine-readable output")

    st = sub.add_parser("status", help="where each window stands, pace, and what is left")
    data_args(st, "14d")
    st.add_argument("--no-estimate", action="store_true", help="skip reading transcripts")
    st.set_defaults(func=cmd_status)

    ra = sub.add_parser("rate", help="the exchange rate: window %% per API-equivalent dollar")
    data_args(ra, "30d")
    ra.add_argument("--window", default="five_hour", choices=list(L.WINDOWS))
    ra.add_argument("--by", default="model", choices=[*GROUPERS, "none"],
                    help="break the rate down by model (default), entrypoint or session")
    ra.add_argument("--intervals", action="store_true", help="list every interval")
    ra.set_defaults(func=cmd_rate)

    g = sub.add_parser("gate", help="exit 0 if the window is under --max, 1 if over, 3 if unknown")
    g.add_argument("--max", type=percent, required=True, help="threshold in percent, e.g. 80")
    g.add_argument("--window", default="five_hour", choices=list(L.WINDOWS))
    g.add_argument("--max-age", type=parse_duration, default=parse_duration("15m"),
                   help="treat samples older than this as unknown (default 15m)")
    g.add_argument("--probe", action="store_true", help="take a probe sample if the last one is stale")
    g.add_argument("-q", "--quiet", action="store_true", help="say nothing when the gate is open")
    probe_args(g)
    g.set_defaults(func=cmd_gate)

    lg = sub.add_parser("log", help="show the most recent samples")
    lg.add_argument("-n", type=positive_int, default=20)
    lg.set_defaults(func=cmd_log)

    su = sub.add_parser("setup", help="route the Claude Code status line through windowmeter")
    su.add_argument("--settings", help="settings.json to edit (default ~/.claude/settings.json)")
    su.add_argument("--write", action="store_true", help="apply (default is a dry run)")
    su.set_defaults(func=cmd_setup)
    return p


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    ns = parser.parse_args(argv)
    if not getattr(ns, "func", None):
        parser.print_help()
        return 0
    try:
        return int(ns.func(ns))
    except BrokenPipeError:
        return 0
    except KeyboardInterrupt:
        return 130
