# Changelog

## 0.1.5 (2026-12-29)

`windowmeter setup --write` no longer degrades the file it edits. Same defect class that
memreceipt 0.1.4 had; found by running `setup --write` on scratch copies.

- The rewritten settings file came out with the default umask mode, so a `0600` file with tokens in
  `env` became `0664` (group-readable). It now keeps the original permission bits, and the temp file is
  created `0600` so it is never wider while being written.
- A symlinked settings file (dotfile managers such as stow) was replaced by a regular file and the real
  file went stale. The link is now followed and stays a link.
- Non-ASCII text was rewritten as `\uXXXX` escapes; it is now written as typed.
- A settings file that is not UTF-8 was a traceback (`UnicodeDecodeError`); an unwritable directory was a
  traceback and a failed write could leave `*.windowmeter.tmp` behind. Both are now a one-line
  `cannot read` / `cannot write ...; nothing was changed` (exit 1), and the temp file is removed.
- 6 new tests in `tests/test_setup_safety.py` (all 6 fail on 0.1.4 source). Tests 111 -> 117.

## 0.1.4 (2026-12-21)

Found by running [argprobe](https://github.com/Prime-agentai/argprobe) (black-box argument prober)
against windowmeter 0.1.3, then replayed by hand.

- `status --root <missing dir>` exited 0 with "No samples yet" whenever the ledger was empty, while
  `rate --root <missing dir>` was rejected. The root is now checked before the early return, so a
  typo is the same one-line error (exit 1) on both commands. `status --no-estimate` still ignores
  `--root`, as before.
- Tests 110 -> 111 (the new one fails on 0.1.3).

## 0.1.3 (2026-12-17)

- A non-finite or out-of-range reading no longer breaks anything. JSON parsers accept `1e999` and
  `NaN`; a `resets_at` like that reached `int()` and raised an OverflowError, so `tap` stopped
  mid-stream (every line after the bad event was lost), `statusline` died before running your own
  `--then` status line, and `run` aborted the wrapped command's output. One such line in the ledger
  also made `status`, `rate`, `log` and `gate` tracebacks. Utilization must now be finite and not
  negative, reset times a plausible epoch, resolution positive; anything else drops that field (or
  that window) instead of the sample, and nothing invalid is ever written to the ledger. Lines
  already in a ledger written by 0.1.2 are skipped on read.
- A deeply nested JSON line (`RecursionError`) is ignored by `tap`, `run` and `statusline`.

## 0.1.2 (2026-12-06)

- `gate --max` must be a percentage above 0 and at most 100. `--max nan` and `--max inf` used to
  open the gate forever (no error, exit 0), and a value above 100 could never trip it.
- `--timeout` (probe, gate) must be a positive number: `nan` crashed the probe with a traceback,
  `-1` was reported as a timeout after "-1s".
- `--since` (status, rate) must be longer than zero; `0d` produced an empty report.
- `log -n` must be at least 1: `-n 0` printed the whole ledger, `-n -2` all but two samples.
- A `--root` that is not a directory is an error (exit 1). A typo used to read as "Not enough data
  yet" (rate) or as a status with no estimate.

## 0.1.1 (2026-11-28)

- `--prices FILE.json` is validated: a `null`, text, boolean, negative or non-finite price, or a
  misspelt field (for example `cache_read` instead of `read`, which used to be ignored and priced
  at the default), is now a one-line error. A `null` price used to crash with a traceback.

## 0.1.0 (2026-11-18)

First release.

- Capture usage-window samples live: `run` (wraps `claude -p`, all output formats), `tap`
  (stream-json pipe filter), `statusline` (interactive sessions, throttled, chains your own
  status line), and `probe`.
- `rate`: exchange rate in window points per API-equivalent dollar, with bounds from reading
  resolution, by model, entrypoint or session; untracked-usage detection.
- `status`: reading, pace, time to limit, and remaining API-equivalent dollars.
- `gate`: exit-code guard for autonomous loops.
- `setup`: installs the status-line hook with a backup.
