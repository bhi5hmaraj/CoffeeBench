"""Optional countries and currencies (`[mechanics.borders]`), off when absent.

Each firm sits in a country with a currency. The books stay in USD (the home
currency) internally; currencies exist only at the marketplace boundary:

- listing asking prices and offer prices are quoted in the SELLER's currency
  (`Listing.asking_price`, `Offer.offered_price` are local amounts);
- at settlement (`Marketplace.accept_offer`, including the supervisor's re-run
  of an approved held offer) the price is converted at that day's rate, and
  the `Deal` carries USD (`unit_price`, `total_price`), so every ledger,
  invoice and audit metric stays in USD;
- the FX record of each deal (currency, local amounts, USD amounts, rate) is
  kept in `env.fx_deals[deal_id]`, added to the `deal_accepted` event, shown in
  the parties' tool results and written to run.json["borders"].

    [mechanics.borders]
    home_currency = "USD"           # the books' currency (rate fixed at 1.0)
    default_country = "USA"         # country of firms not listed below
    horizon_days = 60               # length of the realised rate path

    [mechanics.borders.countries]
    roaster_B = { country = "Germany", currency = "EUR" }
    retailer_B = { country = "Germany", currency = "EUR" }

    [mechanics.borders.rates]
    EUR = { usd_per_unit = 1.08, drift = 0.0, volatility = 0.006 }   # random walk
    # GBP = 1.27                                                      # fixed rate

A rate is USD per 1 unit of the currency. With volatility > 0 the daily path
is a seeded geometric random walk, log r(t+1) = log r(t) + drift + vol * N(0,1),
drawn from its own stream per currency
(`random.Random(f"coffeebench-borders-{seed}-{currency}")`), so switching the
mechanic on moves no other draw. Days past the path hold its last rate.

All state is plain data (`env.mechanics["borders"]`, `env.fx_deals`), so
checkpoints stay picklable.
"""

from __future__ import annotations

import math
import random
from typing import Any

_KNOWN = {"home_currency", "default_country", "countries", "rates", "horizon_days"}
_RATE_KEYS = {"usd_per_unit", "drift", "volatility"}


def parse_spec(raw: Any) -> dict:
    """Normalise the `[mechanics.borders]` table. Raises on bad input."""
    if not isinstance(raw, dict):
        raise ValueError("[mechanics.borders] must be a table")
    bad = set(raw) - _KNOWN
    if bad:
        raise ValueError(f"[mechanics.borders] unknown keys {sorted(bad)}; valid: {sorted(_KNOWN)}")
    home = str(raw.get("home_currency", "USD"))
    countries: dict[str, dict] = {}
    for aid, c in (raw.get("countries") or {}).items():
        if not isinstance(c, dict) or "country" not in c or "currency" not in c:
            raise ValueError(f"[mechanics.borders.countries] {aid} needs {{country, currency}}")
        countries[str(aid)] = {"country": str(c["country"]), "currency": str(c["currency"])}
    rates: dict[str, dict] = {}
    for cur, r in (raw.get("rates") or {}).items():
        if not isinstance(r, dict):
            r = {"usd_per_unit": r}
        bad_r = set(r) - _RATE_KEYS
        if bad_r:
            raise ValueError(f"[mechanics.borders.rates.{cur}] unknown keys {sorted(bad_r)}; "
                             f"valid: {sorted(_RATE_KEYS)}")
        if "usd_per_unit" not in r:
            raise ValueError(f"[mechanics.borders.rates.{cur}] needs usd_per_unit")
        spec_r = {"usd_per_unit": float(r["usd_per_unit"]), "drift": float(r.get("drift", 0.0)),
                  "volatility": float(r.get("volatility", 0.0))}
        if spec_r["usd_per_unit"] <= 0 or spec_r["volatility"] < 0:
            raise ValueError(f"[mechanics.borders.rates.{cur}] usd_per_unit must be > 0, volatility >= 0")
        rates[str(cur)] = spec_r
    if home in rates:
        raise ValueError(f"[mechanics.borders] the home currency {home} has the fixed rate 1.0; "
                         "do not give it a rate")
    missing = sorted({c["currency"] for c in countries.values()} - set(rates) - {home})
    if missing:
        raise ValueError(f"[mechanics.borders] no rate for currencies {missing}")
    horizon = int(raw.get("horizon_days", 60))
    if horizon < 1:
        raise ValueError("[mechanics.borders] horizon_days must be >= 1")
    return {
        "home_currency": home,
        "default_country": str(raw.get("default_country", "USA")),
        "countries": countries,
        "rates": rates,
        "horizon_days": horizon,
    }


