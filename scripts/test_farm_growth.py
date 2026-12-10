"""$0 test of the farm-war growth loops `[mechanics.farm_upgrade]` and
`[mechanics.scale_cost]` (coffeebench/farm_growth.py).

A scripted farm-war game (heuristic farms, roasters, retailers) is stopped at
day 1, farmer_A buys upgrades by hand, the game runs on to the ready day, and
the larger daily cap, inventory cap and tiered growing cost are checked; then
the game finishes and the events are read.

    unset VIRTUAL_ENV; uv run python scripts/test_farm_growth.py
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from coffeebench import main as main_mod  # noqa: E402

BASE = ROOT / "experiments" / "farmwar" / "farmwar_allsonnet_s0.toml"
TABLES = """
[mechanics.farm_upgrade]
enabled = true
capex = 250
extra_kg_per_day = 20
inventory_cap_bonus_kg = 40
build_days = 2
max_upgrades = 3

[mechanics.scale_cost]
enabled = true
tiers = [[30, 1.40], [60, 1.10]]
"""
MODELS = ",".join([f"farmer_{x}:heuristic_farmer" for x in "ABCD"]
                  + ["roaster_A:heuristic_roaster_v2", "roaster_B:heuristic_roaster_v2",
                     "retailer_A:heuristic_retailer", "retailer_B:heuristic_retailer"])
FAILS: list[str] = []


def ck(cond, msg):
    print(("  ok  " if cond else "  FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def build(tmp: Path, tables: str):
    cfg = tmp / "fg.toml"
    cfg.write_text(BASE.read_text().replace('name = "farmwar_allsonnet_s0"', 'name = "fg_test"') + tables)
    argv = sys.argv
    sys.argv = ["coffeebench.main", "--config", str(cfg), "--max_days", "7", "--models", MODELS,
                "--output-root", str(tmp / "out")]
    try:
        args = main_mod.parse_args()
    finally:
        sys.argv = argv
    with contextlib.redirect_stdout(io.StringIO()):
        return main_mod.build_run(args)


def run_to(env, day: int, resume_from: int | None = None):
    env.checkpoint_hook = lambda e, d: d == day
    if resume_from is not None:
        env._resume_day = resume_from
    with contextlib.redirect_stdout(io.StringIO()):
        asyncio.run(env.run(resume=resume_from is not None))
    env.time_manager.virtual_min = day * 1440 + 600


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        # --- off: no tool, no prompt text
        env, _, _ = build(tmp, "")
        ck("buy_farm_upgrade" not in [t.__name__ for t in env.agents["farmer_A"].tools], "off: no upgrade tool")
        ck("Farm upgrade:" not in env.agents["farmer_A"].system_prompt, "off: no prompt text")

        env, out, events = build(tmp, TABLES)
        fa = env.business_apps["farmer_A"]
        ck("buy_farm_upgrade" in [t.__name__ for t in env.agents["farmer_A"].tools], "farms get buy_farm_upgrade")
        ck("buy_farm_upgrade" not in [t.__name__ for t in env.agents["roaster_A"].tools], "roasters do not")
        p = env.agents["farmer_A"].system_prompt
        ck("Farm upgrade: a farmer may call `coffee buy_farm_upgrade` up to 3 times" in p, "prompt states the upgrade")
        ck("each kg beyond 30 kg grown that day costs $1.40" in p and "the first 30 kg grown in a day cost $2/kg" in p,
           "prompt states the cost tiers")
        ck(env.business_apps["roaster_A"].buy_farm_upgrade()["status"] == "error", "a roaster is refused")

        run_to(env, 1)
        cap0 = fa._inventory_cap_kg()
        fa.cash = 600.0
        r = fa.buy_farm_upgrade()
        ck(r["status"] == "success" and r["ready_day"] == 3 and abs(fa.cash - 350.0) < 1e-9, f"upgrade bought {r}")
        ck(fa.buy_farm_upgrade()["upgrades_owned"] == 2, "a second upgrade stacks")
        fa.cash = 600.0
        ck(fa.buy_farm_upgrade()["status"] == "success", "third upgrade")
        ck(fa.buy_farm_upgrade()["status"] == "error", "a fourth is refused")
        ck(fa._inventory_cap_kg() == cap0, "inventory cap unchanged before the ready day")
        used = env._production_used_today.get("farmer_A::green_coffee_kg", 0)
        if used < 30:
            r = fa.produce_item("green_coffee_kg", 31 - used)
            ck(r["status"] == "error", "growing past 30 kg refused before the ready day")

        run_to(env, 3, resume_from=1)
        ck(fa._inventory_cap_kg() == cap0 + 120, f"inventory cap +120 from the ready day ({fa._inventory_cap_kg()})")
        fa.cash = 1000.0
        fa.inventory_cap_overrides = {"farmer": 10_000}  # room to grow the full day's cap
        used = env._production_used_today.get("farmer_A::green_coffee_kg", 0)
        r = fa.produce_item("green_coffee_kg", 90 - used)
        exp = round(sum(2.0 if k < 30 else 1.40 if k < 60 else 1.10 for k in range(used, 90)), 2)
        ck(r["status"] == "success" and abs(r["total_cost"] - exp) < 0.01,
           f"tiered cost: {r.get('total_cost')} == {exp} ({used} kg grown earlier today)")
        ck(fa.produce_item("green_coffee_kg", 1)["status"] == "error", "the 90 kg/day cap holds")
        obs = env._format_observation("farmer_A", 3, None)
        ck("Farm upgrades: 3 active; your green_coffee_kg cap today is 90 kg/day." in obs, "morning line")
        fb = env.business_apps["farmer_B"]
        used_b = env._production_used_today.get("farmer_B::green_coffee_kg", 0)
        ck(used_b >= 30 or fb.produce_item("green_coffee_kg", 31 - used_b)["status"] == "error",
           "a farm without upgrades keeps 30 kg/day")

        env.checkpoint_hook = None
        env._resume_day = 3
        with contextlib.redirect_stdout(io.StringIO()):
            asyncio.run(env.run(resume=True))
            env.save_trajectory(out)
        if env.event_logger is not None:
            env.event_logger.close()
        evs = [json.loads(x) for x in Path(events).read_text().splitlines() if x.strip()]
        ups = [e for e in evs if e.get("type") == "farm_upgrade_bought"]
        ck(len(ups) == 3 and all(k in ups[0] for k in ("day", "agent_id", "capex", "ready_day",
                                                        "extra_kg_per_day", "upgrades_owned")),
           f"3 farm_upgrade_bought events with their fields ({len(ups)})")
        ck(Path(out).exists(), "run.json written")
    print("ALL OK" if not FAILS else f"FAILED: {len(FAILS)}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
