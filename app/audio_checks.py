"""Measured audio signals. Every candidate here is a fact about the sound, confirmed later by a listening model."""
import re
import statistics
import subprocess
from pathlib import Path

from app.schemas import Candidate, FactSheet, Line, Shot


def _cand(source: str, shot: int, time: float, claim: str, line: int | None = None) -> Candidate:
    return Candidate(id=f"audio-{source}-{int(time * 1000)}", lane="audio", category="Audio", shot=shot, claim=claim,
                     line=line, time=time, verify_on="clip", source=source)


def _shot_at(t: float, shots: list[Shot]) -> int:
    for s in shots:
        if s.start <= t < s.end:
            return s.index
    return shots[-1].index if shots else 0


def loudness_series(wav: Path) -> list[tuple[float, float]]:
    """(time, momentary loudness in LUFS) every 0.1 s."""
    proc = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(wav), "-af",
         "ebur128=metadata=1,ametadata=print:key=lavfi.r128.M:file=-", "-f", "null", "-"],
        capture_output=True)
    out: list[tuple[float, float]] = []
    t = None
    for line in proc.stdout.decode(errors="replace").splitlines():
        m = re.search(r"pts_time:([0-9.]+)", line)
        if m:
            t = float(m.group(1))
            continue
        m = re.search(r"lavfi\.r128\.M=(-?[0-9.]+|-?inf|nan)", line)
        if m and t is not None:
            try:
                v = float(m.group(1))
            except ValueError:
                v = -120.0
            out.append((t, max(v, -120.0) if v == v else -120.0))
    return out


def line_loudness(series, line: Line) -> float | None:
    vals = [v for t, v in series if line.start <= t <= line.end and v > -70]
    return statistics.median(vals) if vals else None


def volume_jumps(lines: list[Line], series, min_jump_lu: float = 6.0) -> list[Candidate]:
    out, prev = [], None
    for line in lines:
        cur = line_loudness(series, line)
        if cur is not None and prev is not None and abs(cur - prev) >= min_jump_lu:
            word = "louder" if cur > prev else "quieter"
            out.append(_cand("volume_jumps", line.shot, line.start,
                             f"this line is much {word} than the line before it ({abs(cur - prev):.0f} LU)", line.id))
        if cur is not None:
            prev = cur
    return out


def silences(wav: Path, shots: list[Shot], min_len: float = 0.8, floor_db: float = -50) -> list[Candidate]:
    proc = subprocess.run(
        ["ffmpeg", "-v", "info", "-i", str(wav), "-af", f"silencedetect=noise={floor_db}dB:d={min_len}",
         "-f", "null", "-"], capture_output=True)
    text = proc.stderr.decode(errors="replace")
    starts = [float(x) for x in re.findall(r"silence_start: (-?[0-9.]+)", text)]
    ends = [float(x) for x in re.findall(r"silence_end: (-?[0-9.]+)", text)]
    total = shots[-1].end if shots else 0.0
    out = []
    for i, s in enumerate(starts):
        e = ends[i] if i < len(ends) else total
        if s < 0.5 or e > total - 0.5:
            continue
        out.append(_cand("silences", _shot_at(s, shots), s, f"the sound drops out completely for {e - s:.1f} seconds"))
    return out


def speech_rate_outliers(lines: list[Line], max_wps: float = 3.6, ratio: float = 1.4) -> list[Candidate]:
    rated = [(l, len(l.words) / max(l.end - l.start, 0.05)) for l in lines if len(l.words) >= 4]
    if not rated:
        return []
    median = statistics.median(r for _, r in rated)
    return [_cand("speech_rate", l.shot, l.start, "this line is spoken too fast to follow", l.id)
            for l, r in rated if r > max_wps and r > ratio * median]


def unclear_words(lines: list[Line], min_mean_prob: float = 0.5) -> list[Candidate]:
    out = []
    for l in lines:
        if l.words and sum(w.prob for w in l.words) / len(l.words) < min_mean_prob:
            out.append(_cand("unclear_words", l.shot, l.start, f'this line is not clearly heard ("{l.text[:60]}")', l.id))
    return out


def abrupt_cuts(series, shots: list[Shot], drop_lu: float = 15.0, window: float = 0.2) -> list[Candidate]:
    """Loudness falling off a cliff in the middle of a shot."""
    if not series or not shots:
        return []
    total = shots[-1].end
    bounds = [s.start for s in shots] + [total]
    steps = max(1, round(window / 0.1))
    out, last = [], -10.0
    for i in range(steps, len(series)):
        t, v = series[i]
        _, before = series[i - steps]
        if before - v < drop_lu or before < -50:
            continue
        if t - last < 1.0 or t > total - 0.5 or any(abs(t - b) <= 0.3 for b in bounds):
            continue
        last = t
        out.append(_cand("abrupt_cuts", _shot_at(t, shots), t, "the audio cuts off abruptly in the middle of the shot"))
    return out


def caption_without_speech(shots: list[Shot], sheets: dict[int, FactSheet], lines: list[Line],
                           min_words: int = 3) -> list[Candidate]:
    out = []
    for s in shots:
        sheet = sheets.get(s.index)
        if sheet is None:
            continue
        caption = next((t for t in sheet.onscreen_text if t.kind == "caption"
                        and len(t.text_as_read.split()) >= min_words), None)
        if caption is None or any(l.start < s.end and l.end > s.start for l in lines):
            continue
        c = _cand("missing_voice", s.index, s.start,
                  f'a subtitle is shown ("{caption.text_as_read[:60]}") but no voice is heard')
        out.append(c)
    return out


async def audio_stage(ctx, llm) -> None:
    if ctx.audio is None:
        return
    series = loudness_series(ctx.audio)
    ctx.extra["loudness"] = series
    ctx.candidates += volume_jumps(ctx.lines, series)
    ctx.candidates += silences(ctx.audio, ctx.shots)
    ctx.candidates += speech_rate_outliers(ctx.lines)
    ctx.candidates += unclear_words(ctx.lines)
    ctx.candidates += abrupt_cuts(series, ctx.shots)
