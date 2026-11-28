# Changelog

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
