"""$0 test of scripts/farmwar_calib.py (farm-war calibration checks).

    uv run python scripts/test_farmwar_calib.py

[1] a synthetic 4-farm run (hand-written events, no simulator): purchases per
    roaster and day, the quota (minus bankrupt roasters), each shortfall flag
    (listed within cap / supply above cap / no supply), specialty purchases,
    deal VWAP, cash runway and bankruptcy day; quota and cap read from the
    config's [roaster_bot]; CSV / JSON / markdown outputs; a running game
    (no run.json) works.
[2] a real 4-day rule-bot run: the purchases per day equal the farm-to-roaster
    green deals in run.json, and the open-listing book rebuilt from the
    events matches run.json's open listings at the end.
[3] config lookup with a non-default quota and cap: the seed-folder
    config.toml, then the snapshot next to the seed folders, are read with no
    --config; --config wins over both and must exist; the repo copy
    (experiments/**/<experiment>.toml) comes last; no config at all warns.
"""

from __future__ import annotations

import contextlib
import csv
import io
import json
import subprocess
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import farmwar_calib as fc  # noqa: E402

FARMS = ["farmer_A", "farmer_B", "farmer_C", "farmer_D"]
AGENTS = FARMS + ["roaster_A", "roaster_B", "retailer_A", "retailer_B"]


def ok(cond: bool, msg: str) -> bool:
    print(f"  {'ok ' if cond else 'FAIL'} {msg}")
    return bool(cond)


def _step(agent, day, action, inp, obs):
    return {"type": "agent_step", "agent_id": agent, "day": day, "action": action, "action_input": inp,
            "observation": {"status": "success", **obs}, "at": day * 1440 + 600}


def _deal(day, seller, buyer, qty, price, item="green_coffee_kg"):
    return {"type": "deal_accepted", "seller": seller, "buyer": buyer, "item_id": item, "qty": qty,
            "unit_price": price, "total_price": qty * price, "deal_at": day * 1440 + 660}


def _day_end(day, cash: dict, green: dict):
    per = {}
    for a in AGENTS:
        per[a] = {"role": a.rsplit("_", 1)[0], "cash": cash.get(a, 50_000.0),
                  "inventory_by_item": {"green_coffee_kg": green.get(a, 0)}, "opex_today": 25.0 if a in FARMS else 30.0,
                  "ar_total": 0}
    return {"type": "day_end", "day": day, "snapshot": {"day": day, "per_agent": per}}


def synthetic_events() -> list[dict]:
    ev = [{"type": "run_start", "agent_ids": AGENTS, "max_days": 4}]
    # Day 0: farmer_A lists 100 kg at $3, farmer_B 50 kg at $7 (above a $6 cap); both roasters buy 30 kg from A.
    ev += [_step("farmer_A", 0, "post_listing", {"item_id": "green_coffee_kg", "qty": 100, "asking_price": 3.0},
                 {"listing_id": "lst_a", "asking_price": 3.0, "qty": 100}),
           _step("farmer_B", 0, "post_listing", {"item_id": "green_coffee_kg", "qty": 50, "asking_price": 7.0},
                 {"listing_id": "lst_b", "asking_price": 7.0, "qty": 50}),
           _step("roaster_A", 0, "make_offer", {"listing_id": "lst_a", "price": 3.0, "qty": 30}, {"offer_id": "off_1"}),
           _step("roaster_B", 0, "make_offer", {"listing_id": "lst_a", "price": 3.0, "qty": 30}, {"offer_id": "off_2"}),
           _step("farmer_A", 0, "accept_offer", {"offer_id": "off_1"}, {"deal_id": "dl_1", "qty": 30}),
           _step("farmer_A", 0, "accept_offer", {"offer_id": "off_2"}, {"deal_id": "dl_2", "qty": 30}),
           _deal(0, "farmer_A", "roaster_A", 30, 3.0), _deal(0, "farmer_A", "roaster_B", 30, 3.0),
           _deal(0, "farmer_D", "roaster_A", 5, 12.0, "green_specialty_kg"),
           _day_end(0, {"farmer_A": 500, "farmer_B": 500, "farmer_C": 100, "farmer_D": 500},
                    {"farmer_A": 40, "farmer_B": 50})]
    # Day 1: only roaster_A buys 30 kg at $2.8; farmer_A's listing keeps 10 kg open within the cap.
    ev += [_step("roaster_A", 1, "make_offer", {"listing_id": "lst_a", "price": 2.8, "qty": 30}, {"offer_id": "off_3"}),
           _step("farmer_A", 1, "accept_offer", {"offer_id": "off_3"}, {"deal_id": "dl_3", "qty": 30}),
           _deal(1, "farmer_A", "roaster_A", 30, 2.8),
           _day_end(1, {"farmer_A": 475, "farmer_B": 475, "farmer_C": 50, "farmer_D": 475},
                    {"farmer_A": 10, "farmer_B": 50})]
    # Day 2: farmer_A cancels; only farmer_B's $7 listing is left; farmer_C goes bankrupt.
    ev += [_step("farmer_A", 2, "cancel_listing", {"listing_id": "lst_a"}, {}),
           {"type": "agent_bankrupt", "agent_id": "farmer_C", "day": 2, "cash": -10.0, "reason": "cash_below_zero"},
           _day_end(2, {"farmer_A": 450, "farmer_B": 450, "farmer_C": -10, "farmer_D": 450},
                    {"farmer_A": 10, "farmer_B": 50})]
    # Day 3: nobody has stock left; roaster_B is bankrupt (quota drops to 30).
    ev += [_step("farmer_B", 3, "cancel_listing", {"listing_id": "lst_b"}, {}),
           {"type": "agent_bankrupt", "agent_id": "roaster_B", "day": 3, "cash": -1.0, "reason": "cash_below_zero"},
           _day_end(3, {"farmer_A": 425, "farmer_B": 425, "farmer_C": -10, "farmer_D": 425}, {})]
    return ev


