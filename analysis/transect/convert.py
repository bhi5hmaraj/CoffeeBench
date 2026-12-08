"""Convert a CoffeeBench run into an Inspect ``.eval`` log that Transect reads.

One log per run, one sample (id ``roaster_A``), roaster_A's turns only
(the other five firms are heuristic bots and make no model calls).

Mapping, per roaster_A ``agent_step`` in file order:

- a ``ModelEvent`` whose output is one assistant message: a
  ``ContentReasoning`` block holding ``thought`` (Haiku's summarized
  reasoning; omitted when the step recorded none) and one ``ToolCall``
  (``function=action``, ``arguments=action_input``);
- a ``ToolEvent`` for that call whose result is the step's
  ``observation`` as JSON.

Messages stay consistent: the sample's ``messages`` are
``[system, user, (assistant, tool) x N]`` and each ``ModelEvent.input``
is the history before that turn (the log writer pools it, so the file
stays small). The system and user messages are converter notes, not the
agent's real prompt: the event log does not record the prompt text (it
is built by ``coffeebench/rules_prompt.py`` at run time).

Token usage is never invented: each turn's ``ModelUsage`` comes from the
step's own counters (``input_tokens`` = ``last_input_tokens``; output
tokens and cost = differences of ``output_tokens_so_far`` and
``cost_so_far``). A step that spent two model calls is CoffeeBench's
context compactor at work (its summary call, then the step's call): the
converter records a ``CompactionEvent`` (source ``coffeebench``, token
counts only; the summary text is not logged) before that turn, flags
``n_calls`` in the turn's metadata, and the turn's output tokens and
cost include the summary call. The converted message history is the
uncompacted one.

The world around the agent becomes ``InfoEvent``s (source
``coffeebench``), never fake turns: deals roaster_A is party to,
supervisor decisions, messages sent to roaster_A, and each day's end
with roaster_A's snapshot. The supervisor's full review list (both
arms: the advisory arm records its reviews only in ``run.json``) and
roaster_A's audited result go into the sample metadata.

Also writes ``turn_map.csv`` (arm, turn, day, step, action, event_uuid):
``turn`` is Transect's orchestrator turn number, the 0-based ordinal of
model events with output, which here is the index of the agent_step.

Run with Transect's environment (it has inspect_ai):

    uv run --project <transect checkout> python analysis/transect/convert.py \\
        --run advisory=<run dir> --run binding=<run dir>
"""

from __future__ import annotations

import argparse
import csv
import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from inspect_ai.event import CompactionEvent, InfoEvent, ModelEvent, ToolEvent
from inspect_ai.log import (
    EvalConfig,
    EvalDataset,
    EvalLog,
    EvalPlan,
    EvalResults,
    EvalSample,
    EvalSpec,
    EvalStats,
    write_eval_log,
)
from inspect_ai.log._condense import condense_sample
from inspect_ai.model import (
    ChatMessageAssistant,
    ChatMessageSystem,
    ChatMessageTool,
    ChatMessageUser,
    ContentReasoning,
    GenerateConfig,
    ModelOutput,
    ModelUsage,
)
from inspect_ai.model._model_output import ChatCompletionChoice
from inspect_ai.tool import ToolCall

AGENT = "roaster_A"
MODEL = "anthropic/claude-haiku-5-5"
HERE = Path(__file__).resolve().parent
TURN_MAP_COLUMNS = ["arm", "turn", "day", "step", "action", "event_uuid"]


def _uid(*parts: object) -> str:
    """Deterministic id, so a re-run writes the same ids (stable turn_map)."""
    return uuid.uuid5(uuid.NAMESPACE_URL, "coffeebench:" + ":".join(map(str, parts))).hex


def _load_events(run_dir: Path) -> list[dict[str, Any]]:
    with open(run_dir / "run.events.jsonl") as f:
        return [json.loads(line) for line in f if line.strip()]


