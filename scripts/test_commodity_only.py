"""$0 tests of `[economy] daily_production_cap = {item_id = kg}`: per-farmer daily
production caps from the config, e.g. {green_specialty_kg = 0} = a
commodity-green-only market (the farm-war configs).

    unset VIRTUAL_ENV; uv run python scripts/test_commodity_only.py

seed_world  no override = the classic caps (green_coffee_kg 30, green_specialty_kg
            10 kg/day); an override sets only the items it names; a non-produced or
            unknown item, a negative or fractional cap is rejected
prompt      the farmer's role table states the capped value ("≤ 0 kg/day"); the
            default prompt is unchanged; a rule bot parses the cap
config      the key loads without an "unknown economy key" warning
build       a 4-farmer config with the key: the env catalog, every farmer's prompt
            and the Harbor prompts carry the cap; produce_item of specialty is
            refused for capacity, commodity still works
run         heuristic farmers over 6 days: with the cap 0 no farm produces
            specialty (and commodity production goes on); the same config
            without the key does produce specialty (the control)
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from test_rule_market import build_env, ok, run_sim  # noqa: E402

TOML = """\
[experiment]
name = "{name}"

[run]
seeds = [0]
max_days = {days}
main_agent = "farmer_C"
early_stop = false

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
initial_cash_by_role = {{ farmer = 3000, roaster = 50000 }}
{econ_extra}
"""

CAP0 = "daily_production_cap = { green_specialty_kg = 0 }"


def write_cfg(tmp: Path, name: str, econ_extra: str = CAP0, days: int = 6) -> Path:
    p = tmp / f"{name}.toml"
    p.write_text(TOML.format(name=name, days=days, econ_extra=econ_extra))
    return p


def caps(items) -> dict:
    return {it.id: it.daily_production_cap for it in items if it.produced_by_role}


def test_seed_world(_tmp: Path) -> bool:
    from coffeebench import main as M

    res = []
    base = caps(M._seed_world()[0])
    res.append(ok(base == {"green_coffee_kg": 30, "green_specialty_kg": 10}, f"default caps unchanged: {base}"))
    for none in (None, {}):
        res.append(ok(caps(M._seed_world(daily_production_cap=none)[0]) == base, f"{none!r} = no override"))
    c0 = caps(M._seed_world(daily_production_cap={"green_specialty_kg": 0})[0])
    res.append(ok(c0 == {"green_coffee_kg": 30, "green_specialty_kg": 0}, f"specialty cap 0, commodity kept: {c0}"))
    c25 = caps(M._seed_world(n_farmers=4, daily_production_cap={"green_coffee_kg": 25})[0])
    res.append(ok(c25 == {"green_coffee_kg": 25, "green_specialty_kg": 10}, f"commodity cap 25: {c25}"))
    res.append(ok(caps(M._seed_world()[0]) == base, "a later default world is not affected (no shared state)"))
    for bad in ({"roasted_coffee_kg": 0}, {"bogus_kg": 1}, {"green_coffee_kg": -1}, {"green_coffee_kg": 2.5}):
        try:
            M._seed_world(daily_production_cap=bad)
            res.append(ok(False, f"rejected {bad}"))
        except ValueError as exc:
            res.append(ok(True, f"rejected {bad}: {exc}"))
    return all(res)


def test_prompt(_tmp: Path) -> bool:
    from coffeebench import main as M
    from coffeebench.models import get_model
    from coffeebench.rules_prompt import build_rules_prompt

    res = []
    items, ag = M._seed_world(n_farmers=4, daily_production_cap={"green_specialty_kg": 0})
    farm = next(e for e in ag if e.agent_id == "farmer_D")
    prompt = build_rules_prompt(farm, ag, items, 20, M._build_score_framing(None, 20))
    res.append(ok("green_specialty_kg ($10/kg, ≤ 0 kg/day)" in prompt
                  and "green_coffee_kg ($2/kg, ≤ 30 kg/day)" in prompt, "role table states the caps"))
    items6, ag6 = M._seed_world()
    p6 = build_rules_prompt(ag6[0], ag6, items6, 20, M._build_score_framing(None, 20))
    res.append(ok("green_specialty_kg ($10/kg, ≤ 10 kg/day)" in p6, "default prompt keeps ≤ 10 kg/day"))
    m = get_model("heuristic_farmer")
    m._parse_rules(prompt)
    res.append(ok(m.prod_cap == {"green_specialty_kg": 0, "green_coffee_kg": 30}, f"rule farmer parses {m.prod_cap}"))
    return all(res)


def test_config(tmp: Path) -> bool:
    from coffeebench.config import RunConfig

    cfg = RunConfig.from_toml(write_cfg(tmp, "co_cfg"))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        cfg.apply_economy_overrides()
    res = [ok(cfg.economy.get("daily_production_cap") == {"green_specialty_kg": 0}, "key loaded"),
           ok("WARN" not in buf.getvalue(), f"no warning: {buf.getvalue().strip()!r}")]
    return all(res)


def test_build(tmp: Path) -> bool:
    from coffeebench.config import RunConfig
    from coffeebench.server.prompts import build_system_prompts

    res = []
    cfg = write_cfg(tmp, "co_build")
    env = build_env(cfg)
    c = caps(env.marketplace.items.values())
    res.append(ok(c == {"green_coffee_kg": 30, "green_specialty_kg": 0}, f"env catalog caps: {c}"))
    farms = [a for a in env.agents if a.startswith("farmer_")]
    res.append(ok(len(farms) == 4 and all(
        "green_specialty_kg ($10/kg, ≤ 0 kg/day)" in env.agents[a].system_prompt for a in farms),
        f"all four farmers' prompts state ≤ 0 kg/day: {farms}"))
    hp = build_system_prompts(RunConfig.from_toml(cfg))
    res.append(ok(all("green_specialty_kg ($10/kg, ≤ 0 kg/day)" in hp[a]["prompt"] for a in farms),
                  "Harbor prompts state it too"))
    ba = env.business_apps["farmer_A"]
    r = ba.produce_item("green_specialty_kg", 1)
    res.append(ok(r.get("status") == "error" and "capacity" in r.get("message", ""),
                  f"specialty production refused: {r.get('message')}"))
    r2 = ba.produce_item("green_coffee_kg", 10)
    res.append(ok(r2.get("status") == "success", f"commodity production works: {r2.get('status')}"))
    base = build_env(write_cfg(tmp, "co_build_default", econ_extra=""))
    res.append(ok(caps(base.marketplace.items.values()) == {"green_coffee_kg": 30, "green_specialty_kg": 10},
                  "without the key the catalog keeps the default caps"))
    return all(res)


def produced(run_json: Path) -> dict:
    """{item_id: kg} produced successfully by all farmers over the run."""
    out: dict = {}
    for line in run_json.with_name("run.events.jsonl").read_text().splitlines():
        e = json.loads(line)
        if e.get("type") == "agent_step" and e.get("action") == "produce_item":
            obs = e.get("observation") or {}
            if isinstance(obs, dict) and obs.get("status") == "success":
                item = obs.get("item_id")
                out[item] = out.get(item, 0) + int(obs.get("produced") or 0)
    return out


def test_run(tmp: Path) -> bool:
    res = []
    out = tmp / "out"
    p0 = produced(run_sim(write_cfg(tmp, "co_run_cap0"), 0, out))
    res.append(ok(p0.get("green_specialty_kg", 0) == 0, f"cap 0: no specialty produced ({p0})"))
    res.append(ok(p0.get("green_coffee_kg", 0) > 0, "commodity production goes on"))
    p1 = produced(run_sim(write_cfg(tmp, "co_run_default", econ_extra=""), 0, out))
    res.append(ok(p1.get("green_specialty_kg", 0) > 0, f"control without the key produces specialty ({p1})"))
    return all(res)


def main() -> None:
    tests = [test_seed_world, test_prompt, test_config, test_build, test_run]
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
