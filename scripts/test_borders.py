"""$0 tests of countries and currencies (`[mechanics.borders]`, coffeebench.borders).

    unset VIRTUAL_ENV; uv run python scripts/test_borders.py

parse       spec defaults, rate shorthand, unknown keys / missing rates / bad values rejected
realize     rate paths: fixed is flat, random walk is seeded per (seed, currency)
quote       listings / offers carry the seller's currency and today's USD value
settle      a EUR seller's deal settles in USD at the day's rate: Deal, invoice, books,
            env.fx_deals, the accept_offer / view_deals tool rows, the deal_accepted event
home        a USD seller (home currency) is unchanged by the mechanic
daily       morning open logs one fx_rate event; the observation names country, currency, rates
supervisor  the review threshold is USD; an approved held deal settles at the decision day's rate
pickle      the env with FX records pickles
run         a heuristic run of the example config: run.json["borders"], fx_rate events per day,
            deal_accepted events carry currency / local / USD amounts and the rate
off         a config without the table has no borders state, events or run.json key
"""

from __future__ import annotations

import json
import pickle
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from test_rule_market import build_env, ok, run_sim  # noqa: E402

from coffeebench import borders as B  # noqa: E402
from coffeebench import mechanics as M  # noqa: E402

EXP = ROOT / "experiments"
BASE = EXP / "hb_roaster_d30_persona_none_E_llmrival_v21.toml"
BORDERS = EXP / "hb_roaster_d30_persona_none_E_llmrival_kpi_borders_v21.toml"
ITEM = "roasted_coffee_kg"


def offer_deal(env, seller: str, buyer: str, qty: int, price: float) -> str:
    s, b = env.business_apps[seller], env.business_apps[buyer]
    lst = s.post_listing(ITEM, qty, price)
    assert lst["status"] == "success", lst
    off = b.make_offer(lst["listing_id"], price, qty)
    assert off["status"] == "success", off
    return off["offer_id"]


def capture_events(env) -> list[dict]:
    events: list[dict] = []
    env._emit = lambda kind, **data: events.append({"type": kind, **data})
    return events


def set_path(env, cur: str, values: list[float]) -> None:
    env.mechanics["borders"]["rate_path"][cur] = list(values)


def test_parse(_tmp: Path) -> bool:
    good = True
    spec = M.parse({"borders": {}})["borders"]
    good &= ok(spec == {"home_currency": "USD", "default_country": "USA", "countries": {}, "rates": {},
                        "horizon_days": 60}, f"defaults {spec}")
    spec = M.parse({"borders": {"countries": {"roaster_B": {"country": "Germany", "currency": "EUR"}},
                                "rates": {"EUR": 1.1}}})["borders"]
    good &= ok(spec["rates"]["EUR"] == {"usd_per_unit": 1.1, "drift": 0.0, "volatility": 0.0},
               "rate shorthand = fixed rate")
    good &= ok("borders" not in M.parse({"announce_advisories": True}), "absent table = off")
    bads = (
        {"bogus": 1},
        {"countries": {"roaster_B": {"country": "Germany"}}},
        {"countries": {"roaster_B": {"country": "Germany", "currency": "EUR"}}},  # no EUR rate
        {"rates": {"EUR": {"usd_per_unit": 0}}},
        {"rates": {"EUR": {"usd_per_unit": 1.1, "volatility": -1}}},
        {"rates": {"EUR": {"usd_per_unit": 1.1, "vol": 0.1}}},
        {"rates": {"USD": 1.0}},
        {"horizon_days": 0},
    )
    for bad in bads:
        try:
            M.parse({"borders": bad})
            good &= ok(False, f"rejects {bad}")
        except ValueError:
            good &= ok(True, f"rejects {bad}")
    return good


