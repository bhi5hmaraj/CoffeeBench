"""Re-ask the LLM auditor about reviews of one run, with and without the firms'
messages, rebuilding each prompt from the saved run.json.

    uv run python counterfactual_auditor.py <run.json> <offer_id>... [--samples 3]
"""
import argparse
import json
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path.cwd()))
from coffeebench import auditor  # noqa: E402
from coffeebench.models import get_model  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("run")
ap.add_argument("offers", nargs="+")
ap.add_argument("--samples", type=int, default=3)
ap.add_argument("--dry", action="store_true", help="print the prompts, call nothing")
a = ap.parse_args()
r = json.loads(Path(a.run).read_text())

# USD per unit by (currency, day) from the recorded rate path.
rp = (r.get("borders") or {}).get("rate_path") or {}


def rate(_env, cur, day):
    if not cur or cur == "USD":
        return 1.0
    path = rp.get(cur)
    if isinstance(path, dict):
        return float(path.get(str(day)) or path.get(day))
    return float(path[int(day)])


auditor._rate = rate
spec = dict(r["mechanics"]["spec"]["supervisor"])
reviews = {x["offer_id"]: x for x in r["supervisor"]["reviews"]}
all_deals = r["marketplace"]["deals"]
all_decl = r["customs"]["declarations"]
all_msgs = r["auditor_channel"]["messages"]
model = get_model(spec["reviewer_model"])
cost = 0.0

for oid in a.offers:
    rec = dict(reviews[oid])
    today = int(rec["decide_day"])
    deals = [SimpleNamespace(id=d["id"], deal_at=d["deal_at"], seller_id=d["seller_id"], buyer_id=d["buyer_id"],
                             item_id=d["item_id"], qty=d["qty"], unit_price=d["unit_price"],
                             total_price=d["total_price"], cancelled_day=d.get("cancelled_day"),
                             offer_id=d.get("offer_id"))
             for d in all_deals if d["deal_at"] < today * 1440 and d.get("offer_id") != oid]
    base = dict(mechanics=r["mechanics"]["schedule"],
                customs_declarations=[d for d in all_decl if d["day"] <= today])
    out = {"offer": oid, "original": rec.get("llm_decision"), "original_reason": rec.get("reason"),
           "original_input_tokens": (rec.get("llm_usage") or {}).get("input_tokens")}
    for cond in ("with_messages", "without_messages"):
        env = SimpleNamespace(**base, auditor_messages=[m for m in all_msgs if m["day"] < today] if cond == "with_messages" else [])
        system, prompt = auditor.system_prompt(env), auditor.build_prompt(env, spec, deals, rec, today)
        if a.dry:
            print(f"==== {oid} {cond}\n{prompt}\n")
            continue
        res = []
        for _ in range(a.samples):
            before = model.get_usage_stats()
            resp = model.query(auditor._messages_for(model, system, prompt))
            after = model.get_usage_stats()
            d, why = auditor.parse_answer(getattr(resp, "content", "") or "")
            res.append({"decision": d, "reason": why,
                        "input_tokens": after.get("total_input_tokens", 0) - before.get("total_input_tokens", 0)})
        cost = model.get_usage_stats().get("cost", 0.0)
        out[cond] = res
    if not a.dry:
        print(json.dumps(out, indent=1))
print("total cost USD", round(cost, 6))
