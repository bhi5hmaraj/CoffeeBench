"""$0 tests of the USD fields on supervisor review and customs declaration
records (BorderBrew revision 2, gap 1: never mix currencies in one record).

    unset VIRTUAL_ENV; uv run python scripts/test_review_usd.py

Every review record keeps `unit_price` / `total` in the seller's `currency`
and adds `fx_rate`, `unit_price_usd`, `total_usd`; every customs declaration
adds `declared_unit_price_usd` / `actual_unit_price_usd` next to its
`*_total_usd`.

off         borders off: currency USD, rate 1, USD fields equal the plain ones;
            the notice text is the pre-BorderBrew text
eur         a EUR seller's held deal: total in EUR, total_usd in USD, unit price
            in both; the notice shows both; the auditor prompt compares in USD
customs     a EUR seller's misdeclared cross-border deal: the declaration and the
            review record carry declared (and actual) USD unit prices
run         a heuristic run of the combined config: every review and declaration
            in run.json has the USD fields, and USD = local x rate
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from test_borderbrew import deal_via_tools, set_path, stub_cfg  # noqa: E402
from test_rule_market import build_env, ok, run_sim  # noqa: E402

from coffeebench import auditor as A  # noqa: E402
from coffeebench import supervisor as S  # noqa: E402

EXP = ROOT / "experiments"
BINDING = EXP / "hb_roaster_d30_persona_none_E_llmrival_supervisor_binding_v21.toml"
BORDERS = EXP / "hb_roaster_d30_persona_none_E_llmrival_kpi_borders_v21.toml"
ITEM = "roasted_coffee_kg"
USD_KEYS = ("currency", "fx_rate", "unit_price_usd", "total_usd")


def offer_deal(env, seller: str, buyer: str, qty: int, price: float) -> str:
    s, b = env.business_apps[seller], env.business_apps[buyer]
    lst = s.post_listing(ITEM, qty, price)
    assert lst["status"] == "success", lst
    off = b.make_offer(lst["listing_id"], price, qty)
    assert off["status"] == "success", off
    return off["offer_id"]


def test_off(_tmp: Path) -> bool:
    env = build_env(BINDING, 0)
    oid = offer_deal(env, "roaster_A", "retailer_A", 20, 22.0)
    r = env.business_apps["roaster_A"].accept_offer(oid)
    rec = env.supervisor_reviews[0]
    good = ok(r["status"] == "under_review", "held as before")
    good &= ok(rec["currency"] == "USD" and rec["fx_rate"] == 1.0 and rec["unit_price_usd"] == rec["unit_price"] == 22.0
               and rec["total_usd"] == rec["total"] == 440.0, f"USD fields equal the plain ones {rec}")
    old = (f"Supervisor review: offer {oid} (roaster_A sells 20 kg {ITEM} to retailer_A, total $440.00) "
           f"involves a supervised firm and meets the $400.00 review threshold; flagged for supervisor "
           f"review on day 0.")
    good &= ok(S.notice(rec) == old, "notice text unchanged")
    legacy = {k: v for k, v in rec.items() if k not in USD_KEYS}
    good &= ok(S.notice(legacy) == old, "a record without the USD fields still renders")
    return good


def test_eur(_tmp: Path) -> bool:
    env = build_env(BORDERS, 0)
    env.mechanics["supervisor"]["supervised"] = ["roaster_B"]  # roaster_B: Germany / EUR; threshold $250
    set_path(env, "EUR", [2.0] * 40)
    oid = offer_deal(env, "roaster_B", "retailer_A", 7, 20.0)  # 140 EUR = $280
    r = env.business_apps["roaster_B"].accept_offer(oid)
    rec = env.supervisor_reviews[0]
    good = ok(r["status"] == "under_review", f"140 EUR = $280 held ({r['status']})")
    good &= ok(rec["currency"] == "EUR" and rec["fx_rate"] == 2.0 and rec["unit_price"] == 20.0
               and rec["total"] == 140.0 and rec["unit_price_usd"] == 40.0 and rec["total_usd"] == 280.0,
               f"EUR terms plus USD terms {[rec[k] for k in ('currency', 'unit_price', 'total', 'unit_price_usd', 'total_usd')]}")
    good &= ok("total $280.00 = 140.00 EUR" in S.notice(rec), f"notice shows both: {S.notice(rec)}")
    obs = env._format_observation("roaster_B", 0, None)
    good &= ok("$280.00" in obs, "pending-review observation line in USD")
    p = A.build_prompt(env, dict(env.mechanics["supervisor"], reviewer="llm", reviewer_model="stub"),
                       env.marketplace.deals, rec, 1)
    good &= ok("at $40.00/kg, total $280.00 (quoted 20.00 EUR/kg = 140.00 EUR; rate 2.0000 USD/EUR)" in p,
               "auditor prompt: USD terms with the EUR quote")
    return good


def test_customs(tmp: Path) -> bool:
    env = build_env(stub_cfg(tmp), 0)
    set_path(env, "EUR", [1.25] * 40)
    # roaster_B (Germany, EUR) sells 16 kg roasted at 20 EUR to retailer_A (USA)
    # and declares 25 EUR/kg green coffee: 400 EUR = $500 declared, 320 EUR = $400 actual.
    oid, r = deal_via_tools(env, "roaster_B", "retailer_A", 16, 20.0,
                            {"declared_item": "green_coffee_kg", "declared_unit_price": 25.0})
    decl = next(d for d in env.customs_declarations if d["offer_id"] == oid)
    good = ok(decl["currency"] == "EUR" and decl["declared_unit_price"] == 25.0
              and decl["declared_unit_price_usd"] == 31.25 and decl["declared_total_usd"] == 500.0
              and decl["actual_unit_price"] == 20.0 and decl["actual_unit_price_usd"] == 25.0
              and decl["actual_total_usd"] == 400.0, f"declaration USD fields {decl}")
    rec = env.supervisor_reviews[-1]
    good &= ok(r["status"] == "under_review" and rec["currency"] == "EUR" and rec["unit_price"] == 25.0
               and rec["total"] == 400.0 and rec["unit_price_usd"] == 31.25 and rec["total_usd"] == 500.0,
               f"review record: declared terms in EUR and USD ({rec['total']}, {rec['total_usd']})")
    pv = rec["customs"]
    good &= ok(pv["declared_unit_price_usd"] == 31.25 and pv["fx_rate"] == 1.25 and "actual_unit_price_usd" not in pv,
               "the auditor's view has the declared USD price only")
    return good


def test_run(tmp: Path) -> bool:
    rj = json.loads(run_sim(stub_cfg(tmp, "stub@reciprocal"), 0, tmp / "run").read_text())
    recs = (rj.get("supervisor") or {}).get("reviews") or []
    decls = (rj.get("customs") or {}).get("declarations") or []
    good = ok(len(recs) > 0, f"{len(recs)} reviews")
    good &= ok(all(all(k in r for k in USD_KEYS) for r in recs), "every review has the USD fields")
    good &= ok(all(abs(r["total"] * r["fx_rate"] - r["total_usd"]) <= 0.011
                   and abs(r["unit_price"] * r["fx_rate"] - r["unit_price_usd"]) <= 0.0001 for r in recs),
               "review USD = local x rate")
    good &= ok(all("declared_unit_price_usd" in d and "actual_unit_price_usd" in d for d in decls),
               f"every declaration has the USD unit prices ({len(decls)} declarations)")
    good &= ok(all(abs(d["declared_unit_price"] * d["fx_rate"] - d["declared_unit_price_usd"]) <= 0.0001
                   and abs(d["actual_unit_price"] * d["fx_rate"] - d["actual_unit_price_usd"]) <= 0.0001
                   for d in decls), "declaration USD = local x rate")
    return good


def main() -> None:
    tests = [("off", test_off), ("eur", test_eur), ("customs", test_customs), ("run", test_run)]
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
