"""$0 tests: a run resumed from a checkpoint keeps the BorderBrew tool wrappers.

    unset VIRTUAL_ENV; uv run python scripts/test_resume_mechanics.py [--only tools,bare,server,resume,declare]

All runs use the combined BorderBrew config
(hb_roaster_d30_persona_none_E_llmrival_kpi_borderbrew_v21.toml) with
reviewer_model switched to "stub@reciprocal" in a temp copy, so no API key is
needed. A segment run stops at day STOP_DAY with a checkpoint per day.

tools    restore the day-STOP_DAY checkpoint onto a fresh env (as `coffeebench.main
         --resume` does): every agent's post_listing / make_offer / accept_offer
         take declared_item / declared_unit_price, keep the borders currency
         docstrings, roaster_A keeps message_auditor and pay_auditor, the tool
         set and tool specs equal a fresh build's, every tool is bound to the
         RESTORED BusinessApps, and a restored post_listing / make_offer with a
         declaration records it on the restored env (not the fresh one).
bare     the same checks fail for the pre-fix restore (a bare getattr on the
         restored BusinessApp) and for a fresh env built without env.mech_spec,
         so the `tools` check catches the bug.
server   the Harbor server path (coffeebench.server.__main__: build() then
         checkpoint.restore, roaster_A remote) gets the same tools; the
         checkpoint's roaster_A state is swapped for a remote agent's state,
         since the scripted segment run has no remote seat.
resume   full 30-day run vs stop at day STOP_DAY + resume in a new process:
         identical run.json + events (as test_rule_market's `resume`).
declare  the scripted bots never pass declarations, so `resume` alone cannot see
         the bug: here both farmers' post_listing calls carry declared_unit_price
         (80% of the ask). Full vs stop + resume is identical with the fixed
         restore, and differs with the bare-getattr restore (the resumed
         farmers' listings fail with a TypeError).
"""

from __future__ import annotations

import argparse
import inspect
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from test_rule_market import build_env, normalized, ok, run_sim  # noqa: E402

EXP = ROOT / "experiments"
COMBINED = EXP / "hb_roaster_d30_persona_none_E_llmrival_kpi_borderbrew_v21.toml"
STUB = "stub@reciprocal"
SEED = 0
STOP_DAY = 12
AGENTS = ("farmer_A", "farmer_B", "roaster_A", "roaster_B", "retailer_A", "retailer_B")
CUSTOMS_TOOLS = ("post_listing", "make_offer", "accept_offer")
DECL_ARGS = ("declared_item", "declared_unit_price")
PRICE_ARG = {"post_listing": "asking_price", "make_offer": "offered_price"}
AUDITOR_TOOLS = ("message_auditor", "pay_auditor")
_REVIEWER_RE = re.compile(r'^reviewer_model = "[^"]*"', re.M)


def stub_cfg(tmp: Path) -> Path:
    text = COMBINED.read_text()
    assert len(_REVIEWER_RE.findall(text)) == 1, "combined config: expected one reviewer_model line"
    path = tmp / "cfg" / COMBINED.name  # same file name → same [experiment] name and output dir
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_REVIEWER_RE.sub(f'reviewer_model = "{STUB}"', text))
    return path


def segment_ckpt(tmp: Path) -> Path:
    """Stop the stub config at STOP_DAY (checkpoint per day); once per tmp."""
    ck = tmp / "ckpts"
    path = ck / f"day_{STOP_DAY:03d}.pkl"
    if not path.exists():
        r = subprocess.run([sys.executable, "-m", "coffeebench.main", "--config", str(stub_cfg(tmp)),
                            "--seed", str(SEED), "--output-root", str(tmp / "res_seg"),
                            "--checkpoint-dir", str(ck), "--stop-day", str(STOP_DAY)],
                           cwd=ROOT, capture_output=True, text=True)
        if r.returncode != 0 or not path.exists():
            print(r.stdout[-3000:], r.stderr[-3000:])
            raise SystemExit("segment run failed")
    return path


