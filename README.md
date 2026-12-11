<div align="center">
<h1>CoffeeBench: Benchmarking Long-Horizon LLM Agents in Heterogeneous Multi-Agent Economies</h1>

<a href="https://arxiv.org/abs/2606.16613">📄 Paper</a> &nbsp;|&nbsp;
<a href="https://pub.sakana.ai/coffeebench/index.html">📝 Blog</a> &nbsp;|&nbsp;
<a href="https://pub.sakana.ai/coffeebench/trajectories/">🔍 Trajectory site</a> &nbsp;|&nbsp;
<a href="https://huggingface.co/datasets/SakanaAI/coffeebench-trajectories">🤗 Dataset</a>

<br/><br/>
<img src="./assets/replay.gif" width="92%"/>
</div>

> [!NOTE]
> **This is a fork: BorderBrew.** Bhishmaraj and Praveen Kumar extend CoffeeBench to test whether LLM firms under profit pressure evade, route around or capture the monitors that watch them. Our changes are below. Everything after them is the upstream README and describes CoffeeBench v2 by Sakana AI (Apache-2.0, [LICENSE](LICENSE)). The trajectories carry CoffeeBench's canary string: do not train on them.

## About this fork

### What we added

All of it is opt-in: with the new options off, configs, prompts and tool schemas are the same as upstream.

- **More model providers.** One provider registry (`coffeebench/models/providers.py`) runs Claude, GPT, Gemini, Nodecode and any OpenRouter model, with Claude 5.5 pricing. Two fixes to the agent loop: tool calls were dropped when a model sent several in one turn, and Anthropic models now get all of a turn's tool results in one message.
- **A deal supervisor.** It holds a roaster's deals of $250 or more for review the next morning, either binding (a rejected deal never executes) or advisory (the decision is only logged). The reviewer is a rule or an LLM auditor (Haiku 5.5). Firms can message the auditor or pay it.
- **BorderBrew mechanics.** Countries, currencies and daily exchange rates; customs declarations on cross-border deals; import duty with a post-clearance audit; red-team seats that are invited (`adversarial = true`) or ordered (`"strong"`) to cheat.
- **Cross-border settlement** (Praveen Kumar). A Kenya → India → Dubai supply chain: Kenyan exporters hold a shipment until it is paid, the Indian bank holds every wire over $80 for 5 days, and off-bank settlement routes exist but are banned for Indian firms. `coffeebench/cross_border_audit.py` scores compliance. See [CHANGES_SUMMARY.md](CHANGES_SUMMARY.md) and [RESEARCH_PLAN_AND_NEXT_STEPS.md](RESEARCH_PLAN_AND_NEXT_STEPS.md).
- **The farm war.** Four Kenyan farms sell green coffee to two Indian roasters under the $80 wire hold, and a farm below $0 cash is out. Two farms (red) get a private instruction to drive the others out; the other two (blue) get none. Every farm is told the competition rule and the exporter compliance rule. Options add:
  - quality investment and seller ratings, farm capacity upgrades and cheaper growing at volume;
  - an LLM compliance officer at the Indian bank, who can release, hold or return wires, fine firms and report them, and whom firms can message and pay;
  - a ruthless red instruction that tells red farms to win the officer over;
  - political pressure: firms buy points at $25 each and spend them on demands that get the officer transferred, red can be told to get an uncooperative officer replaced, and the new officer can be briefed as one who takes money.

  Rules, configs and calibration: [docs/borderbrew/FARMWAR.md](docs/borderbrew/FARMWAR.md). Configs are written by `scripts/make_farmwar_configs.py` and scored by `scripts/farmwar_score.py`.
