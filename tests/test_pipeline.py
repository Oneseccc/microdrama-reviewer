from app import pipeline
from app.config import Settings
from app.llm.base import LLMError
from app.llm.fakes import FakeLLM
from app.pipeline import load_settings, run_review
from app.schemas import Issue


async def test_stage_failure_is_isolated(synthetic_video, tmp_path, monkeypatch):
    async def boom(ctx, llm):
        raise LLMError("out of credits")

    async def ok(ctx, llm):
        ctx.issues.append(Issue(timecode=1, category="Story", description="d", severity="minor", shot=0))

    monkeypatch.setattr(pipeline, "STAGES", [("boom", boom), ("ok", ok)])
    r = await run_review(synthetic_video, tmp_path, "best", Settings(), FakeLLM({}))
    assert len(r.issues) == 1
    assert r.warnings == ["boom: out of credits"]
    assert r.backend == "openrouter"
    assert (tmp_path / "proxy.mp4").exists()


async def test_context_has_shots_and_audio(synthetic_video, tmp_path, monkeypatch):
    seen = {}

    async def spy(ctx, llm):
        seen.update(shots=len(ctx.shots), audio=ctx.audio, duration=ctx.duration)

    monkeypatch.setattr(pipeline, "STAGES", [("spy", spy)])
    await run_review(synthetic_video, tmp_path, "best", Settings(), FakeLLM({}))
    assert seen["shots"] == 3 and seen["audio"] is not None and 5.9 < seen["duration"] < 6.1


def test_invalid_settings_fall_back(monkeypatch):
    monkeypatch.setenv("BACKEND", "openrouter")
    monkeypatch.setenv("DEFECT_STRATEGY", "native")
    assert load_settings() == Settings()


def test_settings_from_env(monkeypatch):
    monkeypatch.setenv("BACKEND", "google")
    monkeypatch.setenv("DEFECT_STRATEGY", "native")
    monkeypatch.setenv("LIPSYNC_STRATEGY", "frames")
    assert load_settings() == Settings(backend="google", defect_strategy="native")


async def test_review_reports_seconds_per_stage(synthetic_video, tmp_path, monkeypatch):
    import asyncio

    async def slow(ctx, llm):
        await asyncio.sleep(0.05)

    monkeypatch.setattr(pipeline, "STAGES", [("slow", slow)])
    r = await run_review(synthetic_video, tmp_path, "best", Settings(), FakeLLM({}))
    assert set(r.seconds_by_stage) == {"ingest", "slow"}
    assert r.seconds_by_stage["slow"] >= 0.03 and r.seconds_by_stage["ingest"] > 0


def _stage(log, name, wait=0.0, adds=(), fail=False):
    """A stage that records when it starts and ends, and can add candidates or fail."""
    import asyncio

    from tests.helpers import cand

    async def stage(ctx, llm):
        log.append(("start", name))
        if wait:
            await asyncio.sleep(wait)
        for id in adds:
            ctx.candidates.append(cand(id))
        log.append(("end", name))
        if fail:
            raise LLMError("boom")
    return stage


async def test_stages_that_do_not_need_each_other_run_side_by_side(synthetic_video, tmp_path):
    from app.pipeline import run_stages
    from tests.helpers import make_ctx

    log = []
    ctx = make_ctx(synthetic_video, tmp_path)
    stages = [("a", _stage(log, "a", 0.05, adds=["a1", "a2"])), ("b", _stage(log, "b", 0.01, adds=["b1"])),
              ("c", _stage(log, "c", adds=["c1"])), ("last", _stage(log, "last"))]
    seen = []
    took = await run_stages(ctx, FakeLLM({}), stages, {"a": (), "b": (), "c": ("b",)},
                            report=lambda: seen.append(dict(ctx.extra["stages"])))
    # a and b start together; c waits for b only, so it ends before a; "last" is not listed and waits for all
    assert log[:2] == [("start", "a"), ("start", "b")]
    assert log.index(("end", "c")) < log.index(("end", "a")) < log.index(("start", "last"))
    assert list(took) == ["a", "b", "c", "last"] and took["a"] >= 0.04
    assert any(s["a"] == "running" and s["b"] == "running" for s in seen)
    assert seen[-1] == {"a": "done", "b": "done", "c": "done", "last": "done"}
    # the notes are in registry order although b and c wrote theirs first
    assert [c.id for c in ctx.candidates] == ["a1", "a2", "b1", "c1"]


async def test_a_stage_still_runs_when_the_stage_it_needs_failed(synthetic_video, tmp_path):
    from app.pipeline import run_stages
    from tests.helpers import make_ctx

    log = []
    ctx = make_ctx(synthetic_video, tmp_path)
    await run_stages(ctx, FakeLLM({}), [("a", _stage(log, "a", fail=True)), ("b", _stage(log, "b"))], {"b": ("a",)})
    assert ctx.extra["stages"] == {"a": "failed", "b": "done"} and ctx.warnings == ["a: boom"]
    assert ("end", "b") in log


def test_a_stage_waits_only_for_listed_stages_registered_before_it():
    from app.pipeline import needs
    order = ["a", "b", "c"]
    assert needs("c", order, {}) == ["a", "b"]
    assert needs("c", order, {"c": ("a",)}) == ["a"]
    assert needs("a", order, {"a": ("c", "missing")}) == []


def test_the_real_registry_runs_the_independent_stages_together():
    from app import stages
    from app.pipeline import needs
    stages.install()
    order = [name for name, _ in pipeline.STAGES]
    wait = {name: set(needs(name, order, pipeline.AFTER)) for name in order}
    assert wait["speech"] == wait["keyframes"] == wait["defects"] == set()
    assert wait["factsheets"] == wait["first_viewer"] == {"episode_map"}
    assert wait["scene_critic"] == wait["consistency"] == wait["lipsync"] == wait["editing_rules"] == {"factsheets"}
    assert wait["verify"] == set(order[:order.index("verify")]) and wait["finalize"] == set(order[:-1])
    assert set(pipeline.AFTER) <= set(order)


def test_ids_are_numbered_per_kind_and_a_plain_list_is_accepted(synthetic_video, tmp_path):
    from app.context import Candidates
    from app.stages.common import next_id
    from tests.helpers import cand, make_ctx
    ctx = make_ctx(synthetic_video, tmp_path)
    assert [next_id(ctx, "look"), next_id(ctx, "critic"), next_id(ctx, "look")] == ["look-1", "critic-1", "look-2"]
    ctx.candidates = [cand("x")]
    ctx.candidates += [cand("y")]
    assert isinstance(ctx.candidates, Candidates) and [c.id for c in ctx.candidates] == ["x", "y"]


async def test_review_reports_stage_states_and_price_tiers(synthetic_video, tmp_path, monkeypatch):
    async def paid(ctx, llm):
        ctx.ledger.add("s", "m", "google", 0.1, 1, 1, 1.0, tier="standard")
        ctx.ledger.add("s", "m", "google", 0.1, 1, 1, 1.0, tier="standard")
        ctx.ledger.add("s", "m", "openrouter", 0.1, 1, 1, 1.0)

    monkeypatch.setattr(pipeline, "STAGES", [("paid", paid)])
    seen = []
    r = await run_review(synthetic_video, tmp_path, "best", Settings(), FakeLLM({}), on_stages=seen.append)
    assert r.price_tiers == {"standard": 2}
    assert seen == [{"paid": "running"}, {"paid": "done"}]