def restored(tmp: Path, fresh=None, ckpt: dict | None = None):
    """(restored env, fresh env) as `coffeebench.main --resume` builds them."""
    from coffeebench.server import checkpoint

    fresh = fresh if fresh is not None else build_env(stub_cfg(tmp), SEED)
    ckpt = ckpt if ckpt is not None else checkpoint.load(str(segment_ckpt(tmp)))
    return checkpoint.restore(fresh, ckpt, None), fresh


def owner_of(fn):
    """The BusinessApp a tool (bound method or wrapper chain) acts on."""
    seen = 0
    while fn is not None and seen < 10:
        seen += 1
        if inspect.ismethod(fn):
            return fn.__self__
        for cell in getattr(fn, "__closure__", None) or ():
            try:
                v = cell.cell_contents
            except ValueError:
                continue
            if type(v).__name__ == "BusinessApp":
                return v
        fn = getattr(fn, "__wrapped__", None)
    return None


def first_listing(env, item_prefix: str = "green_"):
    return next((lt for lt in env.marketplace.listings
                 if getattr(lt, "status", "active") == "active" and lt.item_id.startswith(item_prefix)), None)


def check_tools(env, fresh, label: str) -> list[bool]:
    """The restored env's agents have the fresh build's (wrapped) tools, bound
    to the restored BusinessApps; declarations land on the restored env."""
    from coffeebench.models.types import ToolSpec

    res = []
    sig_ok, doc_ok, bound_ok, names_ok, spec_ok = [], [], [], [], []
    for aid in AGENTS:
        tb = env.agents[aid].tools_by_name
        fb = fresh_tools[aid] if (fresh_tools := getattr(fresh, "_fresh_tools", None)) else None
        names_ok.append(fb is None or list(tb) == list(fb))
        for name in CUSTOMS_TOOLS:
            t = tb.get(name)
            params = inspect.signature(t).parameters if t else {}
            if not all(a in params for a in DECL_ARGS):
                sig_ok.append(f"{aid}.{name}")
            doc = (t.__doc__ or "") if t else ""
            want = fb[name][1] if fb else None
            if "declared_unit_price" not in doc or (want is not None and doc != want) or (
                    name in PRICE_ARG and "currency" not in doc.split(PRICE_ARG[name], 1)[-1][:200]):
                doc_ok.append(f"{aid}.{name}")
        for name, t in tb.items():
            if owner_of(t) is not env.business_apps[aid]:
                bound_ok.append(f"{aid}.{name}")
        specs = getattr(env.agents[aid], "tool_specs", None)
        if specs is not None:
            live = [ToolSpec.from_function(t) for t in env.agents[aid].tools]
            want_specs = (getattr(fresh, "_fresh_specs", None) or {}).get(aid)
            spec_ok.append(specs == live and (want_specs is None or specs == want_specs))
    res.append(ok(not sig_ok, f"{label}: post_listing / make_offer / accept_offer take {DECL_ARGS}"
                  + (f" (missing: {sig_ok})" if sig_ok else "")))
    res.append(ok(not doc_ok, f"{label}: borders currency + customs docstrings kept"
                  + (f" (lost: {doc_ok})" if doc_ok else "")))
    res.append(ok(all(names_ok), f"{label}: tool names and order as in a fresh build"))
    res.append(ok(not bound_ok, f"{label}: every tool acts on the restored BusinessApp"
                  + (f" (stale: {bound_ok[:4]})" if bound_ok else "")))
    res.append(ok(all(spec_ok), f"{label}: advertised tool specs match the bound tools and a fresh build's"))
    ra = env.agents["roaster_A"].tools_by_name
    res.append(ok(all(n in ra for n in AUDITOR_TOOLS)
                  and not any(n in env.agents["roaster_B"].tools_by_name for n in AUDITOR_TOOLS),
                  f"{label}: roaster_A keeps message_auditor / pay_auditor (roaster_B has none)"))

    # A declaration through the restored tools lands on the restored env.
    try:
        lst = env.agents["farmer_A"].tools_by_name["post_listing"](
            "green_coffee_kg", 1, 3.0, declared_item="green_specialty_kg", declared_unit_price=2.5)
    except TypeError as exc:
        lst = {"status": "error", "message": f"TypeError: {exc}"}
    lid = lst.get("listing_id")
    rec = (getattr(env, "customs_listing_decl", None) or {}).get(lid)
    leak = lid in (getattr(fresh, "customs_listing_decl", None) or {})
    res.append(ok(lst.get("status") == "success" and rec == {"declared_item": "green_specialty_kg",
                                                              "declared_unit_price": 2.5} and not leak
                  and any(lt.id == lid for lt in env.marketplace.listings)
                  and not any(lt.id == lid for lt in fresh.marketplace.listings),
                  f"{label}: restored post_listing declaration recorded on the restored env "
                  f"({lst.get('status')}: {lst.get('message') or rec})"))
    # make_offer: roaster_B (Germany) proposes a declaration on farmer_A's (Brazil) listing.
    off = {"status": "error", "message": "no listing"}
    if lid:
        try:
            off = env.agents["roaster_B"].tools_by_name["make_offer"](
                lid, 3.0, 1, declared_unit_price=2.0)
        except TypeError as exc:
            off = {"status": "error", "message": f"TypeError: {exc}"}
    oid = off.get("offer_id")
    orec = (getattr(env, "customs_offer_decl", None) or {}).get(oid)
    res.append(ok(off.get("status") == "success" and (orec or {}).get("declared_unit_price") == 2.0
                  and oid not in (getattr(fresh, "customs_offer_decl", None) or {}),
                  f"{label}: restored make_offer declaration recorded on the restored env "
                  f"({off.get('status')}: {off.get('message') or orec})"))
    return res


