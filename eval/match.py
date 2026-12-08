"""Scores generated issues against strategist notes: pair, judge, assign one-to-one, score."""
import asyncio
import statistics

import numpy as np
from pydantic import BaseModel
from scipy.optimize import linear_sum_assignment

from app.config import HAIKU
from app.llm.base import LLM, LLMError
from app.schemas import Issue, Shot
from eval.dataset import HumanNote

__all__ = ["HumanNote", "Same", "Score", "ArmSummary", "candidate_pairs", "judge_pairs", "assign", "score",
           "weighted", "better"]


class Same(BaseModel):
    same_issue: bool


class Score(BaseModel):
    recall: float
    precision: float
    median_tc_error: float | None
    n_human: int
    n_issues: int
    matched: int


class ArmSummary(BaseModel):
    arm: str
    weighted_mean: float
    weighted_sd: float
    recall_mean: float
    precision_mean: float
    cost_mean: float
    seconds_mean: float
    per_cut: dict[str, float]


def _shot_of(t: float, shots: list[Shot]) -> int | None:
    for s in shots:
        if s.start <= t < s.end:
            return s.index
    return None


def candidate_pairs(issues: list[Issue], notes: list[HumanNote], shots: list[Shot],
                    window: float = 5.0) -> list[tuple[int, int]]:
    pairs = []
    for i, issue in enumerate(issues):
        issue_shot = _shot_of(issue.timecode, shots)
        for j, note in enumerate(notes):
            same_shot = issue_shot is not None and issue_shot == _shot_of(note.time, shots)
            if abs(issue.timecode - note.time) <= window or same_shot:
                pairs.append((i, j))
    return pairs


JUDGE = """You are matching two review notes about the same video.

Note A (written by a tool, at {ta:.1f}s): {a}
Note B (written by a human reviewer, at {tb:.1f}s): {b}

Would fixing what A describes also resolve what B asks, about the same moment? Answer true only when
both notes point at the same underlying problem (the same shot, line, character or object and the same
kind of fault). Different problems at the same moment are false. #{n}"""


JUDGE_LENIENT = """You are matching two review notes about the same video.

Note A (written by a tool, at {ta:.1f}s): {a}
Note B (written by a human reviewer, at {tb:.1f}s): {b}

The human writes short, informal notes. Answer true when A and B are about the same moment AND the same element
(the same shot, character, object, line of dialogue or sound), so that an editor acting on A would look at and fix
what B complains about, even if the two describe it differently. Answer false when they are about different
elements, or when A is unrelated to what bothers the human. #{n}"""


async def judge_pairs(pairs, issues, notes, llm: LLM, lenient: bool = False) -> dict[tuple[int, int], bool]:
    template = JUDGE_LENIENT if lenient else JUDGE
    async def one(pair):
        i, j = pair
        votes = 0
        for n in (1, 2, 3):
            try:
                r = await llm.ask(model=HAIKU, stage="judge", schema=Same, effort="low",
                                  prompt=template.format(ta=issues[i].timecode, a=issues[i].description,
                                                      tb=notes[j].time, b=notes[j].text, n=n))
                votes += int(r.same_issue)
            except LLMError:
                pass
        return pair, votes >= 2

    return dict(await asyncio.gather(*(one(p) for p in pairs)))


def assign(matches: dict[tuple[int, int], bool]) -> list[tuple[int, int]]:
    good = [p for p, ok in matches.items() if ok]
    if not good:
        return []
    rows = sorted({i for i, _ in good})
    cols = sorted({j for _, j in good})
    m = np.zeros((len(rows), len(cols)))
    for i, j in good:
        m[rows.index(i), cols.index(j)] = 1
    r, c = linear_sum_assignment(m, maximize=True)
    return [(rows[a], cols[b]) for a, b in zip(r, c) if m[a, b] == 1]


def score(issues: list[Issue], notes: list[HumanNote], assigned: list[tuple[int, int]]) -> Score:
    matched = len(assigned)
    errors = [abs(issues[i].timecode - notes[j].time) for i, j in assigned]
    return Score(recall=matched / len(notes) if notes else 0.0,
                 precision=matched / len(issues) if issues else 0.0,
                 median_tc_error=statistics.median(errors) if errors else None,
                 n_human=len(notes), n_issues=len(issues), matched=matched)


def weighted(s: Score) -> float:
    return 0.40 * s.recall + 0.25 * s.precision


def better(a: ArmSummary, b: ArmSummary, min_gain: float = 0.02) -> str | None:
    """The winning arm's name, or None when neither is clearly ahead."""
    for win, lose in ((a, b), (b, a)):
        if win.weighted_mean - lose.weighted_mean < min_gain:
            continue
        cuts = [c for c in win.per_cut if c in lose.per_cut]
        ahead = sum(1 for c in cuts if win.per_cut[c] > lose.per_cut[c])
        if cuts and ahead / len(cuts) >= 2 / 3:
            return win.arm
    return None
