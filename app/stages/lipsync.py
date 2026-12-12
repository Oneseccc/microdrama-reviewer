"""Lip-sync: gross mismatches between a visible speaker's mouth and the spoken line."""
import asyncio
from typing import Literal

from pydantic import BaseModel

from app.llm.base import LLMError, VideoRef
from app.media import frame_at
from app.schemas import Candidate, Line
from app.stages.common import effort, mode, next_id


class MouthState(BaseModel):
    frame: str
    mouth: Literal["open", "closed", "not_visible"]


class MouthOut(BaseModel):
    states: list[MouthState]


class SyncAnswer(BaseModel):
    mismatch: bool
    reason: str


def lipsync_mismatch(speech: list[str], silence: list[str]) -> bool:
    sp = [s for s in speech if s != "not_visible"]
    si = [s for s in silence if s != "not_visible"]
    if len(sp) >= 6 and sp.count("closed") / len(sp) >= 0.75:
        return True
    if len(si) >= 4 and si.count("open") / len(si) >= 0.75:
        return True
    return False


def lipsync_lines(ctx) -> list[Line]:
    out = []
    for line in ctx.lines:
        sheet = ctx.factsheets.get(line.shot)
        if sheet is None or line.end - line.start < 1.2 or sheet.scale not in ("close", "medium"):
            continue
        if any(c.face_visible for c in sheet.characters):
            out.append(line)
    return out


def _candidate(ctx, line: Line, verify_on: str) -> Candidate:
    return Candidate(id=next_id(ctx, "lipsync"), lane="defect", category="Visual defects", shot=line.shot,
                     line=line.id, time=line.start, claim="mouth does not move with the spoken line",
                     verify_on=verify_on, source="defect:lip_sync")


FRAMES_PROMPT = """These frames are from one shot of a drama. Frames labelled speech-N were taken while a line is
being spoken; frames labelled silence-N were taken while nobody speaks. For EACH frame say whether the mouth of the
main visible person is open (lips parted, as in speaking), closed, or not_visible. Use the frame labels exactly."""

NATIVE_PROMPT = """Watch this short clip with sound. The line spoken is: "{text}".
Is there a clear lip-sync fault: the visible speaker's mouth stays closed while the line is heard, moves while
nobody speaks, or moves clearly out of time with the words? Answer mismatch=false if the speaker is off screen,
turned away, too small to judge, or if the sync is acceptable."""


async def lipsync_frames(ctx, llm) -> list[Candidate]:
    m = mode(ctx)

    async def one(line: Line):
        shot = ctx.shots[line.shot]
        end = min(line.end, shot.end)
        step = (end - line.start) / 8
        frames = [(f"speech-{i + 1}", line.start + (i + 0.5) * step) for i in range(8)]
        others = [l for l in ctx.lines if l.id != line.id]
        gaps = []
        for a, b in ((shot.start, line.start), (end, shot.end)):
            if b - a >= 0.4 and not any(l.start < b and l.end > a for l in others):
                gaps.append((a, b))
        if gaps:
            a, b = max(gaps, key=lambda g: g[1] - g[0])
            n = min(4, max(1, int((b - a) / 0.1)))
            frames += [(f"silence-{i + 1}", a + (i + 0.5) * (b - a) / n) for i in range(n)]
        images = []
        for label, t in frames:
            p = ctx.job_dir / "lips" / f"l{line.id}_{label}.jpg"
            if not p.exists():
                await asyncio.to_thread(frame_at, ctx.video, t, p, 540)
            images.append((label, p))
        try:
            out: MouthOut = await llm.ask(model=m.propose_model, schema=MouthOut, stage="lipsync",
                                          effort=effort(ctx, "lipsync"),
                                          prompt=FRAMES_PROMPT, images=images)
        except LLMError:
            return None
        by = {s.frame: s.mouth for s in out.states}
        speech = [by[l] for l, _ in frames if l.startswith("speech") and l in by]
        silence = [by[l] for l, _ in frames if l.startswith("silence") and l in by]
        return _candidate(ctx, line, "frames") if lipsync_mismatch(speech, silence) else None

    return [c for c in await asyncio.gather(*(one(l) for l in lipsync_lines(ctx))) if c]


async def lipsync_native(ctx, llm) -> list[Candidate]:
    m = mode(ctx)

    async def one(line: Line):
        try:
            ans: SyncAnswer = await llm.ask(
                model=m.propose_model, schema=SyncAnswer, stage="lipsync", prompt=NATIVE_PROMPT.format(text=line.text),
                effort=effort(ctx, "lipsync"),
                video=VideoRef(path=ctx.video, start=max(0.0, line.start - 0.3), end=line.end + 0.3, fps=12))
        except LLMError:
            return None
        return _candidate(ctx, line, "clip") if ans.mismatch else None

    return [c for c in await asyncio.gather(*(one(l) for l in lipsync_lines(ctx))) if c]


async def lipsync_stage(ctx, llm) -> None:
    native = ctx.settings.lipsync_strategy == "native"
    ctx.candidates += await (lipsync_native(ctx, llm) if native else lipsync_frames(ctx, llm))
