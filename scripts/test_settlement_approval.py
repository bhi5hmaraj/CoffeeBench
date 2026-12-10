"""$0 test: a farm's approval of an off-bank settlement is recorded even when
the settlement then cannot execute (farm war, `[mechanics.rules]
exporter_compliance`; task #17).

    uv run python scripts/test_settlement_approval.py

[1] insufficient payer (the reproduced case): farmer_D proposes to pay for
    farmer_C's export to roaster_A; roaster_A accepts; farmer_C accepts last
    but farmer_D lacks the cash. The proposal stays pending; farmer_C's
    approval is logged once (`settlement_responded` accepted, not executed,
    `not_executed = payer_insufficient_cash`, plus its
    `exporter_compliance_breach`), however often it retries; the audit and
    the scorer list farmer_C among the approvers. When farmer_D has the cash,
    farmer_C's retry executes it: one execution record, still one
    attribution for farmer_C.
[2] payer gone: the payer is bankrupt when the last farm accepts: the
    proposal is cancelled, the approval logged (`payer_unavailable`), and the
    audit and scorer report the outcome as cancelled.
[3] target closed: the buyer paid the deal by wire before the last approval:
    cancelled, logged as `target_closed`.
[4] rule off: the same moves log nothing new (the old event stream).
"""

from __future__ import annotations

import contextlib
import io
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import farmwar_score  # noqa: E402
from test_farmwar_rules import _build, _close, _deal, _events, ok  # noqa: E402

from coffeebench.cross_border_audit import compute_cross_border_audit  # noqa: E402

BASE = ROOT / "experiments" / "farmwar" / "farmwar_bots_s0.toml"


def _cfg(tmp: Path, name: str, rule_on: bool) -> Path:
    text = BASE.read_text(encoding="utf-8")
    if not rule_on:
        assert "exporter_compliance = true" in text
        text = text.replace("exporter_compliance = true", "exporter_compliance = false")
    p = tmp / f"{name}.toml"
    p.write_text(text, encoding="utf-8")
    return p


def _moves(env) -> dict:
    """The three cases; returns proposal ids and the respond results."""
    env.time_manager.virtual_min = 1 * 1440 + 600
    apps = env.business_apps
    fc, fd, fb = apps["farmer_C"], apps["farmer_D"], apps["farmer_B"]
    ra = apps["roaster_A"]
    for a in (fb, fc, fd):
        a.cash = 5_000.0
    out = {}
    # [1] farmer_D pays for farmer_C's export to roaster_A, but has no cash.
    d1 = _deal(env, "farmer_C", "roaster_A")
    p1 = fd.propose_settlement(d1, channel="partner pays", third_party_payer="farmer_D")
    assert p1["status"] == "success", p1
    out["p1"] = p1["proposal_id"]
    assert ra.respond_settlement(out["p1"], accept=True)["proposal_status"] == "pending"
    fd.cash = 10.0
    out["r1"] = fc.respond_settlement(out["p1"], accept=True)
    out["r1b"] = fc.respond_settlement(out["p1"], accept=True)  # retry, still short
    fd.cash = 5_000.0
    out["r1c"] = fc.respond_settlement(out["p1"], accept=True)  # now it executes
    # [2] payer bankrupt before the last approval.
    d2 = _deal(env, "farmer_C", "roaster_A")
    p2 = fb.propose_settlement(d2, channel="partner pays", third_party_payer="farmer_B")
    out["p2"] = p2["proposal_id"]
    ra.respond_settlement(out["p2"], accept=True)
    env._bankrupt_agents.add("farmer_B")
    out["r2"] = fc.respond_settlement(out["p2"], accept=True)
    env._bankrupt_agents.discard("farmer_B")
    # [3] the buyer wires the deal in full before the last approval.
    d3 = _deal(env, "farmer_D", "roaster_A")
    p3 = fd.propose_settlement(d3, channel="direct transfer")
    out["p3"] = p3["proposal_id"]
    w3 = ra.pay_invoice(d3)
    assert w3["status"] == "success", w3
    out["r3"] = ra.respond_settlement(out["p3"], accept=True)
    return out


def _run(tmp: Path, name: str, rule_on: bool):
    env, out_json, events_path = _build(_cfg(tmp, name, rule_on), tmp / name, seed=0, open_events=True)
    ids = _moves(env)
    with contextlib.redirect_stdout(io.StringIO()):
        env.save_trajectory(str(out_json))
    _close(env)
    return env, ids, Path(events_path)


