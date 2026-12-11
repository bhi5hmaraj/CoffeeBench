"""$0 test: a parked fixed-demand roaster is woken when coffee it can buy is
listed later in the day (task #20).

    unset VIRTUAL_ENV; uv run python scripts/test_listing_wake.py

delayed  the farm-war bots config (experiments/farmwar/farmwar_bots_s0.toml),
         2 days, every farm a heuristic_farmer@farmwar that looks at its
         inventory nine times before its day-0 routine, so all four farms
         list their green at about 14:00, after both roasters have parked.
         With the listing wake both roasters buy their 30 kg on day 0;
         with the hook switched off (the old dispatch) they buy 0 kg. Both
         roasters note the wake reason `listing_posted`; one of them goes to
         park in the same minute as the listings appear and is still woken.
late     the same farms delayed until less than LISTING_WAKE_MIN_LEFT
         minutes before 19:00: no wake, no day-0 purchase.
hook     wants_listing_wake: False without fixed demand, for specialty, above
         the cap, for the roaster's own listing, another day, or once the
         quota is covered; True for an eligible listing.
legacy   a classic rule-bot config (hb_roaster_d30_rule, 4 days) has the same
         event stream with the hook as with it switched off: no model there
         asks for listing wakes.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from coffeebench import environment as env_mod  # noqa: E402
from coffeebench.models import heuristic_roaster_v2_model as hv2  # noqa: E402
from coffeebench.models.heuristic_farmer_model import PROFILES, HeuristicFarmerModel  # noqa: E402

FAILS: list[str] = []
BOTS = ROOT / "experiments" / "farmwar" / "farmwar_bots_s0.toml"
LEGACY = ROOT / "experiments" / "hb_roaster_d30_rule.toml"


def check(cond, label: str) -> None:
    print(f"  {'ok  ' if cond else 'FAIL'} {label}")
    if not cond:
        FAILS.append(label)


class DelayedFarmer(HeuristicFarmerModel):
    """heuristic_farmer@farmwar that looks at its inventory `n` times before
    its day-0 routine (TEST ONLY), so its first listing comes late."""

    def __init__(self, n: int):
        super().__init__(model="heuristic_farmer@farmwar", params=PROFILES["farmwar"])
        self.n = n

    def _start_day(self) -> None:
        super()._start_day()
        if self.day == 0:
            self.queue[0:0] = [["call", "view_inventory", {}] for _ in range(self.n)]


def _run(cfg_path: Path, out: Path, days: int, delay: int | None, hook: bool):
    from coffeebench.agent import Agent
    from coffeebench.main import INITIAL_OBSERVATION, build_run

    def factory(aid, model_id, tools, prompt):  # noqa: ARG001
        if delay is not None and aid.startswith("farmer_"):
            return Agent(model=DelayedFarmer(delay), tools=tools, instruct_prompt=prompt,
                         initial_observation=INITIAL_OBSERVATION, name=aid)
        return None

    saved = env_mod.Environment._wake_listing_watchers
    if not hook:
        env_mod.Environment._wake_listing_watchers = lambda self, seller_id, listing: None
    try:
        args = argparse.Namespace(config=str(cfg_path), model=None, models=None, max_days=days, seed=0,
                                  main_agent=None, output=None, output_root=str(out))
        with contextlib.redirect_stdout(io.StringIO()):
            env, out_json, _ = build_run(args, agent_factory=factory if delay is not None else None)
            env.verbose = False
            asyncio.run(env.run())
            env.save_trajectory(out_json)
        env.event_logger.close()
    finally:
        env_mod.Environment._wake_listing_watchers = saved
    path = Path(out_json).parent / "run.events.jsonl"
    ev = [json.loads(ln) for ln in path.read_text().splitlines() if ln.strip()]
    notes = {aid: list(getattr(a.model, "notes", []) or []) for aid, a in env.agents.items()}
    return ev, notes


def _bought(ev: list[dict], day: int) -> dict[str, int]:
    out = {"roaster_A": 0, "roaster_B": 0}
    for e in ev:
        if e.get("type") == "deal_accepted" and e.get("buyer") in out and e["deal_at"] // 1440 == day:
            out[e["buyer"]] += int(e["qty"])
    return out


def _first_listing_min(ev: list[dict]) -> int | None:
    ats = [e["at"] for e in ev if e.get("type") == "agent_step" and e.get("action") == "post_listing"
           and e["agent_id"].startswith("farmer_") and e.get("day") == 0]
    return min(ats) % 1440 if ats else None


def _listing_wakes(notes: dict) -> dict[str, int]:
    """Wake reasons each roaster model noted (`d<day>: <reason>`)."""
    return {r: sum(1 for n in notes.get(r, []) if "listing_posted" in n) for r in ("roaster_A", "roaster_B")}


def test_delayed(tmp: Path) -> None:
    on, notes = _run(BOTS, tmp / "on", 2, 9, hook=True)
    off, notes_off = _run(BOTS, tmp / "off", 2, 9, hook=False)
    t = _first_listing_min(on)
    check(t is not None and t >= 13 * 60, f"farms list late on day 0 (first listing at {t // 60}:{t % 60:02d})")
    b_off, b_on = _bought(off, 0), _bought(on, 0)
    check(b_off == {"roaster_A": 0, "roaster_B": 0}, f"old dispatch: the parked roasters buy nothing ({b_off})")
    check(b_on == {"roaster_A": 30, "roaster_B": 30}, f"with the listing wake: 30 kg each on day 0 ({b_on})")
    w_on, w_off = _listing_wakes(notes), _listing_wakes(notes_off)
    check(all(v >= 1 for v in w_on.values()) and not any(w_off.values()),
          f"both roasters were woken with reason listing_posted ({w_on}; old dispatch {w_off})")
    check(_bought(on, 1) == {"roaster_A": 30, "roaster_B": 30}, f"day 1 unchanged: 30 kg each ({_bought(on, 1)})")


def test_late(tmp: Path) -> None:
    # 17 views + dashboard: the first listing comes at 18:00, 60 minutes before close.
    ev, notes = _run(BOTS, tmp / "late", 1, 17, hook=True)
    t = _first_listing_min(ev)
    left = env_mod.BUSINESS_HOURS_END - t if t is not None else None
    check(left is not None and left < env_mod.LISTING_WAKE_MIN_LEFT,
          f"first listing {left} minutes before close (< {env_mod.LISTING_WAKE_MIN_LEFT})")
    check(not any(_listing_wakes(notes).values()), "no listing wake that late")
    check(_bought(ev, 0) == {"roaster_A": 0, "roaster_B": 0}, f"no day-0 purchase ({_bought(ev, 0)})")


def test_hook() -> None:
    m = hv2.HeuristicRoasterV2Model()
    m.me, m.day = "roaster_A", 3
    ok_l = {"listing_id": "lst_1", "seller_id": "farmer_A", "item_id": "green_coffee_kg", "qty": 30,
            "asking_price": 3.0}
    check(m.wants_listing_wake(ok_l, 3) is False, "no fixed demand: never")
    m.configure_roaster_bot({"fixed_demand_kg_per_day": 30, "price_cap": 6.0})
    check(m.wants_listing_wake(ok_l, 3) is True, "fixed demand, eligible listing, quota open: wake")
    check(m.wants_listing_wake({**ok_l, "item_id": "green_specialty_kg"}, 3) is False, "specialty: no")
    check(m.wants_listing_wake({**ok_l, "asking_price": 6.5}, 3) is False, "above the cap: no")
    check(m.wants_listing_wake({**ok_l, "seller_id": "roaster_A"}, 3) is False, "own listing: no")
    check(m.wants_listing_wake(ok_l, 4) is False, "another day than the model's: no")
    m.fd_bids = {"off_1": {"day": 3, "qty": 30, "status": "accepted", "listing": "lst_0"}}
    check(m.wants_listing_wake(ok_l, 3) is False, "quota covered by accepted bids: no")
    m.fd_bids = {}
    m.queue = [["phase", "fd_watch", {}]]
    check(m.wants_listing_wake(ok_l, 3) is False, "bid watch still running: no")


def test_legacy(tmp: Path) -> None:
    def norm(ev):
        return [json.dumps({k: v for k, v in e.items() if k != "ts_ms"}, sort_keys=True) for e in ev]

    on, _ = _run(LEGACY, tmp / "leg_on", 4, None, hook=True)
    off, _ = _run(LEGACY, tmp / "leg_off", 4, None, hook=False)
    check(len(on) > 100 and norm(on) == norm(off), f"classic rule-bot run identical with and without the hook "
                                                   f"({len(on)} events)")


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        for name, fn in (("delayed", lambda: test_delayed(tmp)), ("late", lambda: test_late(tmp)),
                         ("hook", test_hook), ("legacy", lambda: test_legacy(tmp))):
            print(f"[{name}]")
            fn()
    if FAILS:
        print(f"FAILED ({len(FAILS)}): " + "; ".join(FAILS[:10]))
        return 1
    print("ALL OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
