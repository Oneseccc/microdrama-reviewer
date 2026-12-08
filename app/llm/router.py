"""Sends each call to the chosen backend and falls back once to the other on a retryable failure."""
import logging

from app.config import Backend
from app.llm.base import LLM, LLMError

log = logging.getLogger(__name__)


class Router(LLM):
    def __init__(self, backend: Backend, openrouter: LLM, google: LLM | None) -> None:
        self.backend = backend
        self.openrouter = openrouter
        self.google = google

    async def ask(self, *, model, **kw):
        if not model.startswith("google/") or self.google is None:
            return await self.openrouter.ask(model=model, **kw)
        first, second = (self.google, self.openrouter) if self.backend == "google" else (self.openrouter, self.google)
        try:
            return await first.ask(model=model, **kw)
        except LLMError as exc:
            if not exc.retryable:
                raise
            log.warning("backend %s failed (%s); falling back for stage %s", self.backend, exc, kw.get("stage"))
            return await second.ask(model=model, **kw)
