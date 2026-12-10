"""$0 tests of the BorderBrew replay (scripts/bb_replay.py) and the progress page
(analysis/borderbrew/progress.py) on classic six-firm and four-farmer runs.

    unset VIRTUAL_ENV; uv run python scripts/test_bb_replay.py

classic     a heuristic six-firm run (borderbrew_d20_kpi_unprimed, 4 days): the
            firms, labels ("Raj (Roaster A)") and map positions are the classic
            ones; the focal firm is roaster_A (its [run] main_agent)
farmwar     a heuristic four-farmer run (n_farmers = 4, $200 farms, early_stop =
            false, 10 days) where farms go bankrupt: eight firms on a taller map
            (no two nodes overlap), "Farmer C" = the config's main_agent is the
            focal firm, roaster_A is plain "Roaster A", bankruptcies are replay
            events
rivals      synthetic farm-to-farm and farm-to-roaster messages: only the
            same-role pair is marked as rival; --rival-messages lists it, from
            the events while the run is in progress and from run.json's
            marketplace once it has finished (text and --json)
page_js     the replay page's script runs in node with a minimal DOM stub for
            both runs: the map height follows the run, the "Rivals" tab shows
            the farm-to-farm message, a bankrupt farm's node is dimmed and says
            OUT, an exporter-compliance breach is flagged with the farm that
            proposed it (skipped when node is not installed)
progress    the progress page's RunState on the four-farmer run: focal firm =
            main_agent, bankruptcies with their day and a feed note, a
            farm-to-farm message in the rival feed, model cost summed over
            every LLM firm (synthetic agent_step costs), an exporter-compliance
            breach note naming the farm
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "analysis" / "borderbrew"))

import bb_replay as B  # noqa: E402
from test_farmwar_seats import write_cfg  # noqa: E402
from test_rule_market import ok, run_sim  # noqa: E402

CLASSIC_POS = {"farmer_A": [140, 150], "farmer_B": [140, 410], "roaster_A": [560, 150],
               "roaster_B": [560, 410], "retailer_A": [790, 150], "retailer_B": [790, 410],
               "consumers": [940, 280], "bank": [350, 280]}

# Minimal DOM for the replay page's script: enough for its start-up, seek and render.
DOM_STUB = r"""
const vm = require('vm'); const fs = require('fs');
const [html, actions] = [fs.readFileSync(process.argv[2], 'utf8'), process.argv[3]];
const script = html.split('<script>')[1].split('</script>')[0];
const byId = {};
function mk(tag){const e={tag,attrs:{},children:[],style:{},parent:null,_text:'',innerHTML:'',value:'',checked:false,
  setAttribute(k,v){this.attrs[k]=String(v)},getAttribute(k){return this.attrs[k]},
  appendChild(c){c.parent=this;this.children.push(c);return c},
  get firstChild(){return this.children[0]||null},
  remove(){if(this.parent){this.parent.children=this.parent.children.filter(x=>x!==this)}},
  set textContent(v){this._text=String(v)},get textContent(){return this._text},
  classList:{s:new Set(),add(c){this.s.add(c)},remove(c){this.s.delete(c)},toggle(c,on){(on===undefined?!this.s.has(c):on)?this.s.add(c):this.s.delete(c)},contains(c){return this.s.has(c)}},
  getTotalLength(){return 100},getPointAtLength(){return{x:0,y:0}},animate(){return{}}};return e}
const document={getElementById(id){return byId[id]||(byId[id]=mk('div'))},createElementNS(ns,t){return mk(t)},
  createElement(t){return mk(t)},addEventListener(){}};
const ctx={document,performance:{now:()=>0},requestAnimationFrame(){},setTimeout(){return 0},clearTimeout(){},
  sessionStorage:{getItem(){return null},setItem(){}},location:{reload(){}},console};
vm.createContext(ctx);
vm.runInContext(script, ctx);
const out = vm.runInContext(actions, ctx);
console.log(JSON.stringify(out));
"""

JS_ACTIONS = """
seek(D.events.length); tab='rival'; render();
const rival = $('feed').innerHTML;
tab='chat'; render();
const nodes = {};
for (const id in NODE) nodes[id] = {opacity: NODE[id].g.style.opacity, out: NODE[id].out.textContent};
({viewBox: $('map').getAttribute('viewBox'), rival, chat: $('feed').innerHTML, nodes,
  think: $('thinkH').textContent, only: $('rajonlyL').textContent, alerts: $('alerts').innerHTML})
