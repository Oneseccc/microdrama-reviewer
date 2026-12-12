"""Compares the same character, and the same scene, across shots to find things that changed and should not have."""
import asyncio
from typing import Literal

from pydantic import BaseModel

from app.llm.base import LLMError
from app.schemas import Candidate
from app.stages.common import effort, flashback_shots, mode, next_id, scene_shots
from app.stages.keyframes import keyframe_path


class LookChange(BaseModel):
    attribute: Literal["hair", "eyewear", "top", "outerwear", "bottoms", "accessories", "face_or_age", "state",
                       "held_prop"]
    shot_a: int
    shot_b: int
    what_changed: str


class CharacterDiff(BaseModel):
    changes: list[LookChange]


class SceneChange(BaseModel):
    attribute: Literal["prop_position", "prop_missing", "location", "lighting", "time_of_day"]
    shot_a: int
    shot_b: int
    what_changed: str


class SceneDiff(BaseModel):
    changes: list[SceneChange]


CRITICAL = {"hair", "face_or_age", "outerwear", "location", "time_of_day"}

CHARACTER_PROMPT = """These stills are from one short drama episode. Each is labelled with its shot number (S-number).
They should all show the same character: {label} ({description}).

How this character was logged in each shot:
{rows}

Compare ONLY this character across the stills and list every place where their look changes between two shots
in a way that would be a continuity error: hair colour, length or style; glasses; each garment (type, colour,
sleeves); accessories; apparent age or a clearly different face; physical state (wet/dry, injuries); what they hold.

The whole episode plays out over one continuous stretch of story time, so the character should look the same in
every still: same hair colour and style, same glasses, same clothes. AI-generated shots often get this wrong.
Go through the stills one by one and compare hair colour, glasses and each garment against the first still.

Rules:
- Report a change only when BOTH stills show that attribute clearly.
- A different outfit, hair colour or glasses in a later shot IS an error, even several shots apart.
- Ignore changes caused by lighting, camera angle, pose or motion blur.
- If the person in a still is clearly a different character, do not report it.
- shot_a is the earlier shot, shot_b the later one. Use the nearest pair of shots where the change is visible.
- what_changed: say exactly what it was and what it became.
Return an empty list if the character looks the same throughout."""

SCENE_PROMPT = """These stills are consecutive shots from {what} of a short drama episode, labelled with shot
numbers. They are meant to be continuous in time and place.

List every continuity jump between two of these shots: a prop that moves or disappears with nobody moving it
(prop_position, prop_missing), a room or setting that is clearly a different place (location), lighting that
changes direction, colour or brightness with no cause (lighting), or daylight turning to night or back
(time_of_day).

Rules:
- Report only what BOTH stills show clearly. Different camera angles of the same place are not errors.
- shot_a is the earlier shot, shot_b the later one.
- what_changed: say exactly what it was and what it became.
Return an empty list if there are no jumps."""


LOG_PROMPT = """A continuity log for one character, {label}, in a short drama that plays out over one continuous
stretch of story time. Each row is how a logger described the character in one shot (S-number). Different loggers
wrote different rows, so wording varies; ignore mere rewording ("dark" vs "dark brown", "vest" vs "sleeveless coat").

{rows}

List the places where the log shows the character actually looking different between two shots: a different
garment type or colour (top, outerwear, bottoms), sleeves versus no sleeves, a different hair colour or style,
glasses of a different shape or colour, glasses on versus off. Ignore rows that say "not visible". Give the nearest
pair of shots for each change (shot_a earlier, shot_b later) and say what it was and what it became. At most 6
changes, the largest first. Return an empty list if the rows agree."""


def appearances(ctx, label: str, max_shots: int = 16) -> list[int]:
    skip = flashback_shots(ctx)
    found = []
    for i in sorted(ctx.factsheets):
        if i in skip:
            continue
        for c in ctx.factsheets[i].characters:
            if c.label.strip().lower() == label.strip().lower():
                found.append((i, c.face_visible))
                break
    if len(found) > max_shots:
        faces = [f for f in found if f[1]]
        pool = faces if len(faces) >= max_shots else found
        step = len(pool) / max_shots
        found = [pool[int(k * step)] for k in range(max_shots)]
    return sorted(i for i, _ in found)


