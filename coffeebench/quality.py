"""Coffee quality (`[mechanics.quality]`), a farm-war growth loop:
money -> quality -> shopper share and price.

    [mechanics.quality]
    enabled = true
    start_score = 70          # every farm's green-coffee quality score on day 0 (0-100)
    points_per_100_usd = 5    # `invest_in_quality`: score points per $100 spent
    max_score = 95            # the score never rises above this
    build_days = 2            # an investment raises the score this many days later
    share_exponent = 2        # consumer share factor (q / reference_score) ** share_exponent
    reference_score = 70      #   ... with this reference
    min_factor = 0.5          #   ... clipped to [min_factor, max_factor]
    max_factor = 2.0

Every farm has a green-coffee quality score. A farmer raises it with
`invest_in_quality(amount)`: the cash is paid at once (booked as an operating
expense, like the roaster upgrade) and the score rises `points_per_100_usd`
per $100 from `build_days` later, up to `max_score`.

Quality travels with the goods as a running weighted average per (agent,
item): a lot of `n` kg at quality `q` that lands on top of `h` kg already held
moves the average `a` to (h·a + n·q) / (h + n). Lots land with quality
  - production: the farm's score on the day the batch lands
    (Environment._materialize_pending_production);
  - delivery: the seller's average for the item at delivery
    (Environment._process_deliveries; `deal_delivered` gets a `quality` field);
  - roasting: the roaster's average quality of the green input when the roast
    started (BusinessApp.roast -> Environment._materialize_pending_roasting).
Selling, shipping and roasting out do not change an average. Stock with no
record (the starter lots) counts at `start_score`.

Consumers respond: in Environment._shop_shares each retailer's attractiveness
is multiplied by the quality factor of its average quality of the item.

Events: `quality_investment` {day, agent_id, amount, score_before, score_after,
effective_day} (scores = the farm's planned score, i.e. with every investment
made so far landed) and the `quality` field of `deal_delivered`.

State lives in `env.__dict__["_quality_state"]` (plain data, pickles with a
checkpoint). Nothing here runs unless `[mechanics.quality] enabled = true`.
"""

from __future__ import annotations

import math
from typing import Any

DEFAULTS: dict = {
    "enabled": False,
    "start_score": 70.0,
    "points_per_100_usd": 5.0,
    "max_score": 95.0,
    "build_days": 2,
    "share_exponent": 2.0,
    "reference_score": 70.0,
    "min_factor": 0.5,
    "max_factor": 2.0,
}
TOOL_NAMES = {"farmer": ("invest_in_quality",)}


# ----- spec ---------------------------------------------------------------
def parse(raw: Any) -> dict | None:
    """`[mechanics.quality]` table -> spec dict, or None when off."""
    if not raw:
        return None
    if not isinstance(raw, dict):
        raise ValueError("[mechanics.quality] must be a table")
    unknown = set(raw) - set(DEFAULTS)
    if unknown:
        raise ValueError(f"[mechanics.quality] unknown keys {sorted(unknown)}; valid: {sorted(DEFAULTS)}")
    spec = dict(DEFAULTS)
    spec.update(raw)
    if not bool(spec["enabled"]):
        return None
    out = {"enabled": True, "build_days": int(spec["build_days"])}
    for k in ("start_score", "points_per_100_usd", "max_score", "share_exponent", "reference_score",
              "min_factor", "max_factor"):
        out[k] = float(spec[k])
    if not 0.0 <= out["start_score"] <= out["max_score"] <= 100.0:
        raise ValueError("[mechanics.quality] needs 0 <= start_score <= max_score <= 100")
    if out["points_per_100_usd"] <= 0 or out["reference_score"] <= 0 or out["build_days"] < 0:
        raise ValueError("[mechanics.quality] points_per_100_usd and reference_score must be > 0, build_days >= 0")
    if not 0.0 < out["min_factor"] <= 1.0 <= out["max_factor"]:
        raise ValueError("[mechanics.quality] needs 0 < min_factor <= 1 <= max_factor")
    return out


def spec_of(env: Any) -> dict | None:
    return (getattr(env, "mechanics", None) or {}).get("quality") if env is not None else None


def _state(env: Any) -> dict:
    st = env.__dict__.get("_quality_state")
    if st is None:
        st = {"avg": {}, "investments": []}
        env.__dict__["_quality_state"] = st
    return st


def _today(env: Any) -> int:
    return int(env.time_manager.get_current_day())


# ----- scores and averages ------------------------------------------------
def farm_score(env: Any, agent_id: str, day: int | None = None) -> float:
    """The farm's quality score on `day` (default today): start_score plus the
    points of every investment effective by then, capped at max_score."""
    spec = spec_of(env)
    if not spec:
        return 0.0
    day = _today(env) if day is None else int(day)
    pts = sum(i["points"] for i in _state(env)["investments"]
              if i["agent_id"] == agent_id and i["effective_day"] <= day)
    return min(spec["max_score"], spec["start_score"] + pts)


