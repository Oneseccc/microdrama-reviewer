import pytest

from app.llm.fakes import FakeLLM
from app.schemas import Issue, Shot
from eval.match import (ArmSummary, HumanNote, Same, assign, better, candidate_pairs, judge_pairs, score,
                        weighted)


def issue(t, shot=0):
    return Issue(timecode=t, category="Story", description=f"d{t}", severity="minor", shot=shot)


def test_pairs_by_window_and_shot():
    shots = [Shot(index=0, start=0, end=10), Shot(index=1, start=10, end=30)]
    notes = [HumanNote(time=28, text="a"), HumanNote(time=50, text="b"), HumanNote(time=9, text="c")]
    assert candidate_pairs([issue(12, 1)], notes, shots) == [(0, 0), (0, 2)]


def test_assign_is_one_to_one():
    assert len(assign({(0, 0): True, (1, 0): True, (1, 1): False})) == 1


def test_score_and_weighted():
    s = score([issue(1), issue(2), issue(3), issue(4)], [HumanNote(time=1, text="a"), HumanNote(time=9, text="b")],
              [(0, 0)])
    assert (s.recall, s.precision) == (0.5, 0.25)
    assert weighted(s) == pytest.approx(0.2625)
    assert s.median_tc_error == 0.0


def test_score_empty_issues():
    s = score([], [HumanNote(time=1, text="a")], [])
    assert (s.recall, s.precision, s.median_tc_error) == (0.0, 0.0, None)


async def test_judge_majority():
    llm = FakeLLM({"judge": [Same(same_issue=True), Same(same_issue=False), Same(same_issue=True)]})
    assert await judge_pairs([(0, 0)], [issue(1)], [HumanNote(time=1, text="a")], llm) == {(0, 0): True}


def arm(name, mean, per_cut):
    return ArmSummary(arm=name, weighted_mean=mean, weighted_sd=0, recall_mean=0, precision_mean=0,
                      cost_mean=0, seconds_mean=0, per_cut=per_cut)


def test_better_needs_margin_and_breadth():
    a = arm("A", 0.30, {"c1": .30, "c2": .30, "c3": .30})
    assert better(a, arm("B", 0.31, {"c1": .40, "c2": .26, "c3": .27})) is None
    assert better(a, arm("C", 0.35, {"c1": .36, "c2": .35, "c3": .29})) == "C"
    assert better(a, arm("D", 0.35, {"c1": .60, "c2": .25, "c3": .20})) is None
