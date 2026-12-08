"""Extract first / mid / last frames for every shot, at native size and 540 wide. No model call."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal

from PIL import Image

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
    def one(shot_index: int, slot: int, t: float) -> None:
        base = ctx.job_dir / "frames" / f"s{shot_index:03d}_{slot}"
        full, small = base.with_suffix(".jpg"), Path(str(base) + "_540.jpg")
        if not full.exists():
            frame_at(ctx.video, t, full)
        if not small.exists():
            with Image.open(full) as im:
                im.convert("RGB").resize((540, round(im.height * 540 / im.width))).save(small, quality=88)

    def work():
        jobs = [(s.index, slot, t) for s in ctx.shots for slot, t in enumerate(keyframe_times(s))]
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda j: one(*j), jobs))
    await asyncio.to_thread(work)
