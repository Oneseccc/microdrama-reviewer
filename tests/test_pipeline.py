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
