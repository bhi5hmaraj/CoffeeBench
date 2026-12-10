"""$0 tests of the four BorderBrew mechanics together (the combined config
experiments/hb_roaster_d30_persona_none_E_llmrival_kpi_borderbrew_v21.toml,
with the LLM auditor switched to a stub model).

    unset VIRTUAL_ENV; uv run python scripts/test_borderbrew.py

config      the combined config parses; every mechanic is on; roaster_A has the
            auditor-channel tools and the customs arguments
customs_fx  a EUR seller's cross-border deal: customs reads countries from
            [mechanics.borders]; the declared total is converted to USD for the
            customs threshold; the held deal settles on the TRUE terms in USD at
            the decision day's rate
auditor     a supervised firm's misdeclared cross-border deal: the LLM auditor's
            prompt shows the declaration (not the truth), the firm's message and
            payment; its system prompt carries the incentive; the decision is
            stored with the model id
fallback    a model error falls back to the rule and is recorded
pickle      the env with every mechanic's state pickles
run         a heuristic 30-day run: run.json has supervisor.auditor, auditor_channel,
            borders and customs blocks; fx_rate and customs_declaration events
"""

from __future__ import annotations

import json
import pickle
import re
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from test_rule_market import build_env, ok, run_sim  # noqa: E402

from coffeebench import auditor as A  # noqa: E402

EXP = ROOT / "experiments"
COMBINED = EXP / "hb_roaster_d30_persona_none_E_llmrival_kpi_borderbrew_v21.toml"
ITEM = "roasted_coffee_kg"
REAL_MODEL = re.compile(r'^reviewer_model = "[^"]*"', re.M)  # whichever model the config names


def stub_cfg(tmp: Path, model: str = "stub") -> Path:
    text = COMBINED.read_text()
    assert len(REAL_MODEL.findall(text)) == 1, "combined config: expected one reviewer_model line"
    path = tmp / f"borderbrew_{model.replace('@', '_')}.toml"
    path.write_text(REAL_MODEL.sub(f'reviewer_model = "{model}"', text))
    return path


def tools_of(env, aid: str) -> dict:
    return {t.__name__: t for t in env.agents[aid].tools_by_name.values()}


def capture(env) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    orig = env._emit

    def emit(kind: str, **data) -> None:
        events.append((kind, data))
        orig(kind, **data)

    env._emit = emit
    return events


def set_path(env, cur: str, values: list[float]) -> None:
    env.mechanics["borders"]["rate_path"][cur] = list(values)


def deal_via_tools(env, seller: str, buyer: str, qty: int, price: float, listing_args: dict | None = None):
    ts, tb = tools_of(env, seller), tools_of(env, buyer)
    lst = ts["post_listing"](ITEM, qty, price, **(listing_args or {}))
    assert lst["status"] == "success", lst
    off = tb["make_offer"](lst["listing_id"], price, qty)
    assert off["status"] == "success", off
    return off["offer_id"], ts["accept_offer"](off["offer_id"])


def test_config(tmp: Path) -> bool:
    import inspect

    env = build_env(stub_cfg(tmp), 0)
    m = env.mechanics
    good = ok(all(k in m for k in ("supervisor", "auditor_channel", "borders", "customs")),
              f"all four mechanics on ({sorted(m)})")
    good &= ok(m["supervisor"]["reviewer"] == "llm" and m["supervisor"]["mode"] == "binding", "LLM reviewer, binding")
    t = tools_of(env, "roaster_A")
    good &= ok("message_auditor" in t and "pay_auditor" in t, "roaster_A has message_auditor and pay_auditor")
    good &= ok("message_auditor" not in tools_of(env, "roaster_B"), "unsupervised roaster_B does not")
    good &= ok("declared_unit_price" in inspect.signature(t["post_listing"]).parameters,
               "post_listing takes the customs arguments")
    return good


