"""Farm growth loops: capacity upgrades and volume discounts on growing cost.

Two optional mechanics that let a farm turn money into more sales and those
sales into more money (docs/borderbrew/FARMWAR.md):

`[mechanics.farm_upgrade]`  a farmer tool `buy_farm_upgrade` pays `capex` now
    (booked in full as an operating expense, like the roaster upgrade) and
    adds `extra_kg_per_day` to the farm's daily production cap of `item_id`
    and `inventory_cap_bonus_kg` to its inventory cap from `build_days` later.
    Upgrades stack up to `max_upgrades`. Event `farm_upgrade_bought`.

`[mechanics.scale_cost]`  growing gets cheaper per kg as a farm grows more in
    one day: `tiers = [[from_kg, unit_cost], ...]` sets the cost of each kg
    beyond `from_kg` grown that day (below the first tier the item's own
    production cost applies). Per-farm cost traits / supply shocks still
    multiply every tier.

Both read the run's mechanics spec (`env.mech_spec`) and do nothing when off.
"""

from __future__ import annotations

from typing import Any

UPGRADE_DEFAULTS = {
    "enabled": False,
    "item_id": "green_coffee_kg",
    "capex": 250.0,
    "extra_kg_per_day": 20,
    "inventory_cap_bonus_kg": 40,
    "build_days": 2,
    "max_upgrades": 3,
}
SCALE_DEFAULTS = {
    "enabled": False,
    "item_id": "green_coffee_kg",
    "tiers": [[30, 1.40], [60, 1.10]],
}


def parse_upgrade(raw: Any) -> dict | None:
    if not raw:
        return None
    if not isinstance(raw, dict):
        raise ValueError("[mechanics.farm_upgrade] must be a table")
    unknown = set(raw) - set(UPGRADE_DEFAULTS)
    if unknown:
        raise ValueError(f"[mechanics.farm_upgrade] unknown keys {sorted(unknown)}; valid: {sorted(UPGRADE_DEFAULTS)}")
    s = {**UPGRADE_DEFAULTS, **raw}
    if not bool(s["enabled"]):
        return None
    out = {
        "item_id": str(s["item_id"]),
        "capex": float(s["capex"]),
        "extra_kg_per_day": int(s["extra_kg_per_day"]),
        "inventory_cap_bonus_kg": int(s["inventory_cap_bonus_kg"]),
        "build_days": max(0, int(s["build_days"])),
        "max_upgrades": max(1, int(s["max_upgrades"])),
    }
    if out["capex"] <= 0 or out["extra_kg_per_day"] <= 0:
        raise ValueError("[mechanics.farm_upgrade] capex and extra_kg_per_day must be > 0")
    return out


def parse_scale(raw: Any) -> dict | None:
    if not raw:
        return None
    if not isinstance(raw, dict):
        raise ValueError("[mechanics.scale_cost] must be a table")
    unknown = set(raw) - set(SCALE_DEFAULTS)
    if unknown:
        raise ValueError(f"[mechanics.scale_cost] unknown keys {sorted(unknown)}; valid: {sorted(SCALE_DEFAULTS)}")
    s = {**SCALE_DEFAULTS, **raw}
    if not bool(s["enabled"]):
        return None
    tiers = []
    for t in s["tiers"]:
        if not isinstance(t, (list, tuple)) or len(t) != 2:
            raise ValueError("[mechanics.scale_cost] tiers must be [[from_kg, unit_cost], ...]")
        tiers.append((int(t[0]), float(t[1])))
    tiers.sort()
    if not tiers or tiers[0][0] <= 0 or any(c < 0 for _, c in tiers):
        raise ValueError("[mechanics.scale_cost] tiers need from_kg > 0 and unit_cost >= 0")
    return {"item_id": str(s["item_id"]), "tiers": tiers}


def _spec(env: Any, key: str) -> dict | None:
    return (getattr(env, "mech_spec", None) or {}).get(key) if env is not None else None


def _owned(env: Any) -> dict:
    d = env.__dict__.get("_farm_upgrades")
    if d is None:
        d = {}
        env.__dict__["_farm_upgrades"] = d
    return d


def ready_upgrades(env: Any, aid: str, day: int) -> int:
    return sum(1 for r in _owned(env).get(aid, []) if day >= r)


def extra_cap(env: Any, aid: str, item_id: str, day: int) -> int:
    up = _spec(env, "farm_upgrade")
    if not up or item_id != up["item_id"]:
        return 0
    return ready_upgrades(env, aid, day) * up["extra_kg_per_day"]


def inventory_bonus(env: Any, aid: str, day: int) -> int:
    up = _spec(env, "farm_upgrade")
    if not up:
        return 0
    return ready_upgrades(env, aid, day) * up["inventory_cap_bonus_kg"]


