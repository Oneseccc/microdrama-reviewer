"""Google Gemini API client: one upload per review, server-side clip offsets, explicit frame rate, high resolution."""
import asyncio
import random
import subprocess
import time
from pathlib import Path

from pydantic import ValidationError

from app.config import PRICES, RATE_LIMIT_WAITS
from app.context import CostLedger
from app.llm.base import LLM, Hold, LLMError, VideoRef
from app.llm.cache import DiskCache, cache_key, file_digest
from app.llm.openrouter import image_bytes



def google_model_id(model: str) -> str:
    if not model.startswith("google/"):
        raise LLMError(f"{model} is not a Google model")
    return model.split("/", 1)[1]


def google_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    price_in, price_out = PRICES[google_model_id(model)]
    return input_tokens / 1e6 * price_in + output_tokens / 1e6 * price_out


def served_tier(usage) -> str | None:
    """The price tier Google reports for a finished call ("standard", "flex", "priority"), or None if it reports none."""
    tier = getattr(usage, "service_tier", None)
    if tier is None:
        return None
    return str(getattr(tier, "value", tier)).lower()


def output_allowance(effort: str) -> int:
    """Thinking is paid for from the output allowance. At high reasoning the tested 16,000 tokens ran out before
    the answer on most scene-critic calls, so high gets 32,768, the largest value every Gemini model here accepts."""
    return 32768 if effort == "high" else 16000


def tier_refused(code: int, message: str) -> bool:
    """Whether a call was turned down because of the price tier it named, not because of its content."""
    text = message.lower().replace("_", "").replace(" ", "")
    return code == 400 and "servicetier" in text


def classify(code: int) -> str:
    """retry: transient; fallback: this account cannot serve the call (billing, quota, permission); fatal: bad request."""
    if code in (402, 403):
        return "fallback"
    if code in (408, 429) or code >= 500:
        return "retry"
    return "fatal"


