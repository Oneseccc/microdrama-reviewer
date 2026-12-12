import asyncio

import pytest
from fastapi.testclient import TestClient

from app import jobs, pipeline
from app.jobs import JobRunner
from app.llm.base import LLMError
from app.llm.fakes import FakeLLM
from app.llm.router import Router
from app.schemas import Issue
from app.storage import LocalStorage


@pytest.fixture
def storage(tmp_path):
    return LocalStorage(tmp_path / "store")


@pytest.fixture
def runner(storage, tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "STAGES", [])
    monkeypatch.setattr(jobs, "make_llm", lambda ledger, settings, job_dir, keys=None: FakeLLM({}))
    monkeypatch.setattr(jobs, "install_stages", lambda: None)
    return JobRunner(storage, tmp_path / "work", heartbeat_s=0.05)


async def wait_done(storage, id, timeout=60):
    for _ in range(int(timeout / 0.05)):
        job = storage.get_json(f"jobs/{id}/job.json")
        if job and job["status"] in ("done", "failed"):
            return job
        await asyncio.sleep(0.05)
    raise AssertionError("job did not finish")


def test_local_storage_roundtrip(tmp_path):
    s = LocalStorage(tmp_path)
    assert s.size("a/b.json") is None and s.get_json("a/b.json") is None
    s.put_json("a/b.json", {"x": 1})
    assert s.get_json("a/b.json") == {"x": 1} and s.size("a/b.json") > 0


async def test_job_done_writes_results(storage, runner, synthetic_video):
    storage.put_file("uploads/j1/source", synthetic_video, "video/mp4")
    runner.submit("j1", "best")
    job = await wait_done(storage, "j1")
    assert job["status"] == "done" and job["review"]["issues"] == []
    assert storage.size("jobs/j1/proxy.mp4") > 0


async def test_job_records_the_state_of_every_stage(storage, runner, synthetic_video, monkeypatch):
    async def fine(ctx, llm):
        return None

    async def broken(ctx, llm):
        raise RuntimeError("no")

    monkeypatch.setattr(pipeline, "STAGES", [("fine", fine), ("broken", broken)])
    storage.put_file("uploads/j7/source", synthetic_video, "video/mp4")
    runner.submit("j7", "best")
    job = await wait_done(storage, "j7")
    assert job["status"] == "done" and job["stages"] == {"fine": "done", "broken": "failed"}


async def test_the_providers_own_words_reach_the_job_record(storage, runner, synthetic_video, monkeypatch):
    async def refused(ctx, llm):
        raise LLMError("Google 429: Your prepayment credits are depleted. key=sk-or-secret")

    async def found(ctx, llm):
        ctx.issues.append(Issue(timecode=1, category="Story", description="d", severity="minor", shot=0))

    monkeypatch.setattr(pipeline, "STAGES", [("refused", refused), ("found", found)])
    storage.put_file("uploads/j10/source", synthetic_video, "video/mp4")
    runner.submit("j10", "best", {"openrouter": "sk-or-secret", "gemini": ""})
    job = await wait_done(storage, "j10")
    said = "refused: Google 429: Your prepayment credits are depleted. key=[key]"  # the visitor's key is never written
    assert job["status"] == "done" and job["warnings"] == [said] and job["review"]["warnings"] == [said]


async def test_a_review_where_no_model_call_went_through_fails_with_the_reason(storage, runner, synthetic_video, monkeypatch):
    said = "OpenRouter 402 (out of credits): Insufficient credits"
    router = Router("openrouter", FakeLLM({"a": [LLMError(said, retryable=True)], "b": [LLMError(said, retryable=True)]}), None)

    async def ask(ctx, llm):
        await llm.ask(model="m", prompt="p", schema=Issue, stage=pipeline.STAGE.get())

    monkeypatch.setattr(jobs, "make_llm", lambda ledger, settings, job_dir, keys=None: router)
    monkeypatch.setattr(pipeline, "STAGES", [("a", ask), ("b", ask)])
    storage.put_file("uploads/j11/source", synthetic_video, "video/mp4")
    runner.submit("j11", "best")
    job = await wait_done(storage, "j11")
    assert job["status"] == "failed" and job["review"] is None
    assert job["error"] == "No model call went through, so there is no review. " + said
    assert job["warnings"] == ["a: " + said, "b: " + said]


