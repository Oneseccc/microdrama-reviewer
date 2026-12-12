"""ffmpeg / ffprobe wrappers: probing, the playback proxy, audio, frames, clips and crops."""
import json
import subprocess
from pathlib import Path

from PIL import Image
from pydantic import BaseModel

from app.config import CLIP_HEIGHT
from app.schemas import Shot


class MediaInfo(BaseModel):
    duration: float
    width: int
    height: int
    fps: float
    has_audio: bool


class MediaError(Exception):
    pass


def _run(args: list[str]) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(args, check=True, capture_output=True)
    except subprocess.CalledProcessError as exc:
        raise MediaError(exc.stderr.decode(errors="replace")[-400:]) from exc


_PROBE_CACHE: dict[tuple, "MediaInfo"] = {}


def probe(path: Path) -> MediaInfo:
    try:
        st = Path(path).stat()
        key = (str(path), st.st_size, st.st_mtime_ns)
    except OSError as exc:
        raise MediaError("file not found") from exc
    if key not in _PROBE_CACHE:
        _PROBE_CACHE[key] = _probe(path)
    return _PROBE_CACHE[key]


def _probe(path: Path) -> MediaInfo:
    try:
        out = subprocess.run(
            ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)],
            check=True, capture_output=True).stdout
        data = json.loads(out)
    except (subprocess.CalledProcessError, json.JSONDecodeError) as exc:
        raise MediaError("not a readable media file") from exc
    video = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    if video is None:
        raise MediaError("no video stream")
    num, _, den = (video.get("avg_frame_rate") or "0/1").partition("/")
    fps = float(num) / float(den or 1) if float(den or 1) else 0.0
    if fps <= 0:
        num, _, den = (video.get("r_frame_rate") or "30/1").partition("/")
        fps = float(num) / float(den or 1)
    duration = float(data.get("format", {}).get("duration") or video.get("duration") or 0.0)
    if duration <= 0:
        raise MediaError("no duration")
    return MediaInfo(
        duration=duration, width=int(video["width"]), height=int(video["height"]), fps=fps,
        has_audio=any(s.get("codec_type") == "audio" for s in data["streams"]))


def make_proxy(src: Path, dst: Path, seconds: float | None = None) -> MediaInfo:
    """One H.264 file that is the single clock for the player, frame extraction and model uploads.
    With `seconds` it holds only that much of the video, from its start."""
    info = probe(src)
    fps = max(1, round(info.fps))
    dst.parent.mkdir(parents=True, exist_ok=True)
    args = ["ffmpeg", "-v", "error", "-y", "-i", str(src), *(["-t", f"{seconds:.3f}"] if seconds else []),
            "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "libx264", "-profile:v", "high", "-pix_fmt", "yuv420p", "-preset", "veryfast", "-crf", "20",
            "-r", str(fps), "-g", "12", "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
            "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(dst)]
    _run(args)
    return probe(dst)


def extract_audio(video: Path, dst_wav: Path) -> Path | None:
    if not probe(video).has_audio:
        return None
    dst_wav.parent.mkdir(parents=True, exist_ok=True)
    _run(["ffmpeg", "-v", "error", "-y", "-i", str(video), "-vn", "-ac", "1", "-ar", "16000", str(dst_wav)])
    return dst_wav


def _scale(width: int | None) -> list[str]:
    return ["-vf", f"scale={width}:-2"] if width else []


def frame_at(video: Path, t: float, dst: Path, width: int | None = None) -> Path:
    info = probe(video)
    t = min(max(0.0, t), max(0.0, info.duration - 1.0 / max(info.fps, 1.0)))
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        _run(["ffmpeg", "-v", "error", "-y", "-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1",
              "-q:v", "2", *_scale(width), str(dst)])
    except MediaError:
        pass
    if not dst.exists() or dst.stat().st_size == 0:  # seek landed past the last decodable frame
        _run(["ffmpeg", "-v", "error", "-y", "-sseof", "-0.5", "-i", str(video), "-update", "1",
              "-q:v", "2", *_scale(width), str(dst)])
    return dst


def frames_between(video: Path, start: float, end: float, fps: float, dst_dir: Path,
                   width: int | None = None) -> list[tuple[float, Path]]:
    """Evenly spaced frames at 1/fps from start (start inclusive, end exclusive); at least one."""
    dst_dir.mkdir(parents=True, exist_ok=True)
    step = 1.0 / fps
    times: list[float] = []
    t = start
    while t < end - 1e-6:
        times.append(round(t, 4))
        t += step
    if not times:
        times = [start]
    out = [(t, dst_dir / f"f_{int(round(t * 1000)):08d}{'_' + str(width) if width else ''}.jpg") for t in times]
    todo = [(t, p) for t, p in out if not p.exists()]
    if len(todo) > 1:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(lambda tp: frame_at(video, tp[0], tp[1], width), todo))
    else:
        for t, p in todo:
            frame_at(video, t, p, width)
    return out


def make_clip(video: Path, start: float, end: float, dst: Path, height: int = CLIP_HEIGHT, crf: int = 30) -> Path:
    """Small re-encoded clip (video + mono audio if present) for sending to a model."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    dur = max(0.05, end - start)
    _run(["ffmpeg", "-v", "error", "-y", "-ss", f"{start:.3f}", "-i", str(video), "-t", f"{dur:.3f}",
          "-map", "0:v:0", "-map", "0:a:0?", "-vf", f"scale=-2:'min({height},ih)'",
          "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf), "-pix_fmt", "yuv420p",
          "-c:a", "aac", "-b:a", "64k", "-ac", "1", "-movflags", "+faststart", str(dst)])
    return dst


def crop(image: Path, box: tuple[float, float, float, float], dst: Path, pad: float = 0.15) -> Path:
    with Image.open(image) as im:
        w, h = im.size
        x0, y0, x1, y1 = box
        px, py = (x1 - x0) * pad, (y1 - y0) * pad
        left, top = max(0, int((x0 - px) * w)), max(0, int((y0 - py) * h))
        right, bottom = min(w, int((x1 + px) * w)), min(h, int((y1 + py) * h))
        if right - left < 8 or bottom - top < 8:
            left, top, right, bottom = 0, 0, w, h
        dst.parent.mkdir(parents=True, exist_ok=True)
        im.crop((left, top, right, bottom)).convert("RGB").save(dst, quality=92)
    return dst


def keyframe_times(shot: Shot) -> list[float]:
    length = shot.end - shot.start
    mid = shot.start + length / 2
    if length < 0.6:
        return [mid]
    return [shot.start + 0.2, mid, shot.end - 0.2]