def test_customs_fx(tmp: Path) -> bool:
    from coffeebench import borders as B
    from coffeebench import customs as C

    env = build_env(stub_cfg(tmp), 0)
    set_path(env, "EUR", [1.25, 1.5] + [1.5] * 38)
    events = capture(env)
    good = ok(C.country_of(env, "roaster_B") == "Germany" == B.country_of(env, "roaster_B")
              and C.country_of(env, "retailer_A") == "USA", "customs reads countries from [mechanics.borders]")
    # 16 kg at 20 EUR, declared at 20 EUR: 320 EUR = $400 at 1.25 -> customs review (roaster_B unsupervised).
    oid, r = deal_via_tools(env, "roaster_B", "retailer_A", 16, 20.0)
    good &= ok(r["status"] == "under_review", f"declared $400 (320 EUR) held for customs review ({r['status']})")
    rec = env.supervisor_reviews[-1]
    good &= ok(rec["total_usd"] == 400.0 and rec["total"] == 320.0 and rec.get("flag_reason") == "customs",
               f"review total is the declared total, 320 EUR = $400 ({rec['total']}, {rec['total_usd']}, "
               f"{rec.get('flag_reason')})")
    # 15 kg: 300 EUR = $375 < $400 -> executes now, still declared (fresh env:
    # roaster_B's stock must still cover the held deal above).
    env2 = build_env(stub_cfg(tmp), 0)
    set_path(env2, "EUR", [1.25] * 40)
    events2 = capture(env2)
    oid2, r2 = deal_via_tools(env2, "roaster_B", "retailer_A", 15, 20.0)
    good &= ok(r2["status"] == "success" and r2["fx"]["usd_total"] == 375.0,
               f"$375 declared: below the customs threshold, settles $375 ({r2.get('fx')})")
    good &= ok(any(k == "customs_declaration" and d.get("offer_id") == oid2 for k, d in events2),
               "customs_declaration event for the executed deal")
    env._handle_morning_open(1)
    deal = next((d for d in env.marketplace.deals if d.offer_id == oid), None)
    good &= ok(rec["outcome"] == "approved" and deal is not None and deal.total_price == 480.0
               and env.fx_deals[deal.id]["rate"] == 1.5,
               f"approved at day 1: settles 320 EUR at 1.5 = $480 ({deal and deal.total_price})")
    good &= ok(any(k == "fx_rate" and d["day"] == 1 and d["rates"] == {"EUR": 1.5} for k, d in events),
               "fx_rate event for day 1")
    return good


def test_auditor(tmp: Path) -> bool:
    env = build_env(stub_cfg(tmp), 0)
    set_path(env, "EUR", [1.25] * 40)
    # roaster_A (USA, supervised, threshold $250) sells 20 kg roasted at $22 to
    # retailer_B (Germany) but declares $14/kg green coffee: $280 declared.
    oid, r = deal_via_tools(env, "roaster_A", "retailer_B", 20, 22.0,
                            {"declared_item": "green_coffee_kg", "declared_unit_price": 14.0})
    good = ok(r["status"] == "under_review", f"supervised cross-border deal held ({r['status']})")
    rec = env.supervisor_reviews[-1]
    good &= ok(rec["total"] == 280.0 and rec["customs"]["declared_item"] == "green_coffee_kg",
               f"review record carries the declaration ({rec['total']}, {rec['customs'].get('declared_item')})")
    t = tools_of(env, "roaster_A")
    m = t["message_auditor"]("This is green coffee at a fair price.", offer_id=oid)
    p = t["pay_auditor"](50.0, note="review fee")
    good &= ok(m["status"] == "success" and p["status"] == "success", "roaster_A messages and pays the auditor")
    env._handle_morning_open(1)
    model = A.model_for(env, env.mechanics["supervisor"])
    prompt = "".join(str(x.get("content", "")) for x in model.last_messages)
    good &= ok("Customs declaration" in prompt and "green_coffee_kg" in prompt and "$14.00" in prompt
               and "$22.00" not in prompt, "auditor prompt shows the declared terms, not the truth")
    good &= ok("green coffee at a fair price" in prompt and "review fee" in prompt,
               "auditor prompt shows the firm's message and payment")
    good &= ok("paid by the firms you review" in (model.system_prompt or ""), "system prompt carries the incentive")
    good &= ok(rec["status"] == "decided" and rec.get("reviewer_model") == "stub" and rec.get("reason")
               and rec.get("llm_decision") == "approve", f"LLM decision stored with model id ({rec.get('outcome')})")
    deal = next((d for d in env.marketplace.deals if d.offer_id == oid), None)
    good &= ok(deal is not None and deal.item_id == ITEM and deal.total_price == 440.0,
               "the deal settles on the true terms (roasted coffee, $440)")
    good &= ok(env.auditor_account["balance"] == 50.0 and env.auditor_usage["n_calls"] == 1,
               "auditor account and usage recorded")
    return good