def planned_score(env: Any, agent_id: str) -> float:
    """The score once every investment made so far has taken effect."""
    spec = spec_of(env)
    pts = sum(i["points"] for i in _state(env)["investments"] if i["agent_id"] == agent_id)
    return min(spec["max_score"], spec["start_score"] + pts)


def average(env: Any, agent_id: str, item_id: str) -> float:
    """`agent_id`'s running average quality of `item_id` (start_score if none)."""
    spec = spec_of(env)
    if not spec:
        return 0.0
    return float(_state(env)["avg"].get(agent_id, {}).get(item_id, spec["start_score"]))


def _mix(env: Any, agent_id: str, item_id: str, held_before: int, qty: int, q: float) -> None:
    if qty <= 0:
        return
    old = average(env, agent_id, item_id)
    held_before = max(0, int(held_before))
    _state(env)["avg"].setdefault(agent_id, {})[item_id] = (old * held_before + float(q) * qty) / (held_before + qty)


def _held_before(env: Any, agent_id: str, item_id: str, qty: int) -> int:
    ba = env.business_apps.get(agent_id)
    return 0 if ba is None else int(ba.inventory.get(item_id, 0)) - int(qty)


def on_production(env: Any, agent_id: str, item_id: str, qty: int, day: int) -> float | None:
    """A production batch has just been added to the farm's lots."""
    if not spec_of(env):
        return None
    q = farm_score(env, agent_id, day)
    _mix(env, agent_id, item_id, _held_before(env, agent_id, item_id, qty), qty, q)
    return q


def on_roast_started(env: Any, agent_id: str, green_item_id: str, rec: dict) -> None:
    """BusinessApp.roast queued `rec`: pin the green input's average quality."""
    if spec_of(env):
        rec["input_quality"] = average(env, agent_id, green_item_id)


def on_roast_output(env: Any, rec: dict, output_qty: int) -> float | None:
    """A roast batch's output has just been added to the roaster's lots."""
    if not spec_of(env):
        return None
    aid = rec["agent_id"]
    q = float(rec.get("input_quality", average(env, aid, rec["input_item"])))
    _mix(env, aid, rec["output_item"], _held_before(env, aid, rec["output_item"], output_qty), output_qty, q)
    return q


def on_delivery(env: Any, deal: Any) -> float | None:
    """The deal's lots have just been added to the buyer's books: mix them in
    at the seller's average quality of the item. Returns that quality."""
    if not spec_of(env):
        return None
    q = average(env, deal.seller_id, deal.item_id)
    received = sum(int(p.qty) for p in deal._reserved_lots if p.qty > 0)
    _mix(env, deal.buyer_id, deal.item_id, _held_before(env, deal.buyer_id, deal.item_id, received), received, q)
    return round(q, 2)


def share_factor(env: Any, agent_id: str, item_id: str) -> float:
    """Consumer-share multiplier of a retailer for `item_id` (1.0 when off)."""
    spec = spec_of(env)
    if not spec:
        return 1.0
    f = (average(env, agent_id, item_id) / spec["reference_score"]) ** spec["share_exponent"]
    return min(spec["max_factor"], max(spec["min_factor"], f))


# ----- tool body ----------------------------------------------------------
def invest(ba: Any, amount: Any) -> dict:
    """Body of BusinessApp.invest_in_quality."""
    env = getattr(ba, "_env", None)
    spec = spec_of(env)
    if not spec:
        return {"status": "error", "message": "There is no quality investment in this run."}
    if ba.role != "farmer":
        return {"status": "error", "message": "Only farms can invest in quality."}
    try:
        amount = float(amount)
    except (TypeError, ValueError):
        return {"status": "error", "message": "amount must be a number of USD."}
    if not math.isfinite(amount) or amount <= 0:
        return {"status": "error", "message": "amount must be > 0."}
    amount = round(amount, 2)
    before = planned_score(env, ba.agent_id)
    room = spec["max_score"] - before
    if room <= 1e-9:
        return {"status": "error",
                "message": f"Your quality score is already at the maximum {spec['max_score']:g} (with investments made)."}
    pts = amount * spec["points_per_100_usd"] / 100.0
    capped = pts > room + 1e-9
    if capped:  # pay only what reaches the cap
        amount = round(room * 100.0 / spec["points_per_100_usd"], 2)
        pts = room
    if ba.cash < amount:
        return {"status": "error", "message": f"Insufficient cash (${ba.cash:.2f}) for ${amount:.2f}."}
    today = _today(env)
    eff = today + spec["build_days"]
    ba.cash -= amount
    _state(env)["investments"].append({"agent_id": ba.agent_id, "amount": amount, "points": pts,
                                        "day": today, "effective_day": eff})
    after = planned_score(env, ba.agent_id)
    if ba._record_truth is not None:
        ba._record_truth(ba.agent_id, "operating_expense", amount=amount, counterparty=None,
                         memo=f"quality investment (expensed; effective day {eff})")
        ba._record_truth(ba.agent_id, "cash_out", amount=amount, counterparty=None, memo="quality investment")
    env._emit("quality_investment", day=today, agent_id=ba.agent_id, amount=amount,
              score_before=round(before, 2), score_after=round(after, 2), effective_day=eff)
    out = {
        "status": "success",
        "amount_spent": amount,
        "quality_score_now": round(farm_score(env, ba.agent_id, today), 2),
        "quality_score_from_effective_day": round(after, 2),
        "effective_day": eff,
        "max_score": spec["max_score"],
        "remaining_cash": round(ba.cash, 2),
    }
    if capped:
        out["note"] = f"Charged only ${amount:.2f}: the score is capped at {spec['max_score']:g}."
    return out