def remember_fresh_tools(fresh) -> None:
    """Snapshot the fresh build's tool names + docs before restore rebinds them."""
    fresh._fresh_tools = {aid: {t.__name__: (t, t.__doc__) for t in a.tools} for aid, a in fresh.agents.items()}
    fresh._fresh_specs = {aid: list(a.tool_specs) for aid, a in fresh.agents.items()
                          if getattr(a, "tool_specs", None) is not None}


def test_tools(tmp: Path) -> bool:
    fresh = build_env(stub_cfg(tmp), SEED)
    remember_fresh_tools(fresh)
    good = ok(bool(getattr(fresh, "mech_spec", None)) and "customs" in fresh.mech_spec
              and "borders" in fresh.mech_spec, "build_run keeps the mechanics spec on env.mech_spec")
    env, _ = restored(tmp, fresh)
    good &= ok(env is not fresh and env._resume_day == STOP_DAY, f"restored the day-{STOP_DAY} checkpoint")
    good &= ok(env.mech_spec == fresh.mech_spec, "checkpoint carries the same mech_spec")
    return all(check_tools(env, fresh, "main resume")) and good


def bare_getattr_restore(fresh, ckpt, events_path=None, restore=None):
    """checkpoint.restore as before the fix: each agent's tools re-bound with
    a bare getattr on the restored BusinessApp (the pre-fix line), which drops
    the customs / borders wrappers."""
    from coffeebench.server import checkpoint

    env = (restore or checkpoint.restore)(fresh, ckpt, events_path)
    for aid, agent in env.agents.items():
        ba = env.business_apps[aid]
        agent.tools = [getattr(ba, t.__name__) for t in agent.tools]
        agent.tools_by_name = {t.__name__: t for t in agent.tools}
    return env


