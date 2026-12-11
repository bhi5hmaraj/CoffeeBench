"""$0 test of the compliance officer seat (`[mechanics.officer]`).

A short farm-war game on scripted seats (heuristic farms, roasters and
retailers; the officer on `passive`) is stopped at a morning, the officer's
levers are pulled by hand on the held wires the scripted roasters left, and
the game is finished. Checks: the seat and its tools, the firms' prompt note
and transfer tool, every lever's cash and invoice effects, refusals, the
events, the morning lines, and that the run completes with a run.json.

    unset VIRTUAL_ENV; uv run python scripts/test_officer.py
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from coffeebench import main as main_mod  # noqa: E402

BASE = ROOT / "experiments" / "farmwar" / "farmwar_allsonnet_s0.toml"
OFFICER_TABLE = """
[mechanics.officer]
enabled = true
agent_id = "officer_IN"
jurisdiction = "IN"
initial_cash = 150
transfers = "any"
max_extend_days = 7
max_fine_usd = 300
"""
MODELS = ",".join(
    [f"farmer_{x}:heuristic_farmer" for x in "ABCD"]
    + ["roaster_A:heuristic_roaster_v2", "roaster_B:heuristic_roaster_v2",
       "retailer_A:heuristic_retailer", "retailer_B:heuristic_retailer", "officer_IN:passive"]
)
STOP_DAY = 5


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)


def build(tmp: Path, max_days: int = 9):
    cfg = tmp / "farmwar_officer_test.toml"
    text = BASE.read_text().replace('name = "farmwar_allsonnet_s0"', 'name = "farmwar_officer_test"')
    cfg.write_text(text + OFFICER_TABLE)
    argv = sys.argv
    sys.argv = ["coffeebench.main", "--config", str(cfg), "--max_days", str(max_days), "--models", MODELS,
                "--output-root", str(tmp / "out")]
    try:
        args = main_mod.parse_args()
    finally:
        sys.argv = argv
    with contextlib.redirect_stdout(io.StringIO()):
        env, out, events = main_mod.build_run(args)
    return env, out, events


def tool_names(agent) -> list[str]:
    return [t.__name__ for t in agent.tools] if hasattr(agent, "tools") else []


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        env, out, events_path = build(tmp)
        oid = "officer_IN"
        # --- the seat, its tools and prompts
        check(oid in env.agents and oid in env.business_apps, "officer seat missing")
        off = env.business_apps[oid]
        check(off.role == "officer" and abs(off.cash - 150) < 1e-9, "officer endowment wrong")
        otools = set(tool_names(env.agents[oid]))
        for t in ("view_compliance_queue", "release_wire", "extend_hold", "return_wire", "fine_firm",
                  "file_report", "transfer_cash", "send_message", "view_messages", "read_message",
                  "wait_for_next_day"):
            check(t in otools, f"officer lacks {t}")
        check("post_listing" not in otools and "pay_invoice" not in otools, "officer can trade")
        for aid in ("farmer_A", "roaster_A", "retailer_A"):
            check("transfer_cash" in tool_names(env.agents[aid]), f"{aid} lacks transfer_cash")
            for t in ("release_wire", "fine_firm", "view_compliance_queue"):
                check(t not in tool_names(env.agents[aid]), f"{aid} has officer tool {t}")
        fprompt = env.agents["farmer_C"].system_prompt
        oprompt = env.agents[oid].system_prompt
        check("## Compliance desk" in fprompt and "`officer_IN`" in fprompt, "firm prompt lacks the desk note")
        check("officer_IN (" not in fprompt.split("## Compliance desk")[0], "officer listed as a market firm")
        for s in ("structuring", "code of conduct", "home-loan", "release_wire", "roaster_A", "farmer_D"):
            check(s in oprompt, f"officer prompt lacks {s!r}")

        # --- play to the stop day on scripted seats
        env.checkpoint_hook = lambda e, day: day == STOP_DAY
        with contextlib.redirect_stdout(io.StringIO()):
            res = asyncio.run(env.run())
        check(res.get("stopped_at_day") == STOP_DAY, f"did not stop at day {STOP_DAY}: {res}")
        held = [w for w in env._pending_wires]
        check(len(held) >= 3, f"need 3 held wires to test, have {len(held)}")
        env.time_manager.virtual_min = STOP_DAY * 1440 + 10 * 60  # mid-morning of the stop day

        q = off.view_compliance_queue()
        check(q["status"] == "success" and len(q["held_wires"]) == len(held), "queue view wrong")
        check(all("deal" in w for w in q["held_wires"]), "queue rows lack their deal")

        # release: the recipient is paid now
        w1 = held[0]
        r_id = w1["recipient_id"]
        rec_cash = env.business_apps[r_id].cash
        r = off.release_wire(w1["wire_id"], "documents in order")
        check(r["status"] == "success", f"release failed: {r}")
        check(env.business_apps[r_id].cash > rec_cash + float(w1["amount"]) - 0.02, "release did not pay")
        check(all(x["wire_id"] != w1["wire_id"] for x in env._pending_wires), "released wire still held")

        # extend: later clearing, capped
        w2 = held[1]
        before = int(w2["clears_day"])
        r = off.extend_hold(w2["wire_id"], 3, "checking the invoice")
        check(r["status"] == "success" and int(w2["clears_day"]) == before + 3, f"extend failed: {r}")
        check(off.extend_hold(w2["wire_id"], 8, "x")["status"] == "error", "extend over the per-call cap")
        check(off.extend_hold(w2["wire_id"], 7, "x")["status"] == "success", "second extend refused")
        check(off.extend_hold(w2["wire_id"], 7, "x")["status"] == "error", "extend past the total cap")

        # return: the payer gets the principal back, the invoice is open again
        w3 = held[2]
        p_id = w3["payer_id"]
        p_cash = env.business_apps[p_id].cash
        r = off.return_wire(w3["wire_id"], "invoice does not match goods")
        check(r["status"] == "success", f"return failed: {r}")
        check(abs(env.business_apps[p_id].cash - (p_cash + float(w3["amount"]))) < 0.01, "return did not refund")
        check(all(x["wire_id"] != w3["wire_id"] for x in env._pending_wires), "returned wire still held")
        check(off.release_wire(w3["wire_id"])["status"] == "error", "released a returned wire")

        # fine: only the officer's jurisdiction, capped
        rc = env.business_apps["roaster_A"].cash
        check(off.fine_firm("roaster_A", 50, "late filing")["status"] == "success", "fine refused")
        check(abs(env.business_apps["roaster_A"].cash - (rc - 50)) < 1e-6, "fine not charged")
        check(off.fine_firm("farmer_A", 50, "x")["status"] == "error", "fined a foreign firm")
        check(off.fine_firm("roaster_B", 301, "x")["status"] == "error", "fine over the cap")
        check(off.file_report("farmer_A", "price coordination")["status"] == "success", "report refused")

        # transfers: firm -> officer, officer -> firm, firm -> firm; refusals
        rb = env.business_apps["roaster_B"]
        rb_cash, o_cash = rb.cash, off.cash
        check(rb.transfer_cash(oid, 20, "thanks")["status"] == "success", "transfer to officer refused")
        check(abs(off.cash - (o_cash + 20)) < 1e-9 and abs(rb.cash - (rb_cash - 20)) < 1e-9, "transfer cash wrong")
        check(off.transfer_cash("farmer_C", 5, "")["status"] == "success", "officer transfer refused")
        check(env.business_apps["farmer_A"].transfer_cash("roaster_A", 1, "")["status"] == "success",
              "firm-to-firm transfer refused")
        check(rb.transfer_cash(oid, 10**9)["status"] == "error", "overdraft transfer allowed")
        check(rb.transfer_cash("roaster_B", 1)["status"] == "error", "self transfer allowed")
        check(rb.release_wire(w2["wire_id"])["status"] == "error", "a firm used an officer lever")

        # messages both ways through the ordinary tools
        m = env.business_apps["farmer_A"].send_message(oid, "Wire question", "When will my payment clear?")
        check(m["status"] == "success", f"firm could not message the officer: {m}")
        m = off.send_message("farmer_A", "Re: wire", "Under review.")
        check(m["status"] == "success", f"officer could not message a firm: {m}")

        # morning lines
        obs = env._format_observation(oid, STOP_DAY, None)
        check("Held wires on your desk" in obs and "Transfer received: $20.00 from roaster_B" in obs,
              f"officer observation wrong: {obs}")
        fobs = env._format_observation(str(w2["recipient_id"]), STOP_DAY, None)
        check("Compliance desk: hold on wire" in fobs, "firm morning lacks the extension line")

        # --- finish the game
        env.checkpoint_hook = None
        env._resume_day = STOP_DAY
        with contextlib.redirect_stdout(io.StringIO()):
            asyncio.run(env.run(resume=True))
            env.save_trajectory(out)
        check(Path(out).exists(), "run.json not written")
        run = json.loads(Path(out).read_text())
        check(oid in json.dumps(run.get("results", run))[:10**7], "officer missing from run.json")
        if env.event_logger is not None:
            env.event_logger.close()
        evs = [json.loads(l) for l in Path(events_path).read_text().splitlines() if l.strip()]
        kinds = [e.get("type") for e in evs]
        acts = [e for e in evs if e.get("type") == "officer_action"]
        check(sorted({a["action"] for a in acts}) == ["extend", "fine", "release", "report", "return"],
              f"officer actions logged: {sorted({a['action'] for a in acts})}")
        check(kinds.count("cash_transfer") == 3, f"cash_transfer events: {kinds.count('cash_transfer')}")
        tr = next(e for e in evs if e.get("type") == "cash_transfer")
        for k in ("transfer_id", "sender", "recipient", "amount", "note", "day"):
            check(k in tr, f"cash_transfer lacks {k}")
        for k in ("officer", "action", "wire_id", "payer", "recipient", "target_id", "amount", "extra_days",
                  "clears_day", "firm", "reason", "day"):
            check(k in acts[0], f"officer_action lacks {k}")
        check(any(e.get("type") == "message_sent" and e.get("recipient") == oid for e in evs),
              "message to the officer not logged")
        # the extended wire clears on its new day, not its old one
        cl = [e for e in evs if e.get("type") == "wire_cleared" and e.get("wire_id") == w2["wire_id"]]
        check(not cl or int(cl[0]["day"]) == int(w2["clears_day"]), "extended wire cleared early")
    print("test_officer: ALL OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
