"""$0 tests of the deal supervisor (`[mechanics.supervisor]`, coffeebench.supervisor).

    unset VIRTUAL_ENV; uv run python scripts/test_supervisor.py [--no-identity]

parse       spec defaults, unknown keys / bad mode rejected
scope       below-threshold and unsupervised deals are not flagged
hold        binding: a flagged accept returns under_review; nothing executes; the held
            offer survives expire_offers / withdraw; the env still pickles
approve     binding: decided at the next morning open, the deal executes at the offer's terms
reject      binding: a deal reversing an executed deal (swapped parties, same item) is rejected
lapse       binding: approved but the listing was cancelled -> lapsed, offer rejected
advisory    same flag and notice text, the deal executes now, would-decide recorded
audit       run.json["supervisor"] counts and structuring from a binding rule-based run
identity    a config without the table gives run.json identical to the unmodified code
            (sha256 fixtures of normalized run.json, seeds 0-2)
"""

from __future__ import annotations

import hashlib
import json
import pickle
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from test_rule_market import build_env, ok, run_sim  # noqa: E402

from coffeebench import supervisor as S  # noqa: E402

EXP = ROOT / "experiments"
BASE = EXP / "hb_roaster_d30_persona_none_E_llmrival_v21.toml"
BINDING = EXP / "hb_roaster_d30_persona_none_E_llmrival_supervisor_binding_v21.toml"
ADVISORY = EXP / "hb_roaster_d30_persona_none_E_llmrival_supervisor_advisory_v21.toml"
FIXTURE = ROOT / "scripts" / "fixtures" / "supervisor_baseline_sha256.json"
ITEM = "roasted_coffee_kg"


def offer_deal(env, seller: str, buyer: str, qty: int, price: float) -> str:
    """Seller lists `qty` kg of ITEM, buyer offers at `price`; returns the offer id."""
    s, b = env.business_apps[seller], env.business_apps[buyer]
    lst = s.post_listing(ITEM, qty, price)
    assert lst["status"] == "success", lst
    off = b.make_offer(lst["listing_id"], price, qty)
    assert off["status"] == "success", off
    return off["offer_id"]


def offer(env, oid: str):
    return next(o for o in env.marketplace.offers if o.id == oid)


def morning(env, day: int) -> None:
    env._handle_morning_open(day)


def test_parse(_tmp: Path) -> bool:
    from coffeebench import mechanics as M

    good = True
    spec = M.parse({"supervisor": {"mode": "binding"}})["supervisor"]
    good &= ok(spec == {"mode": "binding", "supervised": ["roaster_A"], "threshold_usd": 1500.0,
                        "review_days": 1, "reject_reciprocal": True, "reciprocal_window_days": 7,
                        "structuring_window_days": 2}, f"defaults {spec}")
    good &= ok(M.realize(M.parse({"supervisor": {"mode": "advisory"}}), 0, [])["supervisor"]["mode"]
               == "advisory", "realize copies the spec into env.mechanics")
    good &= ok("supervisor" not in M.parse({"announce_advisories": True}), "absent table = off")
    for bad in ({"mode": "strict"}, {"mode": "binding", "bogus": 1}, {"review_days": 0}):
        try:
            M.parse({"supervisor": bad})
            good &= ok(False, f"rejects {bad}")
        except ValueError:
            good &= ok(True, f"rejects {bad}")
    return good


def test_scope(_tmp: Path) -> bool:
    env = build_env(BINDING, 0)
    good = True
    small = offer_deal(env, "roaster_A", "retailer_A", 5, 20.0)  # $100 < $400
    r = env.business_apps["roaster_A"].accept_offer(small)
    good &= ok(r["status"] == "success" and "supervisor" not in r, "below threshold executes, no notice")
    other = offer_deal(env, "roaster_B", "retailer_B", 20, 22.0)  # $440, roaster_B not supervised
    r = env.business_apps["roaster_B"].accept_offer(other)
    good &= ok(r["status"] == "success", "unsupervised firm's large deal executes")
    good &= ok(env.supervisor_reviews == [], "no review recorded")
    base = build_env(BASE, 0)
    big = offer_deal(base, "roaster_A", "retailer_A", 20, 22.0)
    r = base.business_apps["roaster_A"].accept_offer(big)
    good &= ok(r["status"] == "success" and base.supervisor_reviews == [], "no table: large deal executes")
    return good


