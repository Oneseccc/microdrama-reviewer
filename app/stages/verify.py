"""Nothing a detector proposes is emitted until a different model confirms it on fresh evidence."""
import asyncio
import shutil
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from app.llm.base import LLMError, VideoRef
from app.media import crop, frame_at
from app.schemas import Candidate, Verdict
from app.stages.common import effort, mode, tc
from app.stages.keyframes import keyframe_path, keyframe_time


class VerifyOut(BaseModel):
    verdict: Literal["confirmed", "rejected", "cannot_tell", "intentional"]
    reason: str
    best_image: int | None


FRAMES_PROMPT = """You are the second reviewer on a quality check of an AI-generated drama episode. Answer with the
verdict first.

A first reviewer suggested this about the moment shown in the images (it may be wrong):
"{claim}"

The images are numbered in order, starting at 0: {labels}

Decide from what the images actually show:
- confirmed: the problem is clearly visible and a viewer would notice it.
- rejected: the images show nothing wrong, or the claim is explained by something ordinary: motion blur,
  occlusion, a different camera angle, lighting, deliberate style, a different character, a different scene or
  time, or a screen shown inside the story.
- intentional: the change is real but clearly deliberate (a supernatural effect, a flashback, a stated time jump).
{context}
- cannot_tell: the images do not show the thing clearly enough to decide.
Be strict: confirm only what you can point to. best_image: the number of the image where the problem is clearest
(for a change between two images, the later one), or null. reason: one sentence."""

CLIP_PROMPT = """You are the second reviewer on a quality check of a drama episode. Watch and LISTEN to this clip.
Answer with the verdict first.

A first reviewer suggested (it may be wrong): "{claim}"{line}

- confirmed: you can clearly hear or see the problem and a viewer would notice it.
- rejected: the clip is fine in this respect.
- intentional: it is real but clearly a deliberate creative choice.
- cannot_tell: the clip does not let you decide.
best_image: null. reason: one sentence."""


VISIBLE_IN_BOTH = ("Confirm only if the item or body part in question is clearly visible in BOTH images. If one image "
                   "shows it from the side or back, in darkness, or covered by something, answer cannot_tell.")

SAME_SCENE = ("Context: both images are from the same scene, so nothing about the character should differ. A real, "
              "visible difference in hair, glasses, clothes or accessories is a continuity error to confirm. "
              + VISIBLE_IN_BOTH)

OTHER_SCENE = ("Context: the images are from two different scenes of the same episode. The earlier one is set in "
               "\"{place_a}\" and the later one in \"{place_b}\". Characters do change clothes between scenes for a "
               "reason in the story: dressing for an event, time passing, a transformation. Answer intentional when the "
               "whole outfit is different and suits the new place or occasion, when the earlier clothes can be seen "
               "set aside, or when the difference is a supernatural effect switching on or off. Confirm only when "
               "the rest of the outfit is the same and just this one item differs, or when the character clearly "
               "goes straight from one place to the other with no time to change. " + VISIBLE_IN_BOTH)


def look_context(ctx, c: Candidate) -> str:
    """What the frame verifier is told about a character-look change: same scene, or which two scenes."""
    a, b = ctx.shots[c.other_shot], ctx.shots[c.shot]
    if a.scene == b.scene:
        return SAME_SCENE
    place = {sc.index: sc.location for sc in ctx.scenes}
    return OTHER_SCENE.format(place_a=place.get(a.scene, "an earlier place"), place_b=place.get(b.scene, "a later place"))


def _frame(ctx, t: float, width: int | None = None) -> Path:
    p = ctx.job_dir / "verify" / f"v_{int(round(t * 1000)):08d}{'_' + str(width) if width else ''}.jpg"
    if not p.exists():
        frame_at(ctx.video, t, p, width)
    return p