async def test_a_refusal_a_step_swallowed_and_a_fallback_are_both_reported(storage, runner, synthetic_video, monkeypatch):
    google = FakeLLM({"s": [LLMError("Google 429: Your prepayment credits are depleted.", retryable=True)] * 2})
    openrouter = FakeLLM({"s": [Issue(timecode=1, category="Story", description="d", severity="minor", shot=0),
                                LLMError("OpenRouter 402 (out of credits): Insufficient credits", retryable=True)]})
    router = Router("google", openrouter, google)

    async def carries_on(ctx, llm):
        for _ in range(2):
            try:
                await llm.ask(model="google/gemini-4-hydrogen", prompt="p", schema=Issue, stage="s")
            except LLMError:
                pass  # the step goes on without this answer, so no warning comes from the pipeline

    monkeypatch.setattr(jobs, "make_llm", lambda ledger, settings, job_dir, keys=None: router)
    monkeypatch.setattr(pipeline, "STAGES", [("s", carries_on)])
    storage.put_file("uploads/j12/source", synthetic_video, "video/mp4")
    runner.submit("j12", "best")
    job = await wait_done(storage, "j12")
    assert job["status"] == "done" and job["stages"] == {"s": "done"}
    assert job["review"]["warnings"] == [
        "1 model call refused: Google 429: Your prepayment credits are depleted.; the other provider refused too: "
        "OpenRouter 402 (out of credits): Insufficient credits",
        "2 model calls were sent to the other provider because the first one refused: "
        "Google 429: Your prepayment credits are depleted."]


async def test_job_not_a_video_fails_plainly(storage, runner, tmp_path):
    bad = tmp_path / "x.mp4"
    bad.write_text("nope")
    storage.put_file("uploads/j2/source", bad, "video/mp4")
    runner.submit("j2", "best")
    job = await wait_done(storage, "j2")
    assert (job["status"], job["error"], job["review"]) == ("failed", "This file is not a video we can read.", None)


async def test_job_too_long_fails_plainly(storage, runner, long_video):
    storage.put_file("uploads/j3/source", long_video, "video/mp4")
    runner.submit("j3", "best")
    assert (await wait_done(storage, "j3"))["error"] == "The video is longer than 300 seconds."


async def test_missing_upload_fails_plainly(storage, runner):
    runner.submit("j9", "best")
    assert (await wait_done(storage, "j9"))["error"] == "Upload not found."


async def test_submit_is_idempotent(storage, runner, synthetic_video):
    storage.put_file("uploads/j4/source", synthetic_video, "video/mp4")
    runner.submit("j4", "best")
    runner.submit("j4", "best")
    assert runner.queued + int(runner.busy) == 1
    await wait_done(storage, "j4")
    runner.submit("j4", "best")
    assert runner.queued == 0


async def test_reviews_run_side_by_side_and_a_waiting_one_keeps_its_heartbeat(storage, tmp_path, monkeypatch):
    started, release = [], asyncio.Event()

    async def slow_run(self, id, mode, keys=None, efforts=None, *limits):
        started.append(id)
        await release.wait()
        storage.put_json(f"jobs/{id}/job.json", dict(id=id, status="done", heartbeat=0))

    monkeypatch.setattr(JobRunner, "_run", slow_run)
    runner = JobRunner(storage, tmp_path / "work", heartbeat_s=0.05, parallel=2)
    for id in ("p1", "p2", "p3"):
        runner.submit(id, "best")
    await asyncio.sleep(0.02)
    assert started == ["p1", "p2"]  # two at once; the third waits for a slot
    assert runner.busy and runner.queued == 1
    first = storage.get_json("jobs/p3/job.json")
    assert first["status"] == "queued"
    await asyncio.sleep(0.2)
    assert storage.get_json("jobs/p3/job.json")["heartbeat"] > first["heartbeat"]
    release.set()
    await wait_done(storage, "p3")
    await asyncio.sleep(0.02)
    assert started == ["p1", "p2", "p3"]
    assert not runner.busy and runner.queued == 0


async def test_a_crashed_review_frees_its_slot(storage, tmp_path, monkeypatch):
    async def crash(self, id, mode, keys=None, efforts=None, *limits):
        if id == "c1":
            raise RuntimeError("boom")
        storage.put_json(f"jobs/{id}/job.json", dict(id=id, status="done", heartbeat=0))

    monkeypatch.setattr(JobRunner, "_run", crash)
    runner = JobRunner(storage, tmp_path / "work", heartbeat_s=0.05, parallel=1)
    runner.submit("c1", "best")
    runner.submit("c2", "best")
    assert (await wait_done(storage, "c2"))["status"] == "done"


async def test_budget_guard(storage, runner, synthetic_video):
    storage.put_json("spend/total.json", {"total": 999.0})
    storage.put_file("uploads/j5/source", synthetic_video, "video/mp4")
    runner.submit("j5", "best")
    assert (await wait_done(storage, "j5"))["error"] == (
        "The review budget for this demo is used up. Enter your own API keys to run a review.")


