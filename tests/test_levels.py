"""Reasoning levels: a visitor may raise a step above the tested level, never lower it; the models are fixed."""
import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import config, pipeline
from app.llm.fakes import FakeLLM
from app.llm.google import output_allowance
from app.llm.openrouter import build_body
from app.pipeline import run_review
from app.schemas import Review

ROOT = Path(__file__).resolve().parent.parent


def test_levels_default_to_tested_and_only_go_up():
    assert config.resolve_efforts(None) == config.TESTED_EFFORTS
    assert config.resolve_efforts({"scene_critic": "high"})["scene_critic"] == "high"
    assert config.resolve_efforts({"factsheets": "low"}) == config.TESTED_EFFORTS
    for bad in ({"scene_critic": "low"}, {"verify_frames": "minimal"}, {"map_model": "high"}, {"filter": "max"}):
        with pytest.raises(ValueError):
            config.resolve_efforts(bad)


def test_every_copy_of_the_tested_levels_agrees():
    """The Worker and the page each carry the table; neither may drift from app/config.py."""
    worker = (ROOT / "worker" / "src" / "lib.ts").read_text(encoding="utf-8")
    block = re.search(r"TESTED_EFFORTS: Record<string, string> = \{(.*?)\};", worker, re.S).group(1)
    assert dict(re.findall(r'(\w+): "(\w+)"', block)) == config.TESTED_EFFORTS
    page = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    steps = json.loads(re.search(r'<script type="application/json" id="model-steps">(.*?)</script>', page, re.S).group(1))
    assert {s["key"]: s["tested"] for s in steps} == config.TESTED_EFFORTS


def test_high_reasoning_gets_a_larger_output_allowance():
    assert output_allowance("low") == output_allowance("medium") == 16000
    assert output_allowance("high") == 32768

    class Out(Review):
        pass

    body = lambda effort: build_body(model="m", prompt="p", schema=Out, images=[], video_path=None, audio=None, effort=effort)
    assert body("medium")["max_tokens"] == 8000 and body("high")["max_tokens"] == 24000


async def test_review_records_the_levels_it_ran_with(synthetic_video, tmp_path, monkeypatch):
    seen = []

    async def stage(ctx, llm):
        seen.append(dict(ctx.efforts))

    monkeypatch.setattr(pipeline, "STAGES", [("probe", stage)])
    review = await run_review(synthetic_video, tmp_path / "job", "best", config.Settings(), FakeLLM({}),
                              efforts={"consistency": "high"})
    assert seen[0]["consistency"] == "high" and seen[0]["scene_critic"] == "medium"
    assert review.efforts == seen[0]
    with pytest.raises(ValueError):
        await run_review(synthetic_video, tmp_path / "job2", "best", config.Settings(), FakeLLM({}),
                         efforts={"consistency": "low"})


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("R2_BUCKET", raising=False)
    from app.main import create_app
    return TestClient(create_app()), tmp_path / "data"


def test_api_refuses_a_level_below_tested(client):
    c, _ = client
    r = c.post("/api/reviews", json={"id": "aaaaaaaa-0000", "efforts": {"scene_critic": "low"}})
    assert r.status_code == 400 and "below the tested level" in r.json()["detail"]
    assert c.post("/jobs", json={"id": "aaaaaaaa-0000", "efforts": {"nope": "high"}}).status_code == 400


def test_tested_episodes_are_served_from_storage(client):
    c, data = client
    assert c.get("/api/examples").json() == {"examples": []}
    folder = data / "examples" / "a"
    (folder / "evidence").mkdir(parents=True)
    (data / "examples" / "index.json").write_text(json.dumps({"examples": [{"id": "a"}]}), encoding="utf-8")
    (folder / "review.json").write_text(json.dumps({"id": "a", "issues": []}), encoding="utf-8")
    (folder / "video.mp4").write_bytes(b"0123456789")
    (folder / "evidence" / "f.jpg").write_bytes(b"jpg")
    assert c.get("/api/examples").json()["examples"][0]["id"] == "a"
    assert c.get("/api/examples/a").json()["id"] == "a"
    part = c.get("/api/examples/a/video", headers={"Range": "bytes=2-5"})
    assert (part.status_code, part.content, part.headers["content-range"]) == (206, b"2345", "bytes 2-5/10")
    assert c.get("/api/examples/a/evidence/f.jpg").content == b"jpg"
    assert c.get("/api/examples/zz").status_code == 404
    assert c.get("/api/examples/..%2Fjobs").status_code in (400, 404)


def test_readme_diagrams_are_the_sources_the_site_renders():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    blocks = [b.strip() for b in re.findall(r"```mermaid\n(.*?)```", readme, re.S)]
    sources = [(ROOT / "docs" / "diagrams" / f"{name}.mmd").read_text(encoding="utf-8").strip()
               for name in ("pipeline", "model-call", "request")]
    assert blocks == sources
    for name in ("pipeline", "model-call", "request"):
        for theme in ("light", "dark"):
            assert (ROOT / "web" / "diagrams" / f"{name}.{theme}.svg").stat().st_size > 10_000
