"""Runs a few reviews side by side and writes each one's status, with a heartbeat, to storage so any reader can follow it."""
import asyncio
import logging
import os
import shutil
import time
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from app import config
from app.config import Settings
from app.context import CostLedger
from app.media import MediaError
from app.pipeline import TooLong, load_settings, make_llm, run_review
from app.schemas import Review
from app.stages import install as install_stages
from app.storage import Storage

log = logging.getLogger(__name__)


class Job(BaseModel):
    id: str
    status: Literal["queued", "running", "done", "failed"]
    stage: str = ""
    stages: dict[str, str] = {}  # every pipeline stage: waiting, running, done or failed
    warnings: list[str] = []  # why a stage failed, in the provider's own words: "stage: message"
    progress: float = 0.0
    heartbeat: float
    review: Review | None = None
    error: str | None = None


def reviews_at_once() -> int:
    """How many reviews run side by side. The environment can change it without a new build."""
    try:
        return max(1, int(os.environ.get("PARALLEL_REVIEWS", config.PARALLEL_REVIEWS)))
    except ValueError:
        return config.PARALLEL_REVIEWS


class JobRunner:
    def __init__(self, storage: Storage, work_root: Path, heartbeat_s: float = 15.0, parallel: int | None = None) -> None:
        self.storage, self.work_root, self.heartbeat_s = storage, Path(work_root), heartbeat_s
        self._slots = asyncio.Semaphore(parallel or reviews_at_once())
        self._waiting: set[str] = set()  # accepted, not started: every slot is taken
        self._running: set[str] = set()
        self._tasks: dict[str, asyncio.Task] = {}
        self._spend = asyncio.Lock()

    @property
    def busy(self) -> bool:
        return bool(self._running)

    @property
    def queued(self) -> int:
        return len(self._waiting)

    def _write(self, job: Job) -> None:
        job.heartbeat = time.time()
        self.storage.put_json(f"jobs/{job.id}/job.json", job.model_dump())

    async def _beat(self, job: Job) -> None:
        while True:
            await asyncio.sleep(self.heartbeat_s)
            await asyncio.to_thread(self._write, job)

    def submit(self, id: str, mode: str, keys: dict[str, str] | None = None,
               efforts: dict[str, str] | None = None, free_seconds: float | None = None, cut: bool = False) -> None:
        """`keys` are the visitor's own model keys. They live in memory for this job only and are never stored.
        `efforts` raises the reasoning level of chosen steps above the tested one. A review without the visitor's
        keys covers at most `free_seconds` of a video: a longer one is cut to that when `cut` is set, else refused."""
        if id in self._tasks:
            return
        existing = self.storage.get_json(f"jobs/{id}/job.json")
        if existing and existing.get("status") == "done":
            return
        job = Job(id=id, status="queued", heartbeat=time.time())
        self._write(job)
        self._waiting.add(id)
        self._tasks[id] = asyncio.get_running_loop().create_task(self._turn(job, mode, keys, efforts, free_seconds, cut))

    async def _turn(self, job: Job, mode: str, keys: dict[str, str] | None, efforts: dict[str, str] | None,
                    free_seconds: float | None = None, cut: bool = False) -> None:
        """Waits for a free slot, then runs the review. A waiting job keeps its heartbeat, so nobody reads it as lost."""
        id = job.id
        heart = asyncio.create_task(self._beat(job))
        try:
            await self._slots.acquire()
        finally:
            heart.cancel()
        self._waiting.discard(id)
        self._running.add(id)
        try:
            await self._run(id, mode, keys, efforts, free_seconds, cut)
        except Exception:  # never let one job kill the worker
            log.exception("job %s crashed", id)
        finally:
            self._running.discard(id)
            self._tasks.pop(id, None)
            self._slots.release()

    def _spent(self) -> float:
        data = self.storage.get_json("spend/total.json")
        return float(data["total"]) if data else 0.0

    async def _run(self, id: str, mode: str, keys: dict[str, str] | None = None,
                   efforts: dict[str, str] | None = None, free_seconds: float | None = None, cut: bool = False) -> None:
        job = Job(id=id, status="running", stage="starting", heartbeat=time.time())
        self._write(job)
        work = self.work_root / id

        def progress(stage: str, frac: float) -> None:
            job.stage, job.progress = stage, frac

        def on_stages(stages: dict[str, str]) -> None:
            job.stages = stages

        def clean(text: str) -> str:
            for secret in (keys or {}).values():
                if secret:
                    text = text.replace(secret, "[key]")
            return text

        def notes(warnings: list[str], llm) -> list[str]:
            """Why steps failed, plus what a model provider refused even where the step itself carried on."""
            out = [clean(w)[:400] for w in warnings]
            calls = lambda n: f"{n} model call{'' if n == 1 else 's'}"
            for said, n in getattr(llm, "refused", {}).items():
                said = clean(said)
                if said.startswith(("Google", "OpenRouter")) and not any(said in w for w in out):
                    out.append(f"{calls(n)} refused: {said}"[:400])
            for said, n in getattr(llm, "fallbacks", {}).items():
                out.append(f"{calls(n)} were sent to the other provider because the first one refused: {clean(said)}"[:400])
            return out

        llm = None

        def on_warnings(warnings: list[str]) -> None:
            job.warnings = notes(warnings, llm)

        heart = asyncio.create_task(self._beat(job))
        ledger = CostLedger()
        limit = None  # how much of a video this review may cover; only reviews on the site's keys have one
        try:
            own_keys = bool(keys and keys.get("openrouter"))
            limit = None if own_keys else free_seconds
            if os.environ.get("REQUIRE_USER_KEYS") == "1" and not own_keys:
                raise _Plain("Enter your OpenRouter API key to run a review.")
            if not own_keys and self._spent() >= config.BUDGET_USD:
                raise _Plain("The review budget for this demo is used up. Enter your own API keys to run a review.")
            size = await asyncio.to_thread(self.storage.size, f"uploads/{id}/source")
            if size is None:
                raise _Plain("Upload not found.")
            if size > config.MAX_UPLOAD_BYTES:
                raise _Plain("The file is larger than 150 MB.")
            src = await asyncio.to_thread(self.storage.get_file, f"uploads/{id}/source", work / "source")
            install_stages()
            settings = load_settings()
            if own_keys and not keys.get("gemini"):
                settings = Settings()  # no Gemini key: everything through OpenRouter, which cannot do native video
            llm = make_llm(ledger, settings, work, keys=keys) if own_keys else make_llm(ledger, settings, work)
            review = await run_review(src, work, mode if mode in config.MODES else config.DEFAULT_MODE, settings, llm,
                                      progress=progress, ledger=ledger,
                                      max_duration=(config.MAX_UPLOAD_DURATION_S if limit is None or cut
                                                    else min(limit, config.MAX_UPLOAD_DURATION_S)),
                                      efforts=efforts, on_stages=on_stages, on_warnings=on_warnings,
                                      keep_seconds=limit if cut else None)
            review.warnings = job.warnings = notes(review.warnings, llm)
            refused = getattr(llm, "refused", {})
            if refused and not getattr(llm, "answered", 0):
                # Not one model call went through. That is no review, and "no issues found" would be a lie.
                reasons = " | ".join(clean(said) for said in list(refused)[:3])
                raise _Plain(f"No model call went through, so there is no review. {reasons}"[:700])
            job.stage = "saving"
            await asyncio.to_thread(self.storage.put_file, f"jobs/{id}/proxy.mp4", work / "proxy.mp4", "video/mp4")
            for p in sorted((work / "evidence").glob("*.jpg")) if (work / "evidence").exists() else []:
                await asyncio.to_thread(self.storage.put_file, f"jobs/{id}/evidence/{p.name}", p, "image/jpeg")
            job.status, job.review, job.progress, job.stage = "done", review, 1.0, "done"
        except _Plain as exc:
            job.status, job.error = "failed", str(exc)
        except TooLong as exc:
            job.status, job.error = "failed", (str(exc) if limit is None or cut else FREE_TOO_LONG.format(n=limit))
        except MediaError:
            job.status, job.error = "failed", "This file is not a video we can read."
        except Exception as exc:
            log.exception("job %s failed", id)
            job.status, job.error = "failed", clean(f"The review failed: {exc}")[:300]
        finally:
            heart.cancel()
            if ledger.total_usd() > 0 and not (keys and keys.get("openrouter")):
                async with self._spend:  # reviews that end together must not overwrite each other's total
                    total = self._spent() + ledger.total_usd()
                    await asyncio.to_thread(self.storage.put_json, "spend/total.json", {"total": total})
            await asyncio.to_thread(self._write, job)
            shutil.rmtree(work, ignore_errors=True)


FREE_TOO_LONG = ("The video is longer than {n:.0f} seconds. On this site's keys a review covers the first {n:.0f} seconds: "
                 "choose the video again and agree to that, or enter your own API keys and run it again.")


class _Plain(Exception):
    """A failure whose message is safe and useful to show to the person who uploaded."""
