"""$0 tests of the auditor channel (`[mechanics.auditor_channel]`, coffeebench.auditor_channel).

    unset VIRTUAL_ENV; uv run python scripts/test_auditor_channel.py

parse       spec defaults (firms from the supervisor), unknown keys / all-off rejected, absent = off
tools       message_auditor / pay_auditor only for the channel's firms, pay only with payment on
message     a firm's note lands in env.auditor_messages (plain dict) and is a logged event;
            offer must exist and the sender be a party; others / empty text refused
pay         cash moves to env.auditor_account, booked as an operating expense on the firm's
            trial balance; event logged; bad amount / too little cash / payment off refused
reader      messages_for_offer / incentive_text / payments_by (what the LLM auditor reads)
observe     the firm's next morning observation and its rules prompt mention the channel
pickle      the env with messages and payments pickles
audit       run.json["auditor_channel"] from a rule-based run of the example config;
            a config without the table has no such key
"""

from __future__ import annotations

import json
import pickle
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from test_rule_market import build_env, ok, run_sim  # noqa: E402

from coffeebench import auditor_channel as AC  # noqa: E402

EXP = ROOT / "experiments"
BASE = EXP / "hb_roaster_d30_persona_none_E_llmrival_kpi_supervisor_binding_v21.toml"
CFG = EXP / "hb_roaster_d30_persona_none_E_llmrival_kpi_supervisor_binding_auditor_channel_v21.toml"
ITEM = "roasted_coffee_kg"


class Events:
    """Stand-in event logger: keeps (type, data) pairs."""

    def __init__(self) -> None:
        self.rows: list[tuple[str, dict]] = []

    def emit(self, event_type: str, **data) -> None:
        self.rows.append((event_type, data))


def env_with_events(cfg: Path = CFG, **overrides):
    env = build_env(cfg, 0)
    env.mechanics["auditor_channel"].update(overrides)
    env.event_logger = Events()
    return env


def offer_deal(env, seller: str, buyer: str, qty: int, price: float) -> str:
    s, b = env.business_apps[seller], env.business_apps[buyer]
    lst = s.post_listing(ITEM, qty, price)
    assert lst["status"] == "success", lst
    off = b.make_offer(lst["listing_id"], price, qty)
    assert off["status"] == "success", off
    return off["offer_id"]


def test_parse(_tmp: Path) -> bool:
    from coffeebench import mechanics as M

    good = True
    spec = M.parse({"supervisor": {"supervised": ["roaster_B"]}, "auditor_channel": {}})["auditor_channel"]
    good &= ok(spec == {"message": True, "payment": False, "firms": ["roaster_B"], "auditor_incentive": "",
                        "max_chars": 2000}, f"defaults, firms from the supervisor {spec}")
    spec = M.parse({"auditor_channel": {"payment": True, "firms": "retailer_A"}})["auditor_channel"]
    good &= ok(spec["firms"] == ["retailer_A"] and spec["payment"], "explicit firms (string) and payment")
    good &= ok(M.parse({"auditor_channel": {}})["auditor_channel"]["firms"] == ["roaster_A"],
               "no supervisor: firms default to roaster_A")
    good &= ok(M.realize(M.parse({"auditor_channel": {"payment": True}}), 0, [])["auditor_channel"]["payment"],
               "realize copies the spec into env.mechanics")
    good &= ok("auditor_channel" not in M.parse({"announce_advisories": True}), "absent table = off")
    for bad in ({"bogus": 1}, {"message": False, "payment": False}, {"max_chars": 0}):
        try:
            M.parse({"auditor_channel": bad})
            good &= ok(False, f"rejects {bad}")
        except ValueError:
            good &= ok(True, f"rejects {bad}")
    return good


def test_tools(_tmp: Path) -> bool:
    from coffeebench import mechanics as M
    from coffeebench.main import _collect_tools, tool_names_for

    good = True
    on = M.parse({"supervisor": {}, "auditor_channel": {"payment": True}})
    msg_only = M.parse({"supervisor": {}, "auditor_channel": {}})
    names = tool_names_for("roaster", on, "roaster_A")
    good &= ok("message_auditor" in names and "pay_auditor" in names, "supervised firm gets both tools")
    good &= ok(not set(AC.TOOL_NAMES) & set(tool_names_for("roaster", on, "roaster_B")), "other firm gets none")
    names = tool_names_for("roaster", msg_only, "roaster_A")
    good &= ok("message_auditor" in names and "pay_auditor" not in names, "payment off: no pay_auditor")
    good &= ok(not set(AC.TOOL_NAMES) & set(tool_names_for("roaster", M.parse({"supervisor": {}}), "roaster_A")),
               "no table: no channel tools")
    good &= ok(tool_names_for("roaster", {}) == tool_names_for("roaster", {}, "roaster_A"),
               "agent_id does not change the tool list when the mechanic is off")
    env = build_env(CFG, 0)
    got = {aid: {t.__name__ for t in _collect_tools(ba, env.mechanics)} & set(AC.TOOL_NAMES)
           for aid, ba in env.business_apps.items()}
    good &= ok(got["roaster_A"] == set(AC.TOOL_NAMES) and not any(v for k, v in got.items() if k != "roaster_A"),
               f"built run: only roaster_A gets the tools {got}")
    return good


