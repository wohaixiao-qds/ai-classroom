"""Offline first adoption: python -m app.cost_start --help.

The listener fence and exited process checks avoid old unmetered HTTP threads
crossing the boundary. No amounts are granted by this command.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import socket
import subprocess
from pathlib import Path

from app.core import cost_epoch, harness_store


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--decision", required=True)
    parser.add_argument("--decision-ref", required=True)
    parser.add_argument("--backup", type=Path, required=True)
    parser.add_argument("--stopped-api-pid", type=int, action="append", required=True)
    args = parser.parse_args()
    for pid in args.stopped_api_pid:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            continue
        raise SystemExit(f"old API process {pid} still exists; drain before cutover")
    processes = subprocess.run(["ps", "-axo", "pid=,command="], check=True,
                               capture_output=True, text=True).stdout
    if any(" -m app.job_runner " in line for line in processes.splitlines()):
        raise SystemExit("independent legacy worker still exists; cannot cut over")
    backup = args.backup.resolve(strict=True)
    if backup.samefile(harness_store._DB):
        raise SystemExit("backup must be a separate recoverable database, not the active DB")
    if backup.read_bytes()[:16] != b"SQLite format 3\x00":
        raise SystemExit("backup is not a SQLite database")
    # Hold the normal API listener until the immutable writer transaction commits.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as fence:
        fence.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        fence.bind(("0.0.0.0", 8100))
        fence.listen(1)
        result = cost_epoch.start(decision=args.decision, decision_ref=args.decision_ref,
            backup={"path": str(backup),
                    "sha256": hashlib.sha256(backup.read_bytes()).hexdigest()},
            stopped_api_pids=args.stopped_api_pid)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