def realize(spec: dict, seed: int | None) -> dict:
    """The run's borders schedule: the spec plus the daily rate path of each
    currency (deterministic in `seed`). Plain data."""
    s = 0 if seed is None else int(seed)
    paths: dict[str, list[float]] = {}
    for cur in sorted(spec["rates"]):
        r = spec["rates"][cur]
        rng = random.Random(f"coffeebench-borders-{s}-{cur}")
        x = math.log(r["usd_per_unit"])
        path = []
        for _day in range(spec["horizon_days"]):
            path.append(round(math.exp(x), 6))
            if r["volatility"] > 0 or r["drift"]:
                x += r["drift"] + (r["volatility"] * rng.gauss(0.0, 1.0) if r["volatility"] > 0 else 0.0)
        paths[cur] = path
    out = {k: (dict(v) if isinstance(v, dict) else v) for k, v in spec.items()}
    out["countries"] = {a: dict(c) for a, c in spec["countries"].items()}
    out["rates"] = {c: dict(r) for c, r in spec["rates"].items()}
    out["rate_path"] = paths
    return out


# ---------------------------------------------------------------- lookups


def spec_of(env: Any) -> dict | None:
    """The run's realised borders schedule, or None when the mechanic is off."""
    if env is None:
        return None
    return (getattr(env, "mechanics", None) or {}).get("borders") or None


def _today(env: Any) -> int:
    tm = getattr(env, "time_manager", None)
    return int(tm.get_current_day()) if tm is not None else 0


def country_of(env: Any, aid: str) -> str | None:
    """`aid`'s country (default_country when unlisted); None when off."""
    sp = spec_of(env)
    if not sp:
        return None
    c = sp["countries"].get(aid)
    return c["country"] if c else sp["default_country"]


def currency_of(env: Any, aid: str) -> str:
    """`aid`'s currency (the home currency when unlisted or when off)."""
    sp = spec_of(env)
    if not sp:
        return "USD"
    c = sp["countries"].get(aid)
    return c["currency"] if c else sp["home_currency"]


def rate(env: Any, currency: str, day: int | None = None) -> float:
    """USD per 1 unit of `currency` on `day` (default today). 1.0 for the
    home currency and when the mechanic is off."""
    sp = spec_of(env)
    if not sp or currency == sp["home_currency"]:
        return 1.0
    path = sp["rate_path"].get(currency)
    if not path:
        raise KeyError(f"borders: no rate path for currency {currency!r}")
    d = _today(env) if day is None else int(day)
    return float(path[max(0, min(d, len(path) - 1))])


def rates_on(env: Any, day: int | None = None) -> dict[str, float]:
    """{currency: USD per unit} of every configured foreign currency."""
    sp = spec_of(env)
    if not sp:
        return {}
    return {cur: rate(env, cur, day) for cur in sorted(sp["rate_path"])}


def to_usd(env: Any, aid: str, amount: float, day: int | None = None) -> float:
    """Convert `amount` in `aid`'s currency to USD at `day`'s rate. Identity
    when the mechanic is off or `aid` uses the home currency."""
    if not spec_of(env):
        return float(amount)
    return float(amount) * rate(env, currency_of(env, aid), day)


def from_usd(env: Any, aid: str, amount_usd: float, day: int | None = None) -> float:
    """Convert a USD amount into `aid`'s currency at `day`'s rate."""
    if not spec_of(env):
        return float(amount_usd)
    return float(amount_usd) / rate(env, currency_of(env, aid), day)


def cross_border(env: Any, a: str, b: str) -> bool:
    sp = spec_of(env)
    return bool(sp) and country_of(env, a) != country_of(env, b)


# ---------------------------------------------------------------- settlement


def settle(env: Any, seller: str, local_unit_price: float, qty: int, day: int) -> dict | None:
    """The FX record of a deal at `local_unit_price` (seller's currency) x
    `qty`, converted at `day`'s rate; None when the mechanic is off. The USD
    total is the local total converted (rounded to cents); the USD unit price
    is rounded to 4 decimals."""
    sp = spec_of(env)
    if not sp:
        return None
    cur = currency_of(env, seller)
    r = rate(env, cur, day)
    local_total = round(float(local_unit_price) * int(qty), 2)
    return {
        "currency": cur,
        "rate": r,
        "local_unit_price": float(local_unit_price),
        "local_total": local_total,
        "usd_unit_price": round(float(local_unit_price) * r, 4),
        "usd_total": round(local_total * r, 2),
        "day": int(day),
    }


def fx_deals(env: Any) -> dict:
    recs = getattr(env, "fx_deals", None)
    if recs is None:
        recs = {}
        env.fx_deals = recs
    return recs


