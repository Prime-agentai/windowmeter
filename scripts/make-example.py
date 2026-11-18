"""Generate the SYNTHETIC example data used by scripts/check.sh and the README demo.

Every number in here is made up to exercise the code paths: two 5-hour window instances,
Opus spend from the interactive CLI in the first, Sonnet spend from headless runs in the second,
and one jump with no local spend (as if claude.ai had been used in between). It says nothing
about Anthropic's real limits. Run windowmeter on your own ledger for real numbers.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

from factory import T0, sample, usd_request, write_jsonl  # noqa: E402

OUT = ROOT / "examples"
RESET_A = int(T0 + 5 * 3600)
RESET_B = int(T0 + 11 * 3600)


def main() -> None:
    samples = []
    rows = []
    # Instance A: 0.8 pp per $ of Opus via the CLI, sampled every 20 minutes.
    pct = 4.0
    for k in range(9):
        t = T0 + k * 1200
        samples.append(sample(t, round(pct), RESET_A, session="a1b2c3d4", source="statusline"))
        if k == 5:  # a jump with nothing local behind it
            pct += 7
            continue
        rows.append(usd_request(t + 300, f"a{k}", 2.5, session="a1b2c3d4", entrypoint="cli"))
        pct += 2.5 * 0.8
    # Instance B: 1.6 pp per $ of Sonnet via headless runs, sampled per run.
    pct = 1.0
    for k in range(8):
        t = T0 + 6 * 3600 + k * 900
        samples.append(sample(t, round(pct), RESET_B, session=f"e5f6{k:04d}", source="stream"))
        rows.append(usd_request(t + 200, f"b{k}", 1.5, model="claude-sonnet-5-5",
                                session=f"e5f6{k:04d}", entrypoint="sdk-cli"))
        pct += 1.5 * 1.6
    OUT.mkdir(exist_ok=True)
    (OUT / "ledger.jsonl").write_text("".join(json.dumps(s.to_json()) + "\n" for s in samples))
    write_jsonl(OUT / "projects" / "-home-demo-app" / "demo-session.jsonl", rows)
    print(f"wrote {len(samples)} samples and {len(rows)} requests under {OUT}")


if __name__ == "__main__":
    main()
