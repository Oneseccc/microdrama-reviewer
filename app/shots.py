"""Shot boundary detection with ffmpeg's scene score."""
import re
import subprocess
from pathlib import Path

from app.schemas import Shot

_PTS = re.compile(r"pts_time:([0-9.]+)")


def detect_shots(video: Path, duration: float, threshold: float = 0.2, min_len: float = 0.25) -> list[Shot]:
    """Contiguous shots from 0 to duration; always at least one. Cuts closer than min_len are merged."""
    proc = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(video), "-an",
         "-vf", f"scale=360:-2,select='gt(scene,{threshold})',metadata=print:file=-",
         "-f", "null", "-"],
        capture_output=True)
    text = proc.stdout.decode(errors="replace") + proc.stderr.decode(errors="replace")
    cuts: list[float] = []
    for m in _PTS.finditer(text):
        t = float(m.group(1))
        last = cuts[-1] if cuts else 0.0
        if t - last >= min_len and duration - t >= min_len:
            cuts.append(t)
    bounds = [0.0, *cuts, float(duration)]
    return [Shot(index=i, start=a, end=b) for i, (a, b) in enumerate(zip(bounds, bounds[1:]))]