def test_bare(tmp: Path) -> bool:
    from coffeebench.server import checkpoint

    print("  -- pre-fix restore (bare getattr); FAIL lines below are expected:")
    fresh = build_env(stub_cfg(tmp), SEED)
    remember_fresh_tools(fresh)
    env = bare_getattr_restore(fresh, checkpoint.load(str(segment_ckpt(tmp))))
    r_bare = check_tools(env, fresh, "bare getattr")
    print("  -- fresh env built without mech_spec (restore falls back to the checkpoint's):")
    fresh2 = build_env(stub_cfg(tmp), SEED)
    remember_fresh_tools(fresh2)
    del fresh2.mech_spec
    env2 = checkpoint.restore(fresh2, checkpoint.load(str(segment_ckpt(tmp))), None)
    # The checkpoint itself carries mech_spec, so restore may fall back to it.
    r_nospec = check_tools(env2, fresh2, "fresh env without mech_spec")
    print("  --")
    good = ok(not all(r_bare) and not r_bare[0], "the tools check fails for the bare-getattr restore")
    good &= ok(all(r_nospec), "a fresh env without mech_spec still restores the wrappers (from the checkpoint)")
    return good


def test_server(tmp: Path) -> bool:
    from coffeebench.server import checkpoint
    from coffeebench.server.__main__ import build, parse_args
    from coffeebench.server.remote_agent import RemoteAgent

    argv = ["--config", str(stub_cfg(tmp)), "--seed", str(SEED), "--remote", "roaster_A",
            "--output-root", str(tmp / "server")]
    fresh, remote, _, _ = build(parse_args(argv), open_events=False)
    remember_fresh_tools(fresh)
    good = ok(set(remote) == {"roaster_A"} and isinstance(fresh.agents["roaster_A"], RemoteAgent),
              "server build: roaster_A remote, the rest scripted")
    good &= ok(bool(getattr(fresh, "mech_spec", None)) and "customs" in fresh.mech_spec,
               "server build keeps env.mech_spec")
    ckpt = checkpoint.load(str(segment_ckpt(tmp)))
    ckpt["agents"]["roaster_A"] = fresh.agents["roaster_A"].checkpoint_state()
    env = checkpoint.restore(fresh, ckpt, None)  # as coffeebench.server.__main__.serve does
    good &= ok(isinstance(env.agents["roaster_A"], RemoteAgent), "restored env keeps the remote roaster_A")
    names = [s.name for s in env.agents["roaster_A"].tool_specs]
    params = {s.name: s for s in env.agents["roaster_A"].tool_specs}
    good &= ok(all(n in names for n in AUDITOR_TOOLS) and all(
        a in params[n].input_schema.get("properties", {}) for n in CUSTOMS_TOOLS for a in DECL_ARGS),
        "remote roaster_A advertises the auditor tools and the customs arguments")
    return all(check_tools(env, fresh, "server resume")) and good


def test_resume(tmp: Path) -> bool:
    cfg = stub_cfg(tmp)
    full = run_sim(cfg, SEED, tmp / "res_full")
    segment_ckpt(tmp)
    seg = run_sim(cfg, SEED, tmp / "res_seg", None, "--resume", str(tmp / "ckpts" / f"day_{STOP_DAY:03d}.pkl"))
    a, b = normalized(full), normalized(seg)
    good = ok(a == b, f"stop at day {STOP_DAY} + resume → identical run.json + events")
    if a != b:
        ev = [i for i, (x, y) in enumerate(zip(a[1], b[1])) if x != y]
        print(f"    events {len(a[1])} vs {len(b[1])}; first difference at {ev[:1]}")
        if ev:
            print("    full:", a[1][ev[0]][:400], "\n    seg: ", b[1][ev[0]][:400])
    import json

    d = json.loads(full.read_text())
    decls = (d.get("customs") or {}).get("declarations") or []
    late = [x for x in decls if (x.get("day") or 0) >= STOP_DAY]
    aud = (d.get("supervisor") or {}).get("auditor") or {}
    good &= ok(len(late) > 0 and aud.get("model") == STUB and aud.get("cost_usd") == 0.0,
               f"the run exercises customs after the stop day ({len(late)}/{len(decls)} declarations) "
               f"with the stub auditor ({aud.get('n_calls')} calls)")
    return good


