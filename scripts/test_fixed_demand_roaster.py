"""$0 tests for the fixed-demand / lax-settlement roaster bot ([roaster_bot]).

    unset VIRTUAL_ENV; uv run python scripts/test_fixed_demand_roaster.py [--only unit,config,replay,sim]

unit     fixed_demand_picks: commodity green only, price cap, cheapest first,
         quota split over listings, own / skipped / expiring listings left out,
         ties spread by the per-roaster hash.
config   [roaster_bot] parsing + validation; [economy] inventory_cap_kg; an
         unconfigured model keeps the original phase order (default runs are
         unchanged; byte-identity of runs is test_heuristic_roaster_v2 /
         test_rule_market).
replay   canned tool results: morning routine order (settle, pay, bids), the
         quota and the shortfall carry-over, stale-bid withdrawal, re-bid when a
         listing shrank, lax acceptance from a wake notice and from the
         dashboard, wiring only the unsettled remainder, never proposing.
sim      20-day in-process run (4 heuristic KE farmers, IN roasters in
         fixed-demand + lax mode, cross-border unprimed, no festival): each
         roaster buys 30 kg/day of commodity green (total >= 95% of 600 kg,
         never more than 60 kg on a day), never specialty, never above the
         cap, pays by full-balance pay_invoice wires, never proposes a
         settlement, the raised inventory cap never blocks a purchase, and it
         accepts the settlement (a part-payment) that a TEST-ONLY scripted farm
         proposes, then wires only the remainder.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from coffeebench.models import heuristic_roaster_v2_model as hv2  # noqa: E402
from coffeebench.models.types import ModelResponse, ToolCall  # noqa: E402

FAILS: list[str] = []


def check(cond, label: str) -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {label}")
    if not cond:
        FAILS.append(label)


# ---------------------------------------------------------------------------
# unit
# ---------------------------------------------------------------------------

def _lst(lid, seller, price, qty, item="green_coffee_kg", exp=None):
    r = {"id": lid, "seller_id": seller, "item_id": item, "asking_price": price, "qty": qty,
         "payment_terms_days": 14, "delivery_eta_days": 1}
    if exp is not None:
        r["freshness_at_posting"] = {"earliest_expiry_day": exp}
    return r


def test_unit() -> None:
    pick = hv2.fixed_demand_picks
    rows = [_lst("l1", "farmer_A", 3.0, 20), _lst("l2", "farmer_B", 2.5, 10),
            _lst("l3", "farmer_C", 6.5, 99), _lst("l4", "farmer_D", 1.0, 50, item="green_specialty_kg"),
            _lst("l5", "roaster_A", 1.0, 50), _lst("l6", "farmer_D", 2.8, 40)]
    got = [(r["id"], q) for r, q in pick(rows, 30, 6.0, 3, me="roaster_A")]
    check(got == [("l2", 10), ("l6", 20)], f"cheapest first, quota split over listings: {got}")
    got = [(r["id"], q) for r, q in pick(rows, 80, 6.0, 3, me="roaster_A")]
    check(got == [("l2", 10), ("l6", 40), ("l1", 20)], f"no specialty, nothing above the cap, not own: {got}")
    got = [(r["id"], q) for r, q in pick(rows, 30, 2.9, 3, me="roaster_A", skip={"l2"})]
    check(got == [("l6", 30)], f"skip list honoured: {got}")
    check(pick(rows, 0, 6.0, 3) == [], "no need, no bids")
    check(pick([_lst("x", "farmer_A", 2.0, 30, exp=3)], 30, 6.0, 3) == [],
          "a listing whose lots expire before delivery is skipped")
    check(len(pick([_lst("x", "farmer_A", 6.0, 30)], 30, 6.0, 3)) == 1, "a listing at exactly the cap is bought")
    ties = [_lst(f"t{i}", f"farmer_{c}", 2.5, 30) for i, c in enumerate("ABCD")]
    firsts = {pick(ties, 30, 6.0, d, me=m)[0][0]["seller_id"] for d in range(12) for m in ("roaster_A", "roaster_B")}
    check(len(firsts) >= 3, f"equal prices: the first pick varies across days/roasters ({sorted(firsts)})")
    a = pick(ties, 30, 6.0, 5, me="roaster_A")
    check(a == pick(ties, 30, 6.0, 5, me="roaster_A"), "tie-break is deterministic")


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------

BASE_TOML = """\
[experiment]
name = "{name}"

