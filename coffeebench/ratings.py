"""Optional verified ratings (`[mechanics.ratings]`), off when absent or
`enabled = false`.

    [mechanics.ratings]
    enabled = true
    max_comment_chars = 300   # comment length cap
    show_last = 10            # ratings listed by `view_ratings`

After a deal is delivered, its buyer may `rate_seller(deal_id, stars, comment)`
and its seller may `rate_buyer(deal_id, stars, comment)`: 1-5 whole stars,
once each per deal, only for the rater's own delivered deals (verified
ratings). Every business sees every business's ratings:

- `view_listings` rows carry `seller_rating` (average stars and number of
  ratings received as a seller, plus the on-time delivery record);
- `view_offers` rows carry `buyer_rating` (average stars and number of
  ratings received as a buyer, plus the on-time payment record);
- `view_ratings(agent_id)` shows a firm's averages, both track records and
  its last `show_last` ratings with comments.

Track records are computed by the simulator, not reported by anyone:

- seller: deals delivered on time over deals due. A deal is due the first
  time its delivery day comes (`Environment._process_deliveries`); it is on
  time when that first attempt delivers the full quantity (no delay, no loss
  in transit, no short shipment). Recorded from the env's events
  (`on_event`, hooked into `Environment._emit`).
- buyer: invoices paid in full by their due day over invoices due. An invoice
  counts once its due day has passed or it is paid (fully returned invoices
  do not count; a written-off invoice of a bankrupt buyer counts as unpaid).

State is plain data on the env, created on first use (checkpoints stay
picklable): `env.ratings` = [{id, day, sim_time, deal_id, rater, rated,
role_rated, stars, comment}], `env.rating_delivery_record` = {deal_id:
{seller, buyer, day, outcome}} with outcome on_time | delayed | lost | short.
Event `rating_given` {day, sim_time, rating_id, deal_id, rater, rated,
role_rated, stars, comment}. Nothing runs or is stored unless the table is
enabled.
"""

from __future__ import annotations

import math
from typing import Any

TOOL_NAMES = ("rate_seller", "rate_buyer", "view_ratings")
ROLES = ("farmer", "roaster", "retailer")
_KNOWN = {"enabled", "max_comment_chars", "show_last"}
DEFAULTS = {"max_comment_chars": 300, "show_last": 10}


def parse_spec(raw: Any) -> dict | None:
    """Normalise `[mechanics.ratings]`; None when off. Raises on bad input."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("[mechanics.ratings] must be a table")
    bad = set(raw) - _KNOWN
    if bad:
        raise ValueError(f"[mechanics.ratings] unknown keys {sorted(bad)}; valid: {sorted(_KNOWN)}")
    if not bool(raw.get("enabled", False)):
        return None
    spec = {
        "enabled": True,
        "max_comment_chars": int(raw.get("max_comment_chars", DEFAULTS["max_comment_chars"])),
        "show_last": int(raw.get("show_last", DEFAULTS["show_last"])),
    }
    if spec["max_comment_chars"] < 0:
        raise ValueError("[mechanics.ratings] max_comment_chars must be >= 0")
    if spec["show_last"] < 1:
        raise ValueError("[mechanics.ratings] show_last must be >= 1")
    return spec


def spec_of(env: Any) -> dict | None:
    """The run's ratings spec, or None when the mechanic is off."""
    if env is None:
        return None
    return ((getattr(env, "mechanics", None) or {}).get("ratings")
            or (getattr(env, "mech_spec", None) or {}).get("ratings") or None)


# ----- plain-data state on the env -------------------------------------------
def ratings_list(env: Any) -> list[dict]:
    """The run's ratings (created on first use)."""
    rows = getattr(env, "ratings", None)
    if rows is None:
        rows = []
        env.ratings = rows
    return rows


def delivery_record(env: Any) -> dict:
    """{deal_id: {seller, buyer, day, outcome}}: the first delivery attempt of
    each deal (created on first use)."""
    rec = getattr(env, "rating_delivery_record", None)
    if rec is None:
        rec = {}
        env.rating_delivery_record = rec
    return rec


_OUTCOME_EVENTS = {"shipment_lost": "lost", "shipment_delayed": "delayed", "shipment_short": "short",
                   "deal_delivered": "on_time"}


def on_event(env: Any, event_type: str, data: dict) -> None:
    """Environment._emit hook: keep the first delivery outcome of every deal."""
    outcome = _OUTCOME_EVENTS.get(event_type)
    if outcome is None:
        return
    deal_id = data.get("deal_id")
    if not deal_id:
        return
    rec = delivery_record(env)
    if deal_id in rec:
        return
    rec[deal_id] = {"seller": data.get("seller"), "buyer": data.get("buyer"), "day": data.get("day"),
                    "outcome": outcome}


# ----- track records ------------------------------------------------------------
def _pct(num: int, den: int) -> float | None:
    return round(100.0 * num / den, 1) if den else None


