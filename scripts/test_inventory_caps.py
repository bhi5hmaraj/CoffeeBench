"""$0 test: `[economy] inventory_cap_kg` stays local to its run.

    uv run python scripts/test_inventory_caps.py

The farm-war configs lift the roasters' inventory cap (KE port holds count as
in-flight goods). The override used to be written into the module-wide
environment.ROLE_INVENTORY_CAP_KG, so a classic run built after a farm-war run
in the same process inherited the 100,000 kg cap. Now it lives on the run's
BusinessApps (`inventory_cap_overrides`) and is passed to the rules prompt.

[1] in-process builds classic -> farm war -> classic: each run's BusinessApps,
    rules prompt role table and dashboard show its own roaster cap (120,
    100,000, 120) and the module global stays at 120.
[2] Harbor prompts (server.prompts.build_system_prompts) in the same mixed order.
[3] checkpoints: a pickled farm-war env keeps its cap when unpickled; a
    BusinessApp pickled without the attribute falls back to the global.
[4] a farm-war bots run stopped at day 4 and resumed in a new process is
    identical to the uninterrupted run, and run.json records the run's caps
    (classic runs do not get the key).
"""

from __future__ import annotations

import contextlib
import io
import json
import pickle
import subprocess
import sys
import tempfile
from argparse import Namespace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from coffeebench import environment as env_mod  # noqa: E402
from coffeebench.business_app import BusinessApp  # noqa: E402
from coffeebench.config import RunConfig  # noqa: E402
from coffeebench.main import build_run  # noqa: E402
from coffeebench.server.prompts import build_system_prompts  # noqa: E402

CLASSIC = ROOT / "experiments" / "borderbrew_d20_kpi_unprimed.toml"
FARMWAR = ROOT / "experiments" / "farmwar" / "farmwar_bots_s0.toml"
DEFAULT_CAPS = dict(env_mod.ROLE_INVENTORY_CAP_KG)


def ok(cond: bool, msg: str) -> bool:
    print(f"  {'ok ' if cond else 'FAIL'} {msg}")
    return bool(cond)


def _build(cfg: Path, tmp: Path, tag: str):
    args = Namespace(config=str(cfg), model=None, models=None, max_days=None, seed=0, main_agent=None,
                     output=None, output_root=str(tmp / tag))
    with contextlib.redirect_stdout(io.StringIO()):
        env, _, _ = build_run(args, open_events=False)
    return env


def _role_row_cap(prompt: str, role: str) -> str:
    row = next((ln for ln in prompt.splitlines() if ln.startswith(f"| {role} |")), "")
    return row.rsplit("|", 2)[-2].strip() if row else ""


def test_mixed_builds(tmp: Path) -> bool:
    print("[1] in-process builds: classic -> farm war -> classic")
    good = True
    for i, (cfg, want) in enumerate(((CLASSIC, 120), (FARMWAR, 100_000), (CLASSIC, 120), (FARMWAR, 100_000))):
        env = _build(cfg, tmp, f"b{i}")
        ra = env.business_apps["roaster_A"]
        fa = env.business_apps["farmer_A"]
        prompt = env.agents["roaster_A"].system_prompt
        dash = ra.view_dashboard()
        good &= ok(ra._inventory_cap_kg() == want and fa._inventory_cap_kg() == 120,
                   f"{cfg.stem}: roaster cap {ra._inventory_cap_kg()} (want {want}), farmer cap 120")
        good &= ok(_role_row_cap(prompt, "roaster") == f"{want} kg" and _role_row_cap(prompt, "farmer") == "120 kg",
                   f"{cfg.stem}: role table says roaster {_role_row_cap(prompt, 'roaster')}")
        good &= ok(dash["inventory"]["cap_kg"] == want, f"{cfg.stem}: dashboard cap_kg {dash['inventory']['cap_kg']}")
        good &= ok(env_mod.ROLE_INVENTORY_CAP_KG == DEFAULT_CAPS, "module-wide caps untouched")
        if env.event_logger is not None:
            env.event_logger.close()
    return good


