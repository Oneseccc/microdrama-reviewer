"""One whole-episode pass: cast, scenes (with flashback flag), beats, and story-level notes."""
from typing import Literal

from pydantic import BaseModel

from app import config
from app.llm.base import VideoRef
from app.schemas import Candidate, CastMember, Line, Scene, Shot
from app.stages.common import effort, mode, next_id, tc
from app.stages.keyframes import keyframe_path


class StoryNote(BaseModel):
    shot: int
    kind: Literal["hook", "slow_stretch", "ending", "logic"]
    claim: str


class EpisodeMap(BaseModel):
    cast: list[CastMember]
    scenes: list[Scene]
    beats: list[str]
    story_notes: list[StoryNote]


def shot_table(shots: list[Shot], lines: list[Line]) -> str:
    rows = []
    for s in shots:
        said = " ".join(f"L{l.id} '{l.text}'" for l in lines if l.shot == s.index)
        rows.append(f"S{s.index} {tc(s.start)}-{tc(s.end)} | {said}".rstrip(" |") if not said
                    else f"S{s.index} {tc(s.start)}-{tc(s.end)} | {said}")
    return "\n".join(rows)


PROMPT = """You are preparing a short vertical drama episode for review. Watch the whole episode with sound.
Below is the shot table: every shot (S-number) with its start and end time, and the lines spoken in it.

{table}

Return:
- cast: every recurring person or creature. label = a spoken or captioned name when one exists, otherwise a short
  neutral descriptor ("blonde woman with glasses"). description = stable traits only (build, apparent age, face
  shape, natural hair). Do NOT describe clothing here.
- scenes: contiguous ranges of shots that together cover EVERY shot from S0 to S{last}. For each: first_shot,
  last_shot, location, time_of_day. Set is_flashback true for a cold open or flash-forward, a dream, a memory,
  or footage shown on a screen inside the story.
- beats: the story in 4 to 8 short sentences.
- story_notes: at most 4, and ONLY when one of these is clearly true:
  hook: nothing in the first 3 seconds would stop a viewer scrolling;
  slow_stretch: a stretch of 10 seconds or more adds no new information, decision or change;
  ending: the final shot resolves things instead of leaving an open question, or lands flat;
  logic: an event contradicts what was shown earlier.
  For each give the shot number where it applies and a one-sentence claim. Return an empty list if none apply."""


def repair_scenes(scenes: list[Scene], n_shots: int) -> list[Scene]:
    """Clamp and stitch so the scenes cover every shot exactly once."""
    out: list[Scene] = []
    cursor = 0
    for sc in sorted(scenes, key=lambda s: s.first_shot):
        first = max(cursor, min(max(sc.first_shot, 0), n_shots - 1))
        last = min(max(sc.last_shot, first), n_shots - 1)
        if first > last or cursor >= n_shots:
            continue
        if first > cursor and out:
            out[-1].last_shot = first - 1
        elif first > cursor:
            first = cursor
        out.append(sc.model_copy(update=dict(index=len(out), first_shot=first, last_shot=last)))
        cursor = last + 1
    if not out:
        out = [Scene(index=0, first_shot=0, last_shot=n_shots - 1, location="unknown", time_of_day="unknown")]
    out[-1].last_shot = n_shots - 1
    return out


async def episode_map_stage(ctx, llm) -> None:
    m = mode(ctx)
    prompt = PROMPT.format(table=shot_table(ctx.shots, ctx.lines), last=len(ctx.shots) - 1)
    kwargs: dict = dict(video=VideoRef(path=ctx.video, fps=2))
    if ctx.settings.backend != "google":
        # default sampling on OpenRouter is one low-resolution frame per second: anchor shots with stills
        kwargs["images"] = [(f"S{s.index}", keyframe_path(ctx, s.index, "mid", small=True)) for s in ctx.shots]
        if config.WHOLE_EPISODE_AS_FRAMES:
            kwargs["video"], kwargs["audio"] = None, ctx.audio
    result: EpisodeMap = await llm.ask(model=m.map_model, prompt=prompt, schema=EpisodeMap, stage="episode_map",
                                       effort=effort(ctx, "episode_map"), **kwargs)
    ctx.cast = result.cast
    ctx.scenes = repair_scenes(result.scenes, len(ctx.shots))
    for sc in ctx.scenes:
        for s in ctx.shots[sc.first_shot:sc.last_shot + 1]:
            s.scene = sc.index
    ctx.extra["beats"] = result.beats
    for note in result.story_notes[:4]:
        if 0 <= note.shot < len(ctx.shots):
            ctx.candidates.append(Candidate(id=next_id(ctx, "story"), lane="editorial", category="Story",
                                            shot=note.shot, claim=note.claim, verify_on="none",
                                            source=f"story:{note.kind}"))
