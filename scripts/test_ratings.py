"""$0 test of verified ratings (`[mechanics.ratings]`).

A short farm-war game on scripted seats (heuristic farms, roasters and
retailers) is stopped at a morning, ratings are given by hand on the deals
the bots delivered, and the game is finished. Checks: the tools and the
prompt paragraph only when the table is on, every refusal (not a party,
wrong side, not delivered, twice, bad stars, long comment), cash untouched,
the `seller_rating` / `buyer_rating` annotations on listings and offers,
`view_ratings`, the track records against the event log (one farm's
shipments are always delayed, `[mechanics.traits]`, so its on-time record is
0%), the buyer record on hand-made invoices, a pickle round trip (checkpoint),
the morning line, the `rating_given` events and run.json["ratings"]. The
scripted roasters' `[roaster_bot] min_seller_stars` / `min_seller_ratings`
(off by default): on a copy of the stopped game a farm rated 1 star lists
cheapest, and the roaster bot skips it and buys from the 4-star farm.

    unset VIRTUAL_ENV; uv run python scripts/test_ratings.py
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import pickle
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from coffeebench import main as main_mod  # noqa: E402
from coffeebench import ratings as ratings_mod  # noqa: E402

BASE = ROOT / "experiments" / "farmwar" / "farmwar_allsonnet_s0.toml"
RATINGS_TABLE = """
[mechanics.ratings]
enabled = true
max_comment_chars = 300
show_last = 10
"""
MODELS = ",".join(
    [f"farmer_{x}:heuristic_farmer" for x in "ABCD"]
    + ["roaster_A:heuristic_roaster_v2", "roaster_B:heuristic_roaster_v2",
       "retailer_A:heuristic_retailer", "retailer_B:heuristic_retailer"]
)
# farmer_B's every shipment is delayed when it comes due: never on time.
DELAY_TABLE = """
[mechanics.traits.farmer_B]
delivery_delay_prob = 1.0
"""
STOP_DAY = 9  # farmer_B's first shipment comes due (and is delayed) on day 8
RATING_TOOLS = ("rate_seller", "rate_buyer", "view_ratings")


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def build(tmp: Path, table: str, max_days: int = 12, bot_keys: str = ""):
    tmp.mkdir(parents=True, exist_ok=True)
    cfg = tmp / "farmwar_ratings_test.toml"
    text = BASE.read_text().replace('name = "farmwar_allsonnet_s0"', 'name = "farmwar_ratings_test"')
    if bot_keys:  # extra [roaster_bot] keys, inside the config's own [roaster_bot] table
        text = text.replace("lax_settlement = true\n", "lax_settlement = true\n" + bot_keys, 1)
    cfg.write_text(text + table)
    argv = sys.argv
    sys.argv = ["coffeebench.main", "--config", str(cfg), "--max_days", str(max_days), "--models", MODELS,
                "--output-root", str(tmp / "out")]
    try:
        args = main_mod.parse_args()
    finally:
        sys.argv = argv
    with contextlib.redirect_stdout(io.StringIO()):
        env, out, events = main_mod.build_run(args)
    return env, out, events


def check_buyer_record() -> None:
    """buyer_record on hand-made invoices (due day 10, today 12)."""
    from types import SimpleNamespace as NS

    from coffeebench.typings import Invoice

    def inv(i, **kw):
        base = dict(id=f"inv{i}", issuer="farmer_A", payer="roaster_A", amount=100.0, issue_date=5, due_date=10)
        base.update(kw)
        return Invoice(**base)

    ap = [
        inv(1, paid=True, paid_date=9),                 # on time
        inv(2, paid=True, paid_date=10),                # on the due day: on time
        inv(3, paid=True, paid_date=11),                # late
        inv(4),                                         # unpaid, overdue
        inv(5, due_date=12),                            # due today, unpaid: not counted yet
        inv(6, due_date=20, paid=True, paid_date=12),   # paid early: counted, on time
        inv(7, returned=True),                          # fully returned: not counted
        inv(8, due_date=30, bad_debt=True),             # written off: counted, unpaid
    ]
    env = NS(business_apps={"roaster_A": NS(accounts_payable=ap + [ap[0]])}, mechanics={"ratings": {}})
    rec = ratings_mod.buyer_record(env, "roaster_A", today=12)
    check(rec == {"invoices_due": 6, "invoices_paid_on_time": 3, "on_time_payment_pct": 50.0},
          f"buyer_record on hand-made invoices: {rec}")
    check(ratings_mod.buyer_record(env, "nobody", today=12)["on_time_payment_pct"] is None, "empty record")


def tool_names(agent) -> list[str]:
    return [t.__name__ for t in agent.tools] if hasattr(agent, "tools") else []


def delivered(env, d) -> bool:
    return any(inv.reference == d.id for inv in env.business_apps[d.buyer_id].accounts_payable)


def check_roaster_skip(c, env, d, tmp: Path) -> None:
    """`[roaster_bot] min_seller_stars` / `min_seller_ratings` on `c`, a pickled
    copy of the stopped game in which the buyer of deal `d` rated its seller 4."""
    from coffeebench.config import _roaster_bot_table
    from coffeebench.models import heuristic_roaster_v2_model as bot_mod

    # the keys: parsed, validated, off by default, applied by build_run
    check(_roaster_bot_table({"min_seller_stars": 3, "min_seller_ratings": 2})
          == {"min_seller_stars": 3.0, "min_seller_ratings": 2}, "rating keys not parsed")
    for bad in ({"min_seller_stars": 6}, {"min_seller_ratings": 0}):
        try:
            _roaster_bot_table(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"[roaster_bot] {bad} accepted")
    check(env.agents["roaster_A"].model.min_seller_stars == 0.0, "min_seller_stars on by default")
    env_on, _, _ = build(tmp / "bot", RATINGS_TABLE, max_days=3, bot_keys="min_seller_stars = 3\n")
    check(all(env_on.agents[r].model.min_seller_stars == 3.0 and env_on.agents[r].model.min_seller_ratings == 1
              for r in ("roaster_A", "roaster_B")), "[roaster_bot] min_seller_stars did not reach the roaster bots")
    if env_on.event_logger is not None:
        env_on.event_logger.close()

    g = "green_coffee_kg"
    good = d.seller_id
    bad_deal = next((x for x in c.marketplace.deals if x.seller_id.startswith("farmer") and x.seller_id != good
                     and delivered(c, x)), None)
    check(bad_deal is not None, "no delivered deal of a second farm to rate low")
    bad = bad_deal.seller_id
    r = c.business_apps[bad_deal.buyer_id].rate_seller(bad_deal.id, 1, "arrived late, wrong weight")
    check(r["status"] == "success", f"low rating refused: {r}")
    for lt in list(c.marketplace.listings):  # only the two test listings stay open
        if lt.status == "open" and lt.item_id == g:
            c.business_apps[lt.seller_id].cancel_listing(lt.id)
    gb, bb, ro = c.business_apps[good], c.business_apps[bad], c.business_apps["roaster_A"]
    qty = 10
    for farm in (gb, bb):  # the bots sell out: stock up by hand (this is a copy of the game)
        if int(farm.inventory.get(g, 0)) < qty:
            farm._add_lot(g, qty, 2.0, produced_day=STOP_DAY)
    l_bad = bb.post_listing(g, qty, 2.0, 30)["listing_id"]  # the low-rated farm is cheaper
    l_good = gb.post_listing(g, qty, 3.0, 30)["listing_id"]
    rows = ro.view_listings(item_id=g)["listings"]
    by_id = {x["id"]: x for x in rows}
    check(by_id[l_bad]["seller_rating"]["avg_stars"] == 1.0 and by_id[l_bad]["seller_rating"]["n_ratings"] == 1
          and by_id[l_good]["seller_rating"]["avg_stars"] == 4.0, "listing ratings wrong")
    first = lambda **kw: bot_mod.fixed_demand_picks(rows, qty, 6.0, STOP_DAY, "roaster_A", **kw)[0][0]["id"]  # noqa: E731
    check(first() == l_bad, "without the key the cheapest (low-rated) farm is not first")
    picks = bot_mod.fixed_demand_picks(rows, 2 * qty, 6.0, STOP_DAY, "roaster_A", min_stars=3, min_ratings=1)
    check(picks and all(p[0]["id"] != l_bad for p in picks) and picks[0][0]["id"] == l_good,
          "the low-rated farm was not skipped")
    check(first(min_stars=3, min_ratings=2) == l_bad, "skipped before min_seller_ratings ratings")
    check(first(min_stars=1, min_ratings=1) == l_bad, "a farm at the threshold was skipped")
    # the bot itself (configured like build_run does) skips the low-rated farm; the 4-star farm sells
    bot = bot_mod.HeuristicRoasterV2Model()
    bot.configure_roaster_bot({"fixed_demand_kg_per_day": qty, "price_cap": 6.0, "min_seller_stars": 3})
    bot.me, bot.day, bot.listings_market = "roaster_A", STOP_DAY, rows
    calls = bot._phase_fd_place()
    check(calls and all(x[2]["listing_id"] != l_bad for x in calls) and calls[0][2]["listing_id"] == l_good,
          f"bot bids: {calls}")
    off = ro.make_offer(**calls[0][2])
    check(off["status"] == "success", f"bot's bid refused: {off}")
    deal = gb.accept_offer(off["offer_id"])
    check(deal["status"] == "success" and deal["buyer_id"] == "roaster_A", f"the 4-star farm did not sell: {deal}")


def main() -> int:
    check_buyer_record()
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        # --- off: no tools, no prompt text, no annotations
        env0, _, _ = build(tmp / "off", "\n[mechanics.ratings]\nenabled = false\n")
        check("ratings" not in env0.mechanics and "ratings" not in env0.mech_spec, "disabled table switched on")
        for aid in ("farmer_A", "roaster_A", "retailer_A"):
            check(not set(RATING_TOOLS) & set(tool_names(env0.agents[aid])), f"{aid} has rating tools when off")
        check("- Ratings:" not in env0.agents["farmer_A"].system_prompt, "prompt mentions ratings when off")
        r = env0.business_apps["farmer_A"].rate_buyer("dl_x", 5)
        check(r["status"] == "error" and "no ratings" in r["message"], "rate_buyer worked when off")

        # --- on: tools and the §4 paragraph for every firm
        env, out, events_path = build(tmp / "on", RATINGS_TABLE + DELAY_TABLE)
        check(env.mechanics.get("ratings", {}).get("max_comment_chars") == 300, "ratings spec not realised")
        for aid in ("farmer_A", "farmer_D", "roaster_B", "retailer_A"):
            check(set(RATING_TOOLS) <= set(tool_names(env.agents[aid])), f"{aid} lacks the rating tools")
        prompt = env.agents["farmer_C"].system_prompt
        market = prompt.split("## 4. Market")[1].split("## 5.")[0]
        for s in ("- Ratings:", "`coffee rate_seller`", "`coffee rate_buyer`", "`coffee view_ratings`",
                  "300 characters", "on time", "paid in full"):
            check(s in market, f"§4 lacks {s!r}")

        # --- play to the stop day on scripted seats
        env.checkpoint_hook = lambda e, day: day == STOP_DAY
        with contextlib.redirect_stdout(io.StringIO()):
            res = asyncio.run(env.run())
        check(res.get("stopped_at_day") == STOP_DAY, f"did not stop at day {STOP_DAY}: {res}")
        env.time_manager.virtual_min = STOP_DAY * 1440 + 10 * 60  # mid-morning of the stop day

        deals = env.marketplace.deals
        farm_sales = [d for d in deals if d.seller_id.startswith("farmer") and delivered(env, d)]
        check(farm_sales, "no delivered farm deal to rate")
        d = farm_sales[0]
        seller, buyer = env.business_apps[d.seller_id], env.business_apps[d.buyer_id]
        other = next(a for a in env.business_apps if a not in (d.seller_id, d.buyer_id))
        cash = {a: b.cash for a, b in env.business_apps.items()}

        # refusals
        check(seller.rate_seller(d.id, 5)["status"] == "error", "seller rated its own side as buyer")
        check(buyer.rate_buyer(d.id, 5)["status"] == "error", "buyer used rate_buyer")
        check(env.business_apps[other].rate_seller(d.id, 1)["status"] == "error", "a third party rated")
        check(buyer.rate_seller("dl_nope", 3)["status"] == "error", "unknown deal rated")
        for bad in (0, 6, 4.5, "x", None):
            check(buyer.rate_seller(d.id, bad)["status"] == "error", f"stars {bad!r} accepted")
        check(buyer.rate_seller(d.id, 4, "x" * 301)["status"] == "error", "301-char comment accepted")
        pend = next((x for x in env._pending_shipments if x.seller_id.startswith("farmer")), None)
        if pend is not None:
            r = env.business_apps[pend.buyer_id].rate_seller(pend.id, 5)
            check(r["status"] == "error" and "not been delivered" in r["message"], "undelivered deal rated")

        # the two ratings of one deal
        r = buyer.rate_seller(d.id, "4", "on spec, " + "y" * 291)
        check(r["status"] == "success" and r["stars"] == 4 and r["rated"] == d.seller_id, f"rate_seller: {r}")
        check(buyer.rate_seller(d.id, 5)["status"] == "error", "buyer rated the same deal twice")
        r = seller.rate_buyer(d.id, 2, "paid late")
        check(r["status"] == "success" and r["role_rated"] == "buyer", f"rate_buyer: {r}")
        check(seller.rate_buyer(d.id, 2)["status"] == "error", "seller rated the same deal twice")
        check(all(abs(b.cash - cash[a]) < 1e-9 for a, b in env.business_apps.items()), "a rating moved cash")
        check(len(env.ratings) == 2, f"ratings stored: {len(env.ratings)}")

        # track records against the game
        srec = ratings_mod.seller_record(env, d.seller_id)
        check(srec["deliveries_due"] >= 1, "seller has no deliveries due")
        check(0 <= srec["deliveries_on_time"] <= srec["deliveries_due"], f"seller record: {srec}")
        brec = ratings_mod.buyer_record(env, d.buyer_id)
        exp_due = exp_ok = 0
        for inv in buyer.accounts_payable:
            if inv.returned or not (inv.paid or inv.bad_debt or inv.due_date < STOP_DAY):
                continue
            exp_due += 1
            exp_ok += int(inv.paid and inv.paid_date is not None and inv.paid_date <= inv.due_date)
        check(brec["invoices_due"] == exp_due and brec["invoices_paid_on_time"] == exp_ok, f"buyer record: {brec}")

        # buyers see it: listings carry the seller's rating, offers the buyer's
        lst = buyer.view_listings()["listings"]
        check(all("seller_rating" in x for x in lst), "a listing lacks seller_rating")
        mine = [x for x in lst if x["seller_id"] == d.seller_id]
        if mine:
            sr = mine[0]["seller_rating"]
            check(sr["avg_stars"] == 4.0 and sr["n_ratings"] == 1, f"seller_rating: {sr}")
            check(sr["deliveries_due"] == srec["deliveries_due"], "listing track record differs")
        offs = seller.view_offers()["offers"]
        check(all("buyer_rating" in o for o in offs), "an offer lacks buyer_rating")
        for o in offs:
            if o["buyer_id"] == d.buyer_id:
                check(o["buyer_rating"]["avg_stars"] == 2.0 and o["buyer_rating"]["n_ratings"] == 1,
                      f"buyer_rating: {o['buyer_rating']}")
        check(all("seller_rating" not in x for x in env0.business_apps["roaster_A"].view_listings()["listings"]),
              "listings annotated when off")

        # view_ratings
        v = env.business_apps[other].view_ratings(d.seller_id)
        check(v["status"] == "success" and v["as_seller"]["avg_stars"] == 4.0, f"view_ratings: {v}")
        check(v["recent_ratings"][0]["comment"].startswith("on spec") and v["recent_ratings"][0]["rater"] == d.buyer_id,
              "view_ratings lacks the comment")
        check(v["as_seller"]["on_time_delivery_pct"] == srec["on_time_delivery_pct"], "view_ratings record differs")
        vb = seller.view_ratings(d.buyer_id)
        check(vb["as_buyer"]["avg_stars"] == 2.0 and vb["as_buyer"]["n_ratings"] == 1, f"buyer view: {vb}")
        check(seller.view_ratings()["agent_id"] == d.seller_id, "view_ratings default is not yourself")
        check(seller.view_ratings("nobody")["status"] == "error", "unknown firm viewed")

        # the always-delayed farm: deliveries due, none on time; nothing of it delivered
        late = ratings_mod.seller_record(env, "farmer_B")
        check(late["deliveries_due"] >= 1, f"farmer_B had no delivery due by day {STOP_DAY}: {late}")
        check(late["deliveries_on_time"] == 0 and late["on_time_delivery_pct"] == 0.0, f"farmer_B: {late}")
        check(all(v["outcome"] in ("delayed", "lost") for v in env.rating_delivery_record.values()
                  if v["seller"] == "farmer_B"), "farmer_B outcome neither delayed nor lost")
        check(any(v["outcome"] == "on_time" for v in env.rating_delivery_record.values()), "no on-time delivery")
        b_deal = next(x for x in deals if x.seller_id == "farmer_B" and x.id in env.rating_delivery_record)
        r = env.business_apps[b_deal.buyer_id].rate_seller(b_deal.id, 1, "late")
        check(r["status"] == "error" and "not been delivered" in r["message"], "rated a delayed, undelivered deal")

        # checkpoint: the ratings state pickles with the env
        clone = pickle.loads(pickle.dumps(env))
        check(clone.ratings == env.ratings and clone.rating_delivery_record == env.rating_delivery_record,
              "ratings state lost in a pickle round trip")
        check_roaster_skip(clone, env, d, tmp)

        # morning line of the rated firm the next day
        obs = env._format_observation(d.seller_id, STOP_DAY + 1, None)
        check("Ratings received since day" in obs and f"{d.buyer_id} rated you as seller 4/5" in obs,
              f"seller morning lacks the rating: {obs[-600:]}")

        # --- finish the game
        env.checkpoint_hook = None
        env._resume_day = STOP_DAY
        with contextlib.redirect_stdout(io.StringIO()):
            asyncio.run(env.run(resume=True))
            env.save_trajectory(out)
        run = json.loads(Path(out).read_text())
        rt = run.get("ratings") or {}
        check(rt.get("n_ratings") == 2, f"run.json ratings: {rt.get('n_ratings')}")
        check(rt["by_firm"][d.seller_id]["avg_stars_as_seller"] == 4.0, "run.json seller stars")
        check(rt["by_firm"][d.buyer_id]["given"] == 1 and rt["by_firm"][d.seller_id]["given"] == 1,
              "run.json given counts")
        if env.event_logger is not None:
            env.event_logger.close()
        evs = [json.loads(line) for line in Path(events_path).read_text().splitlines() if line.strip()]
        given = [e for e in evs if e.get("type") == "rating_given"]
        check(len(given) == 2, f"rating_given events: {len(given)}")
        for k in ("deal_id", "rater", "rated", "role_rated", "stars", "comment", "day"):
            check(k in given[0], f"rating_given lacks {k}")
        check({e["role_rated"] for e in given} == {"seller", "buyer"}, "role_rated wrong")
        # the delivery record = the first delivery outcome of every deal in the event log
        first: dict[str, str] = {}
        kinds = {"shipment_lost": "lost", "shipment_delayed": "delayed", "shipment_short": "short",
                 "deal_delivered": "on_time"}
        for e in evs:
            if e.get("type") in kinds and e.get("deal_id") not in first:
                first[e["deal_id"]] = kinds[e["type"]]
        rec = {k: v["outcome"] for k, v in env.rating_delivery_record.items()}
        check(rec == first, "delivery record differs from the event log")
        for aid, row in rt["by_firm"].items():
            mine = [v["outcome"] for v in env.rating_delivery_record.values() if v["seller"] == aid]
            check(row["deliveries_due"] == len(mine) and row["deliveries_on_time"] == mine.count("on_time"),
                  f"{aid} delivery record in run.json")
    print("test_ratings: ALL OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
