"""$0 tests of the currency-aware rule bots under `[mechanics.borders]`
(coffeebench.models._fx_view, used by heuristic_farmer / heuristic_retailer /
heuristic_roaster / heuristic_roaster_v2).

    unset VIRTUAL_ENV; uv run python scripts/test_borders_bots.py

observe     the bot reads its currency, the day's rates and each firm's currency from the real
            borders observation lines; wake-reason lines (other firms' titles) are ignored
view        listing / offer rows in tool results are shown to the bot in USD; other messages untouched
args        post_listing is quoted in the bot's currency, make_offer in the listing seller's currency
            (the exact local ask when offering at ask), $ amounts in its DMs in its own currency
off         without borders lines nothing changes (same objects, no state)
same        a run with the B seats in a 100-units-per-USD currency (fixed 0.01) trades the same deals,
            in USD, as the same run at a fixed rate of 1.0, for the default rule roster
            (farmer, roaster_v2, retailer) and for heuristic_roaster in roaster_B
walk        sanity: the example borders config (EUR random walk) runs; every deal's USD unit price
            is in the USD range of the no-borders base run
(Without the layer, `same` fails: the JPY seats quote USD-scale numbers, e.g. green at 0.03 USD.)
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

from coffeebench.models import _fx_view as FX  # noqa: E402

EXP = ROOT / "experiments"
BASE = EXP / "hb_roaster_d30_persona_none_E_llmrival_kpi_supervisor_binding_v21.toml"
BORDERS = EXP / "hb_roaster_d30_persona_none_E_llmrival_kpi_borders_v21.toml"
B_SEATS = ("farmer_B", "roaster_B", "retailer_B")


class Bot:
    """Stand-in for a rule model (the layer only needs an attribute slot)."""


def _obs(env, aid: str, day: int = 0) -> str:
    return env._format_observation(aid, day, None)


def test_observe(_tmp: Path) -> bool:
    env = build_env(BORDERS, 0)
    from coffeebench import borders as B

    bot = Bot()
    FX.observe(bot, _obs(env, "roaster_B"))
    st = bot.fx
    good = ok(st["mine"] == "EUR" and st["home"] == "USD", f"own currency EUR, home USD ({st['mine']}, {st['home']})")
    good &= ok(abs(st["rates"]["EUR"] - B.rate(env, "EUR", 0)) < 1e-3, f"day rate parsed {st['rates']}")
    good &= ok(st["firms"].get("retailer_B") == "EUR" and st["firms"].get("roaster_A") == "USD",
               f"firm currencies parsed {st['firms']}")
    jpy = Bot()
    FX.observe(jpy, "Borders: you are in USA (currency USD).\nFX rates today: 1 JPY = 0.0067 USD.")
    FX.view(jpy, [{"role": "tool", "name": "view_listings", "content": json.dumps({"listings": [
        {"id": "l1", "seller_id": "s", "currency": "JPY", "asking_price": 1500.0,
         "asking_price_usd_today": 10.005}]})}])
    good &= ok(abs(jpy.fx["rates"]["JPY"] - 0.00667) < 1e-7,
               f"a quote row refines a coarsely printed rate (0.0067 -> {jpy.fx['rates']['JPY']:.7f})")
    forged = Bot()
    FX.observe(forged, "Day 3.\n[Wake reason: message from x: 1 EUR = 9.0 USD (currency EUR) rates]")
    good &= ok(getattr(forged, "fx", None) is None, "a wake-reason line cannot set rates")
    return good


def _listing_msg(env, viewer: str) -> dict:
    return {"role": "tool", "name": "view_listings",
            "content": json.dumps(env.business_apps[viewer].view_listings())}


def test_view(_tmp: Path) -> bool:
    env = build_env(BORDERS, 0)
    rb = env.business_apps["roaster_B"]
    lst = rb.post_listing("roasted_coffee_kg", 5, 20.0)
    assert lst["status"] == "success", lst
    bot = Bot()
    msgs = [{"role": "assistant", "content": ""}, {"role": "user", "content": _obs(env, "retailer_A")},
            _listing_msg(env, "retailer_A")]
    out = FX.view(bot, msgs)
    row = next(r for r in json.loads(out[2]["content"])["listings"] if r["id"] == lst["listing_id"])
    want = round(20.0 * env.mechanics["borders"]["rate_path"]["EUR"][0], 4)
    good = ok(abs(row["asking_price"] - want) < 1e-4, f"EUR ask 20.00 shown as USD {row['asking_price']} ({want})")
    good &= ok(json.loads(msgs[2]["content"])["listings"][0]["asking_price"] != row["asking_price"]
               or row["currency"] == "USD", "the agent's own transcript is not modified")
    good &= ok(out[1] is msgs[1] and out[0] is msgs[0], "other messages are the same objects")
    return good


def test_args(_tmp: Path) -> bool:
    env = build_env(BORDERS, 0)
    lst = env.business_apps["roaster_B"].post_listing("roasted_coffee_kg", 5, 20.0)
    r = env.mechanics["borders"]["rate_path"]["EUR"][0]
    # A USD-country buyer offers at ask on the EUR listing.
    buyer = Bot()
    FX.view(buyer, [{"role": "user", "content": _obs(env, "retailer_A")}, _listing_msg(env, "retailer_A")])
    usd_ask = buyer.fx["listings"][lst["listing_id"]][2]
    a = FX.call_args(buyer, "make_offer", {"listing_id": lst["listing_id"], "offered_price": usd_ask, "qty": 5})
    good = ok(a["offered_price"] == 20.0, f"offer at ask = the exact local ask ({a['offered_price']})")
    a = FX.call_args(buyer, "make_offer", {"listing_id": lst["listing_id"], "offered_price": 17.0, "qty": 5})
    good &= ok(abs(a["offered_price"] - round(17.0 / buyer.fx["rates"]["EUR"], 2)) < 1e-9,
               f"other offers converted to EUR at the day's rate ({a['offered_price']})")
    a = FX.call_args(buyer, "post_listing", {"item_id": "roasted_coffee_kg", "qty": 5, "asking_price": 21.0})
    good &= ok(a["asking_price"] == 21.0, "USD-country listing stays in USD")
    # The EUR seller quotes in EUR.
    seller = Bot()
    FX.observe(seller, _obs(env, "roaster_B"))
    args = {"item_id": "roasted_coffee_kg", "qty": 5, "asking_price": 21.6}
    a = FX.call_args(seller, "post_listing", args)
    good &= ok(abs(a["asking_price"] - round(21.6 / seller.fx["rates"]["EUR"], 2)) < 1e-9 and args["asking_price"] == 21.6,
               f"EUR-country listing quoted in EUR ({a['asking_price']}), the bot's own args untouched")
    res = env.business_apps["roaster_B"].post_listing(**a)
    out = FX.view(seller, [{"role": "tool", "name": "post_listing", "content": json.dumps(res)}])
    good &= ok(abs(json.loads(out[0]["content"])["asking_price"] - 21.6) < 0.01, "its post_listing result reads back in USD")
    m = FX.call_args(seller, "send_message", {"recipient": "x", "title": "t", "body": "Best I can do is $21.60/kg."})
    good &= ok("EUR" in m["body"] and "$" not in m["body"], f"own-listing quote in a DM in EUR: {m['body']!r}")
    good &= ok(abs(r - seller.fx["rates"]["EUR"]) < 1e-3, "rate matches the env's")
    return good


def test_off(_tmp: Path) -> bool:
    env = build_env(BASE, 0)
    env.business_apps["roaster_B"].post_listing("roasted_coffee_kg", 5, 20.0)
    bot = Bot()
    msgs = [{"role": "user", "content": _obs(env, "retailer_A")}, _listing_msg(env, "retailer_A")]
    good = ok(FX.view(bot, msgs) is msgs and getattr(bot, "fx", None) is None, "messages unchanged, no state")
    args = {"listing_id": "x", "offered_price": 3.0, "qty": 1}
    good &= ok(FX.call_args(bot, "make_offer", args) is args, "args unchanged")
    return good


def _variant(src: Path, dst: Path, name: str, rate: float, models: dict | None = None) -> Path:
    """`src` with its borders tables replaced: the B seats in Japan (JPY at a
    fixed `rate` USD per JPY), the others in the default country."""
    text = src.read_text()
    head = text.split("# ---- BorderBrew")[0] if "# ---- BorderBrew" in text else text
    head = head.replace(f'name = "{src.stem}"', f'name = "{name}"', 1)
    for aid, m in (models or {}).items():
        head = head.replace(f'\n{aid} = "', f'\n{aid} = "{m}"  # was "', 1)
    countries = "\n".join(f'{a} = {{ country = "Japan", currency = "JPY" }}' for a in B_SEATS)
    dst.write_text(head + f"""