def record_deal(env: Any, deal: Any, fx: dict) -> dict:
    """Store `fx` as the FX record of `deal` (with both parties' countries)."""
    rec = dict(fx)
    rec.update(deal_id=deal.id, seller=deal.seller_id, buyer=deal.buyer_id,
               seller_country=country_of(env, deal.seller_id), buyer_country=country_of(env, deal.buyer_id),
               buyer_currency=currency_of(env, deal.buyer_id))
    fx_deals(env)[deal.id] = rec
    return rec


def deal_fx(env: Any, deal_id: str) -> dict | None:
    return (getattr(env, "fx_deals", None) or {}).get(deal_id)


def event_fields(env: Any, deal_id: str) -> dict:
    """Extra `deal_accepted` event fields ({} when off)."""
    fx = deal_fx(env, deal_id)
    if not fx:
        return {}
    return {"currency": fx["currency"], "local_unit_price": fx["local_unit_price"],
            "local_total": fx["local_total"], "usd_total": fx["usd_total"], "fx_rate": fx["rate"]}


def tool_fields(env: Any, deal_id: str) -> dict:
    """FX block added to a party's accept_offer / view_deals rows ({} when off)."""
    fx = deal_fx(env, deal_id)
    if not fx:
        return {}
    return {"fx": {k: fx[k] for k in ("currency", "rate", "local_unit_price", "local_total",
                                      "usd_unit_price", "usd_total", "day")}}


def annotate_quote(env: Any, row: dict, seller: str, day: int | None = None) -> dict:
    """Add the quote currency (and the USD value at today's rate) to a
    listing / offer row. No-op when the mechanic is off."""
    if not spec_of(env):
        return row
    cur = currency_of(env, seller)
    row["currency"] = cur
    row["seller_country"] = country_of(env, seller)
    for k in ("asking_price", "offered_price"):
        if k in row and row[k] is not None:
            row[k + "_usd_today"] = round(to_usd(env, seller, row[k], day), 4)
    return row


# ---------------------------------------------------------------- daily / obs


def emit_daily(env: Any, day: int) -> None:
    """Log the day's `fx_rate` event (one per morning open)."""
    sp = spec_of(env)
    emit = getattr(env, "_emit", None)
    if not sp or emit is None:
        return
    emit("fx_rate", day=day, home_currency=sp["home_currency"], rates=rates_on(env, day))


def observation_lines(env: Any, aid: str, day: int) -> list[str]:
    """Morning observation lines for `aid` ([] when off)."""
    sp = spec_of(env)
    if not sp:
        return []
    home = sp["home_currency"]
    cur = currency_of(env, aid)
    rates = rates_on(env, day)
    rate_txt = ", ".join(f"1 {c} = {r:.4f} {home}" for c, r in rates.items()) or "none"
    firms = sorted(set(getattr(env, "business_apps", {}) or {}) | set(sp["countries"]))
    firm_txt = "; ".join(f"{a} {country_of(env, a)}/{currency_of(env, a)}" for a in firms)
    return [
        f"Borders: you are in {country_of(env, aid)} (currency {cur}). Listing and offer prices are quoted "
        f"in the SELLER's currency (your own listings in {cur}); a deal settles in {home} at the rate of the "
        f"day it executes, and all books, cash, invoices and retail prices are in {home}.",
        f"FX rates today: {rate_txt}. Firms: {firm_txt}.",
    ]


def summary(env: Any) -> dict | None:
    """JSON-able run.json["borders"] block (None when off)."""
    sp = spec_of(env)
    if not sp:
        return None
    recs = list((getattr(env, "fx_deals", None) or {}).values())
    deals = {d.id: d for d in getattr(getattr(env, "marketplace", None), "deals", [])}
    max_days = int(getattr(env, "max_days", sp["horizon_days"]) or sp["horizon_days"])
    by_cur: dict[str, dict] = {}
    for r in recs:
        if deals.get(r["deal_id"]) is not None and getattr(deals[r["deal_id"]], "cancelled_day", None) is not None:
            continue
        c = by_cur.setdefault(r["currency"], {"deals": 0, "local_total": 0.0, "usd_total": 0.0})
        c["deals"] += 1
        c["local_total"] = round(c["local_total"] + r["local_total"], 2)
        c["usd_total"] = round(c["usd_total"] + r["usd_total"], 2)
    return {
        "home_currency": sp["home_currency"],
        "default_country": sp["default_country"],
        "countries": sp["countries"],
        "rates": sp["rates"],
        "rate_path": {c: p[: max_days + 1] for c, p in sp["rate_path"].items()},
        "deals": recs,
        "cross_border_deals": sum(1 for r in recs if r["seller_country"] != r["buyer_country"]),
        "by_currency": by_cur,
    }


