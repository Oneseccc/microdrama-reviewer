"""Sends each call to the chosen backend and falls back once to the other on a retryable failure.

What a provider said is never lost. `fallbacks` counts the calls that went to the second backend and why,
`refused` counts the calls that failed for good with the message each ended on, and when both backends fail the
error carries both messages, so the person reading it can see which account refused and why."""
import logging

from app.config import Backend
from app.llm.base import LLM, LLMError

log = logging.getLogger(__name__)


class Router(LLM):
    def __init__(self, backend: Backend, openrouter: LLM, google: LLM | None) -> None:
        self.backend = backend
        self.openrouter = openrouter
        self.google = google
        self.fallbacks: dict[str, int] = {}  # the first backend's message -> calls sent to the other backend for it
        self.refused: dict[str, int] = {}  # the final message -> calls that failed with it
        self.answered = 0

    async def ask(self, *, model, **kw):
        try:
            result = await self._ask(model=model, **kw)
        except LLMError as exc:
            self.refused[str(exc)] = self.refused.get(str(exc), 0) + 1
            raise
        self.answered += 1
        return result

    async def _ask(self, *, model, **kw):
        if not model.startswith("google/") or self.google is None:
            return await self.openrouter.ask(model=model, **kw)
        first, second = (self.google, self.openrouter) if self.backend == "google" else (self.openrouter, self.google)
        try:
            return await first.ask(model=model, **kw)
        except LLMError as exc:
            if not exc.retryable:
                raise
            log.warning("backend %s failed (%s); falling back for stage %s", self.backend, exc, kw.get("stage"))
            self.fallbacks[str(exc)] = self.fallbacks.get(str(exc), 0) + 1
            try:
                return await second.ask(model=model, **kw)
            except LLMError as other:
                raise LLMError(f"{exc}; the other provider refused too: {other}", retryable=other.retryable) from other
