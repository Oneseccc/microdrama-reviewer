import asyncio

import pytest
from fastapi.testclient import TestClient

from app import jobs, pipeline
from app.jobs import JobRunner
from app.llm.fakes import FakeLLM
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


async def test_budget_guard(storage, runner, synthetic_video):
    storage.put_json("spend/total.json", {"total": 999.0})
    storage.put_file("uploads/j5/source", synthetic_video, "video/mp4")
    runner.submit("j5", "best")
    assert (await wait_done(storage, "j5"))["error"] == "The review budget for this demo is used up."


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
