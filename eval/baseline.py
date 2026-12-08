"""The standard approach the brief describes: send the whole video to a vision model with one prompt."""
from typing import Literal

from pydantic import BaseModel

from app.config import CARBON
from app.llm.base import LLM, VideoRef
from app.schemas import Issue, Shot


class BaselineIssue(BaseModel):
    time_seconds: float
    category: Literal["Character consistency", "Continuity", "Visual defects", "Audio", "Story"]
    description: str
    severity: Literal["critical", "minor"]


class BaselineOut(BaseModel):
    issues: list[BaselineIssue]


PROMPT = """You are reviewing an episode of a short vertical drama made from AI-generated shots, before release.
Watch it and list every issue that needs to change. Categories: Character consistency (a character's face, hair,
outfit or age changes between shots), Continuity (props, location, lighting or time of day jump between shots),
Visual defects (distorted hands or faces, rendering glitches, illegible on-screen text, lip-sync that is off),
Audio (wrong or missing voice, abrupt cuts, volume jumps), Story (weak opening hook, slow stretches, a cliffhanger
that does not land). For each issue give the time in seconds, the category, a one-sentence description and a
severity (critical or minor)."""


async def run_baseline(llm: LLM, video, shots: list[Shot], duration: float) -> list[Issue]:
    out: BaselineOut = await llm.ask(model=CARBON, prompt=PROMPT, schema=BaselineOut, stage="baseline",
                                     video=VideoRef(path=video), effort="medium")
    issues = []
    for b in out.issues:
        t = min(max(b.time_seconds, 0.0), max(0.0, duration - 0.05))
        shot = next((s.index for s in shots if s.start <= t < s.end), shots[-1].index)
        issues.append(Issue(timecode=t, category=b.category, description=b.description, severity=b.severity, shot=shot))
    return sorted(issues, key=lambda i: i.timecode)