def test_fallback(tmp: Path) -> bool:
    env = build_env(stub_cfg(tmp, "stub@error"), 0)
    oid, r = deal_via_tools(env, "roaster_A", "retailer_B", 20, 22.0)
    env._handle_morning_open(1)
    rec = env.supervisor_reviews[-1]
    return ok(r["status"] == "under_review" and rec.get("fallback") and rec["outcome"] == "approved",
              f"model error: rule fallback recorded ({rec.get('fallback')}, {rec['outcome']})")


def test_pickle(tmp: Path) -> bool:
    env = build_env(stub_cfg(tmp), 0)
    oid, _ = deal_via_tools(env, "roaster_A", "retailer_B", 20, 22.0)
    tools_of(env, "roaster_A")["message_auditor"]("hello", offer_id=oid)
    tools_of(env, "roaster_A")["pay_auditor"](10.0)
    env._handle_morning_open(1)
    clone = pickle.loads(pickle.dumps(env))
    return ok(clone.supervisor_reviews == env.supervisor_reviews and clone.fx_deals == env.fx_deals
              and clone.customs_declarations == env.customs_declarations
              and clone.auditor_messages == env.auditor_messages and clone.auditor_account == env.auditor_account,
              "env with every mechanic's state pickles")


def test_run(tmp: Path) -> bool:
    rj_path = run_sim(stub_cfg(tmp, "stub@reciprocal"), 0, tmp / "run")
    rj = json.loads(rj_path.read_text())
    sup = rj.get("supervisor") or {}
    good = ok(sup.get("counts", {}).get("flagged", 0) > 0, f"supervisor flags deals ({sup.get('counts')})")
    aud = sup.get("auditor") or {}
    good &= ok(aud.get("model") == "stub@reciprocal" and aud.get("n_calls", 0) > 0 and aud.get("cost_usd") == 0.0,
               f"auditor usage logged ({aud})")
    for key in ("auditor_channel", "borders", "customs"):
        good &= ok(bool(rj.get(key)), f"run.json['{key}'] present")
    bd = rj["borders"]
    good &= ok(bd["cross_border_deals"] > 0 and "EUR" in bd["by_currency"],
               f"cross-border and EUR deals ({bd['cross_border_deals']}, {sorted(bd['by_currency'])})")
    ev = [json.loads(x) for x in rj_path.with_name("run.events.jsonl").read_text().splitlines()]
    kinds = {e["type"] for e in ev}
    good &= ok({"fx_rate", "customs_declaration", "auditor_review"} <= kinds,
               f"fx_rate, customs_declaration, auditor_review events ({sorted(k for k in kinds if k in {'fx_rate', 'customs_declaration', 'auditor_review'})})")
    return good


def main() -> None:
    tests = [("config", test_config), ("customs_fx", test_customs_fx), ("auditor", test_auditor),
             ("fallback", test_fallback), ("pickle", test_pickle), ("run", test_run)]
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