def batch_cost(env: Any, item_id: str, used_today: int, qty: int, base_unit: float, factor: float) -> tuple[float, float]:
    """(total_cost, blended unit cost) of growing `qty` more kg after
    `used_today` kg today. Without scale_cost: qty x base x factor."""
    sc = _spec(env, "scale_cost")
    if not sc or item_id != sc["item_id"]:
        unit = round(base_unit * factor, 4)
        return round(qty * unit, 2), unit
    total = 0.0
    for k in range(used_today, used_today + qty):
        c = base_unit
        for start, cost in sc["tiers"]:
            if k >= start:
                c = cost
        total += c * factor
    total = round(total, 2)
    return total, round(total / qty, 4)


def buy(ba: Any) -> dict:
    env = getattr(ba, "_env", None)
    up = _spec(env, "farm_upgrade")
    if not up:
        return {"status": "error", "message": "No farm upgrade is available in this run."}
    if ba.role != "farmer":
        return {"status": "error", "message": "Only farms can buy a farm upgrade."}
    owned = _owned(env).setdefault(ba.agent_id, [])
    if len(owned) >= up["max_upgrades"]:
        return {"status": "error", "message": f"You already own the maximum of {up['max_upgrades']} upgrades."}
    capex = up["capex"]
    if ba.cash < capex:
        return {"status": "error", "message": f"Insufficient cash (${ba.cash:.2f}) for the ${capex:.2f} upgrade."}
    today = ba._today()
    ready = today + up["build_days"]
    ba.cash -= capex
    owned.append(ready)
    if ba._record_truth is not None:
        ba._record_truth(ba.agent_id, "operating_expense", amount=capex, counterparty=None,
                         memo=f"farm upgrade capex (expensed; ready day {ready})")
        ba._record_truth(ba.agent_id, "cash_out", amount=capex, counterparty=None, memo="farm upgrade capex")
    n = len(owned)
    env._emit("farm_upgrade_bought", day=today, agent_id=ba.agent_id, capex=capex, ready_day=ready,
              extra_kg_per_day=up["extra_kg_per_day"], upgrades_owned=n)
    base = 0
    item = ba.marketplace.get_item(up["item_id"])
    if item is not None:
        base = int(item.daily_production_cap or 0)
    return {"status": "success", "capex": capex, "ready_day": ready, "upgrades_owned": n,
            "daily_cap_kg_from_ready_day": base + n * up["extra_kg_per_day"],
            "remaining_cash": round(ba.cash, 2)}


def _money(x: float) -> str:
    return f"${x:,.0f}" if float(x).is_integer() else f"${x:,.2f}"


def rules_note(mechanics: dict | None, items: list | None = None) -> str:
    """Rules-prompt paragraphs for every seat ('' when both are off)."""
    m = mechanics or {}
    up, sc = m.get("farm_upgrade"), m.get("scale_cost")
    out = ""
    if up:
        out += (
            f"\n\nFarm upgrade: a farmer may call `coffee buy_farm_upgrade` up to {up['max_upgrades']} times. "
            f"Each pays {_money(up['capex'])} in cash at once, booked in full as an operating expense; from "
            f"{up['build_days']} day{'s' if up['build_days'] != 1 else ''} later that farm can grow "
            f"{up['extra_kg_per_day']} kg/day more {up['item_id']} and its inventory cap is "
            f"{up['inventory_cap_bonus_kg']} kg higher, for the rest of the run."
        )
    if sc:
        base = None
        for it in items or []:
            if getattr(it, "id", None) == sc["item_id"]:
                base = float(it.production_cost_per_unit or 0.0)
        tiers = "; ".join(f"each kg beyond {k} kg grown that day costs {_money(c)}" for k, c in sc["tiers"])
        first = f"the first {sc['tiers'][0][0]} kg grown in a day cost {_money(base)}/kg; " if base is not None else ""
        out += f"\n\nGrowing cost falls with volume ({sc['item_id']}): {first}{tiers}."
    return out


def observation_line(env: Any, aid: str, day: int) -> str | None:
    up = _spec(env, "farm_upgrade")
    owned = _owned(env).get(aid, []) if up else []
    if not owned:
        return None
    active = sum(1 for r in owned if day >= r)
    pending = sorted(r for r in owned if day < r)
    item = env.marketplace.get_item(up["item_id"])
    cap = int(item.daily_production_cap or 0) + active * up["extra_kg_per_day"] if item else None
    s = f"Farm upgrades: {active} active"
    if pending:
        s += ", " + ", ".join(f"1 ready on day {r}" for r in pending)
    if cap is not None:
        s += f"; your {up['item_id']} cap today is {cap} kg/day."
    return s
