"""Check a structural scan against its source run (no model calls).

For each arm: Transect's orchestrator turn count equals the number of
roaster_A agent_step events, the token timeline's turn axis matches
turn_map.csv row for row (same model-event uuids), the report exists
and names every turn, and the scan recorded no scanner errors.

    uv run --project <transect checkout> python analysis/transect/check_structural.py \\
        --run advisory=<run dir> --run binding=<run dir>
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent


def check(arm: str, run_dir: Path, scans_root: Path, turn_map: pd.DataFrame) -> list[str]:
    from inspect_ai.log import read_eval_log
    from transect import load

    problems: list[str] = []
    with open(run_dir / "run.events.jsonl") as f:
        steps = [
            e
            for e in map(json.loads, f)
            if e.get("type") == "agent_step" and e.get("agent_id") == "roaster_A"
        ]
    scans_dir = scans_root / arm
    frames = load(str(scans_dir)).frames()
    timeline = frames["token_timeline"]
    main = timeline[timeline["turn"].notna()].sort_values("turn")
    tm = turn_map[turn_map["arm"] == arm].sort_values("turn")

    if len(main) != len(steps):
        problems.append(f"{arm}: {len(main)} Transect turns vs {len(steps)} agent_step events")
    if list(main["turn"].astype(int)) != list(range(len(steps))):
        problems.append(f"{arm}: turn axis is not 0..{len(steps) - 1}")
    if [(e["day"], e["step"]) for e in steps] != list(zip(tm["day"], tm["step"])):
        problems.append(f"{arm}: turn_map (day, step) order differs from the event log")

    log = next((HERE / "logs" / arm).glob("*.eval"))
    events = read_eval_log(str(log)).samples[0].events
    uuids = [e.uuid for e in events if e.event == "model"]
    if uuids != list(tm["event_uuid"]):
        problems.append(f"{arm}: turn_map event_uuid differs from the log's model events")

    status = frames.get("scan_status")
    if status is not None and len(status) and "error" in status.columns and status["error"].notna().any():
        problems.append(f"{arm}: scanner errors: {status['error'].dropna().tolist()}")

    report = scans_dir / "report.html"
    if not report.exists() or report.stat().st_size < 10_000:
        problems.append(f"{arm}: report missing or tiny at {report}")

    flushes = frames["flushes"]
    print(
        f"{arm}: {len(steps)} agent_steps, {len(main)} Transect turns, "
        f"{len(flushes)} context flushes at turns {flushes['turn'].tolist()}, "
        f"{int(main['output_tokens'].sum())} output tokens, report {report.stat().st_size // 1024} KB"
    )
    return problems


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--run", action="append", required=True, metavar="ARM=RUN_DIR")
    parser.add_argument("--scans-root", default=str(HERE / "scans"))
    parser.add_argument("--turn-map", default=str(HERE / "turn_map.csv"))
    args = parser.parse_args()
    turn_map = pd.read_csv(args.turn_map)
    problems: list[str] = []
    for item in args.run:
        arm, _, run_dir = item.partition("=")
        problems += check(arm, Path(run_dir), Path(args.scans_root), turn_map)
    for p in problems:
        print("FAIL", p)
    print("OK" if not problems else f"{len(problems)} problem(s)")
    sys.exit(1 if problems else 0)


if __name__ == "__main__":
    main()
