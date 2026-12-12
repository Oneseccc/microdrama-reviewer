"""Runs one review: ingest, then every registered stage as soon as the stages it needs are finished.

Stages that do not need each other run side by side. Each is isolated from the others' failures."""
import asyncio
import logging
import os
import time
from pathlib import Path
from typing import Awaitable, Callable

from app import config
from app.config import (GOOGLE_CONCURRENCY, MAX_DURATION_S, OPENROUTER_CONCURRENCY, Settings, resolve_efforts,
                        settings_valid)
from app.context import STAGE, CostLedger, ReviewContext
from app.llm.base import LLM
from app.media import MediaError, extract_audio, make_proxy, probe
from app.schemas import Review
from app.shots import detect_shots

log = logging.getLogger(__name__)

Stage = Callable[[ReviewContext, LLM], Awaitable[None]]
STAGES: list[tuple[str, Stage]] = []
# Which earlier stages a stage needs. A stage that is not listed needs every stage registered before it.
AFTER: dict[str, tuple[str, ...]] = {}


class TooLong(MediaError):
    pass


def register(name: str):
    def deco(fn: Stage) -> Stage:
        STAGES.append((name, fn))
        return fn
    return deco


def needs(name: str, order: list[str], after: dict[str, tuple[str, ...]]) -> list[str]:
    """The stages `name` waits for: the listed ones that are registered before it, or all before it."""
    earlier = order[:order.index(name)]
    if name not in after:
        return earlier
    return [d for d in after[name] if d in earlier]


async def run_stages(ctx: ReviewContext, llm: LLM, stages: list[tuple[str, Stage]],
                     after: dict[str, tuple[str, ...]], report: Callable[[], None] | None = None) -> dict[str, float]:
    """Runs every stage once its needs are finished and returns the seconds each took.

    ctx.extra["stages"] holds the state of each stage for anyone following the review:
    waiting, running, done or failed."""
    order = [name for name, _ in stages]
    state: dict[str, str] = {name: "waiting" for name in order}
    ctx.extra["stages"] = state
    timings: dict[str, float] = {}
    tasks: dict[str, asyncio.Task] = {}
    report = report or (lambda: None)

    async def run(name: str, stage: Stage) -> None:
        await asyncio.gather(*(tasks[d] for d in needs(name, order, after)))
        STAGE.set(name)
        ctx.candidates.in_order(order)  # what this stage reads is in registry order, whoever finished first
        state[name] = "running"
        ctx.progress(name, sum(s in ("done", "failed") for s in state.values()) / max(1, len(order)))
        report()
        started = time.monotonic()
        try:
            await stage(ctx, llm)
            state[name] = "done"
        except Exception as exc:  # one failed stage must never fail the review
            log.exception("stage %s failed", name)
            ctx.warnings.append(f"{name}: {exc}")
            state[name] = "failed"
        timings[name] = time.monotonic() - started
        report()

    for name, stage in stages:
        tasks[name] = asyncio.create_task(run(name, stage))
    await asyncio.gather(*tasks.values())
    ctx.candidates.in_order(order)
    return {name: timings[name] for name in order}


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


def calls_at_once(variable: str, default: int) -> int:
    """How many calls one provider gets at a time. The environment can change it without a new build."""
    try:
        return max(1, int(os.environ.get(variable, default)))
    except ValueError:
        return default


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
    openrouter = OpenRouterLLM(ledger, cache, keys.get("openrouter", ""), job_dir,
                               concurrency=calls_at_once("OPENROUTER_CONCURRENCY", OPENROUTER_CONCURRENCY))
    google = GoogleLLM(ledger, cache, keys["gemini"],
                       concurrency=calls_at_once("GOOGLE_CONCURRENCY", GOOGLE_CONCURRENCY)) if keys.get("gemini") else None
    return Router(settings.backend if google else "openrouter", openrouter, google)


async def run_review(src: Path, job_dir: Path, mode: str, settings: Settings, llm: LLM,
                     progress: Callable[[str, float], None] | None = None,
                     ledger: CostLedger | None = None, ctx_sink: list | None = None,
                     max_duration: float = MAX_DURATION_S, efforts: dict[str, str] | None = None,
                     on_stages: Callable[[dict[str, str]], None] | None = None,
                     on_warnings: Callable[[list[str]], None] | None = None,
                     keep_seconds: float | None = None) -> Review:
    """With `keep_seconds` only that much of a longer video is reviewed, from its start. `on_stages` receives the state of every stage (waiting, running, done, failed) whenever one changes, and
    `on_warnings` the reasons collected so far for the failed ones ("stage: what the provider said")."""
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
    cut = keep_seconds is not None and info.duration > keep_seconds
    proxy = job_dir / "proxy.mp4"
    if not proxy.exists():
        make_proxy(src, proxy, seconds=keep_seconds if cut else None)
    info = probe(proxy)
    ctx.video, ctx.duration, ctx.width, ctx.height, ctx.fps = proxy, info.duration, info.width, info.height, info.fps
    ctx.audio = extract_audio(proxy, job_dir / "audio.wav")
    ctx.shots = detect_shots(proxy, info.duration)
    timings: dict[str, float] = {"ingest": time.monotonic() - started}

    def report() -> None:
        if on_stages:
            on_stages(dict(ctx.extra["stages"]))
        if on_warnings:
            on_warnings(list(ctx.warnings))

    timings.update(await run_stages(ctx, llm, list(STAGES), dict(AFTER), report=report))
    progress("done", 1.0)
    return Review(issues=ctx.issues, warnings=ctx.warnings, cost_usd=ctx.ledger.total_usd(),
                  seconds=time.monotonic() - started, mode=mode, backend=settings.backend,
                  cost_by_stage=ctx.ledger.by_stage(), seconds_by_stage=timings, efforts=ctx.efforts,
                  price_tiers=ctx.ledger.tiers(), reviewer=config.REVIEWER_PROFILE,
                  first_seconds=keep_seconds if cut else None)
