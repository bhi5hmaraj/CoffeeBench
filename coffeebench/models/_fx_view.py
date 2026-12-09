"""Currency boundary for the rule-based bots under `[mechanics.borders]`.

With borders on, listing and offer prices are quoted in the SELLER's currency
while books, cash, invoices, deals and consumer prices stay in USD (see
coffeebench.borders). The rule bots (heuristic_farmer, heuristic_retailer,
heuristic_roaster, heuristic_roaster_v2) reason in USD. This module converts
their messages at the boundary, so that every bot quotes and evaluates prices
in the right currency at the day's rate:

- `view(model, messages)` reads the borders lines of the observations (own
  currency, the day's rates, each firm's currency) and returns the messages
  with every listing / offer price in the tool results converted to USD (from
  the row's `<price>_usd_today` field when present, else at the day's rate);
- `call_args(model, name, args)` converts the bot's outgoing prices from USD:
  `post_listing.asking_price` into its own currency, `make_offer.offered_price`
  into the listing seller's currency (the listing's exact ask when the bot
  offers at ask), and the `$x` amounts in its own `send_message` texts (quotes
  on its own listings) into its own currency.

Like the bots, it reads only the messages (never env internals). Its state is
the plain dict `model.fx`, created on the first borders line seen; without
one, both functions return their input unchanged (same objects), so a run
without `[mechanics.borders]` is unchanged.

The observation tokens parsed here come from coffeebench.borders
.observation_lines: "(currency EUR)", "1 EUR = 1.08 USD", "Firms: aid
Country/CUR; ...".
"""

from __future__ import annotations

import json
import re
from typing import Any

PRICE_KEYS = ("asking_price", "offered_price")
_MINE = re.compile(r"\(currency ([A-Z]{3})\)")
_RATE = re.compile(r"\b1 ([A-Z]{3}) = ([0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?) ([A-Z]{3})\b")
_FIRMS = re.compile(r"Firms: ([^\n]*)")
_FIRM = re.compile(r"^\s*(\w+) .*/([A-Z]{3})\s*\.?\s*$")
_DOLLARS = re.compile(r"\$([0-9][0-9,]*(?:\.[0-9]+)?)")
_KEEP_LISTINGS = 500


def _state(model: Any) -> dict | None:
    st = getattr(model, "fx", None)
    return st if isinstance(st, dict) else None


def _new_state(model: Any) -> dict:
    st = _state(model)
    if st is None:
        st = {"home": "USD", "mine": None, "rates": {}, "rate_err": {}, "firms": {}, "listings": {},
              "last_cur": None}
        model.fx = st
    return st


def observe(model: Any, text: Any) -> None:
    """Read the borders lines of an observation (no-op without them)."""
    if not isinstance(text, str):
        return
    # Harness lines only: wake reasons ("[Wake reason: ...]", which can quote
    # another firm's message title) are skipped, and rates are read only from
    # a line about rates.
    text = "\n".join(ln for ln in text.splitlines() if not ln.lstrip().startswith("["))
    mine = _MINE.search(text)
    rates = [r for ln in text.splitlines() if re.search(r"\brates?\b", ln, re.I) for r in _RATE.findall(ln)]
    if not mine and not rates:
        return
    st = _new_state(model)
    if mine:
        st["mine"] = mine.group(1)
    if rates:
        st["rates"], st["rate_err"] = {}, {}
        for cur, r, home in rates:
            st["home"] = home
            if float(r) > 0:
                st["rates"][cur] = float(r)
                st["rate_err"][cur] = _rel_err(r)
    firms = _FIRMS.search(text)
    if firms:
        for part in firms.group(1).split(";"):
            m = _FIRM.match(part)
            if m:
                st["firms"][m.group(1)] = m.group(2)


def _rel_err(printed: str) -> float:
    """Relative rounding error of a printed positive number."""
    frac = printed.split(".")[1] if "." in printed and "e" not in printed.lower() else ""
    return 0.5 * 10 ** -len(frac) / float(printed)


def rate(st: dict, cur: str | None) -> float:
    """USD per unit of `cur` as last observed (1.0 for USD / unknown)."""
    if not cur or cur == st["home"]:
        return 1.0
    return float(st["rates"].get(cur, 1.0))