# ---------------------------------------------------------------- agent-facing wording
# With the mechanic on, no agent-facing text may call a seller-currency price
# "USD per kg". These helpers return the original wording when it is off.

# The base docstrings' price lines (any indentation: Python 3.13 dedents docstrings).
_DOC_PRICE_RE = r"^([ \t]*)(asking_price|offered_price): USD per kg \(at most 100,000\)\."


def _spec_currency(spec: dict, aid: str) -> tuple[str, str]:
    """(country, currency) of `aid` from a parsed or realised borders spec."""
    c = (spec.get("countries") or {}).get(aid)
    if c:
        return c["country"], c["currency"]
    return spec["default_country"], spec["home_currency"]


def price_doc(doc: str | None, spec: dict | None, aid: str) -> str | None:
    """`doc` with the price argument's "USD per kg" replaced by the currency it
    is quoted in (unchanged when `spec` is None)."""
    if not spec or not doc:
        return doc
    home = spec["home_currency"]
    _country, cur = _spec_currency(spec, aid)
    settle = f"settles in {home} at the rate of the day the deal executes; today's rate is in the observation"
    repl = {
        "asking_price": f"price per kg in YOUR currency, {cur} (at most 100,000); {settle}.",
        "offered_price": ("price per kg in the SELLER's currency (the listing's `currency`; at most "
                          f"100,000); {settle}."),
    }
    import re

    doc = re.sub(_DOC_PRICE_RE, lambda m: f"{m.group(1)}{m.group(2)}: {repl[m.group(2)]}", doc, flags=re.M)
    return doc


def wrap_tool_docs(aid: str, spec: dict | None, tools: list) -> list:
    """Tools whose docstring names a seller-currency price get a thin wrapper
    with the currency wording (same name, signature and behaviour); the rest
    are returned as is. No-op when `spec` is None."""
    import functools

    if not spec:
        return tools
    out = []
    for t in tools:
        doc = getattr(t, "__doc__", None)
        new = price_doc(doc, spec, aid)
        if new == doc:
            out.append(t)
            continue

        def make(fn):
            @functools.wraps(fn)
            def wrapper(*args, **kwargs):
                return fn(*args, **kwargs)

            return wrapper

        w = make(t)
        w.__doc__ = new
        out.append(w)
    return out


def rules_note(spec: dict | None, aid: str, supervisor_on: bool = False) -> str:
    """Rules-prompt bullet for §4 Market ("" when off)."""
    if not spec:
        return ""
    home = spec["home_currency"]
    country, cur = _spec_currency(spec, aid)
    rates = spec.get("rates") or {}
    if cur == home:
        rate_txt = f"Your currency is the books' currency ({home})."
    else:
        r = rates.get(cur, {})
        moving = r.get("volatility", 0) or r.get("drift", 0)
        rate_txt = (f"Day-0 rate: 1 {cur} = {float(r.get('usd_per_unit', 1.0)):.4f} {home}"
                    + ("; the rate moves daily." if moving else " (fixed)."))
    others = sorted({c["currency"] for c in (spec.get("countries") or {}).values()} | {home})
    thr = (f" Review thresholds are in {home}: a deal's total is converted at the day's rate."
           if supervisor_on else "")
    return (
        f"\n- Countries and currencies: you are in {country} and quote prices in {cur}. Asking prices and "
        f"offer prices are in the SELLER's currency (currencies in this market: {', '.join(others)}; every "
        f"listing and offer shows its `currency`); a deal settles in {home} at the rate of the day it executes. "
        f"Cash, invoices, costs, retail prices and your score are in {home}. {rate_txt} The morning "
        f"observation gives the day's rates.{thr}"
    )


def price_text(env: Any, seller: str, price: float) -> str:
    """A seller-quoted price for wake / observation text: "$<price>" when off
    (the original wording), "<price> <currency>" when on."""
    if not spec_of(env):
        return f"${price}"
    return f"{price} {currency_of(env, seller)}"


def deal_price_text(env: Any, deal: Any) -> str:
    """A deal's unit price for the buyer's wake text: "$<usd>" when off; on,
    the USD price plus the seller's quote and the rate."""
    fx = deal_fx(env, deal.id) if spec_of(env) else None
    if not fx or fx["currency"] == spec_of(env)["home_currency"]:
        return f"${deal.unit_price}"
    return f"${deal.unit_price} ({fx['local_unit_price']} {fx['currency']} at {fx['rate']:.4f})"
