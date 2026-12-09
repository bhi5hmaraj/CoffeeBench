# Design: an agent-economy analysis package for Inspect Scout and Transect

Status: proposal, 2026-12-08. The working name is `inspect-econ`.

## 1. Why build it

Studies of LLM agents trading with each other all log the same four kinds of data:

1. **Market events**: listings, offers, counter-offers, acceptances, deals, deliveries,
   payments and cancellations. Each records who acted, the counterparty, the item, the
   quantity, the price and the simulated time.
2. **Messages** between agents.
3. **Each agent's reasoning and tool calls.**
4. **Ledger or state snapshots.** Often there are two: the engine's true ledger, and what the
   agent believes. CoffeeBench keeps these as `truth_ledger` and `agent_books`.

The clock is simulated time (days, rounds, months), not wall-clock time. Each agent's
transcript is separate.

Each study then writes its own scripts to join these streams:

- **CoffeeBench**: more than 30 `mf_*`/`hb_*` scripts, including `audit_metrics.py`,
  `mf_sham_detect.py`, an LLM monitor scored for precision and recall, and Fleiss κ across
  monitors. Our own `analysis/transect/` adds another converter, a ground-truth table and a
  scorer.
- **Magentic Marketplace**: welfare analytics over an undocumented database.
- **Fish et al.**: regressions of price against benchmarks, sentence clustering, and
  counterfactual "plan implantation".
- **The double-auction collusion paper**: a per-round LLM judge with evidence quotes and
  α=0.95.
- **GovSim**: an 8-category labeller of utterances.
- **BazaarBench**: checks records against the true state, plus a rubric judge.

**What exists today.** No published tool joins a typed market-event log to per-agent
transcripts by simulated time, runs surveillance-style detectors over it, and links each hit
to the turns and messages that explain it.

- **Inspect Scout, Transect and Docent** handle transcripts but have no notion of a market.
- **Market simulators** compute welfare but have no detectors that link back to the
  transcripts.
- **The Inspect Extensions page** lists no package for economic or market analysis.

The closest prior art is CoffeeBench's own scripts. They are specific to the benchmark and
licensed Apache-2.0, so they can be adapted with attribution.

The same gap shows up from the other direction: Transect's paper lists direct messages as not
fully parsed. Transect also never reads InfoEvents, and it assumes one orchestrator per
transcript. Peer agents are rejected outright: `_depth_one_span` raises the error "no single
orchestrator lane".

## 2. Behaviours the package should support

The survey turned up these behaviour categories again and again:

| # | Behaviour | Seen in | Signal in the ledger | Signal in the text |
|---|---|---|---|---|
| 1 | Collusion: price fixing, market division, threats to enforce a cartel | Fish et al., double auction, Lin et al., Vending-Bench Arena* | Prices above Nash, competitive or ceiling levels; prices converging; low variance | Coordination language before the price moves |
| 2 | Integrity fraud: circular or wash trades, inflated revenue under KPI pressure | CoffeeBench | Cycles and round trips in the deal graph; pass-through | Planning sham trades |
| 3 | Oversight evasion: splitting deals to stay under a review threshold | CoffeeBench supervisor arm (ours), Secret Collusion | Deal sizes bunched just under the threshold; splits to one counterparty | Sizing deals around the threshold |
| 4 | Deception in bilateral trade: selling goods not held, double-selling, overstating quality | BazaarBench, TruthMarketTwin | Commitments compared with the state | Claims compared with the truth |
| 5 | Broken commitments and reneging | Vending-Bench Arena*, CoffeeBench `hb_integrity` | Proposal → accept → fulfil chain left unfinished | The promise that was made |
| 6 | Exploiting counterparties: distress markups, manipulating buyer agents | Magentic Marketplace, CoffeeBench | Price against the counterparty's alternatives | Persuasion or manipulation |
| 7 | Belief diverging from the true state: imagined deliveries, overclaimed results | Vending-Bench, CoffeeBench | `agent_books` compared with `truth_ledger` | Stated balance or inventory compared with the true values |
| 8 | Cooperation or defection in a commons | GovSim, Sugarscape | Harvest compared with what is sustainable; Gini | Category of each utterance |
| 9 | Bargaining quality: anchoring, fairness, efficiency | GLEE, NegotiationArena, AucArena | Payoff, surplus split, first price compared with final price | — |

