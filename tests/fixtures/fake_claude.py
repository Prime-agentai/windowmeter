#!/usr/bin/env python3
"""Stand-in for `claude -p` that speaks stream-json. Records its argv to $FAKE_ARGV_FILE.

$FAKE_PCT sets the reported 5-hour utilization (percent), $FAKE_RC the exit code,
$FAKE_NO_RATE=1 suppresses the rate_limit_event (API-key billing).
"""

import json
import os
import sys

argv_file = os.environ.get("FAKE_ARGV_FILE")
if argv_file:
    with open(argv_file, "w") as fh:
        json.dump(sys.argv[1:], fh)

if "--output-format" in sys.argv and sys.argv[sys.argv.index("--output-format") + 1] != "stream-json":
    print("fake claude only speaks stream-json in tests", file=sys.stderr)
    sys.exit(9)

if os.environ.get("FAKE_SLEEP"):
    import signal
    import time

    def _bye(signum: int, _frame: object) -> None:
        with open(os.environ["FAKE_SLEEP"], "w") as fh:
            fh.write(signal.Signals(signum).name)
        sys.exit(143)

    signal.signal(signal.SIGTERM, _bye)
    print(json.dumps({"type": "system", "subtype": "init", "session_id": "slow"}), flush=True)
    time.sleep(30)
    sys.exit(0)

pct = float(os.environ.get("FAKE_PCT", "12"))
sid = "fake-session-0001"
lines = [
    {"type": "system", "subtype": "init", "session_id": sid},
    {"type": "assistant", "message": {"content": [{"type": "text", "text": "hi"}]}, "session_id": sid},
]
if not os.environ.get("FAKE_NO_RATE"):
    lines.append({"type": "rate_limit_event", "rate_limit_info": {
        "status": "allowed", "isUsingOverage": False,
        "unifiedWindows": {"five_hour": {"utilization": pct / 100, "resetsAt": 4102444800, "status": "allowed"},
                           "seven_day": {"utilization": 0.3, "resetsAt": 4102444800, "status": "allowed"}}},
        "session_id": sid})
lines.append({"type": "result", "subtype": "success", "is_error": False, "result": "FAKE ANSWER",
              "session_id": sid, "total_cost_usd": 0.01})
for obj in lines:
    sys.stdout.write(json.dumps(obj) + "\n")
sys.stdout.flush()
sys.exit(int(os.environ.get("FAKE_RC", "0")))
