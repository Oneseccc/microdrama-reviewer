"""OpenRouter Chat Completions client. Video is cut locally and sent as base64; cost comes from usage.cost."""
import asyncio
import base64
import copy
import io
import json
import random
import time
from pathlib import Path

import httpx
from PIL import Image
from pydantic import BaseModel, ValidationError

from app.config import RATE_LIMIT_WAITS
from app.context import CostLedger
from app.llm.base import LLM, Hold, LLMError, VideoRef
from app.llm.cache import DiskCache, cache_key, file_digest
from app.media import make_clip

URL = "https://openrouter.ai/api/v1/chat/completions"
MAX_IMAGE_WIDTH = 1080


def strict_schema(model: type[BaseModel]) -> dict:
    """JSON schema with additionalProperties false and every property required, on every object."""
    schema = copy.deepcopy(model.model_json_schema())

    def walk(node):
        if isinstance(node, dict):
            if node.get("type") == "object" or "properties" in node:
                node["additionalProperties"] = False
                node["required"] = list(node.get("properties", {}).keys())
            node.pop("default", None)
            node.pop("title", None)
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(schema)
    return schema


def image_bytes(path: Path) -> bytes:
    with Image.open(path) as im:
        if im.width > MAX_IMAGE_WIDTH:
            im = im.resize((MAX_IMAGE_WIDTH, round(im.height * MAX_IMAGE_WIDTH / im.width)))
        buf = io.BytesIO()
        im.convert("RGB").save(buf, format="JPEG", quality=90)
        return buf.getvalue()


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def build_body(*, model, prompt, schema, images, video_path: Path | None, audio, effort) -> dict:
    parts: list[dict] = [{"type": "text", "text": prompt}]
    for label, path in images:
        parts.append({"type": "text", "text": label})
        parts.append({"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + _b64(image_bytes(path))}})
    if video_path is not None:
        parts.append({"type": "video_url", "video_url": {
            "url": "data:video/mp4;base64," + _b64(Path(video_path).read_bytes()), "processing": "static"}})
    if audio is not None:
        parts.append({"type": "input_audio", "input_audio": {"data": _b64(Path(audio).read_bytes()), "format": "wav"}})
    return {
        "model": model,
        "max_tokens": 24000 if effort == "high" else 8000,  # reasoning is paid for from this allowance
        "messages": [{"role": "user", "content": parts}],
        "response_format": {"type": "json_schema", "json_schema": {
            "name": schema.__name__, "strict": True, "schema": strict_schema(schema)}},
        "plugins": [{"id": "response-healing"}],
        "reasoning": {"effort": effort},
        "provider": {"require_parameters": True, "data_collection": "deny"},
    }


def said(r: httpx.Response) -> str:
    """The provider's own error text, shortened. It is shown to the person whose review failed."""
    try:
        error = r.json().get("error", {})
        msg = error.get("message", r.text) if isinstance(error, dict) else error
    except (json.JSONDecodeError, AttributeError):
        msg = r.text
    return str(msg or "no message")[:200]


class OpenRouterLLM(LLM):
    backend = "openrouter"

    def __init__(self, ledger: CostLedger, cache: DiskCache, api_key: str, work_dir: Path,
                 concurrency: int = 4, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.ledger, self.cache, self.api_key = ledger, cache, api_key
        self.work_dir = Path(work_dir)
        self._sem = asyncio.Semaphore(concurrency)
        self._hold = Hold(RATE_LIMIT_WAITS)
        self._client = httpx.AsyncClient(transport=transport, timeout=httpx.Timeout(600.0, connect=30.0))
        self._digests: dict[Path, str] = {}

    def _digest(self, path: Path) -> str:
        if path not in self._digests:
            self._digests[path] = file_digest(path)
        return self._digests[path]

    def _clip(self, video: VideoRef) -> Path:
        if video.start is None and video.end is None:
            start, end = 0.0, 36000.0
        else:
            start, end = video.start or 0.0, video.end if video.end is not None else 36000.0
        name = cache_key(self._digest(video.path), f"{start:.3f}", f"{end:.3f}")[:24]
        dst = self.work_dir / "clips" / f"{name}.mp4"
        if not dst.exists():
            make_clip(video.path, start, end, dst)
        return dst

    async def ask(self, *, model, prompt, schema, stage, images=(), video=None, audio=None, effort="low"):
        video_path = await asyncio.to_thread(self._clip, video) if video is not None else None
        key_parts: list[str | bytes] = [self.backend, model, prompt, schema.__name__, effort]
        key_parts += [image_bytes(p) for _, p in images]
        key_parts += [label for label, _ in images]
        if video is not None:
            key_parts += [self._digest(video.path), f"{video.start}", f"{video.end}"]
        if audio is not None:
            key_parts.append(self._digest(Path(audio)))
        key = cache_key(*key_parts)
        hit = self.cache.get(key)
        if hit is not None:
            return schema.model_validate_json(hit)
        body = build_body(model=model, prompt=prompt, schema=schema, images=images,
                          video_path=video_path, audio=audio, effort=effort)
        async with self._sem:
            for parse_attempt in range(2):
                started = time.monotonic()
                data = await self._post(body)
                usage = data.get("usage") or {}
                self.ledger.add(stage, model, self.backend, float(usage.get("cost") or 0.0),
                                int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0),
                                time.monotonic() - started)
                try:
                    content = data["choices"][0]["message"]["content"]
                    if isinstance(content, list):
                        content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
                    result = schema.model_validate_json(content)
                except (KeyError, IndexError, TypeError, ValidationError, ValueError) as exc:
                    if parse_attempt == 1:
                        raise LLMError(f"model output did not match the schema: {str(exc)[:160]}") from exc
                    continue
                self.cache.put(key, result.model_dump_json())
                return result
        raise LLMError("unreachable")

    async def _post(self, body: dict) -> dict:
        last = "request failed"
        attempt = refusals = 0
        while attempt < 3:
            await self._hold.wait()
            code = 0
            try:
                r = await self._client.post(URL, json=body, headers={"Authorization": f"Bearer {self.api_key}"})
            except httpx.HTTPError as exc:
                last = f"OpenRouter connection error: {exc.__class__.__name__}"
            else:
                if r.status_code == 200:
                    data = r.json()
                    if "error" in data and "choices" not in data:
                        last = "OpenRouter: " + str(data["error"].get("message", data["error"]))[:200]
                        code = data["error"].get("code")
                        if code not in (408, 429, 500, 502, 503, 504):
                            raise LLMError(last, retryable=False)
                    else:
                        return data
                elif r.status_code == 402:
                    # The account or the key's spending limit cannot pay for the call. OpenRouter's own words say which.
                    raise LLMError(f"OpenRouter 402 (out of credits): {said(r)}", retryable=True)
                elif r.status_code in (408, 429) or r.status_code >= 500:
                    last, code = f"OpenRouter {r.status_code}: {said(r)}", r.status_code
                else:
                    raise LLMError(f"OpenRouter {r.status_code}: {said(r)}", retryable=False)
            if code == 429 and self._hold.refused(refusals):
                refusals += 1  # waited for in _hold.wait(); does not use up an attempt
                continue
            attempt += 1
            if attempt < 3:
                await asyncio.sleep((2 ** (attempt - 1)) + random.random())
        raise LLMError(last, retryable=True)
