"""The one interface every stage uses to reach a model."""
import asyncio
import random
import time
from pathlib import Path
from typing import Literal, Protocol, Sequence, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)
Effort = Literal["minimal", "low", "medium", "high"]


class LLMError(Exception):
    def __init__(self, message: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


class Hold:
    """Holds every call to one provider for a while after it answers "too many requests".

    Calls wait here while holding their slot, so a provider that is rate-limiting a key gets fewer calls at
    once without any stage having to know. Each further refusal of the same call waits longer. Once one call
    has sat out every wait and is still refused, the key is taken to have no quota left: later calls are not
    held any more, so they fail fast and the caller can fall back."""

    def __init__(self, waits: Sequence[float]) -> None:
        self.waits = tuple(waits)
        self._until = 0.0
        self.gave_up = False

    def refused(self, times: int) -> bool:
        """Records one more refusal of a call already refused `times` times. False when waiting is over."""
        if self.gave_up:
            return False
        if times >= len(self.waits):
            self.gave_up = True
            return False
        self._until = max(self._until, time.monotonic() + self.waits[times] + random.random())
        return True

    async def wait(self) -> None:
        while (left := self._until - time.monotonic()) > 0:
            await asyncio.sleep(left)


class VideoRef(BaseModel):
    """A stretch of the review's proxy video. Backends decide how to deliver it."""
    path: Path
    start: float | None = None
    end: float | None = None
    fps: float = 1.0


class LLM(Protocol):
    async def ask(self, *, model: str, prompt: str, schema: type[T], stage: str,
                  images: Sequence[tuple[str, Path]] = (), video: VideoRef | None = None,
                  audio: Path | None = None, effort: Effort = "low") -> T: ...