def test_local_api_flow(tmp_path, monkeypatch, synthetic_video):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("R2_BUCKET", raising=False)
    monkeypatch.setattr(pipeline, "STAGES", [])
    monkeypatch.setattr(jobs, "make_llm", lambda ledger, settings, job_dir: FakeLLM({}))
    monkeypatch.setattr(jobs, "install_stages", lambda: None)
    from app.main import create_app
    with TestClient(create_app()) as client:
        assert client.get("/health").json()["ok"] is True
        up = client.post("/api/uploads").json()
        assert client.put(up["uploadUrl"], content=synthetic_video.read_bytes()).status_code == 200
        assert client.post("/api/reviews", json={"id": up["id"], "mode": "best"}).json() == {"id": up["id"]}
        import time
        for _ in range(400):
            job = client.get(f"/api/reviews/{up['id']}").json()
            if job["status"] in ("done", "failed"):
                break
            time.sleep(0.05)
        assert job["status"] == "done"
        r = client.get(f"/api/reviews/{up['id']}/video", headers={"Range": "bytes=0-99"})
        assert r.status_code == 206 and len(r.content) == 100
        assert client.get("/api/reviews/00000000-0000").status_code == 404
        assert client.get("/").status_code == 200


def test_concurrent_json_writes_never_fail(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    s = LocalStorage(tmp_path)

    def write(n):
        s.put_json("jobs/x/job.json", {"n": n})
        return s.get_json("jobs/x/job.json")

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(write, range(200)))
    assert s.get_json("jobs/x/job.json")["n"] in range(200)
    assert all(r is None or "n" in r for r in results)


async def test_live_site_needs_the_visitors_own_keys(storage, runner, synthetic_video, monkeypatch):
    monkeypatch.setenv("REQUIRE_USER_KEYS", "1")
    storage.put_file("uploads/k1/source", synthetic_video, "video/mp4")
    runner.submit("k1", "best")
    assert (await wait_done(storage, "k1"))["error"] == "Enter your OpenRouter API key to run a review."


async def test_visitors_keys_are_used_and_never_stored(storage, runner, synthetic_video, monkeypatch):
    monkeypatch.setenv("REQUIRE_USER_KEYS", "1")
    seen = {}

    def fake(ledger, settings, job_dir, keys=None):
        seen.update(keys=keys, backend=settings.backend)
        return FakeLLM({})

    monkeypatch.setattr(jobs, "make_llm", fake)
    storage.put_json("spend/total.json", {"total": 9999})  # the owner's budget does not apply to a visitor's keys
    storage.put_file("uploads/k2/source", synthetic_video, "video/mp4")
    runner.submit("k2", "best", dict(openrouter="sk-or-visitor-secret", gemini=""))
    job = await wait_done(storage, "k2")
    assert job["status"] == "done"
    assert seen == dict(keys=dict(openrouter="sk-or-visitor-secret", gemini=""), backend="openrouter")
    stored = "".join(p.read_text(errors="ignore") for p in storage.root.rglob("*.json"))
    assert "sk-or-visitor-secret" not in stored


async def test_review_on_the_sites_keys_is_cut_to_its_first_seconds(storage, runner, synthetic_video):
    storage.put_file("uploads/f1/source", synthetic_video, "video/mp4")
    runner.submit("f1", "best", None, None, 2.0, True)
    job = await wait_done(storage, "f1")
    assert job["status"] == "done" and job["review"]["first_seconds"] == 2.0
    from app.media import probe
    assert probe(storage.path("jobs/f1/proxy.mp4")).duration == pytest.approx(2.0, abs=0.2)


async def test_review_on_the_sites_keys_refuses_a_longer_video_that_may_not_be_cut(storage, runner, synthetic_video):
    storage.put_file("uploads/f2/source", synthetic_video, "video/mp4")
    runner.submit("f2", "best", None, None, 2.0, False)
    job = await wait_done(storage, "f2")
    assert job["status"] == "failed" and job["error"].startswith("The video is longer than 2 seconds. On this site's keys")


async def test_a_short_video_on_the_sites_keys_is_reviewed_whole(storage, runner, synthetic_video):
    storage.put_file("uploads/f3/source", synthetic_video, "video/mp4")
    runner.submit("f3", "best", None, None, 100.0, False)
    job = await wait_done(storage, "f3")
    assert job["status"] == "done" and job["review"]["first_seconds"] is None


async def test_the_visitors_own_keys_lift_the_limit_of_the_sites_keys(storage, runner, synthetic_video):
    storage.put_file("uploads/f4/source", synthetic_video, "video/mp4")
    runner.submit("f4", "best", dict(openrouter="sk-or-own", gemini=""), None, 2.0, False)
    job = await wait_done(storage, "f4")
    assert job["status"] == "done" and job["review"]["first_seconds"] is None