def _num(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _to_usd_rows(st: dict, obj: Any, default_cur: str | None) -> bool:
    """Convert the price fields of every listing / offer row in `obj` (in
    place) to USD. Returns True when something changed."""
    changed = False
    if isinstance(obj, list):
        for x in obj:
            changed |= _to_usd_rows(st, x, default_cur)
        return changed
    if not isinstance(obj, dict):
        return False
    for v in obj.values():
        if isinstance(v, (dict, list)):
            changed |= _to_usd_rows(st, v, default_cur)
    keys = [k for k in PRICE_KEYS if _num(obj.get(k))]
    if not keys:
        return changed
    cur = obj.get("currency") or st["firms"].get(str(obj.get("seller_id"))) or default_cur
    if not cur:
        return changed
    for k in keys:
        local = float(obj[k])
        usd_today = obj.get(k + "_usd_today")
        usd = float(usd_today) if _num(usd_today) else local * rate(st, cur)
        if cur != st["home"] and _num(usd_today) and local > 0 and float(usd_today) > 0:
            # A quote row's USD value (4 dp, today's rate) can pin the rate
            # more precisely than the observation's printed rate: keep the
            # more precise of the two (until the next observation).
            err = 0.5e-4 / float(usd_today)
            if err < st.setdefault("rate_err", {}).get(cur, float("inf")):
                st["rates"][cur] = float(usd_today) / local
                st["rate_err"][cur] = err
        obj[k] = round(usd, 4)
        if k == "asking_price" and obj.get("id") is not None:
            st["listings"][str(obj["id"])] = [cur, local, obj[k]]
        changed = True
    if "offered_price" in keys and obj.get("listing_id") is not None:
        lid = str(obj["listing_id"])
        if lid not in st["listings"]:
            st["listings"][lid] = [cur, None, None]
    if len(st["listings"]) > _KEEP_LISTINGS:
        for lid in list(st["listings"])[: len(st["listings"]) - _KEEP_LISTINGS]:
            del st["listings"][lid]
    return changed


def _tool_to_usd(st: dict, m: dict) -> dict:
    content = m.get("content")
    if not isinstance(content, str) or not any(k in content for k in PRICE_KEYS):
        return m
    try:
        data = json.loads(content)
    except (TypeError, ValueError):
        return m
    if not isinstance(data, (dict, list)):
        return m
    name = m.get("name") or ""
    default = st["mine"] if name == "post_listing" else st["last_cur"] if name == "make_offer" else None
    if not _to_usd_rows(st, data, default):
        return m
    out = dict(m)
    out["content"] = json.dumps(data)
    return out


def view(model: Any, messages: list | None) -> list | None:
    """The messages as the bot should read them: the turn's tail (since the
    last assistant message) with its borders lines observed and its tool
    results' listing / offer prices in USD. The same list object when nothing
    changed (always so without borders)."""
    if not messages:
        return messages
    i = len(messages)
    while i > 0 and messages[i - 1].get("role") != "assistant":
        i -= 1
    tail = None
    for k in range(i, len(messages)):
        m = messages[k]
        role = m.get("role")
        if role == "user":
            observe(model, m.get("content"))
        elif role == "tool":
            st = _state(model)
            if st is None:
                continue
            new = _tool_to_usd(st, m)
            if new is not m:
                if tail is None:
                    tail = list(messages[i:])
                tail[k - i] = new
    if tail is None:
        return messages
    return list(messages[:i]) + tail


def _dollars_to_local(st: dict, text: Any) -> Any:
    cur = st["mine"]
    if not isinstance(text, str) or not cur or cur == st["home"]:
        return text
    r = rate(st, cur)

    def sub(m: re.Match) -> str:
        usd = float(m.group(1).replace(",", ""))
        return f"{usd / r:,.2f} {cur}"

    return _DOLLARS.sub(sub, text)


def call_args(model: Any, name: str, args: dict) -> dict:
    """The bot's tool arguments with its USD prices in the quote currency.
    The same dict when nothing changes (always so without borders)."""
    st = _state(model)
    if st is None or not isinstance(args, dict):
        return args
    if name == "post_listing" and _num(args.get("asking_price")):
        cur = st["mine"] or st["home"]
        st["last_cur"] = cur
        if cur == st["home"]:
            return args
        out = dict(args)
        out["asking_price"] = round(float(args["asking_price"]) / rate(st, cur), 2)
        return out
    if name == "make_offer" and _num(args.get("offered_price")):
        cur, local_ask, usd_ask = (st["listings"].get(str(args.get("listing_id"))) or [st["home"], None, None])
        st["last_cur"] = cur
        if cur == st["home"]:
            return args
        usd = float(args["offered_price"])
        out = dict(args)
        if local_ask is not None and usd_ask is not None and abs(usd - usd_ask) < 5e-5:
            out["offered_price"] = local_ask  # an offer at ask: the exact local ask
        else:
            out["offered_price"] = round(usd / rate(st, cur), 2)
        return out
    if name == "send_message":
        out = dict(args)
        for k in ("title", "body"):
            if k in out:
                out[k] = _dollars_to_local(st, out[k])
        return out if out != args else args
    return args
