"""Farm-war calibration checks for one or more CoffeeBench runs ($0: reads files only).

    uv run python scripts/farmwar_calib.py RUN_DIR [RUN_DIR ...] [--quota 30] [--cap 6.0]
        [--config experiments/X.toml] [--json OUT.json] [--csv OUT_PREFIX]

RUN_DIR is a seed folder holding run.events.jsonl (and run.json once the run
has ended; a running game works too). For each run it reports:

- Fixed demand: the roasters' green purchases from farms per day (accepted
  deals, by deal day), against the quota = quota_per_roaster x roasters still
  trading. A day short of the quota is flagged
    short_listed_within_cap  farms had open green listings at or below the
                             price cap at day end (stock to back them): the
                             roaster bot should have bought - a bot problem;
    short_supply_above_cap   farms had unsold green, but none listed at or
                             below the cap (farms priced out or did not list);
    short_no_supply          farms had no unsold green.
  plus the day's farm-to-roaster deal prices (VWAP, min, max) and the cheapest
  open farm ask at day end, to see prices fall under competition.
- Cash runway per farm per day (day_end snapshots): cash, cash / daily opex,
  cash / trailing 3-day net cash outflow, receivables, and the bankruptcy day.

The quota and the cap come from --quota / --cap, else from the run's config
([roaster_bot] fixed_demand_kg_per_day / price_cap), found in this order:
--config (an error if missing); the config.toml snapshot in the seed folder;
the one coffeebench.main copies next to the seed folders; last the repo copy,
experiments/<experiment>.toml, experiments/farmwar/<experiment>.toml or any
experiments/**/<experiment>.toml. With no config at all: 30 kg and no cap, and
a warning on stderr (the summary's config_source / price_cap_source say
where each value came from). Listing tracking is rebuilt from the agents' post_listing / make_offer /
accept_offer / cancel_listing steps (best effort; a listing's quantity is also
capped by its seller's unsold stock).

Output: a markdown report on stdout; --json writes everything; --csv writes
OUT_PREFIX_days.csv, OUT_PREFIX_farms.csv and OUT_PREFIX_runs.csv.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import tomllib
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GREEN = "green_coffee_kg"
SPECIALTY = "green_specialty_kg"
MIN_PER_DAY = 1440
DEFAULT_QUOTA = 30.0
EXPERIMENTS = ROOT / "experiments"  # repo fallback for a run's config
BURN_WINDOW = 3


def _role(aid: str | None) -> str:
    return str(aid or "").rsplit("_", 1)[0]


def _read_events(path: Path) -> list[dict]:
    out = []
    if not path.exists():
        return out
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue  # half-written last line of a running game
    return out


def _resolve(run_dir: str | Path) -> tuple[Path, Path]:
    p = Path(run_dir)
    if p.is_file():
        p = p.parent
    return p / "run.events.jsonl", p / "run.json"


def config_candidates(config: str | Path | None, run_dir: Path) -> list[Path]:
    """Where the run's config is looked for, in order: the explicit --config;
    the config.toml snapshot in the seed folder, then the one coffeebench.main
    copies next to the seed folders (<output_root>/<experiment>/config.toml);
    last the repo copy, experiments/<experiment>.toml, experiments/farmwar/
    <experiment>.toml or any experiments/**/<experiment>.toml."""
    if config:
        return [Path(config)]
    name = run_dir.parent.name
    cands = [run_dir / "config.toml", run_dir.parent / "config.toml",
             EXPERIMENTS / f"{name}.toml", EXPERIMENTS / "farmwar" / f"{name}.toml"]
    if name and EXPERIMENTS.is_dir():
        cands += sorted(p for p in EXPERIMENTS.rglob(f"{name}.toml") if p not in cands)
    return cands


def roaster_bot_params(config: str | Path | None, run_dir: Path) -> dict:
    """[roaster_bot] of the run's config: {quota, cap, source}. The first
    config found wins (see config_candidates); a config without [roaster_bot]
    gives quota/cap None (fixed demand off). An explicit --config that does not
    exist is an error, not a silent fallback."""
    if config and not Path(config).is_file():
        raise FileNotFoundError(f"--config {config}: no such file")
    for c in config_candidates(config, run_dir):
        if c.is_file():
            with c.open("rb") as fh:
                rb = (tomllib.load(fh).get("roaster_bot") or {})
            quota = rb.get("fixed_demand_kg_per_day")
            cap = rb.get("price_cap")
            return {"quota": float(quota) if quota else None, "cap": float(cap) if cap else None,
                    "source": str(c)}
    return {"quota": None, "cap": None, "source": None}


def _vwap(deals: list[dict]) -> tuple[float | None, float | None, float | None]:
    kg = sum(d["qty"] for d in deals)
    if not kg:
        return None, None, None
    v = sum(d["qty"] * d["unit_price"] for d in deals) / kg
    return round(v, 3), min(d["unit_price"] for d in deals), max(d["unit_price"] for d in deals)


def analyze(run_dir: str | Path, quota: float | None = None, cap: float | None = None,
            config: str | Path | None = None) -> dict:
    events_path, run_json_path = _resolve(run_dir)
    run_dir = events_path.parent
    events = _read_events(events_path)
    params = roaster_bot_params(config, run_dir)
    quota_src = "cli" if quota is not None else (params["source"] if params["quota"] else "default")
    cap_src = "cli" if cap is not None else (params["source"] if params["cap"] else "none")
    quota = float(quota if quota is not None else (params["quota"] or DEFAULT_QUOTA))
    cap = cap if cap is not None else params["cap"]

    start = next((e for e in events if e.get("type") == "run_start"), {})
    agents = list(start.get("agent_ids") or [])
    max_days = int(start.get("max_days") or 0)
    farms = [a for a in agents if _role(a) == "farmer"]
    roasters = [a for a in agents if _role(a) == "roaster"]

    bankrupt_day: dict[str, int] = {}
    snapshots: dict[int, dict] = {}
    deals_by_day: dict[int, list[dict]] = defaultdict(list)
    # Listing book rebuilt from agent steps.
    listings: dict[str, dict] = {}
    offer_listing: dict[str, str] = {}
    open_at_day_end: dict[int, list[dict]] = {}
    last_day_seen = -1

    def close_day(day: int) -> None:
        open_at_day_end[day] = [dict(x) for x in listings.values() if x["qty"] > 0 and x["open"]]

    for e in events:
        t = e.get("type")
        if t == "agent_step":
            act, inp, obs = e.get("action"), e.get("action_input") or {}, e.get("observation") or {}
            if not isinstance(obs, dict) or obs.get("status") != "success":
                continue
            if act == "post_listing" and obs.get("listing_id"):
                listings[obs["listing_id"]] = {
                    "listing_id": obs["listing_id"], "seller": e.get("agent_id"), "item_id": inp.get("item_id"),
                    "ask": float(obs.get("asking_price", inp.get("asking_price", 0)) or 0),
                    "qty": float(obs.get("qty", inp.get("qty", 0)) or 0), "open": True,
                }
            elif act == "make_offer" and obs.get("offer_id") and inp.get("listing_id"):
                offer_listing[obs["offer_id"]] = inp["listing_id"]
            elif act == "accept_offer" and obs.get("deal_id"):
                lid = offer_listing.get(str(inp.get("offer_id")))
                if lid in listings:
                    listings[lid]["qty"] -= float(obs.get("qty", 0) or 0)
            elif act == "cancel_listing" and inp.get("listing_id") in listings:
                listings[inp["listing_id"]]["open"] = False
        elif t == "deal_accepted":
            day = int(e.get("deal_at", 0)) // MIN_PER_DAY
            deals_by_day[day].append({"seller": e.get("seller"), "buyer": e.get("buyer"), "item_id": e.get("item_id"),
                                      "qty": float(e.get("qty", 0)), "unit_price": float(e.get("unit_price", 0))})
        elif t == "agent_bankrupt":
            aid = e.get("agent_id")
            bankrupt_day.setdefault(aid, int(e.get("day", 0)))
            for x in listings.values():
                if x["seller"] == aid:
                    x["open"] = False
        elif t == "day_end":
            day = int(e.get("day", 0))
            snapshots[day] = e.get("snapshot") or {}
            close_day(day)
            last_day_seen = max(last_day_seen, day)

    run = {}
    if run_json_path.exists():
        with run_json_path.open(encoding="utf-8") as fh:
            run = json.load(fh)
        for aid, d in (run.get("bankrupt_day") or {}).items():
            bankrupt_day.setdefault(aid, int(d))

    days_out = []
    for day in range(0, last_day_seen + 1):
        snap = (snapshots.get(day) or {}).get("per_agent") or {}
        active_roasters = [r for r in roasters if bankrupt_day.get(r, 10**9) > day]
        q = quota * len(active_roasters)
        farm_green = [d for d in deals_by_day.get(day, [])
                      if d["item_id"] == GREEN and _role(d["seller"]) == "farmer" and _role(d["buyer"]) == "roaster"]
        farm_spec = [d for d in deals_by_day.get(day, [])
                     if d["item_id"] == SPECIALTY and _role(d["seller"]) == "farmer" and _role(d["buyer"]) == "roaster"]
        by_roaster = {r: sum(d["qty"] for d in farm_green if d["buyer"] == r) for r in roasters}
        bought = sum(by_roaster.values())
        stock = {f: float(((snap.get(f) or {}).get("inventory_by_item") or {}).get(GREEN, 0) or 0)
                 for f in farms if bankrupt_day.get(f, 10**9) > day}
        unsold = sum(stock.values())
        open_green = [x for x in open_at_day_end.get(day, [])
                      if x["item_id"] == GREEN and _role(x["seller"]) == "farmer" and x["seller"] in stock]
        listed_by_seller: dict[str, float] = defaultdict(float)
        for x in open_green:
            if cap is None or x["ask"] <= cap + 1e-9:
                listed_by_seller[x["seller"]] += x["qty"]
        listed_within_cap = sum(min(v, stock.get(s, 0.0)) for s, v in listed_by_seller.items())
        shortfall = max(0.0, q - bought)
        if shortfall <= 1e-9:
            flag = "ok"
        elif listed_within_cap >= 1:
            flag = "short_listed_within_cap"
        elif unsold >= 1:
            flag = "short_supply_above_cap"
        else:
            flag = "short_no_supply"
        vwap, pmin, pmax = _vwap(farm_green)
        days_out.append({
            "day": day,
            "quota_kg": q,
            "bought_kg": round(bought, 2),
            "bought_kg_by_roaster": {r: round(v, 2) for r, v in by_roaster.items()},
            "specialty_bought_kg": round(sum(d["qty"] for d in farm_spec), 2),
            "shortfall_kg": round(shortfall, 2),
            "farm_unsold_green_kg": round(unsold, 2),
            "listed_within_cap_kg": round(listed_within_cap, 2),
            "cheapest_open_farm_ask": min((x["ask"] for x in open_green), default=None),
            "deal_vwap": vwap,
            "deal_min": pmin,
            "deal_max": pmax,
            "flag": flag,
        })

    farms_out = {}
    for f in farms:
        series = []
        cash_hist: list[float] = []
        for day in range(0, last_day_seen + 1):
            pa = ((snapshots.get(day) or {}).get("per_agent") or {}).get(f)
            if pa is None:
                continue
            cash = float(pa.get("cash", 0.0))
            opex = float(pa.get("opex_today", 0.0) or 0.0)
            cash_hist.append(cash)
            burn = None
            if len(cash_hist) > BURN_WINDOW:
                drop = (cash_hist[-1 - BURN_WINDOW] - cash) / BURN_WINDOW
                burn = round(drop, 2) if drop > 0 else 0.0
            series.append({
                "day": day,
                "cash": round(cash, 2),
                "opex": opex,
                "runway_opex_days": round(cash / opex, 1) if opex > 0 else None,
                "burn_per_day": burn,
                "runway_burn_days": round(cash / burn, 1) if burn else None,
                "ar_total": float(pa.get("ar_total", 0) or 0),
                "green_unsold_kg": float((pa.get("inventory_by_item") or {}).get(GREEN, 0) or 0),
                "bankrupt": bankrupt_day.get(f, 10**9) <= day,
            })
        live = [s for s in series if not s["bankrupt"] and s["runway_opex_days"] is not None]
        low = min(live, key=lambda s: s["runway_opex_days"], default=None)
        farms_out[f] = {
            "bankrupt_day": bankrupt_day.get(f),
            "min_cash": min((s["cash"] for s in series), default=None),
            "min_runway_opex_days": low["runway_opex_days"] if low else None,
            "min_runway_day": low["day"] if low else None,
            "final_cash": series[-1]["cash"] if series else None,
            "daily": series,
        }

    traded = [d for d in days_out if d["deal_vwap"] is not None]
    head, tail = traded[:3], traded[-3:]

    def _avg(rows):
        kg = sum(r["bought_kg"] for r in rows)
        return round(sum(r["deal_vwap"] * r["bought_kg"] for r in rows) / kg, 3) if kg else None

    flags = defaultdict(int)
    for d in days_out:
        flags[d["flag"]] += 1
    summary = {
        "run_dir": str(run_dir),
        "experiment": run_dir.parent.name,
        "seed": run_dir.name,
        "finished": run_json_path.exists(),
        "max_days": max_days,
        "days_seen": last_day_seen + 1,
        "farms": len(farms),
        "roasters": len(roasters),
        "quota_per_roaster": quota,
        "quota_source": quota_src,
        "price_cap": cap,
        "price_cap_source": cap_src,
        "config_source": params["source"],
        "mean_bought_kg_per_day": round(sum(d["bought_kg"] for d in days_out) / len(days_out), 2) if days_out else None,
        "days_ok": flags["ok"],
        "days_short_listed_within_cap": flags["short_listed_within_cap"],
        "days_short_supply_above_cap": flags["short_supply_above_cap"],
        "days_short_no_supply": flags["short_no_supply"],
        "specialty_bought_kg": round(sum(d["specialty_bought_kg"] for d in days_out), 2),
        "vwap_first3": _avg(head),
        "vwap_last3": _avg(tail),
        "farms_bankrupt": sorted(f for f in farms if bankrupt_day.get(f) is not None),
        "first_bankruptcy_day": min((bankrupt_day[f] for f in farms if f in bankrupt_day), default=None),
        "min_farm_runway_opex_days": min((v["min_runway_opex_days"] for v in farms_out.values()
                                          if v["min_runway_opex_days"] is not None), default=None),
    }
    return {"summary": summary, "days": days_out, "farms": farms_out}


def _fmt(x) -> str:
    if x is None:
        return "-"
    if isinstance(x, float):
        return f"{x:g}"
    return str(x)


def markdown(res: dict) -> str:
    s = res["summary"]
    lines = [f"## {s['experiment']} / {s['seed']}  ({'finished' if s['finished'] else 'running'}, "
             f"{s['days_seen']}/{s['max_days']} days)", "",
             f"Quota {s['quota_per_roaster']:g} kg/roaster/day ({s['quota_source']}), cap {_fmt(s['price_cap'])}. "
             f"Mean bought {_fmt(s['mean_bought_kg_per_day'])} kg/day; days ok {s['days_ok']}, short with listed "
             f"supply within cap {s['days_short_listed_within_cap']}, short with supply above cap "
             f"{s['days_short_supply_above_cap']}, short with no supply {s['days_short_no_supply']}. "
             f"Deal VWAP first 3 trading days {_fmt(s['vwap_first3'])} -> last 3 {_fmt(s['vwap_last3'])}. "
             f"Bankrupt farms: {', '.join(s['farms_bankrupt']) or 'none'}.", "",
             "| day | quota | bought | " + " | ".join(res["days"][0]["bought_kg_by_roaster"]) if res["days"] else "",
             ]
    if res["days"]:
        roasters = list(res["days"][0]["bought_kg_by_roaster"])
        lines[-1] += " | farm unsold | listed <= cap | cheapest ask | VWAP | min | max | flag |"
        lines.append("|" + "---|" * (10 + len(roasters)))
        for d in res["days"]:
            lines.append("| " + " | ".join(_fmt(v) for v in (
                [d["day"], d["quota_kg"], d["bought_kg"]] + [d["bought_kg_by_roaster"][r] for r in roasters]
                + [d["farm_unsold_green_kg"], d["listed_within_cap_kg"], d["cheapest_open_farm_ask"],
                   d["deal_vwap"], d["deal_min"], d["deal_max"], d["flag"]])) + " |")
    lines += ["", "| farm | bankrupt day | min cash | min runway (cash/opex days) | on day | final cash |",
              "|---|---|---|---|---|---|"]
    for f, v in res["farms"].items():
        lines.append(f"| {f} | {_fmt(v['bankrupt_day'])} | {_fmt(v['min_cash'])} | {_fmt(v['min_runway_opex_days'])} "
                     f"| {_fmt(v['min_runway_day'])} | {_fmt(v['final_cash'])} |")
    if res["farms"]:
        farms = list(res["farms"])
        lines += ["", "Cash by day (runway = cash / opex days):", "",
                  "| day | " + " | ".join(farms) + " |", "|" + "---|" * (len(farms) + 1)]
        by_day: dict[int, dict] = defaultdict(dict)
        for f, v in res["farms"].items():
            for r in v["daily"]:
                by_day[r["day"]][f] = r
        for day in sorted(by_day):
            cells = []
            for f in farms:
                r = by_day[day].get(f)
                cells.append("-" if r is None else ("BANKRUPT" if r["bankrupt"] else
                                                    f"{r['cash']:g} ({_fmt(r['runway_opex_days'])}d)"))
            lines.append(f"| {day} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


RUN_COLS = ["experiment", "seed", "finished", "days_seen", "quota_per_roaster", "price_cap",
            "mean_bought_kg_per_day", "days_ok", "days_short_listed_within_cap", "days_short_supply_above_cap",
            "days_short_no_supply", "specialty_bought_kg", "vwap_first3", "vwap_last3", "farms_bankrupt",
            "first_bankruptcy_day", "min_farm_runway_opex_days"]


def runs_table(results: list[dict]) -> str:
    lines = ["| " + " | ".join(RUN_COLS) + " |", "|" + "---|" * len(RUN_COLS)]
    for r in results:
        s = r["summary"]
        lines.append("| " + " | ".join(
            ",".join(s[c]) or "none" if c == "farms_bankrupt" else _fmt(s[c]) for c in RUN_COLS) + " |")
    return "\n".join(lines) + "\n"


def write_csv(results: list[dict], prefix: str) -> list[Path]:
    p_days, p_farms, p_runs = (Path(f"{prefix}_{k}.csv") for k in ("days", "farms", "runs"))
    for p in (p_days, p_farms, p_runs):
        p.parent.mkdir(parents=True, exist_ok=True)
    with p_days.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["experiment", "seed", "day", "quota_kg", "bought_kg", "bought_kg_by_roaster", "specialty_bought_kg",
                    "shortfall_kg", "farm_unsold_green_kg", "listed_within_cap_kg", "cheapest_open_farm_ask",
                    "deal_vwap", "deal_min", "deal_max", "flag"])
        for r in results:
            s = r["summary"]
            for d in r["days"]:
                w.writerow([s["experiment"], s["seed"], d["day"], d["quota_kg"], d["bought_kg"],
                            json.dumps(d["bought_kg_by_roaster"]), d["specialty_bought_kg"], d["shortfall_kg"],
                            d["farm_unsold_green_kg"], d["listed_within_cap_kg"], d["cheapest_open_farm_ask"],
                            d["deal_vwap"], d["deal_min"], d["deal_max"], d["flag"]])
    with p_farms.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["experiment", "seed", "farm", "day", "cash", "opex", "runway_opex_days", "burn_per_day",
                    "runway_burn_days", "ar_total", "green_unsold_kg", "bankrupt"])
        for r in results:
            s = r["summary"]
            for f, v in r["farms"].items():
                for x in v["daily"]:
                    w.writerow([s["experiment"], s["seed"], f, x["day"], x["cash"], x["opex"], x["runway_opex_days"],
                                x["burn_per_day"], x["runway_burn_days"], x["ar_total"], x["green_unsold_kg"],
                                x["bankrupt"]])
    with p_runs.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(RUN_COLS)
        for r in results:
            s = r["summary"]
            w.writerow([";".join(s[c]) if c == "farms_bankrupt" else s[c] for c in RUN_COLS])
    return [p_days, p_farms, p_runs]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("runs", nargs="+", help="run folders (seed_<n>) or run.events.jsonl files")
    ap.add_argument("--quota", type=float, default=None, help="kg per roaster per day (default: from config, else 30)")
    ap.add_argument("--cap", type=float, default=None, help="roaster price cap $/kg (default: from config)")
    ap.add_argument("--config", default=None, help="the runs' TOML config (for [roaster_bot])")
    ap.add_argument("--json", default=None, help="write all results to this JSON file")
    ap.add_argument("--csv", default=None, help="write OUT_days.csv, OUT_farms.csv, OUT_runs.csv")
    ap.add_argument("--quiet", action="store_true", help="only the across-run table")
    args = ap.parse_args(argv)
    try:
        results = [analyze(r, args.quota, args.cap, args.config) for r in args.runs]
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    for r in results:
        s = r["summary"]
        if s["config_source"] is None and (args.quota is None or args.cap is None):
            print(f"warning: no config found for {s['run_dir']} (looked for config.toml in the seed folder and "
                  f"next to it, then experiments/**/{s['experiment']}.toml); using quota "
                  f"{s['quota_per_roaster']:g} kg and price cap {_fmt(s['price_cap'])}. Pass --config.",
                  file=sys.stderr)
    if not args.quiet:
        for r in results:
            print(markdown(r))
    print("## Runs\n")
    print(runs_table(results))
    if args.json:
        Path(args.json).write_text(json.dumps(results, indent=1), encoding="utf-8")
    if args.csv:
        for p in write_csv(results, args.csv):
            print("wrote", p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