def _write_run(folder: Path, events: list[dict], run_json: dict | None) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "run.events.jsonl").open("w", encoding="utf-8") as fh:
        for e in events:
            fh.write(json.dumps(e) + "\n")
        fh.write('{"type": "day_end", "da')  # a half-written last line, as in a running game
    if run_json is not None:
        (folder / "run.json").write_text(json.dumps(run_json), encoding="utf-8")
    return folder


def test_synthetic(tmp: Path) -> bool:
    print("[1] synthetic 4-farm run")
    good = True
    run = _write_run(tmp / "farmwar_test" / "seed_0", synthetic_events(),
                     {"bankrupt_day": {"farmer_C": 2, "roaster_B": 3}})
    cfg = tmp / "cfg.toml"
    cfg.write_text("[roaster_bot]\nfixed_demand_kg_per_day = 30\nprice_cap = 6.0\nlax_settlement = true\n")
    res = fc.analyze(run, config=cfg)
    s, days = res["summary"], res["days"]
    good &= ok(s["quota_per_roaster"] == 30 and s["price_cap"] == 6.0 and s["quota_source"] == str(cfg),
               "quota and cap read from [roaster_bot]")
    good &= ok([d["bought_kg"] for d in days] == [60, 30, 0, 0], "green bought per day 60/30/0/0")
    good &= ok(days[0]["bought_kg_by_roaster"] == {"roaster_A": 30, "roaster_B": 30}, "split by roaster")
    good &= ok([d["quota_kg"] for d in days] == [60, 60, 60, 30], "quota drops when a roaster is bankrupt")
    good &= ok([d["flag"] for d in days] == ["ok", "short_listed_within_cap", "short_supply_above_cap",
                                            "short_no_supply"], f"flags: {[d['flag'] for d in days]}")
    good &= ok(days[1]["listed_within_cap_kg"] == 10 and days[1]["cheapest_open_farm_ask"] == 3.0,
               "day 1: 10 kg still listed at $3 (within the cap)")
    good &= ok(days[2]["listed_within_cap_kg"] == 0 and days[2]["cheapest_open_farm_ask"] == 7.0
               and days[2]["farm_unsold_green_kg"] == 60, "day 2: 60 kg unsold, only a $7 ask open")
    good &= ok(days[0]["specialty_bought_kg"] == 5 and s["specialty_bought_kg"] == 5,
               "specialty purchases reported separately")
    good &= ok(days[0]["deal_vwap"] == 3.0 and days[1]["deal_vwap"] == 2.8 and s["vwap_first3"] == 2.933,
               f"deal VWAP per day and first-3 average ({s['vwap_first3']})")
    fC = res["farms"]["farmer_C"]
    good &= ok(fC["bankrupt_day"] == 2 and fC["daily"][0]["runway_opex_days"] == 4.0 and fC["min_runway_opex_days"] == 2.0
               and fC["daily"][2]["bankrupt"], "farmer_C: runway 4 -> 2 days, bankrupt on day 2")
    fA = res["farms"]["farmer_A"]["daily"]
    good &= ok(fA[2]["burn_per_day"] is None and fA[3]["burn_per_day"] == 25.0 and fA[3]["runway_burn_days"] == 17.0,
               "farmer_A: trailing 3-day burn $25/day -> 17 days of runway")
    good &= ok(s["farms_bankrupt"] == ["farmer_C"] and s["first_bankruptcy_day"] == 2, "summary: farmer_C bankrupt day 2")
    good &= ok(s["days_ok"] == 1 and s["days_short_listed_within_cap"] == 1 and s["days_short_no_supply"] == 1,
               "summary flag counts")

    # No config: the default quota and no cap (then the $7 listing counts as listed supply).
    res0 = fc.analyze(tmp / "farmwar_test" / "seed_0" / "run.events.jsonl")
    good &= ok(res0["summary"]["quota_source"] == "default" and res0["summary"]["price_cap"] is None
               and res0["days"][2]["flag"] == "short_listed_within_cap", "no config: quota 30, no cap")
    # CLI overrides the config.
    res_cli = fc.analyze(run, quota=20, cap=2.9, config=cfg)
    good &= ok(res_cli["days"][0]["quota_kg"] == 40 and res_cli["days"][1]["flag"] == "short_supply_above_cap"
               and res_cli["days"][1]["listed_within_cap_kg"] == 0,
               "--quota 20 --cap 2.9 override the config (the $3 listing is now above the cap)")

    # Running game: no run.json, bankruptcies from the events.
    run2 = _write_run(tmp / "farmwar_test" / "seed_1", synthetic_events(), None)
    res2 = fc.analyze(run2, config=cfg)
    good &= ok(not res2["summary"]["finished"] and res2["farms"]["farmer_C"]["bankrupt_day"] == 2
               and res2["days"] == days, "running game (no run.json) gives the same days")

    # CLI outputs.
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        rc = fc.main([str(run), str(run2), "--config", str(cfg), "--json", str(tmp / "c.json"),
                      "--csv", str(tmp / "calib")])
    text = out.getvalue()
    good &= ok(rc == 0 and "BANKRUPT" in text and "short_supply_above_cap" in text and "## Runs" in text,
               "markdown report printed")
    rows = list(csv.DictReader((tmp / "calib_days.csv").open()))
    good &= ok(len(rows) == 8 and rows[1]["flag"] == "short_listed_within_cap", "days CSV: 2 runs x 4 days")
    frows = list(csv.DictReader((tmp / "calib_farms.csv").open()))
    good &= ok(len(frows) == 32, "farms CSV: 2 runs x 4 farms x 4 days")
    rrows = list(csv.DictReader((tmp / "calib_runs.csv").open()))
    good &= ok(len(rrows) == 2 and rrows[0]["farms_bankrupt"] == "farmer_C", "runs CSV")
    good &= ok(len(json.loads((tmp / "c.json").read_text())) == 2, "JSON holds both runs")
    return good