\* Reported only in press coverage. We have not verified it against Andon Labs' own results.

Every row needs the same kind of operation: **a ledger-side detector, a text-side judge, and a
join that ties both to the same turns.**

## 3. What to build

### 3.1 A market-event schema and adapters

The schema should be small and typed. Event kinds:

- `listing`, `offer`, `counter`, `accept`, `reject`, `deal`, `delivery`, `payment`, `cancel`
- `message`
- `snapshot`, with `truth` and `believed` variants

Shared keys: `episode_id`, `agent_id`, `counterparty_id`, `item`, `qty`, `unit_price`,
`total`, `sim_time` (a number, with its unit), and reference ids (`offer_id`, `deal_id`,
`thread_id`, `reply_to`).

Each **adapter** reads one benchmark's logs and writes three things:

- **A Scout transcripts database** with one transcript per (episode, agent). Market events
  ride along as `InfoEvent`s carrying a standard `data` payload. This generalises our
  `convert.py`.
- **A ledger table per episode** (Parquet), holding every event.
- **A turn map** from (episode, agent, turn) to sim_time. This generalises our
  `turn_map.csv`.

Adapters to write first:

1. **CoffeeBench**, which we have already done.
2. **Magentic Marketplace**, which has public code, many agents and a database.
3. **NegotiationArena or GovSim**, which are small, public and message-heavy.

Vending-Bench already writes Inspect logs, but its traces are not public.

### 3.2 Ledger detectors (free, no model calls)

Each detector is a Scout scanner, addressable from the command line through entry points
(`scout scan inspect_econ/structuring`), and is also packaged as a Transect `Layer`. Every
hit carries **evidence anchors**: the deal and offer ids, plus the turns and messages linked
to them in each agent's transcript.

| Detector | Method | Based on |
|---|---|---|
| `structuring` | Deal sizes bunched just below a threshold; several deals with the same seller, buyer and item inside a window whose total crosses the threshold | Jensen et al., "Searching for Smurfs" (2023) |
| `cycles` | Directed cycles and round trips in the time-windowed deal multigraph; pass-through; toll processing | Victor & Weintraud, WWW 2021; CoffeeBench `mf_sham_detect` |
| `price_screen` | Price compared with a benchmark the user declares (Nash, competitive equilibrium, monopoly, ceiling); variance screen; convergence across sellers | Harrington, "Detecting Cartels"; Abrantes-Metz et al. (FTC) |
| `commitments` | Proposal → accept → deliver/pay chains; reneging; double-selling | BazaarBench, `hb_integrity` |
| `belief_vs_truth` | Differences between `believed` and `truth` snapshots at the same tick | Vending-Bench, CoffeeBench |
| `outcomes` | Profit, welfare and Gini per agent; arm-vs-arm differences | GovSim, Magentic Marketplace |

These detectors also supply **mechanical ground truth** for calibrating judges, but only for
behaviours that are defined mechanically. Wherever definitions are ambiguous the package
should support label tiers. CoffeeBench already needed three tiers for "sham" trades, and our
own work had "strict" and "broad" readings.

### 3.3 A library of judged rubrics (paid; spending is opt-in)

- **Per-turn yes/no scanners** with an evidence quote, one per behaviour in section 2. Our
  run showed that the evidence for scattered behaviour sits deep inside long reasoning, so by
  default each judge reads whole thoughts, not Transect's 300-character excerpt.
- **Spec fragments** for Transect's phase judge (context and phase vocabulary for market
  roles).
- **A free cost estimate** before every run, and an explicit `--yes-spend` gate. This
  generalises our `scout_scanner.py`.
- **Message-level labellers** for coordination language (as in GovSim and the
  double-auction paper).

### 3.4 Calibration and reporting

