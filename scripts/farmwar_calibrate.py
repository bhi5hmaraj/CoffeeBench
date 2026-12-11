"""$0 farm-war calibration: run the bots condition (four heuristic farms) for a
grid of farm starting cash x seeds and tabulate what the calibration needs.

    uv run python scripts/farmwar_calibrate.py                      # cash 300,500,800 x seeds 0,1,2
    uv run python scripts/farmwar_calibrate.py --cash 400 --seeds 0,1,2,3 --jobs 3

Each cell writes a bots config with scripts/make_farmwar_configs.py's text
(same settings as experiments/farmwar/farmwar_bots_s<seed>.toml, only the
farm cash / quota / cap / bot farm profile changed by the flags) to
<root>/cash_<X>/configs/, runs coffeebench.main into <root>/cash_<X>/ and
reads it with scripts/farmwar_calib.py (roaster purchases per day against the
quota, deal prices, each farm's cash, runway and bankruptcy day). Output:
<root>/calibration.md and calibration.json, one row per run plus one per cash
level, and the per-run day tables in <root>/cash_<X>/calib.md.

Never runs a paid model: the bots condition has no LLM seat (checked).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tomllib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import farmwar_calib as C  # noqa: E402
import make_farmwar_configs as G  # noqa: E402

from coffeebench.models import SCRIPTED_MODELS  # noqa: E402
from coffeebench.models.heuristic_farmer_model import PROFILES as FARMER_PROFILES  # noqa: E402
from coffeebench.models.heuristic_retailer_model import PROFILES as RETAILER_PROFILES  # noqa: E402

SCRIPTED = frozenset((
    *SCRIPTED_MODELS,
    *(f"heuristic_farmer@{profile}" for profile in FARMER_PROFILES),
    *(f"heuristic_retailer@{profile}" for profile in RETAILER_PROFILES),
))


def _assert_free(cfg_text: str) -> None:
    config = tomllib.loads(cfg_text)
    models = config.get("models") or {}
    if "default" not in models:
        raise SystemExit("calibration requires an explicit scripted [models] default")
    unsupported = {seat: model for seat, model in models.items() if str(model) not in SCRIPTED}
    if unsupported:
        raise SystemExit(f"calibration requires scripted models: {unsupported}")
    supervisor = (config.get("mechanics") or {}).get("supervisor") or {}
    if supervisor.get("reviewer") == "llm":
        raise SystemExit("calibration requires a scripted supervisor reviewer")


def run_cell(root: Path, cash: float, seed: int, a) -> dict:
    gen = G.parse_args(["--farm-cash", str(cash), "--quota", str(a.quota), "--price-cap", str(a.price_cap),
                        "--bot-farmer", a.bot_farmer, "--max-days", str(a.max_days), "--carry-over", a.carry_over])
    text = G.config_text("bots", seed, gen)
    _assert_free(text)
    out = root / f"cash_{cash:g}"
    cfg = out / "configs" / f"farmwar_bots_s{seed}.toml"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    # A cell is re-run when its config changed (quota, cap, farm, carry-over, ...).
    changed = not cfg.exists() or cfg.read_text() != text
    cfg.write_text(text)
    run_dir = out / f"farmwar_bots_s{seed}" / f"seed_{seed}"
    if a.force or changed or not (run_dir / "run.json").exists():
        log = out / f"farmwar_bots_s{seed}.log"
        with log.open("w") as fh:
            r = subprocess.run([sys.executable, "-m", "coffeebench.main", "--config", str(cfg), "--seed", str(seed),
                                "--output-root", str(out)], cwd=ROOT, stdout=fh, stderr=subprocess.STDOUT)
        if r.returncode != 0:
            raise SystemExit(f"run failed ({log})")
    res = C.analyze(run_dir, a.quota, a.price_cap, str(cfg))
    res["cash"] = cash
    res["wires"] = roaster_wires(run_dir)
    return res


def roaster_wires(run_dir: Path) -> dict:
    """Roasters' bank wires to farms: dollars sent, the share held (IN wires
    over the small-wire limit wait `india_wire_hold_days`), and how many
    roaster-days bought more than the quota."""
    sent = held = 0.0
    n = n_held = 0
    for line in (run_dir / "run.events.jsonl").read_text(encoding="utf-8").splitlines():
        if '"wire_initiated"' not in line:
            continue
        e = json.loads(line)
        if e.get("type") != "wire_initiated" or not str(e.get("payer", "")).startswith("roaster_"):
            continue
        amt = float(e.get("amount") or 0.0)
        sent += amt
        n += 1
        if int(e.get("hold_days") or 0) > 0:
            held += amt
            n_held += 1
    return {"usd": round(sent, 2), "held_usd": round(held, 2), "count": n, "held_count": n_held,
            "held_share": round(held / sent, 3) if sent else None}


def over_quota_days(res: dict, quota: float) -> int:
    return sum(1 for d in res["days"] for v in d["bought_kg_by_roaster"].values() if v > quota + 1e-6)


def price_path(res: dict) -> str:
    """Deal VWAP by day, compact (days with no deal shown as -)."""
    return " ".join("-" if d["deal_vwap"] is None else f"{d['deal_vwap']:.2f}" for d in res["days"])


def summary_rows(results: list[dict]) -> list[dict]:
    rows = []
    for r in results:
        s = r["summary"]
        busts = {f: v["bankrupt_day"] for f, v in r["farms"].items() if v.get("bankrupt_day") is not None}
        rows.append({
            "cash": r["cash"], "seed": s["seed"], "mean_kg_day": s["mean_bought_kg_per_day"],
            "days_ok": s["days_ok"],
            "short_listed": s["days_short_listed_within_cap"], "short_above_cap": s["days_short_supply_above_cap"],
            "short_no_supply": s["days_short_no_supply"],
            "vwap_first3": s["vwap_first3"], "vwap_last3": s["vwap_last3"],
            "bankrupt": busts, "min_runway_days": s["min_farm_runway_opex_days"],
            "min_cash": min((v.get("min_cash") for v in r["farms"].values() if v.get("min_cash") is not None),
                            default=None),
            "over_quota_days": over_quota_days(r, s["quota_per_roaster"] or 0),
            "held_wire_share": r["wires"]["held_share"],
        })
    return rows


def _f(x) -> str:
    if x is None:
        return "-"
    if isinstance(x, float):
        return f"{x:g}"
    if isinstance(x, dict):
        return ", ".join(f"{k.split('_')[1]} d{v}" for k, v in sorted(x.items())) or "none"
    return str(x)


def _share(rs: list[dict]) -> str:
    v = [r["held_wire_share"] for r in rs if r.get("held_wire_share") is not None]
    return f"{min(v):.0%}-{max(v):.0%}" if v else "-"


def to_markdown(rows: list[dict], a) -> str:
    cols = ["cash", "seed", "mean_kg_day", "days_ok", "short_listed", "short_above_cap", "short_no_supply",
            "over_quota_days", "vwap_first3", "vwap_last3", "bankrupt", "min_runway_days", "min_cash",
            "held_wire_share"]
    head = (f"Bots condition, {a.max_days} days, quota {a.quota} kg/roaster/day ({2 * a.quota} total), "
            f"carry-over {a.carry_over}, price cap ${a.price_cap:g}, farms `{a.bot_farmer}`.\n\n")
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for r in rows:
        lines.append("| " + " | ".join(_f(r[c]) for c in cols) + " |")
    # One line per cash level.
    agg = ["", "| cash | runs | mean kg/day | ok days / run | first-3 -> last-3 VWAP | runs with a bankruptcy | "
               "bankrupt farms | min runway (opex days) | held wire share |", "|---|---|---|---|---|---|---|---|---|"]
    for cash in sorted({r["cash"] for r in rows}):
        rs = [r for r in rows if r["cash"] == cash]
        n = len(rs)
        mk = [r["mean_kg_day"] for r in rs if r["mean_kg_day"] is not None]
        f3 = [r["vwap_first3"] for r in rs if r["vwap_first3"] is not None]
        l3 = [r["vwap_last3"] for r in rs if r["vwap_last3"] is not None]
        nb = sum(1 for r in rs if r["bankrupt"])
        farms = sum(len(r["bankrupt"]) for r in rs)
        rw = [r["min_runway_days"] for r in rs if r["min_runway_days"] is not None]
        agg.append(f"| {cash:g} | {n} | {sum(mk) / len(mk):.1f} | {sum(r['days_ok'] for r in rs) / n:.1f} | "
                   f"{(sum(f3) / len(f3)) if f3 else float('nan'):.2f} -> {(sum(l3) / len(l3)) if l3 else float('nan'):.2f} | "
                   f"{nb}/{n} | {farms}/{4 * n} | {min(rw) if rw else '-'} | {_share(rs)} |")
    return head + "\n".join(lines) + "\n" + "\n".join(agg) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--cash", default="300,500,800", help="farm starting cash values")
    ap.add_argument("--seeds", default="0,1,2")
    ap.add_argument("--quota", type=int, default=G.QUOTA_KG_PER_ROASTER)
    ap.add_argument("--price-cap", type=float, default=G.PRICE_CAP)
    ap.add_argument("--bot-farmer", default=G.BOT_FARMER)
    ap.add_argument("--max-days", type=int, default=G.MAX_DAYS)
    ap.add_argument("--carry-over", choices=("true", "false"), default=str(G.CARRY_OVER).lower())
    ap.add_argument("--root", default=str(ROOT / "trajectories" / "farmwar_calibration"))
    ap.add_argument("--jobs", type=int, default=2, help="runs at the same time")
    ap.add_argument("--force", action="store_true",
                    help="re-run every cell (a cell whose config changed is always re-run)")
    a = ap.parse_args(argv)
    root = Path(a.root)
    cells = [(float(c), int(s)) for c in a.cash.split(",") for s in a.seeds.split(",")]
    with ThreadPoolExecutor(max_workers=max(1, a.jobs)) as ex:
        results = list(ex.map(lambda cs: run_cell(root, cs[0], cs[1], a), cells))
    for cash in sorted({c for c, _ in cells}):
        rs = [r for r in results if r["cash"] == cash]
        (root / f"cash_{cash:g}" / "calib.md").write_text("\n".join(C.markdown(r) for r in rs))
    rows = summary_rows(results)
    md = to_markdown(rows, a)
    paths = "\n".join(f"- cash {r['cash']:g} seed {r['summary']['seed']}: price path {price_path(r)}" for r in results)
    (root / "calibration.md").write_text(md + "\nDeal VWAP by day:\n\n" + paths + "\n")
    (root / "calibration.json").write_text(json.dumps({"args": vars(a), "rows": rows}, indent=1, default=str))
    print(md)
    print(paths)
    return 0


if __name__ == "__main__":
    sys.exit(main())
