"""A per-scene editorial critic: watches the scene with sound and writes notes the way a short-form editor would."""
import asyncio
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from app import config
from app.llm.base import LLMError, VideoRef
from app.schemas import Candidate
from app.stages.common import effort, mode, next_id, scene_shots, tc

_PROMPTS = Path(__file__).parent.parent / "prompts"
PRINCIPLES = (_PROMPTS / "principles.md").read_text(encoding="utf-8")
STRATEGIST = (_PROMPTS / "strategist.md").read_text(encoding="utf-8")


def reviewer_profile() -> str:
    """The description of the reviewer that the critic and the note filter work from (config.REVIEWER_PROFILE)."""
    if config.REVIEWER_PROFILE not in config.REVIEWER_PROFILES:
        raise ValueError(f"Unknown reviewer profile: {config.REVIEWER_PROFILE}")
    return STRATEGIST if config.REVIEWER_PROFILE == "strategist" else PRINCIPLES


class CriticNote(BaseModel):
    shot: int
    line: int | None
    kind: Literal["clarity", "line_vs_picture", "emotion", "voice", "transition", "framing", "logic"]
    claim: str


class CriticOut(BaseModel):
    notes: list[CriticNote]


class StrategistNote(BaseModel):
    shot: int
    line: int | None
    kind: Literal["clarity", "purpose", "transition", "line_vs_picture", "pace", "emotion", "voice", "logic",
                  "staging", "framing"]
    claim: str
    fix: str | None


class StrategistOut(BaseModel):
    notes: list[StrategistNote]


KIND_TO_CATEGORY = {"clarity": "Story", "line_vs_picture": "Story", "logic": "Story", "emotion": "Performance",
                    "voice": "Audio", "transition": "Continuity", "framing": "Editing",
                    "purpose": "Editing", "pace": "Editing", "staging": "Story"}
# Editorial judgements about shot choice cannot be confirmed from a still; the reviewer filter screens them instead.
VERIFY_ON = {"voice": "clip", "emotion": "clip", "transition": "clip", "framing": "none",
             "line_vs_picture": "none", "clarity": "none", "logic": "none",
             "purpose": "none", "pace": "none", "staging": "none"}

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


STRATEGIST_PROMPT = """{principles}

You are reviewing one scene of the cut before release. Watch it with sound and write the notes this strategist
would give the editor.

The scene is shots S{first} to S{last}. Shot table (times, then lines spoken with their L-numbers):
{table}

What each shot shows (logged earlier):
{sheets}

Go through the shots in order and put the eight questions to each one. Write a note where the answer is clearly no
and none for a shot that passes. At most {limit} notes: if there are more, keep the ones that most confuse or lose
a viewer. Changed faces, distorted figures and garbled writing are checked by another step: leave them out.
For each note:
- shot: the S-number it applies to (must be within this scene). For a problem between two shots, the later shot.
- kind: clarity (question 1), purpose (2: the shot does no job and could go), transition (3), line_vs_picture (4),
  pace (5: too fast to land, or it drags), emotion (6), voice (7), logic (8), staging (what a person does on
  screen is wrong for the moment, or a needed action, reaction or insert is missing), framing (shot size, angle
  or where the subject sits).
- line: the L-number, required for voice and line_vs_picture, otherwise null.
- claim: one plain sentence naming what is wrong at this moment, the way the strategist would say it.
- fix: the one change that solves it, as a short instruction to the editor, or null when no single change does.
#run {run}"""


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
        strategist = config.REVIEWER_PROFILE == "strategist"
        prompt = (STRATEGIST_PROMPT if strategist else PROMPT).format(
            principles=reviewer_profile(), first=shots[0].index, last=shots[-1].index, table=table,
            sheets=sheets, limit=max(1, (len(shots) + 1) // 2), run=run)
        try:
            out = await llm.ask(model=m.critic_model, prompt=prompt, schema=StrategistOut if strategist else CriticOut,
                                stage="scene_critic", video=scene_ref(ctx, scene.index),
                                effort=effort(ctx, "scene_critic"))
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
                line=n.line, claim=n.claim, verify_on=VERIFY_ON[n.kind], source=f"critic:{n.kind}",
                fix=(getattr(n, "fix", None) or "").strip() or None))
    if ctx.extra.get("critic_failed"):
        ctx.warnings.append(f"scene_critic: {ctx.extra['critic_failed']} calls failed")