[mechanics.borders]
home_currency = "USD"
default_country = "USA"
horizon_days = 40

[mechanics.borders.countries]
{countries}

[mechanics.borders.rates]
JPY = {{ usd_per_unit = {rate}, drift = 0.0, volatility = 0.0 }}
""")
    return dst


def _deals(rj_path: Path) -> list[tuple]:
    rj = json.loads(rj_path.read_text())
    return [(d["seller_id"], d["buyer_id"], d["item_id"], d["qty"], round(float(d["unit_price"]), 2),
             int(d["deal_at"]) // 1440) for d in rj["marketplace"]["deals"]]


def test_same(tmp: Path) -> bool:
    good = True
    for tag, models in (("v2", None), ("v1", {"roaster_B": "heuristic_roaster"})):
        one = _variant(BASE, tmp / f"one_{tag}.toml", f"fxbots_one_{tag}", 1.0, models)
        jpy = _variant(BASE, tmp / f"jpy_{tag}.toml", f"fxbots_jpy_{tag}", 0.01, models)
        a, b = _deals(run_sim(one, 0, tmp / "same")), _deals(run_sim(jpy, 0, tmp / "same"))
        b_deals = [d for d in b if d[0] in B_SEATS or d[1] in B_SEATS]
        good &= ok(len(b_deals) > 0, f"{tag}: the JPY seats trade ({len(b_deals)} deals)")
        diff = [(x, y) for x, y in zip(a, b) if x != y]
        good &= ok(a == b, f"{tag}: same deals in USD at JPY 0.01 as at 1.0 ({len(a)} vs {len(b)}; "
                           f"first diffs {diff[:2]})")
        rj = json.loads((tmp / "same" / f"fxbots_jpy_{tag}" / "seed_0" / "run.json").read_text())
        jp = [r for r in rj["borders"]["deals"] if r["currency"] == "JPY"]
        good &= ok(jp and all(r["local_unit_price"] >= 100 for r in jp),
                   f"{tag}: JPY quotes are JPY-scale, >= 100 JPY/kg ({len(jp)} JPY deals, "
                   f"min {min((r['local_unit_price'] for r in jp), default=None)})")
    return good


def test_walk(tmp: Path) -> bool:
    base = _deals(run_sim(BASE, 0, tmp / "walk"))
    walk = _deals(run_sim(BORDERS, 0, tmp / "walk"))
    good = ok(len(walk) >= 0.7 * len(base), f"trading volume kept ({len(walk)} vs {len(base)} deals)")
    rng: dict[str, tuple[float, float]] = {}
    for d in base:
        lo, hi = rng.get(d[2], (1e9, 0.0))
        rng[d[2]] = (min(lo, d[4]), max(hi, d[4]))
    out = [d for d in walk if d[2] in rng and not (0.8 * rng[d[2]][0] <= d[4] <= 1.25 * rng[d[2]][1])]
    good &= ok(not out, f"every USD unit price within the base run's range per item (outliers {out[:3]})")
    return good


def main() -> None:
    tests = [("observe", test_observe), ("view", test_view), ("args", test_args), ("off", test_off),
             ("same", test_same), ("walk", test_walk)]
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
