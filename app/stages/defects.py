"""Rendering and anatomy defects. Two strategies: our own frames (any backend) or native video (Google)."""
import asyncio
from typing import Literal

from pydantic import BaseModel

from app.llm.base import LLMError
from app.media import frames_between
from app.schemas import Candidate
from app.stages.common import effort, mode, next_id, shot_ref

DefectKind = Literal["hand", "face", "body", "object_morph", "glitch"]


class FrameFinding(BaseModel):
    kind: DefectKind
    frame: str
    box_2d: list[int] | None
    symptom: str


class FrameDefects(BaseModel):
    findings: list[FrameFinding]


class NativeFinding(BaseModel):
    kind: DefectKind
    offset_s: float
    box_2d: list[int] | None
    symptom: str


class NativeDefects(BaseModel):
    findings: list[NativeFinding]


RULES = """You are a quality-control inspector for AI-generated video. Look for rendering defects a viewer would
notice at normal playback speed:
- hand: wrong number of fingers, fused or melted fingers, a hand merging with an object.
- face: distorted or asymmetric features, wrong eyes or teeth, a face that melts or warps.
- body: an extra or missing limb, impossible anatomy.
- object_morph: an object that changes shape, appears or vanishes while the camera does not cut.
- glitch: flicker, smearing, a texture that swims, a frozen or duplicated region.

Rules:
- Report only what is concrete. Name the body part or object AND the symptom ("left hand has six fingers",
  "the cup merges into the table"). "Looks unnatural" is not a finding.
- Normal motion blur, shallow focus, stylised lighting and a deliberately supernatural character are NOT defects.
- At most 2 findings, the most visible ones. Return an empty list when nothing is wrong: most shots are clean.
- box_2d: [ymin, xmin, ymax, xmax] on a 0-1000 scale around the defect, or null."""

FRAMES_PROMPT = RULES + """

These are consecutive frames of one shot, in time order, each labelled like {example}.
For each finding give the label of the frame where it is clearest."""

NATIVE_PROMPT = RULES + """

This is one shot. For each finding give offset_s: seconds from the start of this clip to where it is clearest."""


def to_box(box_2d: list[int] | None) -> tuple[float, float, float, float] | None:
    if not box_2d or len(box_2d) != 4:
        return None
    ymin, xmin, ymax, xmax = (max(0.0, min(1.0, v / 1000)) for v in box_2d)
    if xmax <= xmin or ymax <= ymin:
        return None
    return (xmin, ymin, xmax, ymax)


def frame_label(shot: int, n: int) -> str:
    return f"S{shot}-F{n:02d}"


def _candidate(ctx, shot: int, kind: str, time: float, box, symptom: str, verify_on: str) -> Candidate | None:
    if len(symptom.split()) < 3:
        return None
    return Candidate(id=next_id(ctx, "defect"), lane="defect", category="Visual defects", shot=shot, claim=symptom,
                     time=time, box=to_box(box), verify_on=verify_on, source=f"defect:{kind}",
                     severity_hint="critical" if kind in ("hand", "face") else None)


async def defects_frames(ctx, llm) -> list[Candidate]:
    m = mode(ctx)

    async def chunk(shot, frames):
        times = {label: t for label, t, _ in frames}
        try:
            out: FrameDefects = await llm.ask(
                model=m.propose_model, schema=FrameDefects, stage="defects", effort=effort(ctx, "defects"),
                prompt=FRAMES_PROMPT.format(example=frames[0][0]), images=[(label, p) for label, _, p in frames])
        except LLMError:
            return []
        found = []
        for f in out.findings[:2]:
            if f.frame not in times:
                continue
            verify = "burst" if f.kind in ("object_morph", "glitch") else "frames"
            c = _candidate(ctx, shot.index, f.kind, times[f.frame], f.box_2d, f.symptom, verify)
            if c:
                found.append(c)
        return found

    jobs = []
    for shot in ctx.shots:
        raw = await asyncio.to_thread(frames_between, ctx.video, shot.start, shot.end, ctx.settings.defect_fps,
                                      ctx.job_dir / "burst")
        labelled = [(frame_label(shot.index, n), t, p) for n, (t, p) in enumerate(raw)]
        for i in range(0, len(labelled), 16):
            jobs.append(chunk(shot, labelled[i:i + 16]))
    return [c for group in await asyncio.gather(*jobs) for c in group]


async def defects_native(ctx, llm) -> list[Candidate]:
    m = mode(ctx)

    async def one(shot):
        try:
            out: NativeDefects = await llm.ask(
                model=m.propose_model, schema=NativeDefects, stage="defects", prompt=NATIVE_PROMPT,
                effort=effort(ctx, "defects"),
                video=shot_ref(ctx, shot, max(8.0, ctx.settings.defect_fps)))
        except LLMError:
            return []
        found = []
        for f in out.findings[:2]:
            t = min(max(shot.start + f.offset_s, shot.start), shot.end - 0.05)
            c = _candidate(ctx, shot.index, f.kind, t, f.box_2d, f.symptom, "burst")
            if c:
                found.append(c)
        return found

    return [c for group in await asyncio.gather(*(one(s) for s in ctx.shots)) for c in group]


async def defect_stage(ctx, llm) -> None:
    native = ctx.settings.defect_strategy == "native"
    ctx.candidates += await (defects_native(ctx, llm) if native else defects_frames(ctx, llm))
