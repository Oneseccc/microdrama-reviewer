"""Word-timed transcript (faster-whisper, local) grouped into spoken lines."""
import asyncio
import threading
from pathlib import Path

from app.schemas import Line, Shot, Word

_model = None
_lock = threading.Lock()


def load_model():
    global _model
    with _lock:
        if _model is None:
            from faster_whisper import WhisperModel
            _model = WhisperModel("small", device="cpu", compute_type="int8")
    return _model


def transcribe(wav: Path) -> list[Word]:
    load_model()
    # Decode with ffmpeg ourselves: faster-whisper's own decoder breaks on newer PyAV releases.
    import subprocess

    import numpy as np
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(wav), "-f", "s16le", "-ac", "1", "-ar", "16000", "-"],
                         check=True, capture_output=True).stdout
    audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    segments, _ = _model.transcribe(audio, word_timestamps=True, vad_filter=True)
    words: list[Word] = []
    for seg in segments:
        for w in seg.words or []:
            text = w.word.strip()
            if text:
                words.append(Word(text=text, start=float(w.start), end=float(w.end), prob=float(w.probability)))
    return words


def _shot_at(t: float, shots: list[Shot]) -> int:
    for s in shots:
        if s.start <= t < s.end:
            return s.index
    return shots[-1].index if shots else 0


def to_lines(words: list[Word], shots: list[Shot], max_gap: float = 0.6) -> list[Line]:
    groups: list[list[Word]] = []
    for w in words:
        if groups:
            prev = groups[-1][-1]
            if w.start - prev.end > max_gap or prev.text[-1:] in ".!?":
                groups.append([w])
                continue
            groups[-1].append(w)
        else:
            groups.append([w])
    return [Line(id=i, start=g[0].start, end=g[-1].end, text=" ".join(w.text for w in g), words=g,
                 shot=_shot_at(g[0].start, shots)) for i, g in enumerate(groups)]


async def speech_stage(ctx, llm) -> None:
    if ctx.audio is None:
        ctx.lines = []
        ctx.warnings.append("speech: no audio track")
        return
    words = await asyncio.to_thread(transcribe, ctx.audio)
    ctx.lines = to_lines(words, ctx.shots)