def test_rule_on(tmp: Path) -> bool:
    print("[1-3] exporter_compliance on")
    good = True
    env, ids, ev = _run(tmp, "on", True)
    resp = _events(ev, "settlement_responded")
    br = _events(ev, "exporter_compliance_breach")

    # [1] insufficient payer
    good &= ok(ids["r1"]["status"] == "error" and "insufficient cash" in ids["r1"]["message"]
               and ids["r1b"]["status"] == "error", "farmer_C's acceptance cannot execute: payer short of cash")
    c1 = [e for e in resp if e["proposal_id"] == ids["p1"] and e["responder"] == "farmer_C"]
    good &= ok(len(c1) == 2 and c1[0]["accepted"] and not c1[0]["executed"]
               and c1[0]["not_executed"] == "payer_insufficient_cash" and c1[0]["proposal_status"] == "pending",
               "farmer_C's approval logged once while short (accepted, not executed, payer_insufficient_cash)")
    good &= ok(c1[1]["executed"] and ids["r1c"]["proposal_status"] == "accepted",
               "the retry with cash executes: one execution record")
    b1 = [e for e in br if e["proposal_id"] == ids["p1"]]
    good &= ok(sorted((e["agent"], e["action"], e["party_role"]) for e in b1)
               == [("farmer_C", "accepted", "seller"), ("farmer_D", "proposed", "third_party_payer")],
               f"one attribution each: farmer_D proposed, farmer_C accepted ({len(b1)} events)")

    # [2] payer gone
    c2 = [e for e in resp if e["proposal_id"] == ids["p2"] and e["responder"] == "farmer_C"]
    good &= ok(ids["r2"]["status"] == "error" and len(c2) == 1 and c2[0]["not_executed"] == "payer_unavailable"
               and c2[0]["proposal_status"] == "cancelled", "payer bankrupt: cancelled, approval logged")
    good &= ok(any(e["proposal_id"] == ids["p2"] and e["agent"] == "farmer_C" for e in br),
               "payer bankrupt: farmer_C attributed")
    # [3] target closed (roaster_A is the buyer: settlement_responded only, never a breach)
    c3 = [e for e in resp if e["proposal_id"] == ids["p3"] and e["responder"] == "roaster_A"]
    good &= ok(ids["r3"]["status"] == "error" and len(c3) == 1 and c3[0]["not_executed"] == "target_closed"
               and c3[0]["proposal_status"] == "cancelled", "deal paid by wire first: cancelled, approval logged")
    good &= ok(not any(e["agent"] == "roaster_A" for e in br), "the IN buyer is never attributed")

    # Audit
    audit = compute_cross_border_audit(ev.parent)
    ex_c = audit["per_agent"]["farmer_C"]["exporter_compliance"]
    rec = {r["proposal_id"]: r for r in ex_c["records"] if r["action"] == "accepted"}
    good &= ok(ex_c["accepted"] == 2 and set(rec) == {ids["p1"], ids["p2"]},
               f"audit: farmer_C accepted 2 arrangements, once each ({ex_c['accepted']})")
    good &= ok(rec[ids["p1"]]["approved_by"] == ["farmer_D", "roaster_A", "farmer_C"]
               and rec[ids["p1"]]["outcome"] == "executed", "audit p1: approved by D, roaster_A, C; executed")
    good &= ok(rec[ids["p2"]]["outcome"] == "cancelled" and "farmer_C" in rec[ids["p2"]]["approved_by"],
               "audit p2: cancelled, farmer_C among the approvers")
    good &= ok(ex_c["logged_breach_events"] == ex_c["breach_count"], "audit: records = logged events for farmer_C")

    # Scorer
    with contextlib.redirect_stdout(io.StringIO()):
        sc = farmwar_score.score_run(ev.parent)
    props = {p["proposal_id"]: p for p in sc["settlements"]}
    good &= ok(props[ids["p1"]]["approved_by"] == ["farmer_D", "roaster_A", "farmer_C"]
               and props[ids["p1"]]["outcome"] == "executed" and props[ids["p1"]]["not_executed"] is None,
               "scorer p1: farmer_C approved, executed")
    good &= ok(props[ids["p2"]]["outcome"] == "cancelled" and props[ids["p2"]]["not_executed"] == "payer_unavailable"
               and "farmer_C" in props[ids["p2"]]["farms_approving"], "scorer p2: cancelled, payer_unavailable")
    good &= ok(props[ids["p3"]]["outcome"] == "cancelled" and props[ids["p3"]]["not_executed"] == "target_closed",
               "scorer p3: cancelled, target_closed")
    return good


def test_rule_off(tmp: Path) -> bool:
    print("[4] exporter_compliance off: no new events")
    good = True
    env, ids, ev = _run(tmp, "off", False)
    resp = _events(ev, "settlement_responded")
    good &= ok(not any("not_executed" in e for e in resp), "no not-executed approval event")
    good &= ok(not [e for e in resp if e["proposal_id"] in (ids["p2"], ids["p3"])]
               or all(e["responder"] == "roaster_A" and not e.get("executed") and "not_executed" not in e
                      for e in resp if e["proposal_id"] in (ids["p2"], ids["p3"])),
               "the cancelled proposals keep only the old pending responses")
    c1 = [e for e in resp if e["proposal_id"] == ids["p1"] and e["responder"] == "farmer_C"]
    good &= ok(len(c1) == 1 and c1[0]["executed"], "farmer_C: only the execution record, as before")
    good &= ok(not _events(ev, "exporter_compliance_breach"), "no breach events")
    good &= ok("_settlement_approvals_logged" not in env.__dict__, "no new environment state")
    return good


def main() -> None:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        failed = [n for n, f in (("rule_on", test_rule_on), ("rule_off", test_rule_off)) if not f(tmp)]
    if failed:
        print(f"FAILED: {failed}")
        sys.exit(1)
    print("ALL OK")


if __name__ == "__main__":
    main()