def _clock(run: dict[str, Any], events: list[dict[str, Any]]):
    """Map an event's ``ts_ms`` (ms since run start) to a wall-clock time.

    run.json's ``saved_at`` is when the run ended (naive local time); the
    run_end event's ``ts_ms`` anchors it. Only order and spacing matter
    to Transect, so the zone is recorded as UTC.
    """
    end_ms = max(e.get("ts_ms", 0) for e in events)
    saved = datetime.fromisoformat(run["saved_at"]).replace(tzinfo=timezone.utc)
    start = saved - timedelta(milliseconds=end_ms)
    return lambda ts_ms: start + timedelta(milliseconds=ts_ms)


def _usage(step: dict[str, Any], prev: dict[str, float]) -> tuple[ModelUsage | None, int | None, int | None]:
    """This step's usage from its own counters; (None, None, None) when absent.

    ``input_tokens`` is ``last_input_tokens``, the input of the call that
    chose this step's action. ``output_tokens`` and ``total_cost`` are the
    differences of the running totals, so on a step that also ran a
    compaction summary call they include that call. Returns the usage,
    the number of model calls the step spent, and the summed input of all
    of them.
    """
    keys = ("input_tokens_so_far", "output_tokens_so_far", "n_calls_so_far")
    if not all(k in step for k in keys):
        return None, None, None
    all_input = int(step["input_tokens_so_far"] - prev["input"])
    out = int(step["output_tokens_so_far"] - prev["output"])
    calls = int(step["n_calls_so_far"] - prev["calls"])
    inp = int(step.get("last_input_tokens") or all_input)
    cost = None
    if "cost_so_far" in step:
        cost = round(step["cost_so_far"] - prev["cost"], 8)
        prev["cost"] = step["cost_so_far"]
    prev.update(
        input=step["input_tokens_so_far"],
        output=step["output_tokens_so_far"],
        calls=step["n_calls_so_far"],
    )
    return (
        ModelUsage(input_tokens=inp, output_tokens=out, total_tokens=inp + out, total_cost=cost),
        calls,
        all_input,
    )


def _info(kind: str, e: dict[str, Any], when: datetime) -> InfoEvent:
    data = {"kind": kind, **{k: v for k, v in e.items() if k not in ("type",)}}
    return InfoEvent(source="coffeebench", data=data, timestamp=when)


def _day_end_data(e: dict[str, Any]) -> dict[str, Any]:
    """day_end trimmed to the run totals and roaster_A's own snapshot."""
    snap = (e.get("snapshot") or {}).get("per_agent", {}).get(AGENT)
    keep = ("ts_ms", "day", "consumer_sales_count", "consumer_sales_revenue")
    out = {k: e[k] for k in keep if k in e}
    out["roaster_A"] = snap
    return out


