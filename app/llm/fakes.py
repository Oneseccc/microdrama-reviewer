"""Test double: replies are queued per stage and popped in call order."""
from pydantic import BaseModel

from app.llm.base import LLM


class FakeLLM(LLM):
    def __init__(self, replies: dict[str, list[BaseModel | Exception]]) -> None:
        self.replies = {k: list(v) for k, v in replies.items()}
        self.calls: list[dict] = []

    async def ask(self, *, model, prompt, schema, stage, images=(), video=None, audio=None, effort="low"):
        self.calls.append(dict(model=model, prompt=prompt, schema=schema, stage=stage,
                               images=list(images), video=video, audio=audio, effort=effort))
        queue = self.replies.get(stage)
        if not queue:
            raise AssertionError(f"FakeLLM has no reply left for stage {stage!r}")
        reply = queue.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply
