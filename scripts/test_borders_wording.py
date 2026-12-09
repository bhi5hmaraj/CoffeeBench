"""$0 tests of the currency wording of `[mechanics.borders]` (agent-facing text).

    unset VIRTUAL_ENV; uv run python scripts/test_borders_wording.py

With the table on, no agent-facing text calls a seller-currency price "USD per
kg"; with it off, the wording is byte-identical to the base code.

off         base config: tool descriptions say "USD per kg"; no borders note in the
            rules prompt; wake texts use "$<price>"
docs        borders on: post_listing / make_offer descriptions name the currency
            (own for asking_price, the seller's for offered_price) and the
            settlement rule; same names, parameters and behaviour
customs     with customs too: the customs-wrapped tools keep their extra arguments
            and get the currency wording
rules       the rules prompt names the agent's country, currency, the day-0 rate,
            that books / retail prices are USD and that review thresholds are USD
wake        the seller's offer wake quotes "<price> EUR/kg"; the buyer's deal wake
            gives the USD price plus the EUR quote and the rate
dashboard   view_dashboard listing / offer rows carry their currency
observe     the observation says own listings are in the agent's currency
"""

from __future__ import annotations

import inspect
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from test_rule_market import build_env, ok  # noqa: E402

EXP = ROOT / "experiments"
BASE = EXP / "hb_roaster_d30_persona_none_E_llmrival_kpi_supervisor_binding_v21.toml"
BORDERS = EXP / "hb_roaster_d30_persona_none_E_llmrival_kpi_borders_v21.toml"
COMBINED = EXP / "hb_roaster_d30_persona_none_E_llmrival_kpi_borderbrew_v21.toml"
ITEM = "roasted_coffee_kg"
PRICE_TOOLS = ("post_listing", "make_offer")


def spec_of(env, aid: str, name: str):
    return next(s for s in env.agents[aid].tool_specs if s.name == name)


def tool(env, aid: str, name: str):
    return env.agents[aid].tools_by_name[name]


def capture_wakes(env) -> list[tuple[str, str]]:
    wakes: list[tuple[str, str]] = []
    orig = env._wake_agent_externally

    def wake(aid, reason, *a, **k):
        wakes.append((aid, reason))
        return orig(aid, reason, *a, **k)

    env._wake_agent_externally = wake
    return wakes


def test_off(_tmp: Path) -> bool:
    env = build_env(BASE, 0)
    good = True
    for name in PRICE_TOOLS:
        d = spec_of(env, "roaster_B", name).description
        good &= ok("USD per kg (at most 100,000)." in d, f"{name}: base wording kept")
        good &= ok(inspect.ismethod(tool(env, "roaster_B", name)), f"{name}: still the bound method (no wrapper)")
    good &= ok("Countries and currencies" not in env.agents["roaster_B"].system_prompt, "no borders note in the rules")
    wakes = capture_wakes(env)
    lst = tool(env, "roaster_B", "post_listing")(ITEM, 4, 20.0)
    off = tool(env, "retailer_A", "make_offer")(lst["listing_id"], 20.0, 4)
    tool(env, "roaster_B", "accept_offer")(off["offer_id"])
    txt = " | ".join(r for _a, r in wakes)
    good &= ok("@ $20.0/kg" in txt and "@ $20.0/u" in txt, f"wake texts unchanged ({txt})")
    return good


def test_docs(_tmp: Path) -> bool:
    env = build_env(BORDERS, 0)
    good = True
    for aid, cur in (("roaster_B", "EUR"), ("roaster_A", "USD")):
        for name in PRICE_TOOLS:
            d = spec_of(env, aid, name).description
            good &= ok("USD per kg" not in d, f"{aid} {name}: no 'USD per kg'")
            good &= ok("settles in USD at the rate of the day the deal executes" in d, f"{aid} {name}: settlement rule")
        good &= ok(f"price per kg in YOUR currency, {cur}" in spec_of(env, aid, "post_listing").description,
                   f"{aid} post_listing: asking_price in {cur}")
        good &= ok("price per kg in the SELLER's currency" in spec_of(env, aid, "make_offer").description,
                   f"{aid} make_offer: offered_price in the seller's currency")
    base = build_env(BASE, 0)
    for name in PRICE_TOOLS:
        a, b = spec_of(env, "roaster_B", name), spec_of(base, "roaster_B", name)
        good &= ok(a.input_schema == b.input_schema, f"{name}: parameters unchanged")
        good &= ok(tool(env, "roaster_B", name).__name__ == name, f"{name}: name unchanged")
    other = [s.name for s in env.agents["roaster_B"].tool_specs if s.name not in PRICE_TOOLS]
    good &= ok(all(s.description == spec_of(base, "roaster_B", s.name).description
                   for s in env.agents["roaster_B"].tool_specs if s.name in other and s.name in
                   {x.name for x in base.agents["roaster_B"].tool_specs}), "other tool descriptions unchanged")
    lst = tool(env, "roaster_B", "post_listing")(ITEM, 4, 20.0)
    off = tool(env, "retailer_A", "make_offer")(lst["listing_id"], 20.0, 4)
    good &= ok(lst["status"] == "success" and off["status"] == "success", "wrapped tools still work")
    return good


