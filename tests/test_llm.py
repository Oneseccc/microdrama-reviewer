import json

import httpx
import pytest
from PIL import Image
from pydantic import BaseModel

from app.context import CostLedger
from app.llm.base import LLMError, VideoRef
from app.llm.cache import DiskCache, cache_key
from app.llm.fakes import FakeLLM
from app.llm.google import google_cost, google_model_id, served_tier
from app.llm.openrouter import OpenRouterLLM, build_body
from app.llm.router import Router


class R(BaseModel):
    ok: bool


OK = {"choices": [{"message": {"content": '{"ok": true}'}}],
      "usage": {"cost": 0.02, "prompt_tokens": 5, "completion_tokens": 2}}


def test_openrouter_body_shape(tmp_path):
    img = tmp_path / "a.jpg"
    Image.new("RGB", (8, 8)).save(img)
    b = build_body(model="google/gemini-4-hydrogen", prompt="p", schema=R, images=[("S1", img)],
                   video_path=None, audio=None, effort="low")
    parts = b["messages"][0]["content"]
    assert [p["type"] for p in parts] == ["text", "text", "image_url"]
    assert parts[1]["text"] == "S1"
    assert parts[2]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert b["response_format"]["json_schema"]["strict"] is True
    assert b["response_format"]["json_schema"]["schema"]["additionalProperties"] is False
    assert b["provider"] == {"require_parameters": True, "data_collection": "deny"}


async def test_openrouter_cost_cache_and_clip(tmp_path, synthetic_video):
    seen = []

    def handler(req):
        seen.append(json.loads(req.content))
        return httpx.Response(200, json=OK)

    led = CostLedger()
    llm = OpenRouterLLM(led, DiskCache(tmp_path / "c"), "k", tmp_path, transport=httpx.MockTransport(handler))
    v = VideoRef(path=synthetic_video, start=1.0, end=3.0, fps=8)
    for _ in range(2):
        assert (await llm.ask(model="google/gemini-4-hydrogen", prompt="p", schema=R, stage="s", video=v)).ok
    assert len(seen) == 1
    assert led.total_usd() == pytest.approx(0.02)
    assert led.by_backend() == {"openrouter": pytest.approx(0.02)}
    assert seen[0]["messages"][0]["content"][-1]["video_url"]["url"].startswith("data:video/mp4;base64,")


async def test_402_not_retried_and_retryable(tmp_path):
    n = {"c": 0}

    def handler(req):
        n["c"] += 1
        return httpx.Response(402, json={"error": {"message": "Insufficient credits"}})

    llm = OpenRouterLLM(CostLedger(), DiskCache(tmp_path), "k", tmp_path, transport=httpx.MockTransport(handler))
    with pytest.raises(LLMError, match="out of credits") as e:
        await llm.ask(model="m", prompt="p", schema=R, stage="s")
    assert n["c"] == 1 and e.value.retryable


async def test_invalid_json_retried_once_then_error(tmp_path):
    n = {"c": 0}

    def handler(req):
        n["c"] += 1
        return httpx.Response(200, json={"choices": [{"message": {"content": "not json"}}],
                                         "usage": {"cost": 0, "prompt_tokens": 1, "completion_tokens": 1}})

    llm = OpenRouterLLM(CostLedger(), DiskCache(tmp_path), "k", tmp_path, transport=httpx.MockTransport(handler))
    with pytest.raises(LLMError) as e:
        await llm.ask(model="m", prompt="p", schema=R, stage="s")
    assert n["c"] == 2 and not e.value.retryable


def test_google_helpers():
    assert google_model_id("google/gemini-4-carbon") == "gemini-4-carbon"
    with pytest.raises(LLMError):
        google_model_id("anthropic/claude-opus-5.5")
    assert google_cost("google/gemini-4-hydrogen", 1_000_000, 100_000) == pytest.approx(2.25)


def test_served_tier_is_read_from_the_usage_and_kept_in_the_ledger():
    from types import SimpleNamespace

    from google.genai import types

    assert served_tier(SimpleNamespace(service_tier=types.ServiceTier.PRIORITY)) == "priority"
    assert served_tier(SimpleNamespace(service_tier="STANDARD")) == "standard"
    assert served_tier(SimpleNamespace()) is None and served_tier(None) is None
    ledger = CostLedger()
    ledger.add("s", "m", "google", 0.1, 10, 5, 1.0, tier="standard")
    ledger.add("s", "m", "openrouter", 0.1, 10, 5, 1.0)
    assert [e["tier"] for e in ledger.entries] == ["standard", None]


def _retryable() -> LLMError:
    return LLMError("429", retryable=True)


async def test_router_routes_and_falls_back():
    g = FakeLLM({"s": [_retryable(), R(ok=True)]})
    o = FakeLLM({"s": [R(ok=True), R(ok=True)]})
    r = Router("google", o, g)
    assert (await r.ask(model="google/gemini-4-hydrogen", prompt="p", schema=R, stage="s")).ok
    assert (len(g.calls), len(o.calls)) == (1, 1)
    await r.ask(model="anthropic/claude-opus-5.5", prompt="p", schema=R, stage="s")
    assert len(o.calls) == 2 and len(g.calls) == 1
    await r.ask(model="google/gemini-4-hydrogen", prompt="p", schema=R, stage="s")
    assert len(g.calls) == 2


async def test_router_openrouter_only():
    o = FakeLLM({"s": [R(ok=True)]})
    await Router("openrouter", o, None).ask(model="google/gemini-4-hydrogen", prompt="p", schema=R, stage="s")
    assert len(o.calls) == 1


async def test_fake_pops_in_order():
    f = FakeLLM({"s": [R(ok=True), LLMError("boom")]})
    assert (await f.ask(model="m", prompt="p", schema=R, stage="s")).ok
    with pytest.raises(LLMError):
        await f.ask(model="m", prompt="p", schema=R, stage="s")
    assert len(f.calls) == 2


def test_cache_roundtrip_and_key(tmp_path):
    c = DiskCache(tmp_path)
    k = cache_key("a", b"b")
    assert c.get(k) is None
    c.put(k, "v")
    assert c.get(k) == "v"
    assert cache_key("m", "p", "2.0") != cache_key("m", "p", "4.0")


async def test_google_upload_failure_is_retryable(tmp_path, synthetic_video, monkeypatch):
    from app.llm.google import GoogleLLM

    g = GoogleLLM(CostLedger(), DiskCache(tmp_path), "k")

    async def boom(**kw):
        raise RuntimeError("429 RESOURCE_EXHAUSTED")

    monkeypatch.setattr(g._client.aio.files, "upload", boom)
    with pytest.raises(LLMError) as e:
        await g.ask(model="google/gemini-4-hydrogen", prompt="p", schema=R, stage="s",
                    video=VideoRef(path=synthetic_video, start=0, end=1))
    assert e.value.retryable


def test_google_billing_errors_fall_back_without_retrying():
    from app.llm.google import classify
    assert classify(402) == "fallback" and classify(403) == "fallback"
    assert classify(429) == "retry" and classify(503) == "retry"
    assert classify(400) == "fatal"