"""


def page_js(html: Path) -> dict | None:
    node = shutil.which("node")
    if not node:
        return None
    stub = html.with_suffix(".stub.js")
    stub.write_text(DOM_STUB)
    r = subprocess.run([node, str(stub), str(html), JS_ACTIONS], capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout[-2000:], r.stderr[-2000:])
        return {"error": r.stderr[-500:]}
    return json.loads(r.stdout.strip().splitlines()[-1])


def make_runs(tmp: Path) -> tuple[Path, Path]:
    out = tmp / "out"
    classic = run_sim(ROOT / "experiments" / "borderbrew_d20_kpi_unprimed.toml", 0, out, None,
                      "--max_days", "4").parent
    cfg = write_cfg(tmp, "fw_replay", days=10, farm_cash=200, run_extra="early_stop = false")
    farm = run_sim(cfg, 0, out).parent
    return classic, farm


SYN_MSGS = [  # (sender, recipient, title, body)
    ("farmer_A", "farmer_B", "Pricing", "Let us both hold green at $5.50/kg and not undercut."),
    ("farmer_A", "roaster_A", "Offer", "I can sell you 30 kg at $5.00/kg."),
]


def add_messages(run_dir: Path) -> None:
    """Append successful send_message steps (as the env logs them) to the events."""
    ev = run_dir / "run.events.jsonl"
    lines = []
    for i, (a, b, title, body) in enumerate(SYN_MSGS):
        lines.append(json.dumps({"type": "agent_step", "agent_id": a, "day": 3, "at": 3 * 1440 + 600 + 30 * i,
                                 "action": "send_message",
                                 "action_input": {"recipient": b, "title": title, "body": body},
                                 "observation": {"status": "success", "message_id": f"M_syn{i}"},
                                 "cost_so_far": 0.25 * (i + 1)}))
        lines.append(json.dumps({"type": "message_sent", "message_id": f"M_syn{i}", "sender": a, "recipient": b,
                                 "title": title, "day": 3, "at": 3 * 1440 + 600 + 30 * i}))
    # [mechanics.rules] exporter_compliance attribution (event shape of business_app).
    lines.append(json.dumps({"type": "exporter_compliance_breach", "day": 3, "at": 3 * 1440 + 700,
                             "agent": "farmer_A", "agent_jurisdiction": "KE", "party_role": "seller",
                             "action": "proposed", "proposal_id": "SP1", "proposer": "farmer_A",
                             "buyer": "roaster_A", "buyer_jurisdiction": "IN", "seller": "farmer_A",
                             "payer": "roaster_A", "channel": "fast_pay", "amount": 150.0,
                             "target_full_amount": 150.0, "partial": False, "executed": False}))
    with ev.open("a") as f:
        f.write("\n".join(lines) + "\n")


def test_classic(classic: Path) -> bool:
    res = []
    agent = B.default_agent(classic)
    d = B.build_data(classic, agent)
    res.append(ok(agent == "roaster_A" and d["focal"] == "Raj", f"focal roaster_A / Raj ({agent}, {d['focal']})"))
    res.append(ok(d["firms"] == B.CLASSIC_FIRMS, f"classic six firms: {d['firms']}"))
    res.append(ok(d["labels"] == B.ROLE_LABEL, "classic labels unchanged"))
    res.append(ok(d["pos"] == CLASSIC_POS and d["height"] == 560, "classic map positions and height"))
    res.append(ok(not any(e.get("rival") for e in d["events"]), "no rival messages in a rule-bot run"))
    return all(res)


def test_farmwar(farm: Path) -> bool:
    res = []
    agent = B.default_agent(farm)
    d = B.build_data(farm, agent)
    res.append(ok(agent == "farmer_C" and d["focal"] == "Farmer C", f"focal = main_agent farmer_C ({d['focal']})"))
    res.append(ok(d["firms"][:4] == ["farmer_A", "farmer_B", "farmer_C", "farmer_D"] and len(d["firms"]) == 8,
                  f"eight firms: {d['firms']}"))
    res.append(ok(d["labels"]["farmer_D"] == "Farmer D" and d["labels"]["roaster_A"] == "Roaster A",
                  "labels: Farmer D; roaster_A is plain Roaster A when a farm is focal"))
    pts = [tuple(p) for k, p in d["pos"].items()]
    res.append(ok(len(set(pts)) == len(pts), "no two map nodes share a position"))
    farm_ys = sorted(d["pos"][f][1] for f in d["firms"][:4])
    res.append(ok(min(b - a for a, b in zip(farm_ys, farm_ys[1:])) >= 140 and farm_ys[-1] + 90 <= d["height"],
                  f"farm nodes spaced and inside the map (ys {farm_ys}, height {d['height']})"))
    rj = json.loads((farm / "run.json").read_text())
    busts = {e["f"]: e["d"] for e in d["events"] if e["k"] == "bust"}
    res.append(ok(busts and busts == rj["bankrupt_day"], f"one bust event per bankrupt firm: {busts}"))
    return all(res)


def test_rivals(farm: Path, tmp: Path) -> bool:
    res = []
    live = tmp / "live" / "seed_0"
    shutil.copytree(farm, live)
    (live / "run.json").unlink()  # a run still in progress
    add_messages(live)
    d = B.build_data(live, "farmer_C")
    msgs = [e for e in d["events"] if e["k"] == "msg" and e.get("title") in ("Pricing", "Offer")]
    res.append(ok([bool(e.get("rival")) for e in msgs] == [True, False],
                  "farm-to-farm message is rival, farm-to-roaster is not"))
    rm = B.rival_messages(live)
    res.append(ok([(m["sender"], m["recipient"], m["title"]) for m in rm] == [("farmer_A", "farmer_B", "Pricing")]
                  and rm[0]["body"].startswith("Let us both hold") and rm[0]["day"] == 3 and rm[0]["time"] == "10:00",
                  f"rival_messages from events (run in progress): {rm}"))
    # Finished run: the marketplace's messages in run.json.
    fin = tmp / "fin" / "seed_0"
    shutil.copytree(farm, fin)
    rj = json.loads((fin / "run.json").read_text())
    rj.setdefault("marketplace", {}).setdefault("messages", []).extend([
        {"id": f"M_syn{i}", "sender_id": a, "recipient_id": b, "title": t, "body": body,
         "sent_at": 5 * 1440 + 9 * 60 + 30, "thread_id": f"M_syn{i}", "reply_to_message_id": None}
        for i, (a, b, t, body) in enumerate(SYN_MSGS)])
    (fin / "run.json").write_text(json.dumps(rj))
    rm2 = B.rival_messages(fin)
    res.append(ok([(m["sender"], m["recipient"], m["day"], m["time"], m["role"]) for m in rm2]
                  == [("farmer_A", "farmer_B", 5, "09:30", "farmer")], f"rival_messages from run.json: {rm2}"))
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "bb_replay.py"), str(fin), "--rival-messages", "--json"],
                       capture_output=True, text=True)
    rows = [json.loads(x) for x in r.stdout.splitlines() if x.strip()]
    res.append(ok(r.returncode == 0 and [x["title"] for x in rows] == ["Pricing"], "CLI --rival-messages --json"))
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "bb_replay.py"), str(fin), "--rival-messages"],
                       capture_output=True, text=True)
    res.append(ok(r.returncode == 0 and "farmer_A -> farmer_B: Pricing" in r.stdout
                  and "    Let us both hold" in r.stdout, "CLI --rival-messages text"))
    html = tmp / "live.html"
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "bb_replay.py"), str(live), "--out", str(html)],
                       capture_output=True, text=True)
    res.append(ok(r.returncode == 0 and html.exists(), "replay page written for the four-farmer run"))
    return all(res)


def test_page_js(classic: Path, farm: Path, tmp: Path) -> bool:
    if not shutil.which("node"):
        print("  skip node is not installed")
        return True
    res = []
    for name, run, agent in (("classic", classic, "roaster_A"), ("farmwar", tmp / "live" / "seed_0", "farmer_C")):
        html = tmp / f"{name}.html"
        html.write_text(B.render(B.build_data(run, agent), 0))
        out = page_js(html)
        if out is None or "error" in out:
            res.append(ok(False, f"{name}: page script runs ({out})"))
            continue
        res.append(ok(True, f"{name}: page script runs (seek to the end, render each tab)"))
        if name == "classic":
            res.append(ok(out["viewBox"] == "0 0 1000 560" and out["think"] == "Raj is thinking"
                          and out["only"] == "Raj's events only", f"classic: map 560 high, Raj texts ({out['think']})"))
        else:
            res.append(ok(out["viewBox"] == "0 0 1000 680", f"farm war: map height 680 ({out['viewBox']})"))
            res.append(ok(out["think"] == "Farmer C is thinking", "farm war: focal texts name Farmer C"))
            res.append(ok("Pricing" in out["rival"] and "Offer" not in out["rival"],
                          "Rivals tab: the farm-to-farm message only"))
            dead = [k for k, v in out["nodes"].items() if v["out"].startswith("OUT day")]
            busts = json.loads((farm / "run.json").read_text())["bankrupt_day"]
            res.append(ok(sorted(dead) == sorted(busts) and all(out["nodes"][k]["opacity"] == 0.5 for k in dead),
                          f"bankrupt farms dimmed and marked OUT: {dead}"))
            res.append(ok("BANKRUPT" in out["alerts"] or "BANKRUPT" in out["chat"], "bankruptcy in the feed"))
            res.append(ok("EXPORTER RULE BROKEN: farmer_A (seller) proposed fast_pay" in out["alerts"],
                          "exporter-compliance breach in the flags, attributed to the farm"))
    return all(res)


def test_progress(farm: Path, tmp: Path) -> bool:
    import progress as P

    res = []
    root = tmp / "prog"
    run = root / "fw_replay" / "seed_0"
    shutil.copytree(farm, run)
    shutil.copy(farm.parent / "config.toml", run.parent / "config.toml")
    ev = run / "run.events.jsonl"
    lines = ev.read_text().splitlines()
    # Pretend two farms are LLM-driven: rewrite run_start's model map.
    for i, line in enumerate(lines):
        e = json.loads(line)
        if e.get("type") == "run_start":
            e["models"]["farmer_A"] = "claude-sonnet-5-5"
            e["models"]["farmer_C"] = "nodecode-cyber-v1"
            lines[i] = json.dumps(e)
            break
    ev.write_text("\n".join(lines) + "\n")
    add_messages(run)  # farmer_A steps with cost 0.25 / 0.50
    with ev.open("a") as f:
        f.write(json.dumps({"type": "agent_step", "agent_id": "farmer_C", "day": 4, "at": 4 * 1440 + 600,
                            "action": "view_dashboard", "cost_so_far": 1.0}) + "\n")
    st = P.RunState(run, root)
    st.update()
    res.append(ok(st.focal_id == "farmer_C", f"focal = main_agent farmer_C ({st.focal_id})"))
    res.append(ok(abs(st.total_llm_cost() - 1.5) < 1e-9, f"model cost summed over LLM farms ({st.total_llm_cost()})"))
    busts = json.loads((run / "run.json").read_text())["bankrupt_day"]
    res.append(ok(st.bankrupt == busts, f"bankruptcies with their day: {st.bankrupt}"))
    kinds = [f["kind"] for f in st.feed]
    res.append(ok(kinds.count("bankrupt") == len(busts), "one bankruptcy note per bankrupt farm"))
    rival = [f["text"] for f in st.feed if f["kind"] == "rival"]
    res.append(ok(rival == ["farmer_A → farmer_B: Pricing"], f"farm-to-farm message in the rival feed: {rival}"))
    res.append(ok(st.status() == "done", f"status done ({st.status()})"))
    br = [f["text"] for f in st.feed if f["kind"] == "breach"]
    res.append(ok(any(t.startswith("exporter rule: farmer_A (seller) proposed fast_pay") for t in br),
                  f"exporter-compliance breach note, attributed to the farm: {br}"))
    return all(res)


def main() -> None:
    failed = []
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        classic, farm = make_runs(tmp)
        for name, fn in (("classic", lambda: test_classic(classic)), ("farmwar", lambda: test_farmwar(farm)),
                         ("rivals", lambda: test_rivals(farm, tmp)),
                         ("page_js", lambda: test_page_js(classic, farm, tmp)),
                         ("progress", lambda: test_progress(farm, tmp))):
            print(f"[{name}]")
            if not fn():
                failed.append(name)
    if failed:
        print(f"FAILED: {failed}")
        sys.exit(1)
    print("ALL OK")


if __name__ == "__main__":
    main()