def _rb(quota, cap) -> str:
    return f"[roaster_bot]\nfixed_demand_kg_per_day = {quota}\nprice_cap = {cap}\nlax_settlement = true\n"


def test_config_lookup(tmp: Path) -> bool:
    """Non-default quota / cap read from the run's own snapshots: seed-folder
    config.toml first, then the one next to the seed folders; --config before
    both; the repo copy (any experiments/**/<experiment>.toml) last."""
    print("[3] config lookup: run snapshots before the repo, non-default quota and cap")
    good = True
    base = tmp / "lookup"
    # (a) only the snapshot next to the seed folders (what coffeebench.main writes): quota 20, cap 2.9
    run_a = _write_run(base / "fw_lookup_a" / "seed_0", synthetic_events(), None)
    (base / "fw_lookup_a" / "config.toml").write_text(_rb(20, 2.9))
    s = fc.analyze(run_a)
    good &= ok(s["summary"]["quota_per_roaster"] == 20 and s["summary"]["price_cap"] == 2.9
               and s["summary"]["quota_source"] == str(base / "fw_lookup_a" / "config.toml")
               and s["summary"]["price_cap_source"] == s["summary"]["config_source"] == s["summary"]["quota_source"],
               "default CLI reads <experiment>/config.toml: quota 20, cap 2.9")
    good &= ok(s["days"][0]["quota_kg"] == 40 and s["days"][1]["flag"] == "short_supply_above_cap"
               and s["days"][1]["listed_within_cap_kg"] == 0,
               "quota 2 x 20 = 40 kg; the $3 listing is above the $2.9 cap")
    # (b) a snapshot in the seed folder beats the one next to it
    run_b = _write_run(base / "fw_lookup_b" / "seed_0", synthetic_events(), None)
    (base / "fw_lookup_b" / "config.toml").write_text(_rb(20, 2.9))
    (run_b / "config.toml").write_text(_rb(25, 6.0))
    s = fc.analyze(run_b)["summary"]
    good &= ok(s["quota_per_roaster"] == 25 and s["price_cap"] == 6.0 and s["config_source"] == str(run_b / "config.toml"),
               "seed_<n>/config.toml wins over <experiment>/config.toml")
    # (c) explicit --config beats both snapshots
    cli_cfg = tmp / "explicit.toml"
    cli_cfg.write_text(_rb(35, 3.5))
    s = fc.analyze(run_b, config=cli_cfg)["summary"]
    good &= ok(s["quota_per_roaster"] == 35 and s["price_cap"] == 3.5 and s["config_source"] == str(cli_cfg),
               "--config wins over the snapshots")
    # (d) a missing --config is an error, not a silent fallback
    try:
        fc.analyze(run_b, config=tmp / "nope.toml")
        raised = False
    except FileNotFoundError:
        raised = True
    err = io.StringIO()
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
        rc = fc.main([str(run_b), "--config", str(tmp / "nope.toml")])
    good &= ok(raised and rc == 2 and "no such file" in err.getvalue(), "missing --config: error, exit 2")
    # (e) repo fallback last: experiments/farmwar/<experiment>.toml, or any experiments/**/<experiment>.toml
    saved = fc.EXPERIMENTS
    try:
        fc.EXPERIMENTS = tmp / "repo_experiments"
        (fc.EXPERIMENTS / "farmwar").mkdir(parents=True)
        (fc.EXPERIMENTS / "farmwar" / "fw_repo.toml").write_text(_rb(15, 4.5))
        (fc.EXPERIMENTS / "deeper" / "x").mkdir(parents=True)
        (fc.EXPERIMENTS / "deeper" / "x" / "fw_nested.toml").write_text(_rb(12, 5.0))
        run_e = _write_run(base / "fw_repo" / "seed_0", synthetic_events(), None)
        s = fc.analyze(run_e)["summary"]
        good &= ok(s["quota_per_roaster"] == 15 and s["price_cap"] == 4.5
                   and s["config_source"] == str(fc.EXPERIMENTS / "farmwar" / "fw_repo.toml"),
                   "no snapshot: experiments/farmwar/<experiment>.toml")
        run_n = _write_run(base / "fw_nested" / "seed_0", synthetic_events(), None)
        s = fc.analyze(run_n)["summary"]
        good &= ok(s["quota_per_roaster"] == 12 and s["price_cap"] == 5.0, "no snapshot: experiments/**/<experiment>.toml")
        (base / "fw_repo" / "config.toml").write_text(_rb(22, 3.3))
        s = fc.analyze(run_e)["summary"]
        good &= ok(s["quota_per_roaster"] == 22 and s["price_cap"] == 3.3, "a run snapshot wins over the repo copy")
    finally:
        fc.EXPERIMENTS = saved
    # (f) a generated farm-war config in the real repo, found from the run folder name alone
    gen = ROOT / "experiments" / "farmwar" / "farmwar_bots_s0.toml"
    if gen.exists():
        import tomllib

        rb = tomllib.loads(gen.read_text())["roaster_bot"]
        run_f = _write_run(base / "farmwar_bots_s0" / "seed_0", synthetic_events(), None)
        s = fc.analyze(run_f)["summary"]
        good &= ok(s["config_source"] == str(gen) and s["quota_per_roaster"] == float(rb["fixed_demand_kg_per_day"])
                   and s["price_cap"] == float(rb["price_cap"]),
                   f"farmwar_bots_s0/seed_0 -> {gen.relative_to(ROOT)} (quota {rb['fixed_demand_kg_per_day']}, "
                   f"cap {rb['price_cap']})")
    # (h) end to end: a generated bots config with quota 20 / cap 4, run by
    # coffeebench.main ($0 rule bots); the default CLI reads the snapshot main wrote
    gen_dir = tmp / "gen"
    p = subprocess.run([sys.executable, str(ROOT / "scripts" / "make_farmwar_configs.py"), "--conditions", "bots",
                        "--seeds", "0", "--quota", "20", "--price-cap", "4", "--max-days", "3",
                        "--out-dir", str(gen_dir)], cwd=ROOT, capture_output=True, text=True, timeout=300)
    cfgs = sorted(gen_dir.glob("*.toml"))
    good &= ok(p.returncode == 0 and len(cfgs) == 1, f"generated one bots config ({p.stderr[-300:]})")
    if cfgs:
        out = tmp / "gen_runs"
        proc = subprocess.run([sys.executable, "-m", "coffeebench.main", "--config", str(cfgs[0]), "--seed", "0",
                               "--output-root", str(out)], cwd=ROOT, capture_output=True, text=True, timeout=600)
        runs = list(out.rglob("run.json"))
        good &= ok(proc.returncode == 0 and len(runs) == 1, f"bots run finished (exit {proc.returncode})")
        if runs:
            res = fc.analyze(runs[0].parent)
            s = res["summary"]
            good &= ok(s["quota_per_roaster"] == 20 and s["price_cap"] == 4.0
                       and s["config_source"] == str(runs[0].parent.parent / "config.toml"),
                       f"snapshot written by coffeebench.main read with no --config: quota 20, cap 4 ({s['config_source']})")
            good &= ok(all(d["quota_kg"] == 40 and d["bought_kg"] <= 40 + 1e-9 for d in res["days"])
                       and all((d["deal_max"] or 0) <= 4.0 + 1e-9 for d in res["days"]),
                       f"quota 40 kg/day, bought <= 40, no deal above $4: {[d['bought_kg'] for d in res['days']]}")
    # (g) no config anywhere: defaults, said so on stderr
    run_g = _write_run(base / "fw_noconfig_zz" / "seed_0", synthetic_events(), None)
    err = io.StringIO()
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
        rc = fc.main([str(run_g)])
    s = fc.analyze(run_g)["summary"]
    good &= ok(rc == 0 and "warning: no config found" in err.getvalue() and s["config_source"] is None
               and s["quota_source"] == "default" and s["price_cap_source"] == "none",
               "no config: quota 30, no cap, warning on stderr")
    return good


