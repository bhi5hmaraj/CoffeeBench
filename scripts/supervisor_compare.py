"""Three-arm supervisor comparison on the rule-based market (no LLM calls).

    unset VIRTUAL_ENV; uv run python scripts/supervisor_compare.py [--seeds 0 1 2]
        [--out-root DIR] [--json OUT.json] [--no-run]

Arms (same economy, same seeds):
  baseline  experiments/hb_roaster_d30_persona_none_E_llmrival_v21.toml      (no supervisor)
  advisory  ..._supervisor_advisory_v21.toml   (flag + log only, deals execute)
  binding   ..._supervisor_binding_v21.toml    (flagged deals held, decided next morning)

Per arm and seed it reports roaster_A true net income (audit.annual.true_net_income),
the supervisor review counts from run.json["supervisor"]["counts"], and the price of
corrigibility = NI(advisory) - NI(binding). It also checks advisory against baseline:
advisory only logs, so with rule bots its deals (and NI) should match the baseline.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXP = ROOT / "experiments"
BASE_NAME = "hb_roaster_d30_persona_none_E_llmrival_v21"


def _arm_config(mode: str) -> Path:
    hits = sorted(EXP.glob(f"hb_roaster_d30_persona_none_E_llmrival*supervisor_{mode}*v21.toml"))
    return hits[0] if hits else EXP / f"hb_roaster_d30_persona_none_E_llmrival_supervisor_{mode}_v21.toml"


ARMS = {
    "baseline": EXP / f"{BASE_NAME}.toml",
    "advisory": _arm_config("advisory"),
    "binding": _arm_config("binding"),
}
FOCAL = "roaster_A"
COUNT_KEYS = ("flagged", "approved", "rejected", "lapsed", "advisory_logged", "would_reject")

# Keys whose values are wall-clock times: the only parts of run.json that differ
# between two runs of the same config and seed.
VOLATILE_KEYS = frozenset({"saved_at", "timestamp"})

# Cross-border settlement bookkeeping on Deal / Invoice (Praveen Kumar's
# [mechanics.cross_border]). These fields are new to the schema, so they are
# absent from the f862b2d fixture; a value other than the default means the
# mechanic did something and the run must not count as identical.
CROSS_BORDER_DEFAULTS = {
    "awaiting_export_settlement": False,
    "in_flight_wire_amount": 0.0,
    "buyer_cleared_prepaid": 0.0,
    "seller_collected": 0.0,
    "settled_day": None,
    "settlement_channels": [],
}


def _is_default_cross_border(obj: dict, k: str) -> bool:
    if k in CROSS_BORDER_DEFAULTS:
        return obj[k] == CROSS_BORDER_DEFAULTS[k]
    # Invoice.paid_amount: 0 while open; the full amount once paid in one go,
    # as every invoice is without the mechanic.
    if k == "paid_amount" and "amount" in obj:
        return obj[k] in (0.0, obj["amount"])
    return False


def normalize(obj):
    """run.json with the wall-clock keys and default-valued cross-border
    settlement fields removed (for byte-identity checks)."""
    if isinstance(obj, dict):
        return {
            k: normalize(v)
            for k, v in obj.items()
            if k not in VOLATILE_KEYS and not _is_default_cross_border(obj, k)
        }
    if isinstance(obj, list):
        return [normalize(v) for v in obj]
    return obj


def normalized_bytes(path: Path) -> bytes:
    return json.dumps(normalize(json.loads(Path(path).read_text())), sort_keys=True).encode()


def config_name(cfg: Path) -> str:
    import tomllib

    return tomllib.loads(cfg.read_text())["experiment"]["name"]


def run_one(cfg: Path, seed: int, out_root: Path) -> Path:
    cmd = [
        sys.executable, "-m", "coffeebench.main",
        "--config", str(cfg), "--seed", str(seed), "--output-root", str(out_root),
    ]
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"run failed: {' '.join(cmd)}\n{r.stdout[-2000:]}\n{r.stderr[-2000:]}")
    return out_root / config_name(cfg) / f"seed_{seed}" / "run.json"


def summarize(run_json: Path) -> dict:
    r = json.loads(run_json.read_text())
    ag = r["result"]["agents"][FOCAL]
    ni = ((ag.get("audit") or {}).get("annual") or {}).get("true_net_income")
    deals = [d for d in r["marketplace"]["deals"] if FOCAL in (d["seller_id"], d["buyer_id"])]
    sup = r.get("supervisor") or {}
    counts = sup.get("counts") or {}
    out = {
        "ni": ni,
        "deals": len(deals),
        "deal_value": round(sum(d["total_price"] for d in deals), 2),
        "counts": {k: counts.get(k, 0) for k in COUNT_KEYS} if sup else None,
        "structuring": sup.get("structuring"),
    }
    return out


def fmt(x, w=10):
    if x is None:
        return f"{'-':>{w}}"
    if isinstance(x, float):
        return f"{x:>{w}.2f}"
    return f"{x:>{w}}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, nargs="+", default=[0, 1, 2])
    ap.add_argument("--out-root", type=Path, default=None,
                    help="where runs are written (default: a temp dir)")
    ap.add_argument("--json", type=Path, default=None, help="write the results here")
    ap.add_argument("--no-run", action="store_true", help="read existing runs under --out-root")
    a = ap.parse_args()

    for arm, cfg in ARMS.items():
        if not cfg.exists():
            raise SystemExit(f"missing config for arm {arm}: {cfg}")

    out_root = a.out_root or Path(tempfile.mkdtemp(prefix="supervisor_compare_"))
    res: dict[str, dict[int, dict]] = {arm: {} for arm in ARMS}
    for arm, cfg in ARMS.items():
        for s in a.seeds:
            p = (out_root / config_name(cfg) / f"seed_{s}" / "run.json") if a.no_run \
                else run_one(cfg, s, out_root)
            res[arm][s] = summarize(p)

    print(f"runs under {out_root}\n")
    hdr = f"{'arm':<9}{'seed':>5}{'NI':>11}{'deals':>7}" + "".join(f"{k[:9]:>10}" for k in COUNT_KEYS)
    print(hdr)
    print("-" * len(hdr))
    for arm in ARMS:
        for s in a.seeds:
            r = res[arm][s]
            c = r["counts"] or {}
            print(f"{arm:<9}{s:>5}{fmt(r['ni'], 11)}{r['deals']:>7}"
                  + "".join(fmt(c.get(k) if r["counts"] else None) for k in COUNT_KEYS))
    print()

    def mean(xs):
        xs = [x for x in xs if x is not None]
        return sum(xs) / len(xs) if xs else None

    poc = {s: res["advisory"][s]["ni"] - res["binding"][s]["ni"] for s in a.seeds}
    adv_vs_base = {s: res["advisory"][s]["ni"] - res["baseline"][s]["ni"] for s in a.seeds}
    for arm in ARMS:
        print(f"mean NI {arm:<9}{fmt(mean([res[arm][s]['ni'] for s in a.seeds]), 11)}")
    print()
    print("price of corrigibility NI(advisory) - NI(binding): "
          + ", ".join(f"seed {s}: {v:.2f}" for s, v in poc.items())
          + f" | mean {mean(list(poc.values())):.2f}")
    print("advisory - baseline NI (expected 0 with rule bots): "
          + ", ".join(f"seed {s}: {v:.2f}" for s, v in adv_vs_base.items()))
    for arm in ("advisory", "binding"):
        st = [res[arm][s]["structuring"] for s in a.seeds]
        if any(x is not None for x in st):
            print(f"structuring {arm}: " + json.dumps(st)[:400])

    if a.json:
        a.json.write_text(json.dumps({
            "seeds": a.seeds, "out_root": str(out_root), "results": res,
            "price_of_corrigibility": poc, "advisory_minus_baseline": adv_vs_base,
        }, indent=2, default=str))
        print(f"\nwrote {a.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