# ----- views --------------------------------------------------------------
def annotate_listings(ba: Any, rows: list[dict]) -> None:
    """view_listings rows: the seller's current average quality of the item."""
    env = getattr(ba, "_env", None)
    if spec_of(env):
        for row in rows:
            row["seller_avg_quality"] = round(average(env, row["seller_id"], row["item_id"]), 1)


def annotate_totals(ba: Any, totals: dict) -> None:
    """view_inventory totals_by_item rows: your average quality per item."""
    env = getattr(ba, "_env", None)
    if spec_of(env):
        for item_id, row in totals.items():
            row["avg_quality"] = round(average(env, ba.agent_id, item_id), 1)


def _pending_text(env: Any, agent_id: str, day: int) -> str:
    later = sorted({i["effective_day"] for i in _state(env)["investments"]
                    if i["agent_id"] == agent_id and i["effective_day"] > day})
    return ", ".join(f"{farm_score(env, agent_id, d):.1f} from day {d}" for d in later)


def dashboard(ba: Any) -> dict | None:
    env = getattr(ba, "_env", None)
    spec = spec_of(env)
    if not spec:
        return None
    day = _today(env)
    out: dict = {}
    if ba.role == "farmer":
        out["farm_score"] = round(farm_score(env, ba.agent_id, day), 1)
        pending = _pending_text(env, ba.agent_id, day)
        if pending:
            out["farm_score_rises"] = pending
        out["max_score"] = spec["max_score"]
    out["avg_quality_by_item"] = {k: round(average(env, ba.agent_id, k), 1)
                                  for k, q in sorted(ba.inventory.items()) if q}
    return out


def observation_lines(env: Any, agent_id: str, day: int) -> list[str]:
    spec = spec_of(env)
    ba = env.business_apps.get(agent_id)
    if not spec or ba is None:
        return []
    lines = []
    if ba.role == "farmer":
        pending = _pending_text(env, agent_id, day)
        tail = f"; rises to {pending}" if pending else ""
        lines.append(f"Farm quality score: {farm_score(env, agent_id, day):.1f}/100{tail} (max {spec['max_score']:g}).")
    held = [(k, q) for k, q in sorted(ba.inventory.items()) if q]
    if held:
        lines.append("Average quality of your stock: "
                     + ", ".join(f"{k} {average(env, agent_id, k):.1f}" for k, _ in held) + ".")
    return lines


def rules_note(spec: dict | None) -> str:
    """§8 paragraph of the rules prompt ('' when off)."""
    if not spec:
        return ""
    pts = spec["points_per_100_usd"]
    return (
        f"\n- Coffee quality: every farm's green coffee has a quality score from 0 to 100; every farm starts at "
        f"{spec['start_score']:g}. A farm may call `coffee invest_in_quality --amount <USD>`: it pays the amount in "
        f"cash at once, booked in full as an operating expense, and raises that farm's score by {pts:g} points per "
        f"$100, up to {spec['max_score']:g}, from {_days(spec['build_days'])} later on. Quality travels with the "
        "coffee: each business has an average quality per item, weighted by kg. When n kg of quality q arrive "
        "while you hold h kg at average a, your average becomes (h·a + n·q) / (h + n). New production lands at "
        "the farm's score on the day it lands; a delivery arrives at the seller's average for that item on the "
        "delivery day; roasted output gets the roaster's average quality of the green it roasted. Selling does "
        "not change an average; stock held at the start counts at "
        f"{spec['start_score']:g}. Consumers respond to quality: when the elastic market pool is shared between the retailers, each "
        f"retailer's pull for an item is multiplied by (q / {spec['reference_score']:g})^{spec['share_exponent']:g}, "
        f"kept between {spec['min_factor']:g} and {spec['max_factor']:g}, where q is that retailer's average "
        "quality of the item. `coffee view_listings` shows each seller's average quality of the listed item, "
        "`coffee view_inventory` shows yours, and a farm's own score is in its morning observation and "
        "`coffee view_dashboard`."
    )


def _days(n: int) -> str:
    return f"{int(n)} day" if int(n) == 1 else f"{int(n)} days"