def evidence_images(ctx, c: Candidate) -> list[tuple[str, Path, float]]:
    shot = ctx.shots[c.shot]
    lo, hi = shot.start, max(shot.start, shot.end - 0.05)

    def clamp(t: float) -> float:
        return min(max(t, lo), hi)

    if c.verify_on == "burst" and c.time is not None:
        times = [clamp(c.time + (i - 3.5) / 8) for i in range(8)]
        return [(f"frame {i}", _frame(ctx, t), t) for i, t in enumerate(times)]
    if c.other_shot is not None and 0 <= c.other_shot < len(ctx.shots):
        return [(f"earlier (S{c.other_shot})", keyframe_path(ctx, c.other_shot, "mid"), keyframe_time(ctx, c.other_shot, "mid")),
                (f"later (S{c.shot})", keyframe_path(ctx, c.shot, "mid"), keyframe_time(ctx, c.shot, "mid"))]
    if c.source == "defect:lip_sync" and c.line is not None:
        line = next((l for l in ctx.lines if l.id == c.line), None)
        if line is not None:
            end = min(line.end, shot.end)
            times = [clamp(line.start + (i + 0.5) * (end - line.start) / 6) for i in range(6)]
            return [(f"during speech {i}", _frame(ctx, t), t) for i, t in enumerate(times)]
    if c.time is not None:
        times = sorted({round(clamp(c.time + d), 3) for d in (-0.25, 0.0, 0.25)})
        out = [(f"frame at {tc(t)}", _frame(ctx, t), t) for t in times]
        if c.box is not None:
            centre = clamp(c.time)
            dst = ctx.job_dir / "verify" / f"crop_{c.id}.jpg"
            crop(_frame(ctx, centre), c.box, dst)
            out.append(("close-up of the area in question", dst, centre))
        return out
    seen, out = set(), []
    for which in ("first", "mid", "last"):
        p = keyframe_path(ctx, c.shot, which)
        if p not in seen:
            seen.add(p)
            out.append((f"{which} frame of the shot", p, keyframe_time(ctx, c.shot, which)))
    return out


def evidence_ref(ctx, c: Candidate) -> VideoRef:
    shot = ctx.shots[c.shot]
    start, end = shot.start, shot.end
    if c.line is not None:
        line = next((l for l in ctx.lines if l.id == c.line), None)
        if line is not None:
            start, end = max(0.0, line.start - 1.0), min(ctx.duration, line.end + 1.0)
    elif c.source == "critic:transition" and c.shot > 0:
        start = ctx.shots[c.shot - 1].start
    elif c.time is not None:
        start, end = max(0.0, min(start, c.time - 1.5)), min(ctx.duration, max(end, c.time + 1.5))
    return VideoRef(path=ctx.video, start=start, end=end, fps=12)


async def verify_stage(ctx, llm) -> None:
    m = mode(ctx)
    pending = [c for c in ctx.candidates if c.id not in ctx.verdicts]
    frame_cands = [c for c in pending if c.verify_on in ("frames", "burst")]
    evidence = await asyncio.to_thread(lambda: {c.id: evidence_images(ctx, c) for c in frame_cands})

    async def one(c: Candidate) -> Verdict:
        if c.verify_on == "none":
            return Verdict(candidate_id=c.id, verdict="confirmed", reason="measured or structural")
        try:
            if c.verify_on == "clip":
                line = next((l for l in ctx.lines if l.id == c.line), None) if c.line is not None else None
                extra = f'\nThe line in question: "{line.text}"' if line else ""
                out: VerifyOut = await llm.ask(model=m.av_verify_model, schema=VerifyOut, stage="verify_clip",
                                               prompt=CLIP_PROMPT.format(claim=c.claim, line=extra),
                                               video=evidence_ref(ctx, c), effort=effort(ctx, "verify_clip"))
                return Verdict(candidate_id=c.id, verdict=out.verdict, reason=out.reason)
            images = evidence[c.id]
            labels = "; ".join(f"{i} = {label}" for i, (label, _, _) in enumerate(images))
            context = ""
            if c.source.startswith("look:") and c.other_shot is not None:
                context = look_context(ctx, c)
            elif c.lane == "consistency":
                context = ("Context: both images are from the same episode, which plays out over one continuous "
                           "stretch of story time. A character whose hair, glasses or clothes differ between the two "
                           "images is a continuity error to confirm, even if the shots are far apart or in different "
                           "rooms; it is not a deliberate costume change.")
            out = await llm.ask(model=m.verify_model, schema=VerifyOut, stage="verify_frames",
                                effort=effort(ctx, "verify_frames"),
                                prompt=FRAMES_PROMPT.format(claim=c.claim, labels=labels, context=context),
                                images=[(f"image {i}: {label}", p) for i, (label, p, _) in enumerate(images)])
            frame_time = None
            if out.best_image is not None and 0 <= out.best_image < len(images):
                frame_time = images[out.best_image][2]
            return Verdict(candidate_id=c.id, verdict=out.verdict, reason=out.reason, frame_time=frame_time)
        except LLMError as exc:
            return Verdict(candidate_id=c.id, verdict="cannot_tell", reason=f"verification failed: {exc}")

    for v in await asyncio.gather(*(one(c) for c in pending)):
        ctx.verdicts[v.candidate_id] = v

    out_dir = ctx.job_dir / "evidence"
    for c in frame_cands:
        if ctx.verdicts[c.id].verdict != "confirmed":
            continue
        out_dir.mkdir(parents=True, exist_ok=True)
        for n, (_, path, _) in enumerate(evidence[c.id][:4]):
            shutil.copyfile(path, out_dir / f"{c.id}_{n}.jpg")