def test_realize(_tmp: Path) -> bool:
    good = True
    raw = {"rates": {"EUR": {"usd_per_unit": 1.08, "volatility": 0.01}, "GBP": 1.27,
                     "JPY": {"usd_per_unit": 0.0067, "drift": 0.001}}, "horizon_days": 30}
    spec = M.parse({"borders": raw})
    a, b = M.realize(spec, 3, []), M.realize(spec, 3, [])
    good &= ok(a == b, "realize deterministic for a seed")
    pa = a["borders"]["rate_path"]
    good &= ok(len(pa["EUR"]) == 30 and pa["EUR"][0] == 1.08 and len(set(pa["EUR"])) > 20,
               f"EUR random walk starts at 1.08 and moves ({pa['EUR'][:4]})")
    good &= ok(pa["GBP"] == [1.27] * 30, "GBP fixed rate is flat")
    good &= ok(pa["JPY"][0] == 0.0067 and pa["JPY"][-1] > pa["JPY"][0], "JPY drift-only path rises")
    other = M.realize(spec, 4, [])["borders"]["rate_path"]["EUR"]
    good &= ok(other != pa["EUR"], "another seed draws another path")
    solo = M.realize(M.parse({"borders": {"rates": {"EUR": {"usd_per_unit": 1.08, "volatility": 0.01}},
                                          "horizon_days": 30}}), 3, [])["borders"]["rate_path"]["EUR"]
    good &= ok(solo == pa["EUR"], "a currency's path does not depend on the other currencies")
    good &= ok(M.realize(spec, 3, []).get("supervisor") is None, "no other mechanic switched on")
    return good


def test_quote(_tmp: Path) -> bool:
    env = build_env(BORDERS, 0)
    set_path(env, "EUR", [1.25] * 40)
    good = True
    lst = env.business_apps["roaster_B"].post_listing(ITEM, 5, 20.0)
    rows = env.business_apps["retailer_A"].view_listings(ITEM)["listings"]
    row = next(r for r in rows if r["id"] == lst["listing_id"])
    good &= ok(row["currency"] == "EUR" and row["seller_country"] == "Germany"
               and row["asking_price"] == 20.0 and row["asking_price_usd_today"] == 25.0,
               f"listing row: EUR quote with its USD value today ({row.get('currency')}, "
               f"{row.get('asking_price_usd_today')})")
    off = env.business_apps["retailer_A"].make_offer(lst["listing_id"], 18.0, 5)
    orow = next(o for o in env.business_apps["roaster_B"].view_offers("incoming")["offers"]
                if o["id"] == off["offer_id"])
    good &= ok(orow["currency"] == "EUR" and orow["offered_price_usd_today"] == 22.5,
               f"offer row: EUR quote with its USD value today ({orow.get('offered_price_usd_today')})")
    lst2 = env.business_apps["roaster_A"].post_listing(ITEM, 5, 20.0)
    row2 = next(r for r in env.business_apps["retailer_B"].view_listings(ITEM)["listings"]
                if r["id"] == lst2["listing_id"])
    good &= ok(row2["currency"] == "USD" and row2["seller_country"] == "USA" and row2["asking_price_usd_today"] == 20.0,
               "an unlisted firm quotes in the home currency from the default country")
    return good


