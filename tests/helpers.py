"""Builders shared by stage tests."""
from pathlib import Path

from app.config import Settings
from app.context import ReviewContext
from app.schemas import Candidate, CharacterLook, FactSheet, Line, OnscreenText, Shot, Verdict, Word


def mk_line(id: int, start: float, end: float, n_words: int = 5, prob: float = 0.9, shot: int = 0) -> Line:
    step = (end - start) / n_words
    words = [Word(text=f"w{i}", start=start + i * step, end=start + (i + 1) * step, prob=prob) for i in range(n_words)]
    return Line(id=id, start=start, end=end, text=" ".join(w.text for w in words), words=words, shot=shot)


def look(label: str = "Ann", face: bool = True) -> CharacterLook:
    return CharacterLook(label=label, face_visible=face, hair="dark", eyewear="none", top="shirt", outerwear="none",
                         bottoms="jeans", accessories="none", held="none", state="normal")


def mk(scales, lens=None, faces=None, titles=None, captions=None):
    """Contiguous shots (3 s each unless lens) and matching fact sheets."""
    shots, sheets, t = [], {}, 0.0
    for i, scale in enumerate(scales):
        length = lens[i] if lens else 3.0
        shots.append(Shot(index=i, start=t, end=t + length))
        t += length
        texts = []
        if titles and titles[i]:
            texts.append(OnscreenText(kind="title", text_as_read=titles[i], legible=True, garbled=False))
        if captions and captions[i]:
            texts.append(OnscreenText(kind="caption", text_as_read=captions[i], legible=True, garbled=False))
        face = faces[i] if faces else True
        sheets[i] = FactSheet(shot=i, scale=scale, location="room", time_of_day="day", action="talks",
                              characters=[look(face=face)], onscreen_text=texts, new_info="something", emotion="calm")
    return shots, sheets


def cand(id: str, **kw) -> Candidate:
    base = dict(id=id, lane="editorial", category="Editing", shot=0, claim=f"claim {id}")
    base.update(kw)
    return Candidate(**base)


def verdict(id: str = "x", **kw) -> Verdict:
    base = dict(candidate_id=id, verdict="confirmed", reason="")
    base.update(kw)
    return Verdict(**base)


def make_ctx(video: Path, job_dir: Path, shots: list[Shot] | None = None, mode: str = "economy",
             settings: Settings | None = None) -> ReviewContext:
    ctx = ReviewContext(job_dir=job_dir, mode=mode, settings=settings or Settings())
    ctx.video, ctx.duration, ctx.width, ctx.height, ctx.fps = video, 6.0, 360, 640, 30.0
    ctx.shots = shots or [Shot(index=0, start=0, end=2), Shot(index=1, start=2, end=4), Shot(index=2, start=4, end=6)]
    return ctx
