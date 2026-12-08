"""The one interface every stage uses to reach a model."""
from pathlib import Path
from typing import Literal, Protocol, Sequence, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)
Effort = Literal["minimal", "low", "medium", "high"]


class LLMError(Exception):
    def __init__(self, message: str, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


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