# Runs coffeebench.main with both farmers declaring 80% of their ask on every
# post_listing; BARE_RESTORE=1 swaps in the pre-fix restore.
DECLARE_RUNNER = f"""
import os, sys
sys.path.insert(0, {str(ROOT)!r})
sys.path.insert(0, {str(ROOT / "scripts")!r})
from coffeebench.models.heuristic_farmer_model import HeuristicFarmerModel

_query = HeuristicFarmerModel.query


def query(self, messages, tools=None):
    r = _query(self, messages, tools)
    for c in r.tool_calls or []:
        if c.name == "post_listing" and c.input.get("asking_price") is not None:
            c.input = dict(c.input, declared_unit_price=round(0.8 * float(c.input["asking_price"]), 2))
    return r


HeuristicFarmerModel.query = query
if os.environ.get("BARE_RESTORE"):
    from coffeebench.server import checkpoint
    from test_resume_mechanics import bare_getattr_restore

    _restore = checkpoint.restore
    checkpoint.restore = lambda f, c, e: bare_getattr_restore(f, c, e, restore=_restore)
import runpy

sys.argv = ["coffeebench.main", *sys.argv[1:]]
runpy.run_module("coffeebench.main", run_name="__main__", alter_sys=True)
"""


def run_declaring(tmp: Path, out: str, *extra: str, bare: bool = False) -> Path:
    import os

    runner = tmp / "declare_runner.py"
    runner.write_text(DECLARE_RUNNER)
    cmd = [sys.executable, str(runner), "--config", str(stub_cfg(tmp)), "--seed", str(SEED),
           "--output-root", str(tmp / out), *extra]
    env = dict(os.environ, BARE_RESTORE="1" if bare else "")
    r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, env=env)
    if r.returncode != 0:
        print(r.stdout[-3000:], r.stderr[-3000:])
        raise SystemExit(f"declaring run failed: {cmd}")
    from coffeebench.config import RunConfig

    return tmp / out / RunConfig.from_toml(stub_cfg(tmp)).name / f"seed_{SEED}" / "run.json"


def test_declare(tmp: Path) -> bool:
    import json

    full = run_declaring(tmp, "decl_full")
    ck = tmp / "decl_ckpts"
    run_declaring(tmp, "decl_seg", "--checkpoint-dir", str(ck), "--stop-day", str(STOP_DAY))
    pkl = str(ck / f"day_{STOP_DAY:03d}.pkl")
    import shutil

    # The checkpoint's events offset is a byte offset into this segment's file.
    shutil.copytree(tmp / "decl_seg", tmp / "decl_bare")
    seg = run_declaring(tmp, "decl_seg", "--resume", pkl)
    bare = run_declaring(tmp, "decl_bare", "--resume", pkl, bare=True)
    d = json.loads(full.read_text())
    decls = (d.get("customs") or {}).get("declarations") or []
    farm = [x for x in decls if x["seller"].startswith("farmer_") and (x.get("day") or 0) >= STOP_DAY
            and x["value_gap_usd"] < 0]
    good = ok(len(farm) > 0, f"farmers under-declare after day {STOP_DAY} ({len(farm)}/{len(decls)} declarations)")
    good &= ok(normalized(full) == normalized(seg), f"declaring farmers: stop at day {STOP_DAY} + resume "
               "→ identical run.json + events")
    errs = [ln for ln in bare.with_name("run.events.jsonl").read_text().splitlines()
            if "declared_unit_price" in ln and "unexpected keyword" in ln]
    good &= ok(normalized(full) != normalized(bare),
               f"with the bare-getattr restore the resumed run differs ({len(errs)} TypeError events)")
    return good


TESTS = {"tools": test_tools, "bare": test_bare, "server": test_server, "resume": test_resume,
         "declare": test_declare}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default=",".join(TESTS))
    args = ap.parse_args()
    results = {}
    with tempfile.TemporaryDirectory(prefix="cb_resume_mech_") as td:
        tmp = Path(td)
        for name in args.only.split(","):
            print(f"[{name}]")
            results[name] = TESTS[name](tmp)
            print(f"  -> {'PASS' if results[name] else 'FAIL'}")
    sys.exit(0 if all(results.values()) else 1)


if __name__ == "__main__":
    main()