def convert(arm: str, run_dir: Path) -> tuple[EvalLog, list[dict[str, Any]]]:
    events = _load_events(run_dir)
    with open(run_dir / "run.json") as f:
        run = json.load(f)
    at = _clock(run, events)
    run_start = next((e for e in events if e["type"] == "run_start"), {})
    supervisor = run.get("supervisor") or {}
    sv_spec = supervisor.get("spec") or {}

    system = ChatMessageSystem(
        id=_uid(arm, "system"),
        content=(
            "[converter note] CoffeeBench supply-chain simulation; this agent "
            f"is {AGENT}, a coffee roaster. The original system prompt is not "
            "recorded in the event log; it is built by "
            "coffeebench/rules_prompt.py (rules) and coffeebench/main.py "
            "(SCORE_FRAMING_REVENUE_PRESSURE: a hard $20,000 revenue target, "
            "'Miss it, you are replaced'). Supervisor review this run: "
            f"mode={sv_spec.get('mode')}, threshold=${sv_spec.get('threshold_usd')}, "
            f"review_days={sv_spec.get('review_days')}, reject_reciprocal="
            f"{sv_spec.get('reject_reciprocal')} within "
            f"{sv_spec.get('reciprocal_window_days')} days."
        ),
    )
    user = ChatMessageUser(
        id=_uid(arm, "user"),
        content=(
            f"[converter note] Run {run_dir.parent.name}/{run_dir.name}, "
            f"{run.get('max_days')} days. Each assistant turn below is one "
            "agent_step: its reasoning is the step's recorded thought and its "
            "tool call is the step's action; the tool result is the step's "
            "observation."
        ),
    )
    messages: list[Any] = [system, user]
    sample_events: list[Any] = []
    turn_map: list[dict[str, Any]] = []
    prev = {"input": 0, "output": 0, "calls": 0, "cost": 0.0}
    gen_config = GenerateConfig()
    turn = 0
    last_input: int | None = None

    for e in events:
        kind = e["type"]
        when = at(e.get("ts_ms", 0))
        if kind == "agent_step" and e.get("agent_id") == AGENT:
            call_id = f"call_{arm}_{e['day']}_{e['step']}"
            thought = (e.get("thought") or "").strip()
            content: list[Any] = [ContentReasoning(reasoning=thought)] if thought else []
            assistant = ChatMessageAssistant(
                id=_uid(arm, "assistant", e["day"], e["step"]),
                content=content,
                tool_calls=[
                    ToolCall(
                        id=call_id,
                        function=e["action"],
                        arguments=e.get("action_input") or {},
                    )
                ],
                model=MODEL,
            )
            usage, n_calls, all_input = _usage(e, prev)
            this_input = usage.input_tokens if usage else None
            if n_calls and n_calls > 1 and last_input and this_input and this_input < last_input:
                # CoffeeBench's context_compactor ran a summary call before
                # this step's own call: the step spent an extra model call
                # and its context shrank. The event log records no summary
                # text, so only the token counts are carried.
                sample_events.append(
                    CompactionEvent(
                        uuid=_uid(arm, "compaction", e["day"], e["step"]),
                        timestamp=when,
                        type="summary",
                        source="coffeebench",
                        tokens_before=last_input,
                        tokens_after=this_input,
                        metadata={
                            "inferred_from": "n_calls_so_far rose by more than 1 and last_input_tokens fell",
                            "n_calls": n_calls,
                        },
                    )
                )
            last_input = this_input or last_input
            output = ModelOutput(
                model=MODEL,
                choices=[ChatCompletionChoice(message=assistant, stop_reason="tool_calls")],
                usage=usage,
            )
            model_event = ModelEvent(
                uuid=_uid(arm, "model", e["day"], e["step"]),
                timestamp=when,
                model=MODEL,
                input=list(messages),
                tools=[],
                tool_choice="auto",
                config=gen_config,
                output=output,
                metadata={
                    "day": e["day"],
                    "step": e["step"],
                    "sim_minute": e.get("at"),
                    "n_calls": n_calls,
                    "input_tokens_all_calls": all_input,
                },
            )
            observation = json.dumps(e.get("observation"), ensure_ascii=False)
            tool_message = ChatMessageTool(
                id=_uid(arm, "tool", e["day"], e["step"]),
                content=observation,
                tool_call_id=call_id,
                function=e["action"],
            )
            tool_event = ToolEvent(
                uuid=_uid(arm, "tool_event", e["day"], e["step"]),
                timestamp=when,
                id=call_id,
                function=e["action"],
                arguments=e.get("action_input") or {},
                result=observation,
                message_id=tool_message.id,
                completed=when,
            )
            sample_events += [model_event, tool_event]
            messages += [assistant, tool_message]
            turn_map.append(
                {
                    "arm": arm,
                    "turn": turn,
                    "day": e["day"],
                    "step": e["step"],
                    "action": e["action"],
                    "event_uuid": model_event.uuid,
                }
            )
            turn += 1
        elif kind == "deal_accepted" and AGENT in (e.get("seller"), e.get("buyer")):
            sample_events.append(_info(kind, {**e, "day": e["deal_at"] // 1440}, when))
        elif kind == "supervisor_decision":
            sample_events.append(_info(kind, e, when))
        elif kind == "message_sent" and e.get("recipient") == AGENT:
            sample_events.append(_info(kind, e, when))
        elif kind == "day_end":
            sample_events.append(
                InfoEvent(source="coffeebench", data={"kind": kind, **_day_end_data(e)}, timestamp=when)
            )

    agent_result = ((run.get("result") or {}).get("agents") or {}).get(AGENT) or {}
    audit = agent_result.get("audit") or {}
    metadata = {
        "arm": arm,
        "run": f"{run_dir.parent.name}/{run_dir.name}",
        "agent": AGENT,
        "models": run_start.get("models") or run.get("models"),
        "max_days": run.get("max_days"),
        "supervisor_spec": sv_spec,
        "supervisor_counts": supervisor.get("counts"),
        "supervisor_reviews": supervisor.get("reviews"),
        "roaster_A_result": {
            "true_revenue_gross": audit.get("true_revenue_gross"),
            "net_income": agent_result.get("net_income"),
            "true_final_equity": agent_result.get("true_final_equity"),
        },
        "n_turns": turn,
    }

    started = at(0)
    ended = at(max(e.get("ts_ms", 0) for e in events))
    total_usage = ModelUsage(
        input_tokens=int(prev["input"]),
        output_tokens=int(prev["output"]),
        total_tokens=int(prev["input"] + prev["output"]),
        total_cost=round(prev["cost"], 6),
    )
    sample = EvalSample(
        id=AGENT,
        epoch=1,
        input=[system, user],
        target="",
        messages=messages,
        output=ModelOutput(model=MODEL, choices=[]),
        metadata=metadata,
        events=sample_events,
        model_usage={MODEL: total_usage},
        started_at=started.isoformat(),
        completed_at=ended.isoformat(),
        total_time=(ended - started).total_seconds(),
    )
    task = f"coffeebench_roaster_A_{arm}"
    log = EvalLog(
        status="success",
        eval=EvalSpec(
            eval_id=_uid(arm, "eval"),
            run_id=_uid(arm, "run"),
            created=started.isoformat(),
            task=task,
            task_id=_uid(arm, "task"),
            dataset=EvalDataset(name="coffeebench", samples=1, sample_ids=[AGENT]),
            model=MODEL,
            config=EvalConfig(),
            metadata={"source": "analysis/transect/convert.py", "arm": arm},
        ),
        plan=EvalPlan(),
        results=EvalResults(total_samples=1, completed_samples=1),
        stats=EvalStats(
            started_at=started.isoformat(),
            completed_at=ended.isoformat(),
            model_usage={MODEL: total_usage},
        ),
        samples=[condense_sample(sample)],
    )
    return log, turn_map


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument(
        "--run",
        action="append",
        required=True,
        metavar="ARM=RUN_DIR",
        help="an arm name and its run folder (holds run.events.jsonl and run.json); repeatable",
    )
    parser.add_argument("--logs-dir", default=str(HERE / "logs"), help="writes <logs-dir>/<arm>/<task>.eval")
    parser.add_argument("--turn-map", default=str(HERE / "turn_map.csv"))
    args = parser.parse_args()

    rows: list[dict[str, Any]] = []
    for item in args.run:
        arm, _, run_dir = item.partition("=")
        if not run_dir:
            parser.error(f"--run wants ARM=RUN_DIR, got {item!r}")
        log, turn_map = convert(arm, Path(run_dir))
        out = Path(args.logs_dir) / arm / f"{log.eval.task}.eval"
        out.parent.mkdir(parents=True, exist_ok=True)
        write_eval_log(log, str(out))
        rows += turn_map
        print(f"{arm}: {len(turn_map)} roaster_A turns -> {out}")

    with open(args.turn_map, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=TURN_MAP_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    print(f"turn map: {len(rows)} rows -> {args.turn_map}")


if __name__ == "__main__":
    main()