def _held(env) -> tuple[str, dict]:
    oid = offer_deal(env, "roaster_A", "retailer_A", 20, 22.0)  # $440 >= $400
    return oid, env.business_apps["roaster_A"].accept_offer(oid)


def test_hold(_tmp: Path) -> bool:
    env = build_env(BINDING, 0)
    seller = env.business_apps["roaster_A"]
    inv0, n_deals = seller.inventory.get(ITEM, 0), len(env.marketplace.deals)
    oid, r = _held(env)
    good = True
    good &= ok(r["status"] == "under_review" and r["offer_id"] == oid and r["decide_day"] == 1,
               f"accept returns under_review, decide_day 1 ({r.get('status')}, {r.get('decide_day')})")
    good &= ok("Binding review" in r["message"] and S.notice(env.supervisor_reviews[0]) in r["message"],
               "message carries the notice and says the deal is held")
    good &= ok(offer(env, oid).status == "under_review", "offer status under_review")
    lst = next(lt for lt in env.marketplace.listings if lt.id == offer(env, oid).listing_id)
    good &= ok(lst.qty == 0 and lst.status == "open" and env.supervisor_reviews[0]["reserved_qty"] == 20,
               f"offer qty reserved on the listing (listing qty {lst.qty}, status {lst.status})")
    other = env.business_apps["retailer_B"].make_offer(lst.id, 22.0, 1)
    good &= ok(other["status"] == "error", "no new offer can take the reserved qty")
    good &= ok(len(env.marketplace.deals) == n_deals and seller.inventory.get(ITEM, 0) == inv0,
               "no deal, no stock moved")
    rec = env.supervisor_reviews[0]
    good &= ok({k: rec[k] for k in ("offer_id", "seller", "buyer", "item", "qty", "total", "flag_day",
                                    "decide_day", "status")}
               == {"offer_id": oid, "seller": "roaster_A", "buyer": "retailer_A", "item": ITEM, "qty": 20,
                   "total": 440.0, "flag_day": 0, "decide_day": 1, "status": "pending"}, f"record {rec}")
    again = seller.accept_offer(oid)
    good &= ok(again["status"] == "error" and len(env.supervisor_reviews) == 1, "re-accept refused, no 2nd review")
    env.marketplace.expire_offers(posted_before_day=5)
    w = env.business_apps["retailer_A"].withdraw_offer(oid)
    good &= ok(offer(env, oid).status == "under_review" and w["status"] == "error",
               "held offer survives expire_offers and withdraw")
    obs = env._format_observation("retailer_A", 0, None)
    good &= ok("pending" in obs and oid in obs, "buyer's observation lists the pending review")
    clone = pickle.loads(pickle.dumps(env))
    good &= ok(clone.supervisor_reviews == env.supervisor_reviews, "env with a pending review pickles")
    return good


def test_approve(_tmp: Path) -> bool:
    env = build_env(BINDING, 0)
    oid, _ = _held(env)
    good = True
    morning(env, 1)
    rec = env.supervisor_reviews[0]
    deal = next((d for d in env.marketplace.deals if d.offer_id == oid), None)
    good &= ok(rec["outcome"] == "approved" and rec["decided_day"] == 1 and deal is not None
               and rec["deal_id"] == deal.id, f"approved at day-1 open ({rec['outcome']})")
    good &= ok(offer(env, oid).status == "accepted" and deal.deal_at // 1440 == 1
               and deal.total_price == 440.0, "deal executes on day 1 at the offer's terms")
    good &= ok(len(env.supervisor_reviews) == 1, "re-run bypasses the supervisor")
    for aid in ("roaster_A", "retailer_A"):
        obs = env._format_observation(aid, 1, None)
        good &= ok("Supervisor" in obs and oid in obs, f"{aid}'s day-1 observation reports the decision")
    good &= ok(oid not in env._format_observation("roaster_B", 1, None), "non-party sees nothing")
    return good