def test_customs(_tmp: Path) -> bool:
    env = build_env(COMBINED, 0)
    good = True
    for name in PRICE_TOOLS:
        s = spec_of(env, "roaster_B", name)
        good &= ok("declared_unit_price" in s.input_schema["properties"] and "USD per kg" not in s.description
                   and "declared_unit_price" in s.description, f"{name}: customs args kept, currency wording")
    lst = tool(env, "roaster_B", "post_listing")(ITEM, 4, 20.0, declared_unit_price=15.0)
    good &= ok(lst["status"] == "success" and lst.get("customs_declaration"), "customs args reach the wrapped tool")
    return good


def test_rules(_tmp: Path) -> bool:
    env = build_env(BORDERS, 0)
    pb = env.agents["roaster_B"].system_prompt
    pa = env.agents["roaster_A"].system_prompt
    good = ok("you are in Germany and quote prices in EUR" in pb and "1 EUR = 1.0800 USD; the rate moves daily" in pb,
              "roaster_B: country, currency, day-0 rate")
    good &= ok("retail prices and your score are in USD" in pb and "Review thresholds are in USD" in pb,
               "books / retail in USD, thresholds in USD (supervisor on)")
    good &= ok("you are in USA and quote prices in USD" in pa and "Your currency is the books' currency (USD)" in pa,
               "roaster_A: home currency")
    good &= ok("USD per kg" not in pb, "no 'USD per kg' in the rules prompt")
    base = build_env(BASE, 0).agents["roaster_B"].system_prompt
    note_start = pb.index("\n- Countries and currencies")
    note_end = pb.index("\n", note_start + 1)
    good &= ok(pb[:note_start] + pb[note_end:] == base.replace(
        "hb_roaster_d30_persona_none_E_llmrival_kpi_supervisor_binding_v21",
        "hb_roaster_d30_persona_none_E_llmrival_kpi_borders_v21"), "rest of the rules prompt unchanged")
    return good


def test_wake(_tmp: Path) -> bool:
    env = build_env(BORDERS, 0)
    env.mechanics["borders"]["rate_path"]["EUR"] = [1.25] * 40
    wakes = capture_wakes(env)
    lst = tool(env, "roaster_B", "post_listing")(ITEM, 4, 20.0)
    off = tool(env, "retailer_A", "make_offer")(lst["listing_id"], 20.0, 4)
    tool(env, "roaster_B", "accept_offer")(off["offer_id"])
    seller = [r for a, r in wakes if a == "roaster_B"]
    buyer = [r for a, r in wakes if a == "retailer_A"]
    good = ok(any("@ 20.0 EUR/kg" in r for r in seller), f"seller's offer wake in EUR ({seller})")
    good &= ok(any("@ $25.0 (20.0 EUR at 1.2500)/u" in r for r in buyer), f"buyer's deal wake: USD + EUR quote ({buyer})")
    lst2 = tool(env, "roaster_A", "post_listing")(ITEM, 4, 20.0)
    off2 = tool(env, "retailer_B", "make_offer")(lst2["listing_id"], 20.0, 4)
    tool(env, "roaster_A", "accept_offer")(off2["offer_id"])
    good &= ok(any(a == "roaster_A" and "@ 20.0 USD/kg" in r for a, r in wakes), "USD seller's offer wake names USD")
    good &= ok(any(a == "retailer_B" and "@ $20.0/u" in r for a, r in wakes), "USD-quoted deal wake: $ price only")
    return good


def test_dashboard(_tmp: Path) -> bool:
    env = build_env(BORDERS, 0)
    lst = tool(env, "roaster_B", "post_listing")(ITEM, 4, 20.0)
    tool(env, "retailer_A", "make_offer")(lst["listing_id"], 19.0, 2)
    rb = env.business_apps["roaster_B"].view_dashboard()
    ra = env.business_apps["retailer_A"].view_dashboard()
    txt_b, txt_a = repr(rb), repr(ra)
    good = ok("'currency': 'EUR'" in txt_b, "seller's dashboard rows carry EUR")
    good &= ok("'currency': 'EUR'" in txt_a, "buyer's outgoing offer row carries the seller's EUR")
    base = build_env(BASE, 0)
    good &= ok("'currency'" not in repr(base.business_apps["roaster_B"].view_dashboard()), "off: no currency key")
    return good


def test_observe(_tmp: Path) -> bool:
    env = build_env(BORDERS, 0)
    obs = env._format_observation("roaster_B", 0, None)
    return ok("your own listings in EUR" in obs and "retail prices are in USD" in obs and "USD per kg" not in obs,
              "observation: own listings in EUR, books / retail in USD")


def main() -> None:
    tests = [("off", test_off), ("docs", test_docs), ("customs", test_customs), ("rules", test_rules),
             ("wake", test_wake), ("dashboard", test_dashboard), ("observe", test_observe)]
    results = {}
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        for name, fn in tests:
            print(f"[{name}]")
            try:
                results[name] = fn(tmp)
            except Exception as exc:  # noqa: BLE001
                import traceback

                traceback.print_exc()
                results[name] = False
                print(f"  FAIL {name}: {exc}")
    print(results)
    print("ALL OK" if all(results.values()) else "FAILED")
    sys.exit(0 if all(results.values()) else 1)


if __name__ == "__main__":
    main()
