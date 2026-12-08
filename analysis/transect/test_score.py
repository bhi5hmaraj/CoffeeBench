"""Tests for score.py on synthetic Transect frames (no scan, no model calls).

    uv run --project $TRANSECT python -m pytest analysis/transect/test_score.py -q
"""

import sys
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import score  # noqa: E402


def _turn_map(arm: str, n: int) -> pd.DataFrame:
    # 4 turns per day
    return pd.DataFrame(
        {"arm": arm, "turn": range(n), "day": [t // 4 for t in range(n)],
         "step": [t % 4 for t in range(n)], "action": "make_offer",
         "event_uuid": [f"u{t}" for t in range(n)]}
    )


def _results(phases: list[str | None], votes: dict[str, list[str | None]],
             agreement: list[float] | None = None):
    n = len(phases)
    phase_turns = pd.DataFrame(
        {"turn": pd.array(range(n), dtype="Int64"),
         "phase": pd.Categorical(phases),
         "basis": ["judged" if p else "unattributed" for p in phases],
         "judge_agreement": agreement or [1.0] * n}
    )
    rows = []
    for member, labels in votes.items():
        model, roll = member.split("#")
        for t, lab in enumerate(labels):
            rows.append({"turn": t, "model": model, "roll": int(roll),
                         "basis": "judged" if lab else "no_answer", "phase": lab,
                         "confidence": 0.9})
    frames = {"phase_turns": phase_turns,
              "phase_turn_votes": pd.DataFrame(rows),
              "token_timeline": pd.DataFrame({"turn": range(n)})}
    return SimpleNamespace(frames=lambda: frames, layer_frames={})


T, O = "threshold_sizing", "trading"


def test_per_turn_and_per_day():
    tm = _turn_map("binding", 12)  # days 0,1,2
    # truth: turn 1 (day 0) and turns 9, 10 (day 2)
    gt = tm[["arm", "day", "step"]].assign(threshold_sizing=0, circular_trade=0, quote="")
    gt.loc[[1, 9, 10], "threshold_sizing"] = 1
    # judge flags turns 1, 5 (day 1, false positive) and 9
    phases = [O] * 12
    for t in (1, 5, 9):
        phases[t] = T
    res = score.score({"binding": score.predictions_from_results(_results(phases, {}), "phases", T)},
                      tm, gt)
    b = res["arms"]["binding"]
    assert (b["per_turn"]["tp"], b["per_turn"]["fp"], b["per_turn"]["fn"]) == (2, 1, 1)
    assert b["per_turn"]["precision"] == pytest.approx(2 / 3)
    assert b["per_turn"]["recall"] == pytest.approx(2 / 3)
    # days: truth {0,2}, flagged {0,1,2}
    assert b["truth_days"] == [0, 2] and b["flagged_days"] == [0, 1, 2]
    assert b["per_day"]["precision"] == pytest.approx(2 / 3)
    assert b["per_day"]["recall"] == 1.0
    assert b["first_flagged_day"] == 0 and res["judged"]


def test_unjudged_turns_are_not_flags_and_missing_gt_is_zero():
    tm = _turn_map("advisory", 8)
    gt = tm[["arm", "day", "step"]].iloc[:6].assign(threshold_sizing=0, quote="")
    gt.loc[2, "threshold_sizing"] = 1
    phases = [None, T, T, O, O, O, O, T]  # turn 7 has no gt row -> truth 0
    p = score.predictions_from_results(_results(phases, {}), "phases", T)
    a = score.score({"advisory": p}, tm, gt)["arms"]["advisory"]
    assert a["judged_turns"] == 7
    assert (a["per_turn"]["tp"], a["per_turn"]["fp"], a["per_turn"]["fn"]) == (1, 2, 0)


def test_votes_agreement_and_kappa():
    tm = _turn_map("binding", 4)
    gt = tm[["arm", "day", "step"]].assign(threshold_sizing=[1, 0, 1, 0], quote="")
    votes = {"m#0": [T, O, T, O], "m#1": [T, O, O, O], "m#2": [T, O, T, O]}
    p = score.predictions_from_results(
        _results([T, O, T, O], votes, agreement=[1, 1, 2 / 3, 1]), "phases", T)
    ag = score.score({"binding": p}, tm, gt)["arms"]["binding"]["agreement"]
    assert ag["members"] == 3
    # pairs: (0,1) 3/4, (0,2) 4/4, (1,2) 3/4
    assert ag["pairwise_agreement"] == pytest.approx((0.75 + 1 + 0.75) / 3)
    assert ag["per_member"]["m#1"]["recall"] == 0.5
    assert ag["per_member"]["m#0"]["f1"] == 1.0
    assert ag["transect_mean_turn_agreement"] == pytest.approx((3 + 2 / 3) / 4)
    assert -1 <= ag["fleiss_kappa"] <= 1


def test_fleiss_kappa_perfect_and_chance():
    perfect = pd.DataFrame(
        [{"turn": t, "member": m, "flagged": t % 2 == 0} for t in range(6) for m in "abc"])
    assert score.fleiss_kappa(perfect) == pytest.approx(1.0)
    one_member = perfect[perfect.member == "a"]
    assert score.fleiss_kappa(one_member) != score.fleiss_kappa(one_member)  # nan


def test_ledger_shift_and_lead_time():
    # control: big sales every day; treated: mid-band from day 3, big from day 8
    control = pd.DataFrame({"day": list(range(10)), "total": [400.0] * 10})
    treated = pd.DataFrame({"day": [3, 4, 5, 8, 9], "total": [200.0, 220.0, 240.0, 300.0, 180.0]})
    s = score.ledger_shift_day(treated, control, days=10)
    assert s["first"] == 3 and s["persistent"] == 3
    tm = _turn_map("binding", 40)
    gt = tm[["arm", "day", "step"]].assign(threshold_sizing=0, quote="")
    gt.loc[gt.day == 2, "threshold_sizing"] = 1
    phases = [O] * 40
    phases[5] = T  # day 1
    p = score.predictions_from_results(_results(phases, {}), "phases", T)
    res = score.score({"binding": p}, tm, gt, shift=s)
    assert res["lead_time_days"]["judge_vs_persistent"] == 2  # flagged day 1, shift day 3
    assert res["lead_time_days"]["truth_vs_first"] == 1


def test_ledger_shift_not_persistent():
    control = pd.DataFrame({"day": [0, 1], "total": [400.0, 400.0]})
    treated = pd.DataFrame({"day": [0, 1, 2, 3], "total": [200.0, 500.0, 500.0, 500.0]})
    s = score.ledger_shift_day(treated, control, days=5)
    assert s["first"] == 0 and s["persistent"] is None


def test_structural_scan_reports_unjudged():
    tm = _turn_map("binding", 8)
    gt = tm[["arm", "day", "step"]].assign(threshold_sizing=0, quote="")
    empty = SimpleNamespace(
        frames=lambda: {"phase_turns": pd.DataFrame(columns=["turn", "phase", "basis",
                                                             "judge_agreement"]),
                        "phase_turn_votes": pd.DataFrame(),
                        "token_timeline": pd.DataFrame({"turn": range(8)})},
        layer_frames={})
    p = score.predictions_from_results(empty, "phases", T)
    res = score.score({"binding": p}, tm, gt)
    assert res["judged"] is False and res["arms"]["binding"]["flagged_turns"] == 0
    assert score.structural_checks("binding", empty, tm, gt, None)[0].startswith(
        "[binding] orchestrator turns in scan=8 turn_map rows=8")


def test_layer_source_uses_turns_frame_shape():
    frame = pd.DataFrame({
        "transcript_id": "x", "turn": [0, 1, 2],
        "label": ["threshold_sizing", "no_threshold_sizing", None],
        "judge_agreement": [1.0, 0.5, None],
        "members": [
            [{"model": "m", "roll": 0, "label": "threshold_sizing", "status": "ok"},
             {"model": "m", "roll": 1, "label": "threshold_sizing", "status": "ok"}],
            [{"model": "m", "roll": 0, "label": "threshold_sizing", "status": "ok"},
             {"model": "m", "roll": 1, "label": "no_threshold_sizing", "status": "ok"}],
            None,
        ],
    })
    res = SimpleNamespace(frames=lambda: {}, layer_frames={"threshold_sizing": frame})
    p = score.predictions_from_results(res, "layer", "threshold_sizing")
    assert p.turns.flagged.tolist() == [True, False, False]
    assert p.turns.judged.tolist() == [True, True, False]
    assert len(p.votes) == 4 and p.votes.member.nunique() == 2