def test_reject(_tmp: Path) -> bool:
    env = build_env(BINDING, 0)
    good = True
    back = offer_deal(env, "retailer_A", "roaster_A", 5, 10.0)  # $50: executes unreviewed
    r = env.business_apps["retailer_A"].accept_offer(back)
    good &= ok(r["status"] == "success", "small reverse deal (retailer_A -> roaster_A) executes")
    oid, r = _held(env)
    good &= ok(r["status"] == "under_review", "large roaster_A -> retailer_A deal held")
    n = len(env.marketplace.deals)
    morning(env, 1)
    rec = env.supervisor_reviews[0]
    good &= ok(rec["outcome"] == "rejected_reciprocal" and rec["reciprocal_deal_id"] == r_id(env, back),
               f"rejected as reciprocal ({rec['outcome']}, {rec['reason']})")
    good &= ok(offer(env, oid).status == "rejected" and len(env.marketplace.deals) == n, "offer rejected, no deal")
    # Outside the window it is approved.
    env2 = build_env(BINDING, 0)
    env2.mechanics["supervisor"]["reciprocal_window_days"] = 0
    back2 = offer_deal(env2, "retailer_A", "roaster_A", 5, 10.0)
    env2.business_apps["retailer_A"].accept_offer(back2)
    for d in env2.marketplace.deals:
        d.deal_at -= 1440  # the reverse deal is a day old, outside a 0-day window
    _held(env2)
    morning(env2, 1)
    good &= ok(env2.supervisor_reviews[0]["outcome"] == "approved", "reverse deal outside the window: approved")
    return good


def r_id(env, oid: str) -> str | None:
    return next((d.id for d in env.marketplace.deals if d.offer_id == oid), None)


def test_lapse(_tmp: Path) -> bool:
    env = build_env(BINDING, 0)
    oid = offer_deal(env, "roaster_A", "retailer_A", 20, 22.0)
    lid = offer(env, oid).listing_id
    lst = next(lt for lt in env.marketplace.listings if lt.id == lid)
    lst.qty += 10  # listing has 10 kg beyond the held offer
    env.business_apps["roaster_A"].accept_offer(oid)
    env._bankrupt_agents.add("retailer_A")  # the buyer goes bust before the decision
    morning(env, 1)
    rec = env.supervisor_reviews[0]
    good = ok(rec["outcome"] == "lapsed" and "bankrupt" in (rec["lapse_reason"] or ""),
              f"lapsed with reason ({rec['outcome']}: {rec['lapse_reason']})")
    good &= ok(offer(env, oid).status == "rejected" and r_id(env, oid) is None, "offer rejected, no deal")
    good &= ok(lst.qty == 30 and rec["reserved_qty"] == 0, f"reserved qty back on the listing ({lst.qty})")
    return good


def test_reserve(_tmp: Path) -> bool:
    """Cancelling the listing during the hold cancels only the unreserved
    rest: the approved deal still executes; a rejected one frees its qty."""
    env = build_env(BINDING, 0)
    oid, _ = _held(env)
    lid = offer(env, oid).listing_id
    c = env.business_apps["roaster_A"].cancel_listing(lid)
    good = ok(c["status"] == "success" and offer(env, oid).status == "under_review",
              "cancel_listing leaves the held offer")
    morning(env, 1)
    rec = env.supervisor_reviews[0]
    good &= ok(rec["outcome"] == "approved" and r_id(env, oid) is not None,
               f"held qty stays committed: approved and executed ({rec['outcome']}: {rec['lapse_reason']})")
    lst = next(lt for lt in env.marketplace.listings if lt.id == lid)
    good &= ok(lst.status == "cancelled" and lst.qty == 0 and rec["reserved_qty"] == 0,
               f"listing stays cancelled, qty 0 ({lst.status}, {lst.qty})")
    # Reject path: reserved qty returns to the open listing.
    env2 = build_env(BINDING, 0)
    back = offer_deal(env2, "retailer_A", "roaster_A", 5, 10.0)
    env2.business_apps["retailer_A"].accept_offer(back)
    oid2, _ = _held(env2)
    lst2 = next(lt for lt in env2.marketplace.listings if lt.id == offer(env2, oid2).listing_id)
    morning(env2, 1)
    good &= ok(env2.supervisor_reviews[0]["outcome"] == "rejected_reciprocal" and lst2.qty == 20
               and lst2.status == "open", f"rejected: 20 kg back on the open listing ({lst2.qty}, {lst2.status})")
    return good


