# Changelog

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