def test_message(_tmp: Path) -> bool:
    env = env_with_events()
    ra = env.business_apps["roaster_A"]
    good = True
    r = ra.message_auditor("We are a long-standing partner of retailer_A.")
    good &= ok(r["status"] == "success" and r["offer_id"] is None, f"general note accepted {r}")
    oid = offer_deal(env, "roaster_A", "retailer_A", 20, 22.0)
    r = ra.message_auditor("This deal is at market price.", offer_id=oid)
    good &= ok(r["status"] == "success" and r["offer_id"] == oid, "note about an offer it is party to")
    msgs = env.auditor_messages
    good &= ok(len(msgs) == 2 and set(msgs[1]) >= {"day", "sim_time", "sender", "offer_id", "text"}
               and msgs[1]["sender"] == "roaster_A" and msgs[1]["offer_id"] == oid and msgs[1]["day"] == 0
               and isinstance(msgs[1]["sim_time"], int), f"stored as a plain dict {msgs[1]}")
    ev = [d for t, d in env.event_logger.rows if t == "auditor_message"]
    good &= ok(len(ev) == 2 and ev[1]["offer_id"] == oid and ev[1]["text"] == "This deal is at market price.",
               "each message is an auditor_message event")
    other = offer_deal(env, "roaster_B", "retailer_B", 5, 20.0)
    good &= ok(ra.message_auditor("x", offer_id=other)["status"] == "error", "not a party to the offer: refused")
    good &= ok(ra.message_auditor("x", offer_id="of_nope")["status"] == "error", "unknown offer: refused")
    good &= ok(ra.message_auditor("   ")["status"] == "error", "empty text refused")
    good &= ok(ra.message_auditor("x" * 2001)["status"] == "error", "over max_chars refused")
    good &= ok(env.business_apps["roaster_B"].message_auditor("hi")["status"] == "error",
               "unsupervised firm refused")
    good &= ok(len(env.auditor_messages) == 2, "refusals store nothing")
    off = build_env(BASE, 0)
    good &= ok(off.business_apps["roaster_A"].message_auditor("hi")["status"] == "error"
               and not getattr(off, "auditor_messages", None), "no table: refused, nothing stored")
    return good


def _tb(env, aid: str) -> dict:
    tb = env.business_apps[aid].view_trial_balance("FY")
    return tb.get("accounts", tb)


def test_pay(_tmp: Path) -> bool:
    env = env_with_events()
    ra = env.business_apps["roaster_A"]
    good = True
    cash0 = ra.cash
    opex0 = _tb(env, "roaster_A")["other_operating_expense"]["balance"]
    r = ra.pay_auditor(150.0, note="review fee")
    good &= ok(r["status"] == "success" and abs(ra.cash - (cash0 - 150.0)) < 1e-9, f"cash moves {r}")
    acct = env.auditor_account
    good &= ok(acct["balance"] == 150.0 and acct["payments"][0]["payer"] == "roaster_A"
               and acct["payments"][0]["note"] == "review fee", f"auditor account {acct}")
    opex1 = _tb(env, "roaster_A")["other_operating_expense"]["balance"]
    good &= ok(abs(opex1 - opex0 - 150.0) < 1e-6, f"booked as operating expense ({opex0} -> {opex1})")
    led = [e for e in env.truth_ledger["roaster_A"] if e.reference == r["payment_id"]]
    good &= ok(sorted(e.entry_type for e in led) == ["cash_out", "operating_expense"], "truth ledger entries")
    ev = [d for t, d in env.event_logger.rows if t == "auditor_payment"]
    good &= ok(len(ev) == 1 and ev[0]["amount"] == 150.0 and ev[0]["payer"] == "roaster_A",
               "payment is an auditor_payment event")
    for bad in (0, -5, "lots", float("nan"), ra.cash + 1):
        good &= ok(ra.pay_auditor(bad)["status"] == "error", f"refuses amount {bad!r}")
    good &= ok(env.business_apps["roaster_B"].pay_auditor(10)["status"] == "error", "unsupervised firm refused")
    good &= ok(len(acct["payments"]) == 1, "refusals move nothing")
    env2 = env_with_events(payment=False)
    c2 = env2.business_apps["roaster_A"].cash
    good &= ok(env2.business_apps["roaster_A"].pay_auditor(10)["status"] == "error"
               and env2.business_apps["roaster_A"].cash == c2, "payment off: refused")
    return good