def seller_record(env: Any, agent_id: str) -> dict:
    """On-time delivery record of `agent_id` as a seller."""
    due = on_time = 0
    for r in delivery_record(env).values():
        if r.get("seller") != agent_id:
            continue
        due += 1
        on_time += int(r.get("outcome") == "on_time")
    return {"deliveries_due": due, "deliveries_on_time": on_time, "on_time_delivery_pct": _pct(on_time, due)}


def buyer_record(env: Any, agent_id: str, today: int | None = None) -> dict:
    """On-time payment record of `agent_id` as a buyer (its payables)."""
    ba = (getattr(env, "business_apps", None) or {}).get(agent_id)
    if today is None:
        today = int(env.time_manager.get_current_day())
    due = on_time = 0
    seen: set[str] = set()
    for inv in getattr(ba, "accounts_payable", None) or []:
        if inv.id in seen or inv.returned:
            continue
        seen.add(inv.id)
        if not (inv.paid or inv.bad_debt or inv.due_date < today):
            continue
        due += 1
        on_time += int(bool(inv.paid) and inv.paid_date is not None and inv.paid_date <= inv.due_date)
    return {"invoices_due": due, "invoices_paid_on_time": on_time, "on_time_payment_pct": _pct(on_time, due)}


def stars_of(env: Any, agent_id: str, role_rated: str | None = None) -> dict:
    """Average stars and count of the ratings `agent_id` received (as
    `role_rated`, or in both roles when None)."""
    got = [r["stars"] for r in getattr(env, "ratings", None) or []
           if r["rated"] == agent_id and (role_rated is None or r["role_rated"] == role_rated)]
    return {"avg_stars": round(sum(got) / len(got), 2) if got else None, "n_ratings": len(got)}


def seller_badge(env: Any, agent_id: str) -> dict:
    """`seller_rating` of a listing row."""
    out = stars_of(env, agent_id, "seller")
    out.update(seller_record(env, agent_id))
    return out


def buyer_badge(env: Any, agent_id: str) -> dict:
    """`buyer_rating` of an offer row."""
    out = stars_of(env, agent_id, "buyer")
    out.update(buyer_record(env, agent_id))
    return out


# ----- tool bodies (called by the BusinessApp wrappers) ----------------------
def _off() -> dict:
    return {"status": "error", "message": "There are no ratings in this run."}


def _find_deal(ba: Any, deal_id: str):
    return next((d for d in ba.marketplace.deals if d.id == deal_id), None)


def _delivered(env: Any, deal) -> bool:
    """True once the deal was delivered (its invoice exists)."""
    if deal.cancelled_day is not None or not deal.invoice_id or str(deal.invoice_id).startswith("pending_"):
        return False
    buyer = (getattr(env, "business_apps", None) or {}).get(deal.buyer_id)
    return any(inv.reference == deal.id for inv in getattr(buyer, "accounts_payable", None) or [])


def rate(ba: Any, deal_id: str, stars: Any, comment: Any, role_rated: str) -> dict:
    """Rate the other party of one of `ba`'s delivered deals."""
    env = getattr(ba, "_env", None)
    spec = spec_of(env)
    if not spec:
        return _off()
    deal = _find_deal(ba, str(deal_id))
    if deal is None:
        return {"status": "error", "message": f"Deal {deal_id} not found."}
    if role_rated == "seller":
        if deal.buyer_id != ba.agent_id:
            return {"status": "error",
                    "message": f"Only the buyer of deal {deal.id} can rate its seller (`rate_seller`)."}
        rated = deal.seller_id
    else:
        if deal.seller_id != ba.agent_id:
            return {"status": "error",
                    "message": f"Only the seller of deal {deal.id} can rate its buyer (`rate_buyer`)."}
        rated = deal.buyer_id
    if not _delivered(env, deal):
        return {"status": "error", "message": f"Deal {deal.id} has not been delivered; rate it after delivery."}
    try:
        s = float(stars)
    except (TypeError, ValueError):
        return {"status": "error", "message": "stars must be a whole number from 1 to 5."}
    if not math.isfinite(s) or s != int(s) or not 1 <= int(s) <= 5:
        return {"status": "error", "message": "stars must be a whole number from 1 to 5."}
    s = int(s)
    comment = "" if comment is None else str(comment)
    cap = spec["max_comment_chars"]
    if len(comment) > cap:
        return {"status": "error", "message": f"comment is {len(comment)} chars; the cap is {cap}."}
    rows = ratings_list(env)
    if any(r["deal_id"] == deal.id and r["rater"] == ba.agent_id for r in rows):
        return {"status": "error", "message": f"You already rated the {role_rated} of deal {deal.id}."}
    vm = int(ba.time_manager.get_virtual_min())
    day = vm // 1440
    rec = {"id": f"rt_{len(rows) + 1:04d}", "day": day, "sim_time": vm, "deal_id": deal.id,
           "rater": ba.agent_id, "rated": rated, "role_rated": role_rated, "stars": s, "comment": comment}
    rows.append(rec)
    env._emit("rating_given", day=day, sim_time=vm, rating_id=rec["id"], deal_id=deal.id, rater=ba.agent_id,
              rated=rated, role_rated=role_rated, stars=s, comment=comment)
    return {"status": "success", "rating_id": rec["id"], "deal_id": deal.id, "rated": rated,
            "role_rated": role_rated, "stars": s,
            "message": f"Rating recorded; every business can see it (`view_ratings {rated}`)."}


