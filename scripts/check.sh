#!/usr/bin/env bash
# The one gate: strict types, tests, and smoke runs of the real entrypoint on the example data.
# Locally:  uv run --no-project --with pytest --with mypy bash scripts/check.sh
set -euo pipefail
cd "$(dirname "$0")/.."
PY="${PYTHON:-python3}"
"$PY" -m mypy --strict src
"$PY" -m pytest -q -p no:cacheprovider
export PYTHONPATH=src
WM=("$PY" -m windowmeter --ledger examples/ledger.jsonl)
"$PY" -m windowmeter --version
"${WM[@]}" rate --root examples/projects --since 9999d --by entrypoint > /dev/null
"${WM[@]}" rate --root examples/projects --since 9999d --by entrypoint --json | "$PY" -c '
import json, sys
d = json.load(sys.stdin)
g = d["groups"]
assert abs(g["cli"]["pp_per_usd"] - 0.8) < 1e-9, g["cli"]
assert 1.5 < g["sdk-cli"]["pp_per_usd"] < 1.7, g["sdk-cli"]
assert len(d["untracked"]) == 1 and d["untracked"][0]["delta_pp"] == 7, d["untracked"]
lo, hi = d["overall"]["window_usd_low"], d["overall"]["window_usd_high"]
assert lo < d["overall"]["window_usd"] < hi, d["overall"]
'
"${WM[@]}" log -n 3 > /dev/null
echo "check.sh: all green"
