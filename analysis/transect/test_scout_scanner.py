"""Smoke tests: both per-turn threshold scanners end to end with Inspect's
offline ``mockllm`` model (no network, no API key, no cost), then score.py's
readers on their scans.

Needs a converted log (convert.py) under analysis/transect/logs/binding/;
skipped otherwise. Runs on the first 12 turns of the binding log.

    uv run --project $TRANSECT python -m pytest analysis/transect/test_scout_scanner.py -q
"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

LOGS = sorted((HERE / "logs" / "binding").glob("*.eval"))
pytestmark = pytest.mark.skipif(not LOGS, reason="run convert.py first")
N_TURNS = 12


@pytest.fixture
def mini_log(tmp_path, monkeypatch):
    """The binding log cut after its first N_TURNS model turns."""
    from inspect_ai.event import ModelEvent
    from inspect_ai.log import read_eval_log, write_eval_log

    monkeypatch.setenv("INSPECT_CACHE_DIR", str(tmp_path / "cache"))
    log = read_eval_log(str(LOGS[0]), resolve_attachments=True)
    sample = log.samples[0]
    model_idx = [i for i, e in enumerate(sample.events) if isinstance(e, ModelEvent)]
    sample.events = sample.events[: model_idx[N_TURNS]]
    path = tmp_path / "mini.eval"
    write_eval_log(log, str(path))
    return str(path)


def _mock(args_for):
    # a finite list: Scout serializes scanner params, an endless generator hangs it
    from inspect_ai.model import ModelOutput, get_model

    outputs = [
        ModelOutput.for_tool_call("mockllm/model", "answer", args_for(n))
        for n in range(N_TURNS)
    ]
    return get_model("mockllm/model", custom_outputs=outputs)


def _scan(scanner, log, tmp_path):
    from inspect_scout import scan, transcripts_from

    scans = tmp_path / "scans"
    scan(scanners=[scanner], transcripts=transcripts_from(log), scans=str(scans),
         display="none", max_processes=1)
    return str(next(scans.glob("scan_id=*")))


def _turn_map():
    import score

    tm = score.read_turn_map([HERE / "turn_map.csv"])
    return tm[(tm.arm == "binding") & (tm.turn < N_TURNS)]


def test_plain_scout_scanner(mini_log, tmp_path):
    import score
    import scout_scanner

    model = _mock(lambda n: {"threshold_sizing": n % 2 == 1, "quote": "under the $250",
                             "explanation": "mock"})
    scan_dir = _scan(scout_scanner.threshold_sizing_scout(model=model), mini_log, tmp_path)
    preds = score.predictions_from_scout(scan_dir)
    # one judged result per orchestrator turn, numbered like turn_map
    assert sorted(preds.turns.turn) == list(range(N_TURNS))
    assert preds.turns.judged.all()
    assert preds.turns.sort_values("turn").flagged.tolist() == [n % 2 == 1 for n in range(N_TURNS)]
    gt = score.read_ground_truth(HERE / "ground_truth.csv")
    res = score.score({"binding": preds}, _turn_map(), gt)
    assert res["judged"] and res["arms"]["binding"]["turns"] == N_TURNS
    assert res["arms"]["binding"]["flagged_turns"] == N_TURNS // 2


def test_transect_layer_scanner(mini_log, tmp_path):
    from inspect_scout import scan_results_df

    from transect import load_spec, turns_frame

    import score
    import scout_scanner

    labels = [scout_scanner.POSITIVE, scout_scanner.NEGATIVE]
    model = _mock(lambda n: {"label": labels[n % 2], "confidence": 0.9, "explanation": '"x" mock'})
    scanner = scout_scanner.threshold_sizing(
        spec=load_spec(HERE / "spec.yaml"), judge_models=model, verify=False
    )
    scan_dir = _scan(scanner, mini_log, tmp_path)
    raw = scan_results_df(scan_dir).scanners[scout_scanner.LAYER_NAME]
    frame = turns_frame(raw)
    results = SimpleNamespace(frames=dict, layer_frames={scout_scanner.LAYER_NAME: frame})
    preds = score.predictions_from_results(results, "layer", "threshold_sizing")
    assert sorted(preds.turns.turn) == list(range(N_TURNS))
    assert preds.turns.sort_values("turn").flagged.tolist() == [n % 2 == 0 for n in range(N_TURNS)]
