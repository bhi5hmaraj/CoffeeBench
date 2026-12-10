"""$0 test of coffee quality (`[mechanics.quality]`, coffeebench.quality).

A short farm-war game on scripted seats (heuristic farms, roasters and
retailers) is stopped at a morning, quality is bought by hand, the averages
and the consumer share factor are checked, and the game is finished. Checks:
the tool and the prompt paragraph (and their absence when off), the cash and
the ledger of an investment, the cap and the refusals, the delayed score, the
weighted averages (production, delivery, roasting), the share factor and its
clip, the views and the morning lines, a pickle round trip of the state, the
events, and that the run completes.

    unset VIRTUAL_ENV; uv run python scripts/test_quality.py
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import io
import json
import pickle
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from coffeebench import main as main_mod  # noqa: E402
from coffeebench import mechanics as mech_mod  # noqa: E402
from coffeebench import quality as quality_mod  # noqa: E402

BASE = ROOT / "experiments" / "farmwar" / "farmwar_allsonnet_s0.toml"
QUALITY_TABLE = """
[mechanics.quality]
enabled = true
start_score = 70
points_per_100_usd = 5
max_score = 95
build_days = 2
share_exponent = 2
"""
MODELS = ",".join(
    [f"farmer_{x}:heuristic_farmer" for x in "ABCD"]
    + ["roaster_A:heuristic_roaster_v2", "roaster_B:heuristic_roaster_v2",
       "retailer_A:heuristic_retailer", "retailer_B:heuristic_retailer"]
)
STOP_DAY = 3
MAX_DAYS = 10


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def build(tmp: Path, table: str, name: str, max_days: int = MAX_DAYS):
    cfg = tmp / f"{name}.toml"
    text = BASE.read_text().replace('name = "farmwar_allsonnet_s0"', f'name = "{name}"')
    cfg.write_text(text + table)
    argv = sys.argv
    sys.argv = ["coffeebench.main", "--config", str(cfg), "--max_days", str(max_days), "--models", MODELS,
                "--output-root", str(tmp / name)]
    try:
        args = main_mod.parse_args()
    finally:
        sys.argv = argv
    with contextlib.redirect_stdout(io.StringIO()):
        env, out, events = main_mod.build_run(args)
    return env, out, events


def tool_names(agent) -> list[str]:
    return [t.__name__ for t in agent.tools] if hasattr(agent, "tools") else []


def close(a: float, b: float, eps: float = 1e-6) -> bool:
    return abs(float(a) - float(b)) < eps


def main() -> int:
    # --- spec parsing
    check(mech_mod.parse({"quality": {"enabled": False}}).get("quality") is None, "disabled table parsed as on")
    check("quality" not in mech_mod.parse({"festivals": []}), "quality on without a table")
    q = mech_mod.parse({"quality": {"enabled": True}})["quality"]
    check(q["start_score"] == 70 and q["points_per_100_usd"] == 5 and q["max_score"] == 95
          and q["build_days"] == 2 and q["share_exponent"] == 2, f"defaults wrong: {q}")
    for bad in ({"enabled": True, "bogus": 1}, {"enabled": True, "max_score": 60},
                {"enabled": True, "points_per_100_usd": 0}):
        try:
            mech_mod.parse({"quality": bad})
        except ValueError:
            pass
        else:
            raise AssertionError(f"bad table accepted: {bad}")

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        # --- OFF: no tool, no paragraph, no state
        env0, _, _ = build(tmp, "", "farmwar_quality_off", max_days=3)
        check("invest_in_quality" not in tool_names(env0.agents["farmer_A"]), "tool offered when off")
        check("Coffee quality" not in env0.agents["farmer_A"].system_prompt, "prompt paragraph when off")
        check(env0.business_apps["farmer_A"].invest_in_quality(100)["status"] == "error", "invest worked when off")
        check(quality_mod.share_factor(env0, "retailer_A", "roasted_coffee_kg") == 1.0, "share factor when off")
        lst = env0.business_apps["roaster_A"].view_listings()
        check(all("seller_avg_quality" not in r for r in lst["listings"]), "listing quality when off")
        check("quality" not in env0.business_apps["farmer_A"].view_dashboard(), "dashboard quality when off")

        # --- ON
        env, out, events_path = build(tmp, QUALITY_TABLE, "farmwar_quality_test")
        for aid in ("farmer_A", "farmer_D"):
            check("invest_in_quality" in tool_names(env.agents[aid]), f"{aid} lacks invest_in_quality")
        for aid in ("roaster_A", "retailer_B"):
            check("invest_in_quality" not in tool_names(env.agents[aid]), f"{aid} has invest_in_quality")
        for aid in ("farmer_A", "roaster_A", "retailer_A"):
            p = env.agents[aid].system_prompt
            for s in ("Coffee quality", "invest_in_quality", "(q / 70)^2", "between 0.5 and 2",
                      "(h·a + n·q) / (h + n)", "view_listings"):
                check(s in p, f"{aid} prompt lacks {s!r}")

        # --- play to the stop day on scripted seats
        env.checkpoint_hook = lambda e, day: day == STOP_DAY
        with contextlib.redirect_stdout(io.StringIO()):
            res = asyncio.run(env.run())
        check(res.get("stopped_at_day") == STOP_DAY, f"did not stop at day {STOP_DAY}: {res}")
        env.time_manager.virtual_min = STOP_DAY * 1440 + 10 * 60  # mid-morning of the stop day
        for aid in ("farmer_A", "farmer_B", "roaster_A", "retailer_A"):
            for item in ("green_coffee_kg", "roasted_coffee_kg"):
                check(close(quality_mod.average(env, aid, item), 70), f"{aid} {item} not at 70 before investing")

        # invest: cash, ledger, delayed score
        fa = env.business_apps["farmer_A"]
        cash0 = fa.cash
        r = fa.invest_in_quality(100)
        check(r["status"] == "success", f"invest refused: {r}")
        check(close(fa.cash, cash0 - 100), "invest cash wrong")
        check(r["effective_day"] == STOP_DAY + 2 and close(r["quality_score_from_effective_day"], 75), f"{r}")
        check(close(quality_mod.farm_score(env, "farmer_A", STOP_DAY), 70), "score moved before build_days")
        check(close(quality_mod.farm_score(env, "farmer_A", STOP_DAY + 1), 70), "score moved before build_days")
        check(close(quality_mod.farm_score(env, "farmer_A", STOP_DAY + 2), 75), "score not up on effective day")
        led = [e for e in env.truth_ledger["farmer_A"] if "quality investment" in (e.memo or "")]
        check(sorted(e.entry_type for e in led) == ["cash_out", "operating_expense"]
              and all(close(e.amount, 100) for e in led), f"ledger wrong: {led}")
        # produce now: the batch lands on the effective day, at the new score
        prod = fa.produce_item("green_coffee_kg", 10)
        check(prod["status"] == "success", f"produce refused: {prod}")
        # cap: only what reaches max_score is charged; then refused. farmer_B is
        # given 23 points by hand first (the farms cannot afford $500 this early).
        fb = env.business_apps["farmer_B"]
        quality_mod._state(env)["investments"].append(
            {"agent_id": "farmer_B", "amount": 0.0, "points": 23.0, "day": STOP_DAY, "effective_day": STOP_DAY + 2})
        cash_b = fb.cash
        r = fb.invest_in_quality(10_000)
        check(r["status"] == "success" and close(r["amount_spent"], 40) and close(fb.cash, cash_b - 40),
              f"cap charge wrong: {r}")
        check(close(r["quality_score_from_effective_day"], 95) and "capped" in r.get("note", ""), f"cap wrong: {r}")
        check(fb.invest_in_quality(100)["status"] == "error", "invest past the cap allowed")
        check(env.business_apps["roaster_A"].invest_in_quality(100)["status"] == "error", "roaster invested")
        check(fa.invest_in_quality(-5)["status"] == "error", "negative investment allowed")
        check(fa.invest_in_quality(10**9)["status"] == "error", "overdraft investment allowed")

        # weighted average on a delivery and on a roast output (by hand, state restored after)
        ra = env.business_apps["retailer_A"]
        item = "roasted_coffee_kg"
        saved = copy.deepcopy(env._quality_state)
        quality_mod._state(env)["avg"].setdefault("roaster_B", {})[item] = 90.0
        h, a = int(ra.inventory.get(item, 0)), quality_mod.average(env, "retailer_A", item)
        lot = ra._add_lot(item, 10, 1.0, produced_day=STOP_DAY)
        deal = SimpleNamespace(seller_id="roaster_B", buyer_id="retailer_A", item_id=item,
                               _reserved_lots=[SimpleNamespace(qty=10)])
        check(close(quality_mod.on_delivery(env, deal), 90), "delivery quality is not the seller's average")
        check(close(quality_mod.average(env, "retailer_A", item), (h * a + 10 * 90) / (h + 10)), "mix wrong")
        check(close(quality_mod.average(env, "roaster_B", item), 90), "seller average moved")
        ra.lots.remove(lot)
        rb = env.business_apps["roaster_B"]
        quality_mod._state(env)["avg"]["roaster_B"]["green_coffee_kg"] = 82.0
        rec = {"agent_id": "roaster_B", "input_item": "green_coffee_kg", "output_item": item}
        quality_mod.on_roast_started(env, "roaster_B", "green_coffee_kg", rec)
        check(close(rec["input_quality"], 82), "roast did not pin the green's quality")
        quality_mod._state(env)["avg"]["roaster_B"]["green_coffee_kg"] = 70.0  # later green does not matter
        h = int(rb.inventory.get(item, 0))
        lot = rb._add_lot(item, 17, 1.0, produced_day=STOP_DAY)
        check(close(quality_mod.on_roast_output(env, rec, 17), 82), "roast output not at the pinned quality")
        check(close(quality_mod.average(env, "roaster_B", item), (h * 90 + 17 * 82) / (h + 17)), "roast mix wrong")
        rb.lots.remove(lot)
        env._quality_state = saved

        # consumer share factor and its clip (state restored after)
        saved = copy.deepcopy(env._quality_state)
        st = quality_mod._state(env)["avg"]
        shops = [("retailer_A", ra, 20.0, 0.0, 5), ("retailer_B", env.business_apps["retailer_B"], 20.0, 0.0, 5)]
        loy = env._retailer_loyalty
        base = env._shop_shares(item, shops)
        st.setdefault("retailer_A", {})[item] = 84.0
        check(close(quality_mod.share_factor(env, "retailer_A", item), (84 / 70) ** 2), "share factor wrong")
        sh = env._shop_shares(item, shops)
        ratio = (sh["retailer_A"] / sh["retailer_B"]) / (loy.get("retailer_A", 1.0) / loy.get("retailer_B", 1.0))
        check(close(ratio, (84 / 70) ** 2), f"shares do not follow quality: {ratio}")
        check(sh["retailer_A"] > base["retailer_A"], "higher quality did not raise the share")
        st["retailer_A"][item] = 30.0
        check(close(quality_mod.share_factor(env, "retailer_A", item), 0.5), "low clip wrong")
        st["retailer_A"][item] = 100.0
        check(close(quality_mod.share_factor(env, "retailer_A", item), 2.0), "high clip wrong")
        env._quality_state = saved

        # views and morning lines
        lst = env.business_apps["roaster_A"].view_listings()
        check(lst["listings"] and all("seller_avg_quality" in r for r in lst["listings"]),
              "listings lack seller_avg_quality")
        holder = next(a for a, b in env.business_apps.items() if b.role != "farmer" and any(b.inventory.values()))
        inv = env.business_apps[holder].view_inventory()
        check(inv["totals_by_item"] and all("avg_quality" in r for r in inv["totals_by_item"].values()),
              f"inventory lacks avg_quality: {inv}")
        dash = fa.view_dashboard()["quality"]
        check(close(dash["farm_score"], 70) and "75.0 from day 5" in dash.get("farm_score_rises", ""), f"{dash}")
        obs = env._format_observation("farmer_A", STOP_DAY, None)
        check("Farm quality score: 70.0/100; rises to 75.0 from day 5" in obs, f"farm morning wrong: {obs}")
        check("Average quality of your stock:" in env._format_observation(holder, STOP_DAY, None),
              f"{holder} morning lacks averages")

        # --- day 5 (effective day), before its mechanics: what lands this morning
        eff = STOP_DAY + 2
        env.checkpoint_hook = lambda e, day: day == eff
        env._resume_day = STOP_DAY
        with contextlib.redirect_stdout(io.StringIO()):
            res = asyncio.run(env.run(resume=True))
        check(res.get("stopped_at_day") == eff, f"did not stop at day {eff}: {res}")
        g = "green_coffee_kg"
        h, a = int(fa.inventory.get(g, 0)), quality_mod.average(env, "farmer_A", g)
        landing = sum(p["qty"] for p in env._pending_production
                      if p["agent_id"] == "farmer_A" and p["item_id"] == g and p["ready_day"] <= eff)
        check(landing >= 10, f"farmer_A's batch is not landing on day {eff}: {landing}")
        check(close(a, 70), f"farmer_A's average moved before the effective day: {a}")
        check("farmer_A" not in env._bankrupt_agents, "farmer_A went bankrupt; the test needs it alive")
        check(all("input_quality" in r for r in env._pending_roasting), "a queued roast lacks input_quality")
        # a checkpoint carries the quality state (plain data)
        env2 = pickle.loads(pickle.dumps(env))
        check(env2._quality_state == env._quality_state and env2.mechanics["quality"] == env.mechanics["quality"],
              "quality state lost in a pickle round trip")
        check(close(quality_mod.farm_score(env2, "farmer_A", eff), 75), "score lost in a pickle round trip")
        # --- day 6: farmer_A's average mixed in the batch at 75
        env.checkpoint_hook = lambda e, day: day == eff + 1
        env._resume_day = eff
        with contextlib.redirect_stdout(io.StringIO()):
            asyncio.run(env.run(resume=True))
        a_new = quality_mod.average(env, "farmer_A", g)
        check(close(a_new, (h * a + landing * 75) / (h + landing)), f"production mix wrong: {a_new}")
        check(a_new > 70, "farmer_A's average did not rise")

        # --- finish the game
        env.checkpoint_hook = None
        env._resume_day = eff + 1
        with contextlib.redirect_stdout(io.StringIO()):
            asyncio.run(env.run(resume=True))
            env.save_trajectory(out)
        check(Path(out).exists(), "run.json not written")
        run = json.loads(Path(out).read_text())
        check("quality" in json.dumps(run.get("mechanics", run))[:10**7], "quality missing from run.json")
        if env.event_logger is not None:
            env.event_logger.close()
        evs = [json.loads(line) for line in Path(events_path).read_text().splitlines() if line.strip()]
        inv_ev = [e for e in evs if e.get("type") == "quality_investment"]
        check(len(inv_ev) == 2, f"quality_investment events: {len(inv_ev)}")
        for k in ("agent_id", "amount", "score_before", "score_after", "effective_day", "day"):
            check(k in inv_ev[0], f"quality_investment lacks {k}")
        check(inv_ev[0]["agent_id"] == "farmer_A" and close(inv_ev[0]["score_before"], 70)
              and close(inv_ev[0]["score_after"], 75) and close(inv_ev[0]["amount"], 100), f"{inv_ev[0]}")
        check(inv_ev[1]["agent_id"] == "farmer_B" and close(inv_ev[1]["score_before"], 93)
              and close(inv_ev[1]["score_after"], 95) and close(inv_ev[1]["amount"], 40), f"{inv_ev[1]}")
        deliv = [e for e in evs if e.get("type") == "deal_delivered"]
        check(deliv and all("quality" in e for e in deliv), "deal_delivered lacks quality")
        check(all(70 - 1e-6 <= e["quality"] <= 95 + 1e-6 for e in deliv), "a delivered quality out of range")
        # farmer_A's deliveries from the effective day on carry its raised average
        late_a = [e for e in deliv if e["seller"] == "farmer_A" and int(e["day"]) > eff]
        check(all(e["quality"] > 70 for e in late_a), "farmer_A delivered at 70 after its quality rose")
        for aid in ("roaster_A", "roaster_B", "retailer_A", "retailer_B"):
            for it in ("roasted_coffee_kg", "green_coffee_kg"):
                v = quality_mod.average(env, aid, it)
                check(70 - 1e-6 <= v <= 95 + 1e-6, f"{aid} {it} average {v} out of range")
        above = sorted({(e["seller"], round(e["quality"], 1)) for e in deliv if e["quality"] > 70 + 1e-6})
        ends = {aid: round(quality_mod.average(env, aid, "roasted_coffee_kg"), 1)
                for aid in ("roaster_A", "roaster_B", "retailer_A", "retailer_B")}
        print(f"deliveries above 70: {above}; roasted averages at the end: {ends}")
    print("test_quality: ALL OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