class GoogleLLM(LLM):
    backend = "google"

    def __init__(self, ledger: CostLedger, cache: DiskCache, api_key: str, concurrency: int = 6) -> None:
        from google import genai

        self.ledger, self.cache = ledger, cache
        self._client = genai.Client(api_key=api_key)
        self._sem = asyncio.Semaphore(concurrency)
        self._hold = Hold(RATE_LIMIT_WAITS)
        self._name_tier = True  # switched off for the rest of the review if the account refuses a named tier
        self._uploads: dict[Path, object] = {}
        self._upload_lock = asyncio.Lock()
        self._digests: dict[Path, str] = {}

    def _digest(self, path: Path) -> str:
        if path not in self._digests:
            self._digests[path] = file_digest(path)
        return self._digests[path]

    async def _upload(self, path: Path):
        async with self._upload_lock:
            if path in self._uploads:
                return self._uploads[path]
            # Upload a smaller copy (same duration and frame rate, so offsets are unchanged): faster to send,
            # and always under Cloudflare's outbound body limit. Gemini resamples frames anyway.
            src = path.with_name(path.stem + "_upload.mp4")
            if not src.exists():
                await asyncio.to_thread(subprocess.run, [
                    "ffmpeg", "-v", "error", "-y", "-i", str(path), "-vf", "scale=-2:'min(1280,ih)'",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "24", "-c:a", "aac", "-b:a", "96k",
                    str(src)], check=True, capture_output=True)
            f = await self._client.aio.files.upload(file=str(src), config={"mime_type": "video/mp4"})
            for _ in range(180):
                state = getattr(f.state, "name", str(f.state))
                if state == "ACTIVE":
                    break
                if state == "FAILED":
                    raise LLMError("Google could not process the uploaded video", retryable=True)
                await asyncio.sleep(1.0)
                f = await self._client.aio.files.get(name=f.name)
            else:
                raise LLMError("Google upload did not become active", retryable=True)
            self._uploads[path] = f
            return f

    async def ask(self, *, model, prompt, schema, stage, images=(), video: VideoRef | None = None,
                  audio=None, effort="low"):
        from google.genai import errors, types

        key_parts: list[str | bytes] = [self.backend, model, prompt, schema.__name__, effort]
        key_parts += [image_bytes(p) for _, p in images]
        key_parts += [label for label, _ in images]
        if video is not None:
            key_parts += [self._digest(video.path), f"{video.start}", f"{video.end}", f"{video.fps}"]
        if audio is not None:
            key_parts.append(self._digest(Path(audio)))
        key = cache_key(*key_parts)
        hit = self.cache.get(key)
        if hit is not None:
            return schema.model_validate_json(hit)

        parts = []
        if video is not None:
            try:
                f = await self._upload(video.path)
            except LLMError:
                raise
            except Exception as exc:  # quota, spend cap or network failure during upload
                raise LLMError(f"Google upload failed: {str(exc)[:160]}", retryable=True) from exc
            meta = types.VideoMetadata(fps=video.fps)
            if video.start is not None:
                meta.start_offset = f"{video.start:.3f}s"
            if video.end is not None:
                meta.end_offset = f"{video.end:.3f}s"
            parts.append(types.Part(file_data=types.FileData(file_uri=f.uri, mime_type="video/mp4"),
                                    video_metadata=meta))
        for label, path in images:
            parts.append(types.Part(text=label))
            parts.append(types.Part.from_bytes(data=image_bytes(path), mime_type="image/jpeg"))
        if audio is not None:
            parts.append(types.Part.from_bytes(data=Path(audio).read_bytes(), mime_type="audio/wav"))
        parts.append(types.Part(text=prompt))
        def settings(name_tier: bool):
            return types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=schema,
                media_resolution=types.MediaResolution.MEDIA_RESOLUTION_HIGH,
                thinking_config=types.ThinkingConfig(thinking_level=effort.upper()),
                max_output_tokens=output_allowance(effort),
                # Asked for by name so a call is never billed at the Priority rate (1.8 times Standard).
                service_tier=types.ServiceTier.STANDARD if name_tier else None,
            )

        model_id = google_model_id(model)
        async with self._sem:
            last = "request failed"
            attempt = refusals = 0
            while attempt < 3:
                await self._hold.wait()
                started = time.monotonic()
                try:
                    resp = await self._client.aio.models.generate_content(
                        model=model_id, contents=[types.Content(role="user", parts=parts)],
                        config=settings(self._name_tier))
                except errors.APIError as exc:
                    code = getattr(exc, "code", 0) or 0
                    message = str(getattr(exc, "message", exc))
                    last = f"Google {code}: {message[:200]}"
                    if self._name_tier and tier_refused(code, message):
                        self._name_tier = False  # the same call without the tier; the account's default applies
                        continue
                    if code == 429 and self._hold.refused(refusals):
                        refusals += 1  # waited for in _hold.wait(); does not use up an attempt
                        continue
                    kind = classify(code)
                    if kind != "retry":
                        raise LLMError(last, retryable=kind == "fallback") from exc
                except Exception as exc:  # network errors
                    last = f"Google connection error: {exc.__class__.__name__}"
                else:
                    usage = resp.usage_metadata
                    tokens_in = int(getattr(usage, "prompt_token_count", 0) or 0)
                    tokens_out = int(getattr(usage, "candidates_token_count", 0) or 0) + int(
                        getattr(usage, "thoughts_token_count", 0) or 0)
                    self.ledger.add(stage, model, self.backend, google_cost(model, tokens_in, tokens_out),
                                    tokens_in, tokens_out, time.monotonic() - started, tier=served_tier(usage))
                    finish = str(getattr((resp.candidates or [None])[0], "finish_reason", "") or "")
                    if "MAX_TOKENS" in finish:  # asking again would spend the same allowance for the same nothing
                        raise LLMError("the model ran out of output allowance before answering", retryable=False)
                    try:
                        result = schema.model_validate_json(resp.text or "")
                    except (ValidationError, ValueError) as exc:
                        last = f"model output did not match the schema: {str(exc)[:160]}"
                        if attempt >= 1:
                            raise LLMError(last, retryable=False) from exc
                        attempt += 1
                        continue
                    self.cache.put(key, result.model_dump_json())
                    return result
                attempt += 1
                if attempt < 3:
                    await asyncio.sleep((2 ** (attempt - 1)) + random.random())
            raise LLMError(last, retryable=True)
