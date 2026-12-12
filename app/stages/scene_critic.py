"""A per-scene editorial critic: watches the scene with sound and writes notes the way a short-form editor would."""
import asyncio
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from app.llm.base import LLMError, VideoRef
from app.schemas import Candidate
from app.stages.common import effort, mode, next_id, scene_shots, tc

PRINCIPLES = (Path(__file__).parent.parent / "prompts" / "principles.md").read_text(encoding="utf-8")


class CriticNote(BaseModel):
    shot: int
    line: int | None
    kind: Literal["clarity", "line_vs_picture", "emotion", "voice", "transition", "framing", "logic"]
    claim: str


class CriticOut(BaseModel):
    notes: list[CriticNote]


KIND_TO_CATEGORY = {"clarity": "Story", "line_vs_picture": "Story", "logic": "Story", "emotion": "Performance",
                    "voice": "Audio", "transition": "Continuity", "framing": "Editing"}
# Editorial judgements about shot choice cannot be confirmed from a still; the reviewer filter screens them instead.
VERIFY_ON = {"voice": "clip", "emotion": "clip", "transition": "clip", "framing": "none",
             "line_vs_picture": "none", "clarity": "none", "logic": "none"}

PROMPT = """You are a content strategist reviewing one scene of a short vertical drama before release. Watch the
scene with sound, as a first-time viewer on a phone, and write the notes you would give the editor.

{principles}

The scene is shots S{first} to S{last}. Shot table (times, then lines spoken with their L-numbers):
{table}

What each shot shows (logged earlier):
{sheets}

Write at most {limit} notes, only where a principle is clearly broken; fewer is fine and none is fine.
For each note:
- shot: the S-number it applies to (must be within this scene). For a problem between two shots, the later shot.
- kind: clarity (not clear what is happening, who this is, where we are, whose camera), line_vs_picture (a line
  refers to something the picture does not show), logic (does not make sense), emotion (the acting does not fit
  the moment), voice (delivery, intonation, robotic, too fast, too quiet, not heard), transition (the cut into
  this shot is abrupt or does not flow), framing (shot choice, subject placement, shot too wide or pointless).
- line: the L-number, required for voice and line_vs_picture, otherwise null.
- claim: one plain sentence saying what is wrong, the way you would say it to the editor. #run {run}"""


def scene_ref(ctx, scene: int, fps: float = 4.0) -> VideoRef:
    shots = scene_shots(ctx, scene)
    return VideoRef(path=ctx.video, start=shots[0].start, end=shots[-1].end, fps=fps)


async def scene_critic_stage(ctx, llm) -> None:
    m = mode(ctx)
    line_ids = {l.id for l in ctx.lines}

    async def one(scene, run):
        shots = scene_shots(ctx, scene.index)
        if not shots:
            return []
        table = "\n".join(
            f"S{s.index} {tc(s.start)}-{tc(s.end)} | " + " ".join(f"L{l.id} '{l.text}'" for l in ctx.lines if l.shot == s.index)
            for s in shots)
        sheets = "\n".join(
            f"S{i}: {ctx.factsheets[i].scale}; {ctx.factsheets[i].action}; new: {ctx.factsheets[i].new_info or '(nothing)'}"
            for i in (s.index for s in shots) if i in ctx.factsheets) or "(not available)"
        prompt = PROMPT.format(principles=PRINCIPLES, first=shots[0].index, last=shots[-1].index, table=table,
                               sheets=sheets, limit=max(1, (len(shots) + 1) // 2), run=run)
        try:
            out: CriticOut = await llm.ask(model=m.critic_model, prompt=prompt, schema=CriticOut, stage="scene_critic",
                                           video=scene_ref(ctx, scene.index), effort=effort(ctx, "scene_critic"))
        except LLMError:
            ctx.extra["critic_failed"] = ctx.extra.get("critic_failed", 0) + 1
            return []
        valid = {s.index for s in shots}
        notes = []
        for n in out.notes:
            if n.shot not in valid:
                continue
            if n.kind in ("voice", "line_vs_picture") and n.line not in line_ids:
                continue
            if n.line is not None and n.line not in line_ids:
                n.line = None
            notes.append(n)
        return notes

    jobs = [one(scene, run) for scene in ctx.scenes for run in range(1, m.critic_runs + 1)]
    for notes in await asyncio.gather(*jobs):
        for n in notes:
            ctx.candidates.append(Candidate(
                id=next_id(ctx, "critic"), lane="editorial", category=KIND_TO_CATEGORY[n.kind], shot=n.shot,
                line=n.line, claim=n.claim, verify_on=VERIFY_ON[n.kind], source=f"critic:{n.kind}"))
    if ctx.extra.get("critic_failed"):
        ctx.warnings.append(f"scene_critic: {ctx.extra['critic_failed']} calls failed")
