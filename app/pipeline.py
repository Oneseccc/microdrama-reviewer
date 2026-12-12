"""Runs one review: ingest, then every registered stage in order, each isolated from the others' failures."""
import logging
import os
import time
from pathlib import Path
from typing import Awaitable, Callable

from app.config import MAX_DURATION_S, Settings, resolve_efforts, settings_valid
from app.context import CostLedger, ReviewContext
from app.llm.base import LLM
from app.media import MediaError, extract_audio, make_proxy, probe
from app.schemas import Review
from app.shots import detect_shots

log = logging.getLogger(__name__)

Stage = Callable[[ReviewContext, LLM], Awaitable[None]]
STAGES: list[tuple[str, Stage]] = []


class TooLong(MediaError):
    pass


def register(name: str):
    def deco(fn: Stage) -> Stage:
        STAGES.append((name, fn))
        return fn
    return deco


def load_settings() -> Settings:
    try:
        s = Settings(backend=os.environ.get("BACKEND", "openrouter"),
                     defect_strategy=os.environ.get("DEFECT_STRATEGY", "frames"),
                     lipsync_strategy=os.environ.get("LIPSYNC_STRATEGY", "frames"))
    except ValueError:
        log.warning("invalid settings in the environment; using defaults")
        return Settings()
    if not settings_valid(s):
        log.warning("native strategies need the google backend; using defaults")
        return Settings()
    return s


def make_llm(ledger: CostLedger, settings: Settings, job_dir: Path, cache_dir: Path | None = None,
             keys: dict[str, str] | None = None) -> LLM:
    """`keys` (openrouter, gemini) are a visitor's own keys for one review; without them the environment's are used."""
    from app.llm.cache import DiskCache
    from app.llm.google import GoogleLLM
    from app.llm.openrouter import OpenRouterLLM
    from app.llm.router import Router

    cache = DiskCache(cache_dir or (job_dir / "cache"))
    if keys is None:
        keys = dict(openrouter=os.environ.get("OPENROUTER_API_KEY", ""), gemini=os.environ.get("GEMINI_API_KEY", ""))
    openrouter = OpenRouterLLM(ledger, cache, keys.get("openrouter", ""), job_dir)
    google = GoogleLLM(ledger, cache, keys["gemini"]) if keys.get("gemini") else None
    return Router(settings.backend if google else "openrouter", openrouter, google)


async def run_review(src: Path, job_dir: Path, mode: str, settings: Settings, llm: LLM,
                     progress: Callable[[str, float], None] | None = None,
                     ledger: CostLedger | None = None, ctx_sink: list | None = None,
                     max_duration: float = MAX_DURATION_S, efforts: dict[str, str] | None = None) -> Review:
    started = time.monotonic()
    job_dir = Path(job_dir)
    job_dir.mkdir(parents=True, exist_ok=True)
    progress = progress or (lambda stage, frac: None)
    ctx = ReviewContext(job_dir=job_dir, mode=mode, settings=settings, progress=progress,
                        efforts=resolve_efforts(efforts))
    if ledger is not None:
        ctx.ledger = ledger
    if ctx_sink is not None:
        ctx_sink.append(ctx)

    progress("ingest", 0.0)
    info = probe(src)
    if info.duration > max_duration:
        raise TooLong(f"The video is longer than {max_duration:.0f} seconds.")
    proxy = job_dir / "proxy.mp4"
    if not proxy.exists():
        make_proxy(src, proxy)
    info = probe(proxy)
    ctx.video, ctx.duration, ctx.width, ctx.height, ctx.fps = proxy, info.duration, info.width, info.height, info.fps
    ctx.audio = extract_audio(proxy, job_dir / "audio.wav")
    ctx.shots = detect_shots(proxy, info.duration)
    timings: dict[str, float] = {"ingest": time.monotonic() - started}

    stages = list(STAGES)
    for n, (name, stage) in enumerate(stages):
        progress(name, n / max(1, len(stages)))
        stage_started = time.monotonic()
        try:
            await stage(ctx, llm)
        except Exception as exc:  # one failed stage must never fail the review
            log.exception("stage %s failed", name)
            ctx.warnings.append(f"{name}: {exc}")
        timings[name] = time.monotonic() - stage_started
    progress("done", 1.0)
    return Review(issues=ctx.issues, warnings=ctx.warnings, cost_usd=ctx.ledger.total_usd(),
                  seconds=time.monotonic() - started, mode=mode, backend=settings.backend,
                  cost_by_stage=ctx.ledger.by_stage(), seconds_by_stage=timings, efforts=ctx.efforts)