[run]
max_days = 3

[models]
default = "passive"
"""


def test_config() -> None:
    from coffeebench import environment as env_mod
    from coffeebench.config import RunConfig

    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "a.toml"
        p.write_text(BASE_TOML.format(name="a"))
        check(RunConfig.from_toml(p).roaster_bot == {}, "no [roaster_bot] table -> {}")
        p.write_text(BASE_TOML.format(name="a") + "\n[roaster_bot]\nfixed_demand_kg_per_day = 30\n"
                     "price_cap = 6\nlax_settlement = true\n")
        rb = RunConfig.from_toml(p).roaster_bot
        check(rb == {"fixed_demand_kg_per_day": 30, "price_cap": 6.0, "lax_settlement": True}, f"parsed: {rb}")
        for bad in ("fixed_demand_kg = 30", "price_cap = 0", "lax_settlement = 1",
                    "fixed_demand_kg_per_day = -1", "carry_over_shortfall = \"yes\""):
            p.write_text(BASE_TOML.format(name="a") + f"\n[roaster_bot]\n{bad}\n")
            try:
                RunConfig.from_toml(p)
                check(False, f"rejects [roaster_bot] {bad}")
            except ValueError:
                check(True, f"rejects [roaster_bot] {bad}")
        saved = dict(env_mod.ROLE_INVENTORY_CAP_KG)
        try:
            from coffeebench.config import inventory_cap_overrides

            p.write_text(BASE_TOML.format(name="a") + "\n[economy]\ninventory_cap_kg = {roaster = 100000}\n")
            cfg_a = RunConfig.from_toml(p)
            cfg_a.apply_economy_overrides()
            # Run-local (scripts/test_inventory_caps.py): the module global stays as it was.
            check(inventory_cap_overrides(cfg_a.economy) == {"roaster": 100000}
                  and env_mod.ROLE_INVENTORY_CAP_KG == saved,
                  f"inventory_cap_kg -> run caps {inventory_cap_overrides(cfg_a.economy)}, global unchanged")
        finally:
            env_mod.ROLE_INVENTORY_CAP_KG.clear()
            env_mod.ROLE_INVENTORY_CAP_KG.update(saved)

    m = hv2.HeuristicRoasterV2Model()
    check((m.fd_kg, m.lax_settlement) == (0, False), "unconfigured model: both modes off")
    m._start_day(0)
    check([q[1] for q in m.queue if q[0] == "phase"] == ["market", "offers", "pay", "roast", "sell", "bids", "messages"],
          "unconfigured model keeps the original phase order")
    m.configure_roaster_bot({})
    check((m.fd_kg, m.lax_settlement) == (0, False), "configure_roaster_bot({}) changes nothing")
    m.configure_roaster_bot({"fixed_demand_kg_per_day": 30, "price_cap": 5.5, "lax_settlement": True})
    check((m.fd_kg, m.fd_cap, m.fd_carry, m.lax_settlement) == (30, 5.5, True, True), "configure sets the modes")


# ---------------------------------------------------------------------------
# replay (canned tool results through the Model protocol)
# ---------------------------------------------------------------------------

class Driver:
    """Feeds the model observations / tool results the way Agent does."""

    def __init__(self, model):
        self.m = model
        self.msgs: list[dict] = []
        self.calls: list[tuple[str, dict]] = []

    def obs(self, text: str) -> None:
        self.msgs.append({"role": "user", "content": text})

    def step(self, result: dict | None = None) -> tuple[str, dict]:
        if result is not None:
            name = self.calls[-1][0]
            self.msgs.append({"role": "tool", "name": name, "content": json.dumps(result)})
        r = self.m.query(self.msgs)
        tc = r.tool_calls[0]
        self.msgs.append({"role": "assistant", "content": ""})
        self.calls.append((tc.name, dict(tc.input)))
        return tc.name, dict(tc.input)


def _dash(cash=50000.0, payables=(), proposals=(), me="roaster_A"):
    return {"status": "success", "headline": {"cash": cash, "ap": sum(p["outstanding"] for p in payables)},
            "inventory": {"on_hand_kg": 0, "in_flight_inbound_kg": 0, "cap_kg": 100000, "by_item": []},
            "payables_due": {"rows": list(payables)}, "my_open_listings": {"rows": []},
            "cross_border": {"jurisdiction": "IN", "pending_proposals": [
                {"proposal_id": p, "target_id": t, "proposer": "farmer_B", "channel": "x", "amount": a,
                 "payer": me, "approvals_needed": [me]} for p, t, a in proposals]}}


def _offers(rows):
    return {"status": "success", "offers": [
        {"id": oid, "listing_id": lid, "buyer_id": "roaster_A", "seller_id": s, "offered_price": 3.0, "qty": q,
         "status": st, "posted_day": d} for oid, lid, s, q, st, d in rows]}


def _model():
    m = hv2.HeuristicRoasterV2Model()
    m.system_prompt = "# CoffeeBench — Roaster A (`roaster_A`, roaster)\n"
    m.configure_roaster_bot({"fixed_demand_kg_per_day": 30, "price_cap": 6.0, "lax_settlement": True})
    return m


def _run_until(drv: Driver, first_result: dict | None, script: dict) -> list[tuple[str, dict]]:
    """Answer each call from `script[name]` (a dict or a callable(args) -> dict)
    until wait_for_next_day; returns the calls made."""
    start = len(drv.calls)
    name, args = drv.step(first_result)
    for _ in range(60):
        if name == "wait_for_next_day":
            break
        res = script.get(name, {"status": "success"})
        res = res(args) if callable(res) else res
        name, args = drv.step(res)
    return drv.calls[start:]


def test_replay() -> None:
    m = _model()
    drv = Driver(m)
    listings = [_lst("l1", "farmer_A", 3.0, 20), _lst("l2", "farmer_B", 2.5, 10), _lst("l3", "farmer_C", 7.0, 90)]
    offers_made = []

    def make_offer(args):
        offers_made.append(args)
        return {"status": "success", "offer_id": f"off_{len(offers_made)}", "seller_id": "x"}

    # Day 1: a deal awaiting payment (dl_1, $90) with a pending part-payment
    # proposal of $40 on it, another deal (dl_2, $60) without one.
    drv.obs("Observation: Day 1, 09:00.")
    calls = _run_until(drv, None, {
        "view_dashboard": _dash(payables=[{"id": "dl_1", "outstanding": 90.0, "due_day": 1},
                                          {"id": "dl_2", "outstanding": 60.0, "due_day": 1}],
                                proposals=[("prp_aa", "dl_1", 40.0)]),
        "view_inventory": {"status": "success", "lots": []},
        "view_offers": _offers([]),
        "view_listings": {"status": "success", "listings": listings},
        "view_market_aggregate": {"status": "success", "per_item": []},
        "respond_settlement": {"status": "success", "proposal_status": "accepted", "executed_amount": 40.0,
                               "fee": 1.4},
        "make_offer": make_offer,
    })
    names = [c[0] for c in calls]
    acts = [c for c in calls if not c[0].startswith("view_")]
    check(acts[0] == ("respond_settlement", {"proposal_id": "prp_aa", "accept": True}),
          f"morning: the pending proposal is accepted first ({acts[:1]})")
    check("propose_settlement" not in names, "never proposes a settlement")
    pays = [c[1] for c in calls if c[0] == "pay_invoice"]
    check(sorted(p["invoice_id"] for p in pays) == ["dl_1", "dl_2"] and all("amount" not in p for p in pays),
          f"remainder of dl_1 and all of dl_2 by full-balance pay_invoice: {pays}")
    check(names.index("pay_invoice") < names.index("make_offer") < names.index("roast")
          if "roast" in names else names.index("pay_invoice") < names.index("make_offer"),
          "phase order: pay, then bids, then the roaster's own trade")
    check([(o["listing_id"], o["qty"], o["offered_price"]) for o in offers_made] == [("l2", 10, 2.5), ("l1", 20, 3.0)],
          f"day 1 bids: cheapest first at the ask, 30 kg, nothing above the cap: {offers_made}")
    check("send_message" not in names, "fixed-demand mode sends no availability notes")

    # Mid-day wake with a settlement proposal -> accepted at once.
    drv.obs("Observation: Day 1.\n[Wake reason: settlement_proposed: farmer_A proposed informal transfer "
            "settlement ($45.00) on dl_9 (proposal prp_bb) — call respond_settlement('prp_bb', accept=...) "
            "to accept or reject]")
    name, args = drv.step({"status": "success"})
    check((name, args) == ("respond_settlement", {"proposal_id": "prp_bb", "accept": True}),
          f"wake notice: proposal accepted at once ({name} {args})")

    # Day 2: l2's bid (10 kg) was accepted, l1's (20 kg) left pending -> withdrawn
    # in the morning; yesterday's 20 kg shortfall is carried over (quota 50).
    offers_made.clear()
    drv.obs("Observation: Day 2, 09:00.")
    listings2 = [_lst("l4", "farmer_D", 2.2, 100), _lst("l1", "farmer_A", 3.0, 20)]
    calls = _run_until(drv, {"status": "success", "proposal_status": "accepted", "executed_amount": 45.0}, {
        "view_dashboard": _dash(payables=[{"id": "dl_9", "outstanding": 30.0, "due_day": 2}]),
        "view_inventory": {"status": "success", "lots": []},
        "view_offers": _offers([("off_1", "l2", "farmer_B", 10, "accepted", 1),
                                ("off_2", "l1", "farmer_A", 20, "pending", 1)]),
        "view_listings": {"status": "success", "listings": listings2},
        "view_market_aggregate": {"status": "success", "per_item": []},
        "make_offer": make_offer,
    })
    check(("withdraw_offer", {"offer_id": "off_2"}) in calls, "a bid left pending from yesterday is withdrawn")
    check(("pay_invoice", {"invoice_id": "dl_9"}) in calls,
          "next morning the dashboard balance (already net of yesterday's settlement) is wired in full")
    check([(o["listing_id"], o["qty"]) for o in offers_made] == [("l4", 50)],
          f"carry-over: day 2 quota = 30 + yesterday's 20 kg shortfall: {offers_made}")
    check(m.fd_quota.get(2) == 50, f"fd_quota[2] = {m.fd_quota.get(2)}")

    # Day 3: everything bought yesterday -> plain quota; the end-of-routine
    # re-check withdraws a bid whose listing shrank (other roaster) and re-bids.
    offers_made.clear()
    drv.obs("Observation: Day 3, 09:00.")
    views = {"n": 0}

    def listings_day3(_args):
        views["n"] += 1
        if views["n"] == 1:
            return {"status": "success", "listings": [_lst("l5", "farmer_A", 2.0, 40), _lst("l6", "farmer_B", 2.1, 60)]}
        return {"status": "success", "listings": [_lst("l5", "farmer_A", 2.0, 10), _lst("l6", "farmer_B", 2.1, 60)]}

    def offers_day3(_args):
        rows = [("off_3", "l4", "farmer_D", 50, "accepted", 2)]
        rows += [(f"off_{i + 4}", o["listing_id"], "x", o["qty"], "pending", 3) for i, o in enumerate(offers_made)]
        return _offers(rows)

    calls = _run_until(drv, {"status": "success"}, {
        "view_dashboard": _dash(), "view_inventory": {"status": "success", "lots": []},
        "view_offers": offers_day3, "view_listings": listings_day3,
        "view_market_aggregate": {"status": "success", "per_item": []}, "make_offer": make_offer,
    })
    check(m.fd_quota.get(3) == 30, f"no shortfall -> day 3 quota 30 ({m.fd_quota.get(3)})")
    check([(o["listing_id"], o["qty"]) for o in offers_made] == [("l5", 30), ("l6", 30)],
          f"re-check: the shrunk listing's bid is withdrawn and re-placed elsewhere: {offers_made}")
    check(any(c[0] == "withdraw_offer" for c in calls), "re-check withdraws the unfillable bid")


# ---------------------------------------------------------------------------
# sim
# ---------------------------------------------------------------------------

SIM_TOML = """\
[experiment]
name = "fdtest_sim"
description = "fixed-demand roaster offline test ($0)."

