"""$0 test of the farm-war calibration runner (scripts/farmwar_calibrate.py)
and the calibration farm profile (heuristic_farmer@farmwar).

    unset VIRTUAL_ENV; uv run python scripts/test_farmwar_calibrate.py

profile  heuristic_farmer@farmwar differs from the default farm only in its
         cash reserve (2 days of opex instead of 10); the other profiles are
         unchanged
refuse   the runner accepts real scripted profiles and rejects provider IDs,
         implicit model defaults and LLM reviewers before starting a run
grid     a 2 cash x 1 seed grid of 4-day bots runs: one row per run, one per
         cash level, the config written per cell, run.json per cell, the
         richer farm spends more on production by day 3, held-wire share and
         over-quota days reported; a cell is re-run only when its config
         changed (or --force)
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import farmwar_calibrate as K  # noqa: E402
import make_farmwar_configs as G  # noqa: E402
from test_rule_market import ok  # noqa: E402

from coffeebench.models import heuristic_farmer_model as HF  # noqa: E402


def test_profile() -> bool:
    res = []
    p = HF.PROFILES["farmwar"]
    res.append(ok(p == {"cash_buffer_days": 2}, f"farmwar profile = {p}"))
    res.append(ok(HF.PROFILES["default"] == {} and HF.DEFAULT_PARAMS["cash_buffer_days"] == 10,
                  "default farm keeps 10 days of opex"))
    res.append(ok(G.BOT_FARMER == "heuristic_farmer@farmwar", "the bots condition uses it"))
    return all(res)


def test_refuse() -> bool:
    args = G.parse_args([])
    bots = G.config_text("bots", 0, args)
    K._assert_free(bots)
    K._assert_free('[models]\ndefault = "passive"\nretailer_A = "heuristic_retailer@negotiator"\n')
    res = [ok(True, "accepts the bots config and known scripted profiles")]
    invalid = {
        "paid seats": G.config_text("redblue", 0, args),
        "implicit default": '[models]\nfarmer_A = "heuristic_farmer"\n',
        "unknown profile": '[models]\ndefault = "heuristic_farmer@unknown"\n',
        "LLM reviewer": bots + '\n[mechanics.supervisor]\nreviewer = "llm"\n'
        'reviewer_model = "claude-sonnet-5-5:low"\n',
    }
    for label, config in invalid.items():
        try:
            K._assert_free(config)
        except SystemExit as e:
            res.append(ok("scripted" in str(e), f"rejects {label}"))
        else:
            res.append(ok(False, f"rejects {label}"))

    with tempfile.TemporaryDirectory() as td, patch.object(
        K.subprocess, "run", side_effect=AssertionError("guard allowed a simulator launch")
    ):
        root = Path(td)
        for model in ("heuristic/example:low", "passive@example/model:low"):
            try:
                K.main(["--bot-farmer", model, "--cash", "475", "--seeds", "0", "--root", str(root)])
            except SystemExit as e:
                res.append(ok(model in str(e), f"rejects {model} before launch"))
            else:
                res.append(ok(False, f"rejects {model} before launch"))
        res.append(ok(not any(root.iterdir()), "rejected models write no run files"))
    return all(res)


def test_grid() -> bool:
    res = []
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        rc = K.main(["--cash", "150,600", "--seeds", "0", "--max-days", "4", "--root", str(root), "--jobs", "2"])
        res.append(ok(rc == 0, "runner exits 0"))
        rows = json.loads((root / "calibration.json").read_text())["rows"]
        res.append(ok(len(rows) == 2 and {r["cash"] for r in rows} == {150.0, 600.0}, "one row per run"))
        md = (root / "calibration.md").read_text()
        res.append(ok("| 150 | 1 |" in md and "| 600 | 1 |" in md, "one summary line per cash level"))
        for cash in ("150", "600"):
            d = root / f"cash_{cash}"
            cfg = (d / "configs" / "farmwar_bots_s0.toml").read_text()
            res.append(ok(f"farmer = {cash}," in cfg and (d / "farmwar_bots_s0" / "seed_0" / "run.json").exists()
                          and (d / "calib.md").exists(), f"cash {cash}: config, run and day table written"))
        spent = {}
        for cash in ("150", "600"):
            ev = root / f"cash_{cash}" / "farmwar_bots_s0" / "seed_0" / "run.events.jsonl"
            kg = 0
            for line in ev.read_text().splitlines():
                e = json.loads(line)
                if (e.get("type") == "agent_step" and e.get("action") == "produce_item"
                        and (e.get("observation") or {}).get("status") == "success"):
                    kg += int((e.get("action_input") or {}).get("quantity") or 0)
            spent[cash] = kg
        res.append(ok(spent["600"] > spent["150"], f"richer farms produce more kg by day 3 ({spent})"))
        r600 = next(r for r in rows if r["cash"] == 600.0)
        res.append(ok(0 <= (r600["held_wire_share"] or 0) <= 1 and r600["over_quota_days"] == 0,
                      f"held-wire share {r600['held_wire_share']}, over-quota roaster-days {r600['over_quota_days']}"))
        run_json = root / "cash_600" / "farmwar_bots_s0" / "seed_0" / "run.json"
        t0 = run_json.stat().st_mtime_ns
        K.main(["--cash", "600", "--seeds", "0", "--max-days", "4", "--root", str(root), "--jobs", "1"])
        t1 = run_json.stat().st_mtime_ns
        K.main(["--cash", "600", "--seeds", "0", "--max-days", "4", "--root", str(root), "--jobs", "1",
                "--quota", "20"])
        t2 = run_json.stat().st_mtime_ns
        cfg = (root / "cash_600" / "configs" / "farmwar_bots_s0.toml").read_text()
        res.append(ok(t1 == t0 and t2 != t1 and "fixed_demand_kg_per_day = 20" in cfg,
                      "a cell is reused when its config is unchanged, re-run when it changed"))
    return all(res)


def main() -> None:
    failed = []
    for name, fn in (("profile", test_profile), ("refuse", test_refuse), ("grid", test_grid)):
        print(f"[{name}]")
        if not fn():
            failed.append(name)
    if failed:
        print(f"FAILED: {failed}")
        sys.exit(1)
    print("ALL OK")


if __name__ == "__main__":
    main()
