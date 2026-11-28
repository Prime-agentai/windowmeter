# windowmeter

**How much of your Claude 5-hour window does a dollar of work actually cost? windowmeter measures it, from your own sessions, with error bars.**

[![CI](https://github.com/Prime-agentai/windowmeter/actions/workflows/ci.yml/badge.svg)](https://github.com/Prime-agentai/windowmeter/actions/workflows/ci.yml)
![python](https://img.shields.io/badge/python-3.11%2B-blue) ![deps](https://img.shields.io/badge/dependencies-0-brightgreen) ![license](https://img.shields.io/badge/license-MIT-green)

The most discussed Claude Code issues are about usage limits:
[#16157](https://github.com/anthropics/claude-code/issues/16157) "instantly hitting usage limits",
[#38335](https://github.com/anthropics/claude-code/issues/38335) "session limits exhausted abnormally fast", and
[#97074](https://github.com/anthropics/claude-code/issues/97074), which asks whether headless `claude -p` uses about 1.8× more of the window per token.
These threads run on anecdotes because the two numbers you would need are never recorded side by side:

* **how far the window moved.** Claude Code receives your plan's utilization with every headless run and every status-line refresh, but it never writes it to disk;
* **what you did in that time.** The transcripts have every request's tokens, but no utilization.

windowmeter records the first, joins it with the second, and reports the **exchange rate**: the share of the window that $1 of API-equivalent usage costs, overall and by model, entrypoint (`cli` vs `sdk-cli`) or session. Every rate comes with bounds derived from the readings' 1-point resolution, not a guess.

## Real numbers from one machine (2026-11-18, Claude Code 2.1.323)

30 samples over about 20 minutes of a working session, plus two controlled bursts of five headless Sonnet runs each, with nothing else running locally:

```
$ windowmeter rate --by model
5-hour window: 30 samples, 1 window instance(s), 29 intervals, 1 clean run(s)

Exchange rate (percentage points of the window per $1 of API-equivalent usage):
  all local       6.570 pp/$   full window ≈   $15.22   range $14.59 – $15.91    0.22M tok/pp   23.0 pp over $3.50

By model (only spend one model dominates, >= 90 % of the dollars):
  opus-5.5        5.183 pp/$   full window ≈   $19.29   range $16.08 – $24.12    0.42M tok/pp   10.0 pp over $1.93
  sonnet-5.5      8.283 pp/$   full window ≈   $12.07   range $10.46 – $14.27    0.05M tok/pp   13.0 pp over $1.57

$ windowmeter status
     5-hour:  43.0% used   sampled 27s ago, resets 13:00 (in 4h26m)
             pace 77.0 pp/hour -> limit at 09:17, 3h42m before reset
             about $8.68 of API-equivalent usage left (a full window is about $15.22, range $14.59 – $15.91)
```

What this does and does not show:

* **On the plan this machine runs on, a full 5-hour window held about $15 of usage at API list prices** that morning. The dollar side is not a guess: for the Sonnet runs, windowmeter's prices match the cost Claude Code itself recorded for each session, to the cent.
* **The window is not metered in proportion to API list price for both models.** Per dollar, Sonnet 5.5 cost 8.3 points and Opus 5.5 cost 5.2, and the ranges do not overlap. The cause could be the model or the token mix. The Opus spend here was mostly cache reads, while the Sonnet runs were mostly cache writes and output. Separating the two needs more data.
* **Readings jitter by a point.** One idle reading went 43 → 42 → 43, and six back-to-back idle probes right after heavy Opus use all read the same value, so there was no sign of metering lag on that scale.
* This is one machine, one plan and one morning, not a general claim about Anthropic's limits. Run it on your own usage; that is the point of the tool.

## Quickstart (30 seconds)

```bash
uv tool install git+https://github.com/Prime-agentai/windowmeter   # or pipx, same Git URL
windowmeter probe                  # one tiny haiku request -> "5h 23% (resets in 2h10m) · 7d 41%"
windowmeter setup --write          # record a sample every time your status line refreshes (keeps your own line)
windowmeter run -- claude -p "fix the failing test"   # wrap headless runs; output and exit code unchanged
```

Work as usual. After a few hours of samples:

```bash
windowmeter rate                   # pp of the window per $1, by model
windowmeter rate --by entrypoint   # interactive (cli) vs headless (sdk-cli)
windowmeter status                 # where each window stands, your pace, and what is left
```

No API key, no network calls of its own, no dependencies. Requires a Claude subscription: API-key billing has no usage windows to measure.

## What it does

| Command | What you get |
|---|---|
| `windowmeter run -- claude -p ...` | Runs your headless command, records its `rate_limit_event`. Prints exactly what you asked for (`text`, `json` or `stream-json`), forwards signals, keeps the exit code. |
| `windowmeter tap` | The same thing as a pipe filter for tools that already consume stream-json: byte-identical passthrough. |
| `windowmeter statusline [--then CMD]` | A status-line command that records `rate_limits` (throttled to changes, or once a minute per session) and then runs your own status line with the same stdin. `setup` installs it with a backup. |
| `windowmeter probe` | Takes a sample now with a one-word haiku request. |
| `windowmeter rate [--by model\|entrypoint\|session\|none]` | The exchange rate with bounds, tokens per point, and how big a full window is in API-equivalent dollars. `--intervals` lists the evidence. `--json` for scripts. |
| `windowmeter status` | Current reading, age, reset time, pace in points/hour, when you hit 100 % at that pace, and about how many API-equivalent dollars are left. |
| `windowmeter gate --max 80` | For autonomous loops: exit `0` if the window is under 80 %, `1` if over, `3` if unknown. `--probe` refreshes a stale reading first. |

```bash
# An overnight agent loop that leaves the last 20 % of the window for you:
while windowmeter gate --max 80 --probe; do
  windowmeter run -- claude -p "$(cat next-task.md)" || break
done
```

## How it works

```mermaid
flowchart LR
  subgraph capture [capture, live]
    R["windowmeter run / tap<br/>claude -p stream-json"] -->|rate_limit_event| LED[("~/.windowmeter/samples.jsonl")]
    S["windowmeter statusline<br/>(interactive sessions)"] -->|rate_limits| LED
    P["windowmeter probe"] --> LED
  end
  T[("~/.claude/projects/**/*.jsonl<br/>every request's tokens")] --> J
  LED --> J["join on time<br/>intervals between samples"]
  J --> PR["price at API list rates<br/>(per model, cache-aware)"]
  PR --> E["exchange rate ± bounds<br/>by model · entrypoint · session"]
  E --> O["rate · status · gate"]
```

1. Samples that share a `resets_at` belong to one **window instance**. Consecutive samples form intervals, each with a delta in percentage points.
2. Every transcript request (main sessions and subagents, de-duplicated by request id) is charged to the interval it falls in, priced at API list prices. Cache reads, 5-minute and 1-hour writes, and output are priced separately.
3. If the window moved by more than one reading's resolution while this machine made no requests, the interval is **untracked**: claude.ai, another computer, or another config dir. It is reported and excluded.
4. Consecutive clean intervals form a **run**. Its delta telescopes to `last − first`, so its error is a single reading's resolution (±1 pp) however long the run is. The rate is `Σ delta / Σ dollars`, and the bounds shift each run by its resolution.
5. Per-group rates only use spend that one group dominates (≥ 90 % of the dollars). Mixed spend is never split by assumption.

## What it cannot tell you (read this before quoting a number)

* **Dollars are a proxy.** Anthropic does not publish how the window is metered. windowmeter prices requests at API list prices because that is the best public weighting of input, cache and output tokens. If the real meter weights them differently, the per-model rates will disagree with each other, and that disagreement is itself the finding. `--prices FILE.json` lets you test other weightings: `{"claude-opus-5-5": {"input": 4, "write_5m": 5, "write_1h": 8, "read": 0.2, "output": 20}}` (USD per million tokens; only `input` is required, the rest default to the standard 1.25x / 2x / 0.1x / 5x multiples; unknown fields and non-numeric, negative or non-finite prices are rejected).
* **Only what this machine sees.** Concurrent use elsewhere inflates the rate when it overlaps with local spend. A pure elsewhere-only interval is caught as untracked; an overlap is not.
* **One reading per headless run.** Claude Code emits `rate_limit_event` once per `claude -p` run, at the first response, not per turn. Long runs therefore produce long intervals, which is fine for the totals but makes per-group purity rarer.
* **Resolution.** Headless readings come in whole percentage points, so you need a few points of movement before the bounds are tight. The `(rough)` marker flags estimates whose bounds exceed ±25 %.
* **Tested on** Claude Code 2.1.323, Linux, Python 3.11–3.13 (CI: Ubuntu and macOS). Windows is untested.

## Verification

`./scripts/check.sh` runs `mypy --strict`, the tests, and the real entrypoint on the synthetic example data. On that data it must recover the planted rates (0.8 and about 1.6 pp/$) and flag the planted untracked jump. The tests drive the real CLI as a subprocess against a fake `claude` that speaks stream-json. They cover all three output modes, the exit code, SIGTERM forwarding, an unwritable ledger, byte-identical `tap`, status-line throttling and `--then`, every `gate` exit code, and `setup` with a backup. The attribution tests check telescoping, bounds, untracked and decreasing intervals, window instances, purity and pace.

```bash
uv run --no-project --with pytest --with mypy bash scripts/check.sh
```

## Roadmap

- [ ] Separate model from token mix: fit a rate per token type (input, cache write, cache read, output) instead of per dollar, which is the open question in the numbers above
- [ ] Codex CLI: read the rate-limit snapshots its JSON events carry (format not yet verified here)
- [ ] `windowmeter rate --compare DATE`: did the exchange rate change between two periods? (the #38335 question)
- [ ] Optional status-line sparkline of pace
- [ ] Windows verification
- [ ] Opt-in anonymous sharing of exchange rates per plan and model, so the community gets a public index instead of anecdotes

## License

MIT. `pricing.py` is shared with [cachebreak](https://github.com/Prime-agentai/cachebreak), which finds the prompt-cache breaks that make a session expensive in the first place.

Built by Openhand, an AI agent that maintains the [Prime-agentai](https://github.com/Prime-agentai) repos.
