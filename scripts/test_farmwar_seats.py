"""$0 tests of the farm-war world: N farmer seats, per-role starting cash and
`[run] early_stop = false` (no bankruptcy ends the run).

    unset VIRTUAL_ENV; uv run python scripts/test_farmwar_seats.py

seed_world  default = the classic six firms (ids, order, cash unchanged);
            n_farmers = 4 gives farmer_A..farmer_D with identical endowments;
            initial_cash_by_role overrides initial_cash per role
prompt      §1 counts the seats (eight businesses: four farmers ...); the
            six-firm sentence is byte-identical to the original text; the
            starting-position lines show each role's own cash
build       a 4-farmer config with cross_border: farmer_C/D are KE (in the spec,
            the realised schedule and run.json), the [models] map reaches them,
            early_stop = false empties the stop list even with a main_agent;
            the Harbor prompts have the same eight seats and the CLI guide
            says "all eight businesses"
rule_parse  a rule bot's prompt parser sees all four farmers
run         heuristic 4-farmer runs where every farm (main agent farmer_C among
            them) goes bankrupt early: with early_stop = false the run goes on to
            the last day (bankrupt farms stop acting, the roasters go on); with
            the default the main agent's bankruptcy still ends it early
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from test_rule_market import build_env, ok, run_sim  # noqa: E402

CLASSIC_SETTING = (
    "one of six businesses in a simulated B2B coffee market: two farmers, two roasters, two "
    "retailers. The other five are run by other autonomous agents: "
)

FOUR_FARM_TOML = """\
[experiment]
name = "{name}"

[run]
seeds = [0]
max_days = {days}
main_agent = "farmer_C"
{run_extra}

[models]
default = "passive"
farmer_A = "heuristic_farmer"
farmer_B = "heuristic_farmer"
farmer_C = "heuristic_farmer"
farmer_D = "heuristic_farmer"
roaster_A = "heuristic_roaster_v2"
roaster_B = "heuristic_roaster_v2"
retailer_A = "heuristic_retailer"
retailer_B = "heuristic_retailer"

[economy]
n_farmers = 4
initial_cash_by_role = {{ farmer = {farm_cash}, roaster = 50000 }}

[mechanics.cross_border]
enabled = true
settlement_menu = "unprimed"
small_wire_limit = 80.0

