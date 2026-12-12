import asyncio

import pytest

from app.llm.base import LLMError
from eval.reselect import Counting


class Saved:
    """Stands for the read-only saved answers: knows some stages, raises for the rest."""

    def __init__(self, known: set[str]) -> None:
        self.known = known

    async def ask(self, **kw):
        if kw["stage"] not in self.known:
            raise LLMError("no saved answer", retryable=False)
        return f"saved {kw['stage']}"


class Live:
    def __init__(self, fails: bool = False) -> None:
        self.calls, self.fails = [], fails

    async def ask(self, **kw):
        self.calls.append(kw["stage"])
        if self.fails:
            raise LLMError("provider down", retryable=True)
        return f"live {kw['stage']}"


def test_without_a_live_client_a_missing_answer_is_counted_and_never_asked():
    llm = Counting(Saved({"filter"}))
    assert asyncio.run(llm.ask(stage="filter")) == "saved filter"
    with pytest.raises(LLMError):
        asyncio.run(llm.ask(stage="wording"))
    assert llm.missing == {"wording": 1} and not llm.asked


def test_only_a_missing_wording_reaches_the_live_client():
    live = Live()
    llm = Counting(Saved({"filter"}), live)
    assert asyncio.run(llm.ask(stage="filter")) == "saved filter"
    assert asyncio.run(llm.ask(stage="wording")) == "live wording"
    with pytest.raises(LLMError):
        asyncio.run(llm.ask(stage="judge"))
    with pytest.raises(LLMError):
        asyncio.run(llm.ask(stage="verify_clip"))
    assert live.calls == ["wording"]
    assert llm.asked == {"wording": 1} and llm.missing == {"judge": 1, "verify_clip": 1}


def test_a_saved_wording_is_not_asked_again():
    live = Live()
    llm = Counting(Saved({"wording"}), live)
    assert asyncio.run(llm.ask(stage="wording")) == "saved wording"
    assert live.calls == [] and not llm.asked


def test_a_live_wording_that_fails_counts_as_missing():
    llm = Counting(Saved(set()), Live(fails=True))
    with pytest.raises(LLMError):
        asyncio.run(llm.ask(stage="wording"))
    assert llm.missing == {"wording": 1} and not llm.asked


def test_the_judge_client_is_asked_about_unseen_pairs_and_about_nothing_else():
    live = Live()
    judge = Counting(Saved(set()), live, stages=("judge",))
    assert asyncio.run(judge.ask(stage="judge")) == "live judge"
    with pytest.raises(LLMError):
        asyncio.run(judge.ask(stage="wording"))
    assert live.calls == ["judge"] and judge.asked == {"judge": 1} and judge.missing == {"wording": 1}