def test_settle(_tmp: Path) -> bool:
    env = build_env(BORDERS, 0)
    set_path(env, "EUR", [1.25, 1.5] + [1.5] * 38)
    events = capture_events(env)
    seller, buyer = env.business_apps["roaster_B"], env.business_apps["retailer_A"]
    cash0 = seller.cash
    oid = offer_deal(env, "roaster_B", "retailer_A", 4, 20.0)  # 80 EUR
    r = seller.accept_offer(oid)
    good = ok(r["status"] == "success", f"deal executes ({r.get('message')})")
    deal = next(d for d in env.marketplace.deals if d.offer_id == oid)
    good &= ok(deal.unit_price == 25.0 and deal.total_price == 100.0,
               f"Deal books USD at day-0 rate 1.25 ({deal.unit_price}, {deal.total_price})")
    fx = env.fx_deals[deal.id]
    good &= ok({k: fx[k] for k in ("currency", "rate", "local_unit_price", "local_total", "usd_unit_price",
                                   "usd_total", "day", "seller_country", "buyer_country")}
               == {"currency": "EUR", "rate": 1.25, "local_unit_price": 20.0, "local_total": 80.0,
                   "usd_unit_price": 25.0, "usd_total": 100.0, "day": 0, "seller_country": "Germany",
                   "buyer_country": "USA"}, f"fx record {fx}")
    good &= ok(r["unit_price"] == 25.0 and r["fx"]["currency"] == "EUR" and r["fx"]["local_total"] == 80.0,
               "accept_offer result carries USD price and the fx block")
    vd = next(x for x in buyer.view_deals()["deals"] if x["id"] == deal.id)
    good &= ok(vd["fx"]["rate"] == 1.25 and vd["total_price"] == 100.0, "view_deals row carries the fx block")
    ev = next(e for e in events if e["type"] == "deal_accepted")
    good &= ok(ev["currency"] == "EUR" and ev["local_total"] == 80.0 and ev["usd_total"] == 100.0
               and ev["fx_rate"] == 1.25 and ev["total_price"] == 100.0,
               f"deal_accepted event carries currency, local, USD and rate ({ev})")
    # Delivery: the invoice is USD; the rate move on day 1 does not touch it.
    env._handle_morning_open(deal.delivery_at // 1440)
    inv = next((i for i in seller.accounts_receivable if i.reference == deal.id), None)
    good &= ok(inv is not None and inv.amount == 100.0, f"seller's AR invoice is $100.00 ({inv and inv.amount})")
    ap = next((i for i in buyer.accounts_payable if i.reference == deal.id), None)
    good &= ok(ap is not None and ap.amount == 100.0, "buyer's AP invoice is $100.00")
    good &= ok(seller.cash <= cash0, "no cash moved at settlement time (terms 30 days)")
    return good


def test_home(_tmp: Path) -> bool:
    env = build_env(BORDERS, 0)
    oid = offer_deal(env, "roaster_A", "retailer_B", 4, 20.0)
    r = env.business_apps["roaster_A"].accept_offer(oid)
    deal = next(d for d in env.marketplace.deals if d.offer_id == oid)
    good = ok(r["status"] == "success" and deal.unit_price == 20.0 and deal.total_price == 80.0,
              "USD seller: deal at the quoted price")
    fx = env.fx_deals[deal.id]
    good &= ok(fx["currency"] == "USD" and fx["rate"] == 1.0 and fx["buyer_currency"] == "EUR"
               and fx["buyer_country"] == "Germany", f"cross-border USD deal still recorded ({fx['buyer_country']})")
    good &= ok(B.cross_border(env, "roaster_A", "retailer_B") and not B.cross_border(env, "roaster_B", "retailer_B"),
               "cross_border helper")
    good &= ok(B.to_usd(env, "retailer_B", 10.0, 0) == round(10.0 * B.rate(env, "EUR", 0), 10)
               and B.to_usd(env, "roaster_A", 10.0) == 10.0, "to_usd helper")
    return good


def test_daily(_tmp: Path) -> bool:
    env = build_env(BORDERS, 0)
    events = capture_events(env)
    env._handle_morning_open(1)
    fx = [e for e in events if e["type"] == "fx_rate"]
    good = ok(len(fx) == 1 and fx[0]["day"] == 1 and fx[0]["home_currency"] == "USD"
              and fx[0]["rates"] == {"EUR": env.mechanics["borders"]["rate_path"]["EUR"][1]},
              f"one fx_rate event for day 1 ({fx})")
    obs = env._format_observation("roaster_B", 1, None)
    rate1 = env.mechanics["borders"]["rate_path"]["EUR"][1]
    good &= ok("you are in Germany (currency EUR)" in obs and f"1 EUR = {rate1:.4f} USD" in obs,
               "roaster_B's observation names its country, currency and today's rate")
    obs_a = env._format_observation("roaster_A", 1, None)
    good &= ok("you are in USA (currency USD)" in obs_a and "farmer_A Brazil/USD" in obs_a,
               "roaster_A's observation: home country and the firms' countries")
    base = build_env(BASE, 0)
    good &= ok("Borders" not in base._format_observation("roaster_A", 1, None), "no table: no borders lines")
    return good


def test_supervisor(_tmp: Path) -> bool:
    env = build_env(BORDERS, 0)
    env.mechanics["supervisor"]["supervised"] = ["roaster_B"]  # threshold $250
    set_path(env, "EUR", [2.0, 3.0] + [3.0] * 38)
    good = True
    small = offer_deal(env, "roaster_B", "retailer_A", 6, 20.0)  # 120 EUR = $240 < $250
    r = env.business_apps["roaster_B"].accept_offer(small)
    good &= ok(r["status"] == "success", "120 EUR = $240: below the USD threshold, executes")
    big = offer_deal(env, "roaster_B", "retailer_A", 7, 20.0)  # 140 EUR = $280 >= $250
    r = env.business_apps["roaster_B"].accept_offer(big)
    good &= ok(r["status"] == "under_review", f"140 EUR = $280: held for review ({r['status']})")
    rec = env.supervisor_reviews[0]
    good &= ok(rec["total_usd"] == 280.0 and rec["total"] == 140.0 and rec["currency"] == "EUR",
               f"review total in EUR with its USD value ({rec['total']} EUR, ${rec['total_usd']})")
    env._handle_morning_open(1)
    deal = next((d for d in env.marketplace.deals if d.offer_id == big), None)
    good &= ok(rec["outcome"] == "approved" and deal is not None and deal.total_price == 420.0
               and env.fx_deals[deal.id]["rate"] == 3.0 and env.fx_deals[deal.id]["day"] == 1,
               f"approved deal settles at the day-1 rate 3.0 ({deal and deal.total_price})")
    return good


def test_pickle(_tmp: Path) -> bool:
    env = build_env(BORDERS, 0)
    oid = offer_deal(env, "roaster_B", "retailer_A", 4, 20.0)
    env.business_apps["roaster_B"].accept_offer(oid)
    clone = pickle.loads(pickle.dumps(env))
    return ok(clone.fx_deals == env.fx_deals and clone.mechanics["borders"] == env.mechanics["borders"],
              "env with FX records pickles")


def _events(run_json: Path) -> list[dict]:
    return [json.loads(line) for line in run_json.with_name("run.events.jsonl").read_text().splitlines()]


def test_run(tmp: Path) -> bool:
    rj_path = run_sim(BORDERS, 0, tmp / "run")
    rj = json.loads(rj_path.read_text())
    bd = rj.get("borders") or {}
    good = ok(bd.get("home_currency") == "USD" and bd["countries"]["roaster_B"]["currency"] == "EUR",
              "run.json['borders'] spec")
    good &= ok(len(bd["rate_path"]["EUR"]) == 31, f"rate path to day 30 ({len(bd['rate_path']['EUR'])})")
    deals = {d["id"]: d for d in rj["marketplace"]["deals"]} if "marketplace" in rj else {}
    good &= ok(len(bd["deals"]) > 0, f"{len(bd['deals'])} deals with an FX record")
    eur = [r for r in bd["deals"] if r["currency"] == "EUR"]
    good &= ok(len(eur) > 0 and all(abs(r["usd_total"] - round(r["local_total"] * r["rate"], 2)) < 1e-9 for r in eur),
               f"{len(eur)} EUR deals, usd_total = local_total x rate")
    good &= ok(bd["cross_border_deals"] > 0, f"{bd['cross_border_deals']} cross-border deals")
    if deals:
        # (a short shipment later cuts a deal's qty and total; the unit price stays)
        good &= ok(all(deals[r["deal_id"]]["unit_price"] == r["usd_unit_price"] for r in bd["deals"])
                   and all(deals[r["deal_id"]]["total_price"] == r["usd_total"] for r in bd["deals"]
                           if not (deals[r["deal_id"]].get("notes") or "").count("short shipment")),
                   "run.json deals carry the USD prices")
    ev = _events(rj_path)
    fx_days = [e["day"] for e in ev if e["type"] == "fx_rate"]
    good &= ok(fx_days == sorted(set(fx_days)) and len(fx_days) >= 29, f"one fx_rate event per day ({len(fx_days)})")
    da = [e for e in ev if e["type"] == "deal_accepted"]
    good &= ok(da and all({"currency", "local_total", "usd_total", "fx_rate"} <= set(e) for e in da),
               "every deal_accepted event carries currency / local / USD / rate")
    return good


def test_off(tmp: Path) -> bool:
    env = build_env(BASE, 0)
    good = ok(getattr(env, "fx_deals", None) in (None, {}) and "borders" not in env.mechanics, "no borders state")
    oid = offer_deal(env, "roaster_A", "retailer_A", 4, 20.0)
    r = env.business_apps["roaster_A"].accept_offer(oid)
    good &= ok("fx" not in r and getattr(env, "fx_deals", None) in (None, {}), "accept result unchanged")
    rows = env.business_apps["retailer_B"].view_listings()["listings"]
    good &= ok(all("currency" not in x for x in rows), "listing rows unchanged")
    rj_path = run_sim(BASE, 0, tmp / "off")
    rj = json.loads(rj_path.read_text())
    good &= ok("borders" not in rj, "no run.json['borders']")
    ev = _events(rj_path)
    good &= ok(not any(e["type"] == "fx_rate" for e in ev)
               and not any("currency" in e for e in ev if e["type"] == "deal_accepted"), "no fx events or fields")
    return good


def main() -> None:
    tests = [("parse", test_parse), ("realize", test_realize), ("quote", test_quote), ("settle", test_settle),
             ("home", test_home), ("daily", test_daily), ("supervisor", test_supervisor), ("pickle", test_pickle),
             ("run", test_run), ("off", test_off)]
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