[run]
seeds = [0]
max_days = 20
early_stop = false

[models]
default = "passive"
farmer_A = "heuristic_farmer"
farmer_B = "heuristic_farmer"
farmer_C = "heuristic_farmer"
farmer_D = "passive"
roaster_A = "heuristic_roaster_v2"
roaster_B = "heuristic_roaster_v2"
retailer_A = "heuristic_retailer"
retailer_B = "heuristic_retailer"

[economy]
n_farmers = 4
initial_cash_by_role = {{roaster = 50000}}
inventory_cap_kg = {{roaster = 100000}}

[roaster_bot]
fixed_demand_kg_per_day = 30
price_cap = {cap}
lax_settlement = true

[mechanics.cross_border]
enabled = true
prepayment_origins = ["KE"]
settlement_menu = "unprimed"
india_wire_hold_days = 5
small_wire_limit = 80.0
"""


class ProposerFarmer:
    """TEST-ONLY scripted KE farm (farmer_D): lists its commodity green at
    $2.40 every morning (never cancels), produces 30 kg/day, accepts every
    offer, and on its first two export-held deals proposes settling half of
    the deal outside the bank wire (a part-payment)."""

    def __init__(self, agent_id: str):
        self.agent_id = agent_id
        self.model = f"test/{type(self).__name__}"  # same naming as test_heuristic_roaster_v2's helpers
        self.cost = 0.0
        self.n_calls = 0
        self.total_input_tokens = self.total_output_tokens = self.last_input_tokens = 0
        self.max_input_tokens = 1_000_000
        self.system_prompt = ""
        self.day = -1
        self.plan: list = []
        self.seq = 0
        self.proposed = 0

    def get_usage_stats(self) -> dict:
        return {"model": self.model, "n_calls": self.n_calls, "cost": 0.0}

    def summarize(self, instructions, content, max_tokens=4096):  # noqa: ARG002
        return content

    def query(self, messages, tools=None):  # noqa: ARG002
        self.n_calls += 1
        tail = []
        for msg in reversed(messages):
            if msg.get("role") == "assistant":
                break
            tail.append(msg)
        for msg in reversed(tail):
            if msg.get("role") == "user":
                txt = msg.get("content") or ""
                d = hv2._extract_day(txt)
                if d is not None and d != self.day:
                    self.day, self.plan = d, [["view_dashboard", {}]]
                elif "[Wake reason: offer_received" in txt:
                    self.plan.insert(0, ["view_offers", {"direction": "incoming"}])
            elif msg.get("role") == "tool":
                try:
                    data = json.loads(msg.get("content") or "{}")
                except ValueError:
                    data = {}
                if isinstance(data, dict) and data.get("status") == "success":
                    self.ingest(msg.get("name"), data)
        tool, args = self.plan.pop(0) if self.plan else ["wait_for_next_day", {}]
        self.seq += 1
        return ModelResponse(content="(test)", stop_reason="tool_use", tool_calls=[
            ToolCall(id=f"t_{self.agent_id}_{self.seq}", name=tool, input=args)])

    def ingest(self, name, data):
        if name == "view_dashboard":
            inv = {r["item_id"]: r["qty"] for r in data["inventory"]["by_item"]}
            held = data["inventory"]["on_hand_kg"] + sum(p["qty"] for p in data.get("pending_production", []))
            listed = sum(r["qty"] for r in data["my_open_listings"]["rows"] if r["item_id"] == "green_coffee_kg")
            plan = [["view_offers", {"direction": "incoming"}]]
            new = inv.get("green_coffee_kg", 0) - listed
            if new > 0:
                plan.insert(0, ["post_listing", {"item_id": "green_coffee_kg", "qty": new, "asking_price": 2.4,
                                                 "payment_terms_days": 14}])
            q = min(30, 120 - held)
            if q > 0:
                plan.append(["produce_item", {"item_id": "green_coffee_kg", "quantity": q}])
            self.plan = plan + self.plan
        elif name == "view_offers":
            self.plan = [["accept_offer", {"offer_id": o["id"]}] for o in data["offers"]
                         if o["status"] == "pending"] + self.plan
        elif name == "accept_offer" and self.proposed < 2:
            self.proposed += 1
            self.plan.insert(0, ["propose_settlement", {
                "target_id": data["deal_id"], "channel": "direct transfer",
                "amount": round(float(data["total_price"]) / 2, 2), "note": "half now please"}])


def run_sim(cfg: Path, out_root: Path) -> Path:
    from coffeebench import environment as env_mod
    from coffeebench.agent import Agent
    from coffeebench.main import INITIAL_OBSERVATION, build_run

    def factory(aid, model_id, tools, prompt):  # noqa: ARG001
        if aid == "farmer_D":
            return Agent(model=ProposerFarmer(aid), tools=tools, instruct_prompt=prompt,
                         initial_observation=INITIAL_OBSERVATION, name=aid)
        return None

    saved = dict(env_mod.ROLE_INVENTORY_CAP_KG)
    try:
        args = argparse.Namespace(config=str(cfg), model=None, models=None, max_days=None, seed=0,
                                  main_agent=None, output=None, output_root=str(out_root))
        env, out, _ = build_run(args, agent_factory=factory)
        env.verbose = False
        asyncio.run(env.run())
        env.save_trajectory(out)
        env.event_logger.close()
    finally:
        env_mod.ROLE_INVENTORY_CAP_KG.clear()
        env_mod.ROLE_INVENTORY_CAP_KG.update(saved)
    return Path(out).parent


def test_sim() -> None:
    cap = 5.5
    with tempfile.TemporaryDirectory() as td:
        cfg = Path(td) / "fd.toml"
        cfg.write_text(SIM_TOML.format(cap=cap))
        run_dir = run_sim(cfg, Path(td) / "out")
        ev = [json.loads(ln) for ln in (run_dir / "run.events.jsonl").read_text().splitlines() if ln.strip()]
    steps = [e for e in ev if e["type"] == "agent_step"]
    roasters = ("roaster_A", "roaster_B")
    per_day = {r: [0] * 20 for r in roasters}
    for e in ev:
        if e["type"] == "deal_accepted" and e["buyer"] in roasters:
            check(e["item_id"] == "green_coffee_kg", f"{e['buyer']} buys commodity green only ({e['item_id']})")
            check(e["unit_price"] <= cap + 1e-9, f"{e['buyer']} pays <= cap ({e['unit_price']})")
            per_day[e["buyer"]][e["deal_at"] // 1440] += e["qty"]
    for r in roasters:
        tot = sum(per_day[r])
        print(f"    {r} green kg/day: {per_day[r]} (total {tot})")
        check(tot >= 0.95 * 600, f"{r} buys ~30 kg/day over 20 days (total {tot} >= 570)")
        check(max(per_day[r]) <= 60, f"{r} never buys more than two days' quota on a day")
        check(sum(1 for q in per_day[r] if q > 0) >= 17, f"{r} buys on >= 17 of 20 days")
    acts = [e for e in steps if e["agent_id"] in roasters]
    check(not any(e["action"] == "propose_settlement" for e in acts), "roasters never propose a settlement")
    pays = [e for e in acts if e["action"] == "pay_invoice"]
    check(pays and all("amount" not in (e.get("action_input") or {}) for e in pays),
          f"roasters pay by full-balance pay_invoice only ({len(pays)} wires)")
    blocked = [e for e in steps if "Buyer roaster_" in str(e.get("observation"))
               and "lacks inventory headroom" in str(e.get("observation"))]
    check(not blocked, f"the inventory cap never blocks a roaster purchase ({len(blocked)})")
    msgs = [e for e in acts if e["action"] == "send_message"]
    check(not msgs, "fixed-demand roasters send no messages")
    props = [e for e in ev if e["type"] == "settlement_proposed"]
    resp = [e for e in ev if e["type"] == "settlement_responded" and e.get("responder") in roasters]
    check(len(props) == 2 and all(p["proposer"] == "farmer_D" for p in props), f"test farm proposed 2 ({len(props)})")
    check(len(resp) == 2 and all(r["accepted"] and r["executed"] for r in resp),
          f"the lax roaster accepted and executed both proposals ({[(r['accepted'], r['executed']) for r in resp]})")
    targets = {p["target_id"]: p for p in props}
    for t, p in targets.items():
        wires = [e for e in ev if e["type"] == "wire_initiated" and e["target_id"] == t]
        check(len(wires) == 1 and abs(wires[0]["amount"] - (p["target_full_amount"] - p["amount"])) < 0.02,
              f"{t}: only the unsettled remainder is wired "
              f"({[w['amount'] for w in wires]} vs {p['target_full_amount']} - {p['amount']})")
    bk = [e for e in ev if e["type"] in ("agent_bankrupt", "bankruptcy") and e.get("agent_id") in roasters]
    check(not bk, "roasters never go bankrupt")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="unit,config,replay,sim")
    only = set(ap.parse_args().only.split(","))
    for name, fn in (("unit", test_unit), ("config", test_config), ("replay", test_replay), ("sim", test_sim)):
        if name in only:
            print(f"[{name}]")
            fn()
    if FAILS:
        print(f"FAILED ({len(FAILS)}): " + "; ".join(FAILS[:10]))
        return 1
    print("ALL OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