async def consistency_stage(ctx, llm) -> None:
    m = mode(ctx)
    skip = flashback_shots(ctx)

    async def character(member):
        shots = appearances(ctx, member.label)
        if len(shots) < 2:
            return
        rows = []
        for i in shots:
            look = next(c for c in ctx.factsheets[i].characters if c.label.strip().lower() == member.label.strip().lower())
            rows.append(f"S{i}: hair {look.hair}; eyewear {look.eyewear}; top {look.top}; outerwear {look.outerwear}; "
                        f"bottoms {look.bottoms}; accessories {look.accessories}; holding {look.held}; state {look.state}")
        try:
            diff: CharacterDiff = await llm.ask(
                model=m.propose_model, schema=CharacterDiff, stage="consistency_character", effort=effort(ctx, "consistency"),
                prompt=CHARACTER_PROMPT.format(label=member.label, description=member.description, rows="\n".join(rows)),
                images=[(f"S{i}", keyframe_path(ctx, i, "mid")) for i in shots])
        except LLMError:
            return
        changes = list(diff.changes)
        try:
            from_log: CharacterDiff = await llm.ask(
                model=m.propose_model, schema=CharacterDiff, stage="consistency_log", effort=effort(ctx, "consistency"),
                prompt=LOG_PROMPT.format(label=member.label, rows="\n".join(rows)))
            seen = {(ch.attribute, min(ch.shot_a, ch.shot_b), max(ch.shot_a, ch.shot_b)) for ch in changes}
            for ch in from_log.changes[:6]:
                key = (ch.attribute, min(ch.shot_a, ch.shot_b), max(ch.shot_a, ch.shot_b))
                if key not in seen and not any(c.attribute == ch.attribute for c in changes):
                    changes.append(ch)
        except LLMError:
            pass
        for ch in changes:
            if ch.shot_a not in shots or ch.shot_b not in shots or ch.shot_a == ch.shot_b:
                continue
            a, b = sorted((ch.shot_a, ch.shot_b))
            ctx.candidates.append(Candidate(
                id=next_id(ctx, "look"), lane="consistency", category="Character consistency", shot=b, other_shot=a,
                claim=f"{member.label}'s {ch.attribute.replace('_', ' ')} changes: {ch.what_changed}",
                verify_on="frames", source=f"look:{ch.attribute}:{member.label}",
                severity_hint="critical" if ch.attribute in CRITICAL else None))

    async def scene_pass(shots: list[int], what: str):
        try:
            diff: SceneDiff = await llm.ask(
                model=m.propose_model, schema=SceneDiff, stage="consistency_scene", effort=effort(ctx, "consistency"),
                prompt=SCENE_PROMPT.format(what=what),
                images=[(f"S{i}", keyframe_path(ctx, i, "mid")) for i in shots])
        except LLMError:
            return
        for ch in diff.changes:
            if ch.shot_a not in shots or ch.shot_b not in shots or ch.shot_a == ch.shot_b:
                continue
            a, b = sorted((ch.shot_a, ch.shot_b))
            ctx.candidates.append(Candidate(
                id=next_id(ctx, "scene"), lane="consistency", category="Continuity", shot=b, other_shot=a,
                claim=f"{ch.attribute.replace('_', ' ')}: {ch.what_changed}", verify_on="frames",
                source=f"scene:{ch.attribute}", severity_hint="critical" if ch.attribute in CRITICAL else None))

    jobs = [character(c) for c in ctx.cast]
    previous = None
    for sc in ctx.scenes:
        if sc.is_flashback:
            continue
        shots = [s.index for s in scene_shots(ctx, sc.index) if s.index not in skip]
        if len(shots) >= 2:
            if len(shots) > 8:
                step = len(shots) / 8
                shots = [shots[int(k * step)] for k in range(8)]
            jobs.append(scene_pass(shots, "one scene"))
        if previous is not None and shots and previous[1].strip().lower() == sc.location.strip().lower():
            jobs.append(scene_pass([previous[0], shots[0]], "two scenes set in the same place"))
        if shots:
            previous = (shots[-1], sc.location)
    await asyncio.gather(*jobs)