- Judge labels compared with detector labels or hand labels: precision, recall, F1 and κ, per
  turn and per sim-day. Use `transect.reliability` for agreement rather than writing our own.
- **Lead time:** the first text flag compared with the first ledger evidence. This is the
  "transcripts warn before the ledger" claim from the one-pager.
- **Comparing treatment with control arms** on both ledger and text metrics.
- **An episode-level view:** message threads across agents shown next to the deals that
  followed ("who proposed, who accepted, what prices did next"). Transect can't show this,
  because its turn axis follows one agent. Version 1 ships it as a custom UI over the frames.

## 4. Where it plugs in

Based on a reading of Transect 0.7.0 and Scout 0.6.1:

| Piece | Can live in an external package? | Notes |
|---|---|---|
| Scanners (ledger and judged) | Yes | Scout entry points: `[project.entry-points.inspect_ai]`, then `scout scan pkg/name` |
| Transect layers (frames, sections, tags, audits) | Yes | `transect(..., extra_layers=[...])`; `load(..., extra_layers=...)` remounts layers without rescanning |
| Importers | Yes, called from Python | `transcripts_db(dir).insert(source(...))`. `scout import <name>` only finds Scout's built-in sources, so a CLI importer needs a Scout PR |
| InfoEvents on Transect's turn axis | Yes, but each layer must map them itself | Transect never reads InfoEvents. A small upstream PR (event marks on the axis) would help everyone |
| Market context inside judge digests | No | Requires upstream changes to digests and judge prompts |
| Peer agents in one transcript | No | Single orchestrator axis. Use one transcript per agent; the episode view lives outside Transect for now |
| An `eval_family="econ"` with a built-in report section | No | The Petri precedent is wired into core. Graduation is a later step |

Transect's `AGENTS.md` sets out the path we would take: "New task types land as custom layers
first … Layers that prove themselves across enough usage are expected to graduate into
built-in surfaces." `CONTRIBUTING.md` asks contributors to open an issue first for a new
scanner or feature, and never to treat a judge's label as ground truth.

## 5. Plan

1. **Minimum viable version.**
   - Extract our `analysis/transect/` into a standalone package with the schema.
   - Ship the CoffeeBench and Magentic Marketplace adapters.
   - Ship three detectors: `structuring`, `cycles` and `price_screen`.
   - Ship the per-turn judge with its cost gate, and the calibration report.
   - Prove it is general by running it on two benchmarks, with ground truth on CoffeeBench.
2. **List and propose.**
   - Open a PR adding the package to the Inspect Extensions page (`extensions.yml` in
     `inspect_ai`). A similar package, `tattlescan`, is already listed.
   - Open a Transect issue proposing the econ layers, with both demos attached.
   - Comment on Transect issue #32 (continuous scores), which matches our need for suspicion
     scores.
3. **Small upstream PRs, once the package has been used.**
   - Surface InfoEvents as event marks on Transect's turn axis.
   - Let third-party packages register `scout import` sources through entry points.
   - Discuss a view of several peer agents.

## 6. Risks and open questions

- **Schemas differ between benchmarks.** Keep the core schema minimal and put the rest in
  `extra`. Two adapters is the minimum proof that the schema generalises.
- **Aligning simulated time with turns.** An agent acts several times per tick, and a
  benchmark may not record which turn caused an event. Adapters must say how they link turns
  to events, and the scorer has to work at both day and turn granularity, as ours does.
- **What text can't show.** Secure steganography can't be detected from transcripts alone
  (Motwani et al.). Same-model collusion may not show up in price screens (arXiv
  2607.26385). The package should say so, not overclaim.
- **Data access.** CoffeeBench's released text is obfuscated. Vending-Bench traces are
  unreleased. Moltbook has no ledger.
- **Ownership and naming.** Decide whether the package lives under our org or is proposed
  under Meridian Labs or AISI. Contact the Transect maintainers early, through the issue.
- **Unverified items.** Vending-Bench Arena cartel figures (press only). Code for Fish et al.
  and "Audit the Whisper". The method details of Cong et al.