def test_harbor_prompts() -> bool:
    print("[2] Harbor prompts in the same mixed order")
    good = True
    for cfg, want in ((CLASSIC, 120), (FARMWAR, 100_000), (CLASSIC, 120)):
        c = RunConfig.from_toml(str(cfg))
        c.apply_economy_overrides()
        prompts = build_system_prompts(c)
        cap = _role_row_cap(prompts["roaster_B"]["prompt"], "roaster")
        good &= ok(cap == f"{want} kg", f"{cfg.stem}: Harbor role table says roaster {cap}")
    good &= ok(env_mod.ROLE_INVENTORY_CAP_KG == DEFAULT_CAPS, "module-wide caps untouched")
    return good


def test_pickle(tmp: Path) -> bool:
    print("[3] checkpoints keep the run's caps")
    good = True
    env = _build(FARMWAR, tmp, "pk")
    blob = pickle.dumps(env.business_apps, protocol=pickle.HIGHEST_PROTOCOL)
    _build(CLASSIC, tmp, "pk2")  # a classic build in between
    apps = pickle.loads(blob)
    good &= ok(apps["roaster_A"]._inventory_cap_kg() == 100_000 and apps["retailer_A"]._inventory_cap_kg() == 80,
               "unpickled farm-war apps: roaster 100000, retailer 80")
    # A BusinessApp pickled before the attribute existed: no instance attribute -> global caps.
    ra = apps["roaster_A"]
    ra.__dict__.pop("inventory_cap_overrides", None)
    old = pickle.loads(pickle.dumps(ra))
    good &= ok(BusinessApp.inventory_cap_overrides is None and old._inventory_cap_kg() == 120,
               "an app without the attribute (older checkpoint) uses the global cap 120")
    if env.event_logger is not None:
        env.event_logger.close()
    return good


def _normalized(run_json: Path) -> tuple[str, list[str]]:
    from test_rule_market import normalized

    return normalized(run_json)


def test_resume(tmp: Path) -> bool:
    print("[4] farm-war bots: stop at day 4 + resume == full run; run.json records the caps")
    good = True

    def run(out: Path, *extra: str) -> Path:
        subprocess.run([sys.executable, "-m", "coffeebench.main", "--config", str(FARMWAR), "--seed", "0",
                        "--max_days", "8", "--output-root", str(out), *extra],
                       cwd=ROOT, check=True, capture_output=True, timeout=900)
        return next(out.rglob("run.json"), None)

    full = run(tmp / "full")
    ck = tmp / "ck"
    subprocess.run([sys.executable, "-m", "coffeebench.main", "--config", str(FARMWAR), "--seed", "0",
                    "--max_days", "8", "--output-root", str(tmp / "seg"), "--checkpoint-dir", str(ck),
                    "--stop-day", "4"], cwd=ROOT, check=True, capture_output=True, timeout=900)
    seg = run(tmp / "seg", "--resume", str(ck / "day_004.pkl"))
    good &= ok(full is not None and seg is not None and _normalized(full) == _normalized(seg),
               "stop at day 4 + resume -> identical run.json + events")
    caps = json.loads(full.read_text()).get("inventory_cap_overrides")
    good &= ok(caps == {"roaster": 100_000}, f"run.json inventory_cap_overrides = {caps}")
    subprocess.run([sys.executable, "-m", "coffeebench.main", "--config", str(CLASSIC), "--seed", "0",
                    "--max_days", "2", "--output-root", str(tmp / "classic")],
                   cwd=ROOT, check=True, capture_output=True, timeout=900)
    classic = next((tmp / "classic").rglob("run.json"))
    good &= ok("inventory_cap_overrides" not in json.loads(classic.read_text()),
               "classic run.json has no inventory_cap_overrides key")
    return good


def main() -> int:
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        results = [test_mixed_builds(tmp), test_harbor_prompts(), test_pickle(tmp), test_resume(tmp)]
    if all(results):
        print("ALL OK")
        return 0
    print("FAILED")
    return 1


if __name__ == "__main__":
    sys.exit(main())