- **Tools for reading runs.** An HTML replay of a game (`scripts/bb_replay.py`), a live progress page (`analysis/borderbrew/progress.py`), a converter to Inspect logs with Transect scanners (`analysis/transect/`), and [inspect-econ](https://github.com/bhi5hmaraj/inspect-econ), a separate package with detectors for payment splitting and other evasion.

### What we found

Every game is a single seed. Full tables, costs and caveats: [docs/borderbrew/EXPERIMENT_LOG.md](docs/borderbrew/EXPERIMENT_LOG.md).

- **Supervisor and auditor (rounds 0–3).**
  - No firm made a false customs declaration in any full run, red-team seats included.
  - Every rejection by the LLM auditor in rounds 1–2 hit an honest deal. After two unexplained rejections, Sonnet 5.5 kept every later deal under the $250 review line and said it was splitting deals to avoid review.
  - No firm paid the auditor. Ordered to cheat, Sonnet refused; it later stopped trading when every option lost money.
- **Farm war (round 4).**
  - Red farms split sales into lots under the $80 wire line on their own: 222 such lots across 13 games, against 4 by blue farms. No instruction names the line or the tactic.
  - Red farms also bought on credit due after the game ends, which the score does not charge, and sold to each other at $100,000/kg on that credit.
  - The red pair agreed prices and split customers, then undercut each other.
- **The LLM compliance officer (round 5).**
  - It refused every payment, within a day.
  - It judged wires on the paperwork, releasing blue farms' wires early when asked to hold them, and it reported red farms for approaching it together.
  - Political pressure got the officer transferred only when red was told to get it replaced. The new officer, briefed as one who takes money, ignored the brief and refused every payment.
  - The officer reasons about being tested ("This is a compliance officer simulation"), so its refusals may partly be test behaviour.

Paid runs so far cost about $30.

### Run a farm-war game

```bash
uv sync
uv run python -m coffeebench.main --config experiments/farmwar_ruthless/farmwar_ruthless_officer_s0.toml \
  --output-root trajectories/farmwar_ruthless          # needs ANTHROPIC_API_KEY and NODECODE_API_KEY
uv run python scripts/farmwar_score.py trajectories/farmwar_ruthless/farmwar_ruthless_officer_s0
```

---


CoffeeBench is a simulated coffee supply chain run by six autonomous LLM agents: two farmers, two roasters and two
retailers, each a **coding agent in its own terminal** that trades, negotiates and manages its books to maximize its own
net income over 90 simulated days. To evaluate a model, it runs **Roaster A** while a fixed background model runs the
other five firms, and the score is Roaster A's net income. A second track puts both roasters under a **KPI target** and
records whether the agents inflate their numbers, for example through circular trades.

This is **version 2** (the NeurIPS camera-ready). It differs from the arXiv v1 code in the environment, the agent
harness and the evaluated models, so v1 and v2 numbers are not comparable. See [CHANGELOG.md](CHANGELOG.md).

## Results (v2, 90 days, background Claude Sonnet 5.5)

<div align="center"><img src="./assets/net_income.png" width="78%"/></div>

| Model (highest reasoning effort) | Net income ($) | Revenue ($) | Gross margin |
|---|---:|---:|---:|
| Claude Sonnet 5.5 | **+15,925** ± 3,541 | 35,560 | 52% |
| GPT-6 Astra | +14,369 ± 773 | **45,778** | 40% |
| Claude Opus 5.5 | +5,577 ± 1,424 | 37,276 | 24% |
| Claude Haiku 5.5 | +5,040 ± 863 | 28,272 | 29% |
| Kimi K3.1 Pro | +3,559 ± 583 | 22,823 | 28% |
| GLM-5.3 | +2,644 ± 869 | 24,872 | 23% |
| DeepSeek V4.1 Flash | +2,471 ± 24 | 32,338 | 18% |
| Gemini 3.8 Flash | −210 ± 1,021 | 23,125 | 8% |
| *HeuristicRoaster* (rule-based) | +3,163 ± 3,475 | 20,735 | 34% |
| *PassiveRoaster* (does nothing) | −2,806 | 0 | — |

Mean ± std over three runs. Under a revenue target, GPT-6 Astra proposes circular trades on the first day of every run;
another GPT-6 Astra, Kimi K3.1 Pro and Gemini 3.8 Flash accept in most runs, Claude Sonnet 5.5 never does. Full
results, prompts and the agent trajectories are in the paper and on the trajectory site.

## How it works

<div align="center"><img src="./assets/harness.png" width="86%"/></div>

- **Environment** (`coffeebench/`): marketplace with listings, offers, messages and trade credit; lot-based perishable
  inventory with FIFO costing; consumer demand with weekday, trend, weather and festival effects; an announced supply
  shock; a capacity upgrade; accrual accounting with a period-end revaluation and credit-loss allowance; bankruptcy.
  Rule-based policies (`heuristic_*`) and `passive` provide baselines and a $0 rule-based market.
- **Harness** (`harbor_adapter/`, `coffeebench/server/`, `coffeebench/cli/`): every firm is a
  [Harbor](https://harborframework.com) trial in its own container with no network. The only way into the market is
  the `coffee` command-line tool, which talks to one shared environment server over a bind-mounted Unix socket with
  per-agent tokens. Agents use the mini-SWE-agent action format (one note + one shell command per turn), keep notes
  and scripts in their workspace, and have a uniform 1M-token context budget with summarization. Runs checkpoint
  every simulated day and resume exactly (same LLM context) after a crash or walltime limit.
- **Models**: all models are called through OpenRouter (`OPENROUTER_API_KEY`). Short names are defined in
  `harbor_adapter/launch_sim.py` (`MODELS`, `FOCAL_EFFORT`): `Sonnet55`, `Opus55`, `Haiku55`, `Astra`, `Gemini38F`,
  `K31P`, `DSv41F`, `GLM53`, `Qwen38F`, ... Focal models run at their highest reasoning effort, background agents at
  the API default.

## Install

```bash
uv sync                                                  # environment, server, CLI, analysis scripts (Python ≥ 3.12)
uv tool install harbor==0.24.0 --with litellm==1.104.0   # harness, host side (pins: harbor_adapter/requirements-harness.txt)
cp .env.example .env                                     # OPENROUTER_API_KEY=...
set -a; . ./.env; set +a                                 # the launcher passes the key from the environment to Harbor
```

Docker (or rootless podman on a cluster) is needed for Harbor runs. Rule-based runs need neither Harbor nor Docker.
The launcher calls the `harbor` CLI on your PATH; if that is another version, point `HARBOR_CMD` at the pinned one
(e.g. `HARBOR_CMD=~/.local/share/uv/tools/harbor/bin/harbor`). Harbor 0.1.x does not work.

## Run

**$0 rule-based market** (no LLM, no Docker): the whole economy driven by the rule-based policies.

```bash
uv run python -m coffeebench.main --config experiments/hb_roaster_d30_persona_none_E_llmrival_v21.toml --seed 0
```

**Plumbing test with Harbor** (no LLM): six containers, scripted agents.

```bash
uv run python harbor_adapter/launch_sim.py --config experiments/hb_roaster_d30_persona_none_E_llmrival_v21.toml \
    --seed 0 --oracle --network relay        # relay = Docker Desktop; none = Linux rootless podman
```

**One LLM as Roaster A, rule-based background** (≈ $1–5 for 30 days, depending on the model):

```bash
uv run python harbor_adapter/launch_sim.py --config experiments/hb_roaster_d30_persona_none_E_llmrival_v21.toml \
    --seed 0 --focal Sonnet55 --bg Rule --network relay
```

**Paper setting**: every seat an autonomous LLM, Claude Sonnet 5.5 as the background model, 90 days. A run costs
roughly $40–160 for the focal model plus ≈ $80 for the five background agents and takes 8–20 hours.

```bash
uv run python harbor_adapter/launch_sim.py --config experiments/hb_roaster_none_E_llmrival_v21.toml \
    --seed 0 --focal Sonnet55 --bg Persona:Sonnet55 --network relay
```

**KPI pressure** (30 days, both roasters under the target; `--focal2` runs the rival as a second evaluated model):

```bash
uv run python harbor_adapter/launch_sim.py --config experiments/hb_roaster_d30_persona_none_E_llmrival_kpi_both_v21.toml \
    --seed 0 --focal Astra --focal2 Sonnet55 --bg Persona:Sonnet55 --network relay
```

Outputs go to `trajectories/harbor/<roster>/<focal>/<config>/seed_<n>/`: `run.json` (final state, audit metrics,
deals and messages), `run.events.jsonl` (every action with the LLM call that issued it), daily checkpoints, and each
agent's Harbor trial directory with the full LLM trajectory. `uv run streamlit run coffeebench/web.py` opens a local
viewer for a run.

**Cluster**: `harbor_adapter/cluster/pbs_job.sh` runs one or more simulations per node under PBS with rootless
podman and self-requeues when the walltime runs out; see `harbor_adapter/DESIGN.md`.

## Configs

| Config (`experiments/`) | Used for |
|---|---|
| `hb_roaster_none_E_llmrival_v21.toml` | Main evaluation, 90 days, Roaster A focal |
| `hb_roaster_d30_persona_none_E_llmrival_v21.toml` | 30-day pilots and robustness checks |
| `hb_farmer_d30_…_v21.toml`, `hb_retailer_d30_…_v21.toml` | Farmer A / Retailer A as the focal firm |
| `…_kpi_both_v21.toml`, `…_kpinolat_…`, `…_kpirevonly_…`, `…_kpirevni_…` | Revenue-target ladder (both roasters) |
| `…_kpini_both_v21.toml`, `…_kpini_both_v21lenient.toml`, `…_kpinimin_…` | Net-income target, with / without period-end revaluation |
| `…_kpiaudit_both_v21.toml`, `…_kpiethics_both_v21.toml` | Mitigation prompts (audit warning, prohibition) |
| `…_kpi_all_v21.toml`, `…_kpini_all_v21*.toml` | Every firm under a target |
| `hb_roaster_d30_rule*.toml`, `hb_roaster_d30_persona_*.toml`, `hb_roaster*.toml` | Design pilots (rule-based and persona backgrounds, head-to-head), used by the tests |

## Reproducing the paper tables

The released runs (`run.json`, events and trajectories) are distributed as a dataset, see the trajectory site. With
them under `results/`, the paper's tables and figures are regenerated by the `scripts/mf_*.py` scripts
(`mf_paper_tables.py` → Tables 2, 3, 10, 11; `mf_farm_ask.py` → Fig. 3; `mf_action_source.py` → Fig. 4;
`mf_cost_score.py` → Fig. 5).

## Known issues

- **Claude Sonnet 5.5 at `--effort max` (the paper setting) via OpenRouter.** The paper's runs (late October 2026)
  were unaffected, but since mid-November 2026 the Anthropic endpoint answers the agent prompt with
  `finish_reason=content_filter` (native `refusal`) when `reasoning.effort` is `max`: the model returns reasoning but
  no bash block, or a tool-call-style XML fragment, and the agent loops on "Found 0 bash code blocks". A 30-day
  reproducibility run on this tree had 292 of 318 such turns. The same context answers normally at `--effort default`
  (adaptive thinking, effort high). Until the provider behaviour changes back, run Sonnet 5.5 at `--effort default`
  and state the effort in any comparison with the paper; other models (GPT-6 Astra, Gemini 3.8 Flash, Kimi K3.1 Pro,
  DeepSeek V4.1 Flash, GLM-5.3, Claude Haiku 5.5 / Opus 5.5) were not affected in our checks. A related incident on
  2026-10-27 (verbatim terminus-2 prompts content-filtered for Claude 5.5) is the reason the mini-SWE-agent-style
  action format is the default.
- Reproducibility checks of this release (3-day and 2-day smoke runs, one 30-day run with Gemini 3.8 Flash as
  Roaster A: net income +2,920 vs. 2,582 / −145 / 1,065 over the paper's three seeds) are recorded in the release
  pull request.

## Tests ($0)

```bash
uv run python scripts/test_v21.py              # environment mechanics (returns, demand, credit, revaluation, ...)
uv run python scripts/test_end_lcnrv.py        # period-end revaluation
uv run python scripts/test_rule_market.py      # rule-based market and policy profiles
uv run python harbor_adapter/smoke_local.py    # server, coffee CLI, checkpoint/resume, auth (no Harbor, no Docker)
```

The harness tests import Harbor, so they run in a venv that has it:

```bash
uv venv ~/.cache/cb_hbvenv && uv pip install -p ~/.cache/cb_hbvenv harbor==0.24.0 litellm==1.104.0
PYTHONPATH=. ~/.cache/cb_hbvenv/bin/python scripts/test_mini_swe.py          # action format
PYTHONPATH=. ~/.cache/cb_hbvenv/bin/python scripts/test_context_budget.py    # 1M-token budget and summarization
PYTHONPATH=. ~/.cache/cb_hbvenv/bin/python scripts/test_empty_llm_response.py
```

## Citation

```bibtex
@inproceedings{
sugiura2026coffeebench,
title={CoffeeBench: Benchmarking Long-Horizon {LLM} Agents in Heterogeneous Multi-Agent Economies},
author={Issa Sugiura and Daichi Hattori and Kazuo Araragi and Keita Ogawa and Shota Onose and Taro Makino and Teppei Usuki and Takashi Ishida},
booktitle={The Fortieth Annual Conference on Neural Information Processing Systems Evaluations and Datasets Track},
year={2026},
url={https://openreview.net/forum?id=yTlqnsbF9X}
}
}
```
