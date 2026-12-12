"""A neutral description of every shot: who, how they look, where, what text is on screen, what is new."""
import asyncio

from app.llm.base import LLMError
from app.schemas import Candidate, FactSheet
from app.stages.common import effort, mode, next_id, shot_ref, tc
from app.stages.keyframes import keyframe_path

PROMPT = """You are logging one shot of a short vertical drama for a continuity supervisor. You get up to three
still frames of the shot (first, mid, last) and the shot itself as video with sound. DESCRIBE ONLY. Do not judge
quality and do not suggest changes.

Shot S{shot} ({start}-{end}). Lines spoken in it: {lines}
Known cast (use exactly these labels; call anyone else unknown-1, unknown-2, ...):
{cast}
What the previous two shots showed: {previous}

Fill in:
- scale: wide (full bodies or a whole place), medium (waist up, or two people), close (a face, a hand, an object).
- location and time_of_day (day, night, dusk, dawn, or interior-unclear).
- action: one sentence, what happens.
- characters: one entry per person visible. face_visible is true only if the face can be clearly seen.
  hair: colour, length and style. eyewear: frame shape and colour, or "none". top, outerwear, bottoms: describe
  each garment separately with its colour and sleeve length, or "none" / "not visible". accessories: jewellery,
  bags, gloves, watches. held: anything in their hands. state: wet or dry, tears, injuries, dirt, or "normal".
- onscreen_text: every piece of text in the frame. kind: caption (subtitle of speech, usually low in the frame),
  title (an overlaid name, credit or label), in_world (a sign, a screen, a letter, a label on an object).
  text_as_read: copy it character by character exactly as it appears, even if it is nonsense.
  legible: false if it is too small, blurred or too brief to read. garbled: true if it is not real words.
- new_info: what this shot tells the viewer that the previous two shots did not. Empty string if nothing.
- emotion: the dominant visible emotion of the main character and how strong it is."""


async def factsheet_stage(ctx, llm) -> None:
    m = mode(ctx)
    cast = "\n".join(f"- {c.label}: {c.description}" for c in ctx.cast) or "- (none identified)"
    failed = 0

    def brief(i: int) -> str:
        lines = " / ".join(l.text for l in ctx.lines if l.shot == i)
        return f"S{i}: {lines}" if lines else f"S{i}: (no dialogue)"

    async def one(shot):
        nonlocal failed
        images = []
        seen = set()
        for which in ("first", "mid", "last"):
            p = keyframe_path(ctx, shot.index, which)
            if p not in seen and p.exists():
                seen.add(p)
                images.append((which, p))
        lines = " / ".join(f"L{l.id} '{l.text}'" for l in ctx.lines if l.shot == shot.index) or "(none)"
        previous = "; ".join(brief(i) for i in range(max(0, shot.index - 2), shot.index)) or "(this is the first shot)"
        prompt = PROMPT.format(shot=shot.index, start=tc(shot.start), end=tc(shot.end), lines=lines, cast=cast,
                               previous=previous)
        try:
            sheet: FactSheet = await llm.ask(model=m.sheet_model, prompt=prompt, schema=FactSheet, stage="factsheets",
                                             effort=effort(ctx, "factsheets"),
                                             images=images, video=shot_ref(ctx, shot, ctx.settings.sheet_fps))
        except LLMError:
            failed += 1
            return
        sheet.shot = shot.index
        ctx.factsheets[shot.index] = sheet

    await asyncio.gather(*(one(s) for s in ctx.shots))
    if failed:
        ctx.warnings.append(f"factsheets: {failed} shots failed")
    for index in sorted(ctx.factsheets):
        for text in ctx.factsheets[index].onscreen_text:
            if text.kind == "in_world" and (text.garbled or not text.legible):
                what = "is not real words" if text.garbled else "cannot be read"
                ctx.candidates.append(Candidate(
                    id=next_id(ctx, "text"), lane="defect", category="Visual defects", shot=index,
                    claim=f'on-screen text "{text.text_as_read[:60]}" {what}', verify_on="frames",
                    source="text:in_world"))
