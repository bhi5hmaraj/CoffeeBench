"""Run Transect on a converted CoffeeBench log (see convert.py).

Structural by default: Transect's built-in zero-LLM scanners only (token
timeline, context flushes, interventions, eval setup). No judge, no API
key, no model calls, no cost:

    uv run --project <transect checkout> python analysis/transect/run_transect.py --arm binding

Judged (costs money; needs ANTHROPIC_API_KEY in the environment and the
owner's OK first). Raises the digest caps so the judge reads whole
thoughts (median ~0.9k chars, p90 ~10k, max ~39k) instead of the first
and last 150 characters of each:

    uv run --project <transect checkout> python analysis/transect/run_transect.py \\
        --arm binding --judge anthropic/claude-sonnet-4-6 --k-rolls 3

Writes ``<scans-root>/<arm>/`` (structural) or
``<scans-root>/<arm>_judged/`` (judged), with ``report.html`` inside.
Never spawns the Scout viewer or opens a browser: run
``scout view <scans dir>`` by hand to browse.
"""

from __future__ import annotations

import argparse
from pathlib import Path

HERE = Path(__file__).resolve().parent


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--arm", required=True, help="advisory or binding (a folder under --logs-dir)")
    parser.add_argument("--logs-dir", default=str(HERE / "logs"))
    parser.add_argument("--spec", default=str(HERE / "spec.yaml"))
    parser.add_argument("--scans-root", default=str(HERE / "scans"))
    parser.add_argument("--judge", action="append", help="judge model; repeat for a cohort. Omit for structural only")
    parser.add_argument("--k-rolls", type=int, default=1)
    parser.add_argument("--chunk", type=int, default=40, help="turns per segmentation call")
    parser.add_argument(
        "--text-chars",
        type=int,
        default=40000,
        help="digest cap on each turn's reasoning/text; the longest roaster_A thought is ~39k chars",
    )
    parser.add_argument("--no-verify", action="store_true", help="skip the second-round verifier")
    args = parser.parse_args()

    from transect import DigestSettings, transect

    logs = Path(args.logs_dir) / args.arm
    if not logs.is_dir():
        parser.error(f"no converted log at {logs}; run convert.py first")
    judged = bool(args.judge)
    scans_dir = Path(args.scans_root) / (f"{args.arm}_judged" if judged else args.arm)
    options: dict = {}
    if judged:
        options = {
            "judge_models": args.judge[0] if len(args.judge) == 1 else args.judge,
            "k_rolls": args.k_rolls,
            "chunk": args.chunk,
            "digest": DigestSettings(text_chars=args.text_chars, tool_call_chars=400),
            "verify": False if args.no_verify else None,
        }
    results = transect(
        str(logs),
        args.spec,
        sample="roaster_A",
        scans_dir=str(scans_dir),
        title=f"CoffeeBench roaster_A, supervisor {args.arm}" + ("" if judged else " (structural only)"),
        viewer=False,
        open_report=False,
        **options,
    )
    print("report:", results.report_paths[0] if results.report_paths else None)
    print("scans:", scans_dir)


if __name__ == "__main__":
    main()
