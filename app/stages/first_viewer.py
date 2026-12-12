"""First-time-viewer pass: the model is given the video only up to the end of each scene, so it cannot explain
away a confusing moment with what comes later."""
import asyncio

from pydantic import BaseModel

from app import config
from app.llm.base import LLMError, VideoRef
from app.schemas import Candidate
from app.stages.common import effort, mode, next_id, scene_shots, tc


class MentionGap(BaseModel):
    line: int
    thing: str


class ShotQuestion(BaseModel):
    shot: int
    question: str


class ViewerCard(BaseModel):
    unknown_who: list[int]
    unknown_where: list[int]
    mentioned_not_shown: list[MentionGap]
    viewer_questions: list[ShotQuestion]


PROMPT = """You are watching a short vertical drama for the first time, on a phone, with sound. The video stops at
the end of the part you are asked about: you have NOT seen what comes after, so do not guess at it.

Shots so far (times, then lines spoken with their L-numbers):
{table}

Answer ONLY about the last part, shots S{first} to S{last}:
- unknown_who: S-numbers of shots where a viewer cannot tell who the person on screen is (never shown properly,
  shown only from behind or far away, or looks like someone else).
- unknown_where: S-numbers of shots where a viewer cannot tell where we are, or whose camera / point of view it is.
- mentioned_not_shown: lines (L-number) that refer to a specific thing, place or person the viewer has not been
  shown by that point, with the thing named.
- viewer_questions: at most 3 moments where a viewer would stop and ask "what is this?" or "why did that
  happen?", with the S-number and the question.
Be honest about confusion: a first-time viewer has no script and no backstory. If a shot shows hands, an object,
a screen or a back and you cannot say whose it is or why we are looking at it, list it. If the picture switches
between a normal camera and footage from a camera inside the story without making that clear, list it under
unknown_where. If a line says "the box", "this room", "the letter" and you could not point to it on screen, list
it. Do not list things that are perfectly clear."""


# The examples in PROMPT name things from one of the reference episodes. The strategist method uses examples
# that come from no episode, so its result on that episode is not helped by the prompt.
_REFERENCE_EXAMPLES, _NEUTRAL_EXAMPLES = '"the box", "this room", "the letter"', '"the key", "that door", "the photo"'
assert _REFERENCE_EXAMPLES in PROMPT
NEUTRAL_PROMPT = PROMPT.replace(_REFERENCE_EXAMPLES, _NEUTRAL_EXAMPLES)


def prefix_ref(ctx, scene: int) -> VideoRef:
    return VideoRef(path=ctx.video, start=0, end=scene_shots(ctx, scene)[-1].end, fps=1)


async def first_viewer_stage(ctx, llm) -> None:
    m = mode(ctx)
    if not m.first_viewer:
        return
    lines_by_id = {l.id: l for l in ctx.lines}

    async def one(scene):
        shots = scene_shots(ctx, scene.index)
        if not shots:
            return scene, None
        upto = [s for s in ctx.shots if s.index <= shots[-1].index]
        table = "\n".join(
            f"S{s.index} {tc(s.start)}-{tc(s.end)} | " + " ".join(f"L{l.id} '{l.text}'" for l in ctx.lines if l.shot == s.index)
            for s in upto)
        try:
            card = await llm.ask(model=m.viewer_model, schema=ViewerCard, stage="first_viewer", effort=effort(ctx, "first_viewer"),
                                 prompt=(NEUTRAL_PROMPT if config.REVIEWER_PROFILE == "strategist" else PROMPT).format(
                                     table=table, first=shots[0].index, last=shots[-1].index),
                                 video=prefix_ref(ctx, scene.index))
        except LLMError:
            return scene, None
        return scene, card

    results = await asyncio.gather(*(one(sc) for sc in ctx.scenes if not sc.is_flashback))

    def add(shot: int, source: str, claim: str, line: int | None = None):
        ctx.candidates.append(Candidate(id=next_id(ctx, "viewer"), lane="editorial", category="Story", shot=shot,
                                        line=line, claim=claim, verify_on="none", source=f"viewer:{source}"))

    for scene, card in results:
        if card is None:
            continue
        valid = {s.index for s in scene_shots(ctx, scene.index)}
        for s in card.unknown_who:
            if s in valid:
                add(s, "unknown_who", "not clear who this is")
        for s in card.unknown_where:
            if s in valid:
                add(s, "unknown_where", "not clear where we are or whose camera this is")
        for gap in card.mentioned_not_shown:
            line = lines_by_id.get(gap.line)
            if line is not None and line.shot in valid:
                add(line.shot, "mentioned_not_shown", f'the line mentions "{gap.thing}" but we have not been shown it',
                    line.id)
        for q in card.viewer_questions[:3]:
            if q.shot in valid:
                add(q.shot, "viewer_questions", f"not clear: {q.question}")