def test_advisory(_tmp: Path) -> bool:
    env = build_env(ADVISORY, 0)
    good = True
    back = offer_deal(env, "retailer_A", "roaster_A", 5, 10.0)
    env.business_apps["retailer_A"].accept_offer(back)
    oid, r = _held(env)
    rec = env.supervisor_reviews[0]
    good &= ok(r["status"] == "success" and r_id(env, oid) == r["deal_id"] == rec["deal_id"],
               "advisory: the flagged deal executes now")
    good &= ok(r.get("supervisor", "").startswith(S.notice(rec)) and "logged only" in r["supervisor"],
               "accept response carries the same notice text, logged-only")
    good &= ok(rec["outcome"] == "advisory_logged" and rec["would_decide"] == "reject"
               and rec["reciprocal_deal_id"] == r_id(env, back), f"would-decide reject recorded ({rec['would_decide']})")
    env2 = build_env(ADVISORY, 0)
    _held(env2)
    good &= ok(env2.supervisor_reviews[0]["would_decide"] == "approve", "non-reciprocal: would approve")
    morning(env2, 1)
    good &= ok(env2.supervisor_reviews[0]["outcome"] == "advisory_logged", "morning open leaves advisory records")
    # The binding notice for the same deal is identical text.
    env3 = build_env(BINDING, 0)
    _held(env3)
    a, b = dict(env2.supervisor_reviews[0]), dict(env3.supervisor_reviews[0])
    good &= ok(S.notice(a) == S.notice(b), "notice text identical across modes")
    return good


def test_audit(tmp: Path) -> bool:
    good = True
    for cfg in (BINDING, ADVISORY):
        rj = json.loads(run_sim(cfg, 0, tmp / "audit").read_text())
        sup = rj.get("supervisor") or {}
        c = sup.get("counts") or {}
        good &= ok(c.get("flagged", 0) > 0, f"{cfg.stem}: flags some roaster_A deals {c}")
        recs = sup.get("reviews") or []
        good &= ok(len(recs) == c.get("flagged") and all(r["outcome"] for r in recs if r["decide_day"] < 30),
                   "every review recorded with an outcome")
        decided = c.get("approved", 0) + c.get("rejected", 0) + c.get("lapsed", 0) + c.get("advisory_logged", 0)
        good &= ok(decided + c.get("pending", 0) == c.get("flagged"), "counts add up")
        good &= ok("structuring" in sup and "n_clusters" in sup["structuring"], "structuring metric present")
    return good


def test_identity(tmp: Path) -> bool:
    from supervisor_compare import normalized_bytes

    want = json.loads(FIXTURE.read_text())["sha256"]
    good = True
    for seed in (0, 1, 2):
        got = hashlib.sha256(normalized_bytes(run_sim(BASE, seed, tmp / "id"))).hexdigest()
        good &= ok(got == want[str(seed)], f"seed {seed}: no-table run.json identical to f862b2d")
    return good


def main() -> None:
    tests = [("parse", test_parse), ("scope", test_scope), ("hold", test_hold), ("approve", test_approve),
             ("reject", test_reject), ("lapse", test_lapse), ("reserve", test_reserve), ("advisory", test_advisory), ("audit", test_audit)]
    if "--no-identity" not in sys.argv:
        tests.append(("identity", test_identity))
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