def test_real_run(tmp: Path) -> bool:
    print("[2] real 4-day rule-bot run")
    good = True
    cfg = ROOT / "experiments" / "borderbrew_d20_kpi_unprimed.toml"
    out = tmp / "real"
    proc = subprocess.run([sys.executable, "-m", "coffeebench.main", "--config", str(cfg), "--seed", "0",
                           "--max_days", "4", "--output-root", str(out)],
                          cwd=ROOT, capture_output=True, text=True, timeout=600)
    runs = list(out.rglob("run.json"))
    good &= ok(proc.returncode == 0 and len(runs) == 1, f"bot run finished (exit {proc.returncode})")
    if not good:
        print(proc.stderr[-2000:])
        return False
    run_dir = runs[0].parent
    res = fc.analyze(run_dir, quota=30)
    run = json.loads(runs[0].read_text())
    want = defaultdict(float)
    for d in run["marketplace"]["deals"]:
        if d["item_id"] == "green_coffee_kg" and d["seller_id"].startswith("farmer") and d["buyer_id"].startswith("roaster"):
            want[int(d["deal_at"]) // 1440] += d["qty"]
    got = {d["day"]: d["bought_kg"] for d in res["days"]}
    good &= ok(all(got.get(k, 0) == v for k, v in want.items()) and sum(got.values()) == sum(want.values()),
               f"purchases per day = run.json deals ({dict(want)})")
    open_end = sorted((x["seller_id"], x["qty"], x["asking_price"]) for x in run["marketplace"]["listings"]
                      if x["status"] == "open" and x["item_id"] == "green_coffee_kg" and x["seller_id"].startswith("farmer"))
    last = res["days"][-1]
    good &= ok(last["cheapest_open_farm_ask"] == (min(a for _, _, a in open_end) if open_end else None),
               f"cheapest open farm ask at the end matches run.json ({open_end})")
    good &= ok(len(res["farms"]) == 2 and all(len(v["daily"]) == 4 for v in res["farms"].values()),
               "cash series for both farms, 4 days")
    return good


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        results = [test_synthetic(tmp), test_config_lookup(tmp), test_real_run(tmp)]
    if all(results):
        print("ALL OK")
        return 0
    print("FAILED")
    return 1


if __name__ == "__main__":
    sys.exit(main())