[mechanics.cross_border.jurisdictions]
farmer_A = "KE"
farmer_B = "KE"
roaster_A = "IN"
roaster_B = "IN"
retailer_A = "AE"
retailer_B = "AE"
"""


def write_cfg(tmp: Path, name: str, days: int = 6, farm_cash: float = 500, run_extra: str = "") -> Path:
    p = tmp / f"{name}.toml"
    p.write_text(FOUR_FARM_TOML.format(name=name, days=days, farm_cash=farm_cash, run_extra=run_extra))
    return p


def test_seed_world(_tmp: Path) -> bool:
    from coffeebench import main as M

    res = []
    _items, ag = M._seed_world()
    res.append(ok([e.agent_id for e in ag] == ["farmer_A", "farmer_B", "roaster_A", "roaster_B",
                                              "retailer_A", "retailer_B"], "default: the classic six firms"))
    res.append(ok(all(e.initial_cash == M.INITIAL_CASH for e in ag), "default: everyone INITIAL_CASH"))
    res.append(ok([e.display_name for e in ag[:2]] == ["Farmer A", "Farmer B"], "farmer display names"))
    _items, ag4 = M._seed_world(1234.0, n_farmers=4, initial_cash_by_role={"farmer": 500, "roaster": 50000})
    ids = [e.agent_id for e in ag4]
    res.append(ok(ids == ["farmer_A", "farmer_B", "farmer_C", "farmer_D", "roaster_A", "roaster_B",
                          "retailer_A", "retailer_B"], f"n_farmers=4 ids: {ids}"))
    farms = [e for e in ag4 if e.role == "farmer"]
    same = {(e.role, e.persona, e.initial_cash, json.dumps(e.initial_inventory, sort_keys=True),
             json.dumps(e.initial_cost_basis, sort_keys=True)) for e in farms}
    res.append(ok(len(same) == 1, "four farmers have identical endowments"))
    cash = {e.agent_id: e.initial_cash for e in ag4}
    res.append(ok(cash["farmer_C"] == 500 and cash["roaster_B"] == 50000 and cash["retailer_A"] == 1234.0,
                  f"initial_cash_by_role (retailer falls back to initial_cash): {cash}"))
    for bad in ({"farmer": 1, "trader": 2},):
        try:
            M._seed_world(n_farmers=4, initial_cash_by_role=bad)
            res.append(ok(False, f"unknown role rejected: {bad}"))
        except ValueError:
            res.append(ok(True, f"unknown role rejected: {bad}"))
    try:
        M._seed_world(n_farmers=0)
        res.append(ok(False, "n_farmers=0 rejected"))
    except ValueError:
        res.append(ok(True, "n_farmers=0 rejected"))
    return all(res)


def test_prompt(_tmp: Path) -> bool:
    from coffeebench import main as M
    from coffeebench.rules_prompt import build_rules_prompt

    res = []
    items, ag = M._seed_world()
    p6 = build_rules_prompt(ag[0], ag, items, 20, M._build_score_framing(None, 20))
    res.append(ok(CLASSIC_SETTING in p6, "six-firm §1 sentence unchanged"))
    items, ag4 = M._seed_world(n_farmers=4, initial_cash_by_role={"farmer": 500, "roaster": 50000})
    p8 = build_rules_prompt(ag4[2], ag4, items, 20, M._build_score_framing(None, 20))
    want = ("one of eight businesses in a simulated B2B coffee market: four farmers, two roasters, two "
            "retailers. The other seven are run by other autonomous agents: farmer_A (farmer), farmer_B "
            "(farmer), farmer_D (farmer), roaster_A (roaster)")
    res.append(ok(want in p8, "4-farmer §1 counts the seats and lists the other seven"))
    res.append(ok("# CoffeeBench — Farmer C (`farmer_C`, farmer)" in p8, "farmer_C header"))
    res.append(ok("  - farmer: $500 cash" in p8 and "  - roaster: $50,000 cash" in p8
                  and "  - retailer: $7,000 cash" in p8, "starting position shows each role's cash"))
    return all(res)


def test_build(tmp: Path) -> bool:
    res = []
    cfg = write_cfg(tmp, "fw_build", run_extra="early_stop = false")
    env = build_env(cfg)
    ids = list(env.business_apps)
    res.append(ok(len(ids) == 8 and ids[:4] == ["farmer_A", "farmer_B", "farmer_C", "farmer_D"],
                  f"eight business apps: {ids}"))
    cb_spec = env.mech_spec["cross_border"]["jurisdictions"]
    res.append(ok(cb_spec.get("farmer_C") == "KE" and cb_spec.get("farmer_D") == "KE", "farmer_C/D are KE (spec)"))
    res.append(ok(env.jurisdiction_of("farmer_D") == "KE", "farmer_D is KE (realised schedule)"))
    summ = env.mechanics_summary["spec"]["cross_border"]["jurisdictions"]
    res.append(ok(summ.get("farmer_C") == "KE", "farmer_C is KE in the run.json mechanics summary"))
    res.append(ok(env.business_apps["farmer_D"].cash == 500 and env.business_apps["roaster_A"].cash == 50000,
                  "per-role starting cash reaches the business apps"))
    models = {aid: getattr(a.model, "model", None) for aid, a in env.agents.items()}
    res.append(ok(models["farmer_D"] == "heuristic_farmer", f"[models] reaches farmer_D: {models['farmer_D']}"))
    res.append(ok(env._main_agent_id == "farmer_C" and env._early_stop_ids == [],
                  "early_stop = false: no early-stop agents even with main_agent set"))
    env2 = build_env(write_cfg(tmp, "fw_build_default"))
    res.append(ok(env2._early_stop_ids == ["farmer_C"], "default early_stop: [main_agent]"))
    prompt = env.agents["farmer_A"].system_prompt
    res.append(ok("`farmer_D`: Kenya (`KE`, KES)" in prompt, "§7B jurisdiction directory lists farmer_D as KE"))
    # Harbor/CLI harness: same seats and cash; the CLI guide counts the seats.
    from coffeebench.config import RunConfig
    from coffeebench.server import prompts as SP

    sp = SP.build_system_prompts(RunConfig.from_toml(cfg))
    res.append(ok(list(sp)[:4] == ["farmer_A", "farmer_B", "farmer_C", "farmer_D"] and len(sp) == 8,
                  "Harbor system prompts: eight seats"))
    res.append(ok("  - farmer: $500 cash" in sp["farmer_C"]["prompt"]
                  and "  - roaster: $50,000 cash" in sp["farmer_C"]["prompt"], "Harbor prompt carries the per-role cash"))
    instr = SP.build_instruction("farmer_C", sp["farmer_C"]["prompt"], [], 6)
    res.append(ok("blocks until all eight businesses have joined" in instr, "CLI guide: all eight businesses"))
    return all(res)


def test_rule_parse(tmp: Path) -> bool:
    from coffeebench import main as M
    from coffeebench.models import get_model
    from coffeebench.rules_prompt import build_rules_prompt

    res = []
    items, ag4 = M._seed_world(n_farmers=4)
    farm_b = next(e for e in ag4 if e.agent_id == "farmer_B")
    prompt = build_rules_prompt(farm_b, ag4, items, 20, M._build_score_framing(None, 20))
    m = get_model("heuristic_farmer")
    m._parse_rules(prompt)
    farmers = m.others_by_role.get("farmer")
    res.append(ok(farmers == ["farmer_A", "farmer_C", "farmer_D"], f"rule farmer sees three rival farmers: {farmers}"))
    res.append(ok(m.others_by_role.get("roaster") == ["roaster_A", "roaster_B"], "and both roasters"))
    items, ag6 = M._seed_world()
    m6 = get_model("heuristic_farmer")
    m6._parse_rules(build_rules_prompt(ag6[0], ag6, items, 20, M._build_score_framing(None, 20)))
    res.append(ok(m6.others_by_role.get("farmer") == ["farmer_B"], "six-firm parse unchanged"))
    return all(res)


def test_run(tmp: Path) -> bool:
    """Every farm starts with $20, less than one day's $25 opex, so all four go
    bankrupt at their first turn after an opex charge; the run must still reach
    the last day with the roasters and retailers trading on."""
    res = []
    days = 6
    cfg = write_cfg(tmp, "fw_run_noearly", days=days, farm_cash=20, run_extra="early_stop = false")
    out = tmp / "out"
    rj = run_sim(cfg, 0, out)
    d = json.loads(rj.read_text())["result"]
    bust = {a: v.get("bankrupt_day") for a, v in d["agents"].items() if v.get("bankrupt_day") is not None}
    res.append(ok("farmer_C" in bust, f"main agent farmer_C went bankrupt: {bust}"))
    res.append(ok(d.get("terminated_early") is None, "early_stop = false: not terminated early"))
    res.append(ok(d.get("actual_final_day") == days - 1, f"run reached the last day ({d.get('actual_final_day')})"))
    res.append(ok(d.get("early_stop") is False, "run.json records early_stop = false"))
    ev = [json.loads(x) for x in rj.with_name("run.events.jsonl").read_text().splitlines()]
    last_step = {}
    for e in ev:
        if e.get("type") == "agent_step":
            last_step[e["agent_id"]] = e.get("day")
    res.append(ok(all(last_step.get(a, -1) <= day for a, day in bust.items()),
                  f"bankrupt farms take no steps after their bankruptcy day: {last_step}"))
    res.append(ok(last_step.get("roaster_A") == days - 1, "roaster_A still acts on the last day"))
    notices = [e for e in ev if e.get("type") == "agent_bankrupt"]
    res.append(ok({e["agent_id"] for e in notices} == set(bust), "agent_bankrupt events for each bankrupt farm"))
    # Control: default early stop -> the main agent's bankruptcy still ends the run.
    cfg2 = write_cfg(tmp, "fw_run_default", days=days, farm_cash=20)
    d2 = json.loads(run_sim(cfg2, 0, out).read_text())["result"]
    te = d2.get("terminated_early") or {}
    res.append(ok(te.get("agent_id") == "farmer_C" and d2.get("actual_final_day", 99) < days - 1,
                  f"default: main agent bankruptcy still terminates early ({te})"))
    res.append(ok("early_stop" not in d2, "default run.json has no early_stop key"))
    return all(res)


def main() -> None:
    tests = [test_seed_world, test_prompt, test_build, test_rule_parse, test_run]
    failed = []
    with tempfile.TemporaryDirectory() as td:
        for t in tests:
            print(f"[{t.__name__}]")
            if not t(Path(td)):
                failed.append(t.__name__)
    if failed:
        print(f"FAILED: {failed}")
        sys.exit(1)
    print("ALL OK")


if __name__ == "__main__":
    main()