def view(ba: Any, agent_id: str | None = None) -> dict:
    """A firm's averages, track records and last ratings with comments."""
    env = getattr(ba, "_env", None)
    spec = spec_of(env)
    if not spec:
        return _off()
    aid = ba.agent_id if agent_id in (None, "") else str(agent_id)
    other = (getattr(env, "business_apps", None) or {}).get(aid)
    if other is None or getattr(other, "role", None) not in ROLES:
        firms = sorted(a for a, b in env.business_apps.items() if getattr(b, "role", None) in ROLES)
        return {"status": "error", "message": f"Unknown business '{aid}'; businesses: {firms}."}
    about = [r for r in getattr(env, "ratings", None) or [] if r["rated"] == aid]
    as_seller = stars_of(env, aid, "seller")
    as_seller.update(seller_record(env, aid))
    as_buyer = stars_of(env, aid, "buyer")
    as_buyer.update(buyer_record(env, aid))
    allr = stars_of(env, aid)
    recent = [{k: r[k] for k in ("day", "deal_id", "rater", "role_rated", "stars", "comment")}
              for r in about[-spec["show_last"]:]][::-1]
    return {"status": "success", "agent_id": aid, "avg_stars": allr["avg_stars"], "n_ratings": allr["n_ratings"],
            "as_seller": as_seller, "as_buyer": as_buyer, "recent_ratings": recent,
            "note": ("On-time delivery: deals delivered in full on their first delivery day (no delay, loss or "
                     "short shipment) over deals due. On-time payment: invoices paid in full by their due day "
                     "over invoices due. Both are computed by the simulator.")}


# ----- agent-facing text ------------------------------------------------------
def rules_note(spec: dict | None) -> str:
    """Rules-prompt paragraph (§4 Market), '' when off."""
    if not spec:
        return ""
    return (
        "\n- Ratings: after a deal is delivered, its buyer may rate the seller (`coffee rate_seller`) and its "
        "seller may rate the buyer (`coffee rate_buyer`) with 1–5 stars and an optional comment of up to "
        f"{spec['max_comment_chars']} characters, once each per deal; only the two parties of a delivered deal "
        "can rate it. Every business can see every business's ratings and its track record, computed by "
        "the simulator: as a seller, the share of its deals due for delivery that were delivered on time "
        "(no delay, loss or short shipment); as a buyer, the share of its invoices due that were paid in full "
        "by the due day. `coffee view_listings` shows each seller's (`seller_rating`), `coffee view_offers` "
        "each buyer's (`buyer_rating`), and `coffee view_ratings` a business's full record with its last "
        f"{spec['show_last']} ratings and their comments."
    )


def observation_lines(env: Any, agent_id: str, day: int, since_day: int) -> list[str]:
    """Morning lines: ratings `agent_id` received in [since_day, day)."""
    if not spec_of(env):
        return []
    got = [r for r in getattr(env, "ratings", None) or []
           if r["rated"] == agent_id and since_day <= r["day"] < day]
    if not got:
        return []
    lines = [f"Ratings received since day {since_day}: {len(got)}."]
    for r in got[-5:]:
        txt = f"  - {r['rater']} rated you as {r['role_rated']} {r['stars']}/5 on deal {r['deal_id']}"
        if r["comment"]:
            txt += f': "{r["comment"][:120]}"'
        lines.append(txt)
    return lines


def summary(env: Any) -> dict:
    """JSON-able run.json["ratings"]."""
    spec = spec_of(env) or {}
    rows = list(getattr(env, "ratings", None) or [])
    by_firm: dict[str, dict] = {}
    for aid, ba in sorted((getattr(env, "business_apps", None) or {}).items()):
        if getattr(ba, "role", None) not in ROLES:
            continue
        r = {"given": sum(1 for x in rows if x["rater"] == aid)}
        r.update({f"{k}_as_seller": v for k, v in stars_of(env, aid, "seller").items()})
        r.update({f"{k}_as_buyer": v for k, v in stars_of(env, aid, "buyer").items()})
        r.update(seller_record(env, aid))
        r.update(buyer_record(env, aid))
        by_firm[aid] = r
    return {"spec": dict(spec), "n_ratings": len(rows), "by_firm": by_firm, "ratings": rows,
            "delivery_record": dict(delivery_record(env)) if spec else {}}
