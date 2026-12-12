"""Runs one review at a time and writes status, with a heartbeat, to storage so any reader can follow it."""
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
    progress: float = 0.0
    heartbeat: float
    review: Review | None = None
    error: str | None = None


class JobRunner:
    def __init__(self, storage: Storage, work_root: Path, heartbeat_s: float = 15.0) -> None:
        self.storage, self.work_root, self.heartbeat_s = storage, Path(work_root), heartbeat_s
        self._queue: list[tuple[str, str, dict[str, str] | None, dict[str, str] | None]] = []
        self._active: str | None = None
        self._task: asyncio.Task | None = None

    @property
    def busy(self) -> bool:
        return self._active is not None

    @property
    def queued(self) -> int:
        return len(self._queue)

    def _write(self, job: Job) -> None:
        job.heartbeat = time.time()
        self.storage.put_json(f"jobs/{job.id}/job.json", job.model_dump())

    def submit(self, id: str, mode: str, keys: dict[str, str] | None = None,
               efforts: dict[str, str] | None = None) -> None:
        """`keys` are the visitor's own model keys. They live in memory for this job only and are never stored.
        `efforts` raises the reasoning level of chosen steps above the tested one."""
        if id == self._active or any(queued[0] == id for queued in self._queue):
            return
        existing = self.storage.get_json(f"jobs/{id}/job.json")
        if existing and existing.get("status") == "done":
            return
        self._queue.append((id, mode, keys, efforts))
        self._write(Job(id=id, status="queued", heartbeat=time.time()))
        if self._task is None or self._task.done():
            self._task = asyncio.get_running_loop().create_task(self._drain())

    async def _drain(self) -> None:
        while self._queue:
            id, mode, keys, efforts = self._queue.pop(0)
            self._active = id
            try:
                await self._run(id, mode, keys, efforts)
            except Exception:  # never let one job kill the worker
                log.exception("job %s crashed", id)
            finally:
                self._active = None

    def _spent(self) -> float:
        data = self.storage.get_json("spend/total.json")
        return float(data["total"]) if data else 0.0

    async def _run(self, id: str, mode: str, keys: dict[str, str] | None = None,
                   efforts: dict[str, str] | None = None) -> None:
        job = Job(id=id, status="running", stage="starting", heartbeat=time.time())
        self._write(job)
        work = self.work_root / id

        async def beat():
            while True:
                await asyncio.sleep(self.heartbeat_s)
                await asyncio.to_thread(self._write, job)

        def progress(stage: str, frac: float) -> None:
            job.stage, job.progress = stage, frac

        def on_stages(stages: dict[str, str]) -> None:
            job.stages = stages

        heart = asyncio.create_task(beat())
        ledger = CostLedger()
        try:
            own_keys = bool(keys and keys.get("openrouter"))
            if os.environ.get("REQUIRE_USER_KEYS") == "1" and not own_keys:
                raise _Plain("Enter your OpenRouter API key to run a review.")
            if not own_keys and self._spent() >= config.BUDGET_USD:
                raise _Plain("The review budget for this demo is used up.")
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
                                      max_duration=config.MAX_UPLOAD_DURATION_S, efforts=efforts,
                                      on_stages=on_stages)
            job.stage = "saving"
            await asyncio.to_thread(self.storage.put_file, f"jobs/{id}/proxy.mp4", work / "proxy.mp4", "video/mp4")
            for p in sorted((work / "evidence").glob("*.jpg")) if (work / "evidence").exists() else []:
                await asyncio.to_thread(self.storage.put_file, f"jobs/{id}/evidence/{p.name}", p, "image/jpeg")
            job.status, job.review, job.progress, job.stage = "done", review, 1.0, "done"
        except _Plain as exc:
            job.status, job.error = "failed", str(exc)
        except TooLong as exc:
            job.status, job.error = "failed", str(exc)
        except MediaError:
            job.status, job.error = "failed", "This file is not a video we can read."
        except Exception as exc:
            log.exception("job %s failed", id)
            message = f"The review failed: {exc}"
            for secret in (keys or {}).values():
                if secret:
                    message = message.replace(secret, "[key]")
            job.status, job.error = "failed", message[:300]
        finally:
            heart.cancel()
            if ledger.total_usd() > 0 and not (keys and keys.get("openrouter")):
                total = self._spent() + ledger.total_usd()
                await asyncio.to_thread(self.storage.put_json, "spend/total.json", {"total": total})
            await asyncio.to_thread(self._write, job)
            shutil.rmtree(work, ignore_errors=True)


class _Plain(Exception):
    """A failure whose message is safe and useful to show to the person who uploaded."""