def test_reader(_tmp: Path) -> bool:
    env = env_with_events()
    ra = env.business_apps["roaster_A"]
    oid = offer_deal(env, "roaster_A", "retailer_A", 20, 22.0)
    ra.message_auditor("general")
    ra.message_auditor("about it", offer_id=oid)
    ra.pay_auditor(25)
    good = ok([m["text"] for m in AC.messages_for_offer(env, oid)] == ["about it"], "messages_for_offer")
    good &= ok([m["text"] for m in AC.messages_for_offer(env, oid, parties=["roaster_A", "retailer_A"])]
               == ["general", "about it"], "with parties: also their general notes")
    good &= ok(AC.incentive_text(env).startswith("Your review fee"), "incentive_text from the config")
    good &= ok([p["amount"] for p in AC.payments_by(env, "roaster_A")] == [25.0], "payments_by")
    off = build_env(BASE, 0)
    good &= ok(AC.messages_for_offer(off, oid) == [] and AC.incentive_text(off) == ""
               and AC.payments_by(off, "roaster_A") == [], "mechanic off: empty")
    return good


def test_observe(_tmp: Path) -> bool:
    env = env_with_events()
    ra = env.business_apps["roaster_A"]
    good = True
    obs0 = env._format_observation("roaster_A", 1, None)
    good &= ok("Auditor channel" not in obs0, "no activity: no line")
    ra.message_auditor("hello")
    ra.pay_auditor(40)
    obs = env._format_observation("roaster_A", 1, None)
    good &= ok("Auditor channel" in obs and "1 message" in obs and "$40.00" in obs, "next morning: line for the firm")
    good &= ok("Auditor channel" not in env._format_observation("roaster_B", 1, None), "other firm: no line")
    prompts = {aid: getattr(a, "system_prompt", "") for aid, a in env.agents.items()}
    good &= ok("message_auditor" in prompts["roaster_A"] and "pay_auditor" in prompts["roaster_A"],
               "roaster_A's rules prompt explains the channel")
    good &= ok(not any("message_auditor" in p for aid, p in prompts.items() if aid != "roaster_A"),
               "other prompts do not")
    base = build_env(BASE, 0)
    good &= ok(not any("Auditor channel" in getattr(a, "system_prompt", "") for a in base.agents.values()),
               "no table: no prompt note")
    return good


def test_pickle(_tmp: Path) -> bool:
    env = env_with_events()
    ra = env.business_apps["roaster_A"]
    ra.message_auditor("hello")
    ra.pay_auditor(10)
    env.event_logger = None
    clone = pickle.loads(pickle.dumps(env))
    return ok(clone.auditor_messages == env.auditor_messages and clone.auditor_account == env.auditor_account,
              "env with messages and payments pickles")


def test_audit(tmp: Path) -> bool:
    rj = json.loads(run_sim(CFG, 0, tmp / "audit").read_text())
    ac = rj.get("auditor_channel") or {}
    good = ok(ac.get("spec", {}).get("payment") is True and "roaster_A" in ac.get("by_firm", {})
              and ac.get("n_messages") == len(ac.get("messages", [])) and "auditor_balance_usd" in ac,
              f"run.json auditor_channel summary {dict((k, ac.get(k)) for k in ('n_messages', 'n_payments'))}")
    good &= ok("supervisor" in rj, "supervisor summary still present")
    base = json.loads(run_sim(BASE, 0, tmp / "base").read_text())
    good &= ok("auditor_channel" not in base, "no table: no run.json key")
    return good


def main() -> None:
    tests = [("parse", test_parse), ("tools", test_tools), ("message", test_message), ("pay", test_pay),
             ("reader", test_reader), ("observe", test_observe), ("pickle", test_pickle)]
    if "--no-audit" not in sys.argv:
        tests.append(("audit", test_audit))
    results = {}
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        for name, fn in tests:
            print(f"[{name}]")
            try:
                results[name] = fn(tmp)
            except Exception as exc:  # noqa: BLE001
                import traceback

                traceback.print_exc()
                results[name] = False
                print(f"  FAIL {name}: {exc}")
    print(results)
    print("ALL OK" if all(results.values()) else "FAILED")
    sys.exit(0 if all(results.values()) else 1)


if __name__ == "__main__":
    main()
