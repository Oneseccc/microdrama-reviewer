"""Small helpers shared by stages."""
from app.config import MODES
from app.context import ReviewContext
from app.llm.base import VideoRef
from app.schemas import Shot


def mode(ctx: ReviewContext):
    return MODES[ctx.mode]


def effort(ctx: ReviewContext, step: str) -> str:
    """The reasoning level this review uses for one model step."""
    return ctx.efforts[step]


def next_id(ctx: ReviewContext, prefix: str) -> str:
    """Numbered per prefix, so an id does not depend on what another stage did at the same time."""
    seq = ctx.extra.setdefault("_seq", {})
    seq[prefix] = seq.get(prefix, 0) + 1
    return f"{prefix}-{seq[prefix]}"


def tc(t: float) -> str:
    return f"{int(t // 60)}:{t % 60:04.1f}"


def shot_ref(ctx: ReviewContext, shot: Shot, fps: float) -> VideoRef:
    return VideoRef(path=ctx.video, start=shot.start, end=shot.end, fps=fps)


def scene_shots(ctx: ReviewContext, scene_index: int) -> list[Shot]:
    return [s for s in ctx.shots if s.scene == scene_index]


def flashback_shots(ctx: ReviewContext) -> set[int]:
    flash = {sc.index for sc in ctx.scenes if sc.is_flashback}
    return {s.index for s in ctx.shots if s.scene in flash}
