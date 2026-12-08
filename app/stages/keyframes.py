"""Extract first / mid / last frames for every shot, at native size and 540 wide. No model call."""
import asyncio
from pathlib import Path
from typing import Literal

from app.media import frame_at, keyframe_times

_WHICH = {"first": 0, "mid": 1, "last": 2}


def keyframe_time(ctx, shot: int, which: Literal["first", "mid", "last"]) -> float:
    times = keyframe_times(ctx.shots[shot])
    return times[_WHICH[which]] if len(times) == 3 else times[0]


def keyframe_path(ctx, shot: int, which: Literal["first", "mid", "last"], small: bool = False) -> Path:
    times = keyframe_times(ctx.shots[shot])
    slot = _WHICH[which] if len(times) == 3 else 0
    return ctx.job_dir / "frames" / f"s{shot:03d}_{slot}{'_540' if small else ''}.jpg"


async def keyframes_stage(ctx, llm) -> None:
    def work():
        for shot in ctx.shots:
            for slot, t in enumerate(keyframe_times(shot)):
                base = ctx.job_dir / "frames" / f"s{shot.index:03d}_{slot}"
                for path, width in ((base.with_suffix(".jpg"), None), (Path(str(base) + "_540.jpg"), 540)):
                    if not path.exists():
                        frame_at(ctx.video, t, path, width)
    await asyncio.to_thread(work)
