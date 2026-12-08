import pytest

from app.audio_checks import (abrupt_cuts, caption_without_speech, silences, speech_rate_outliers, unclear_words,
                              volume_jumps)
from app.llm.fakes import FakeLLM
from app.media import extract_audio
from app.schemas import Shot, Word
from app.speech import speech_stage, to_lines
from tests.helpers import make_ctx, mk, mk_line


def test_lines_split_on_gap_and_shot():
    w = [Word(text="Hi", start=0.1, end=0.3, prob=.9), Word(text="there.", start=0.35, end=0.6, prob=.9),
         Word(text="Go", start=2.5, end=2.7, prob=.9)]
    lines = to_lines(w, [Shot(index=0, start=0, end=2), Shot(index=1, start=2, end=4)])
    assert [(l.id, l.text, l.shot) for l in lines] == [(0, "Hi there.", 0), (1, "Go", 1)]


async def test_no_audio_warns(silent_video, tmp_path):
    ctx = make_ctx(silent_video, tmp_path)
    await speech_stage(ctx, FakeLLM({}))
    assert ctx.lines == [] and "no audio" in ctx.warnings[0]


def test_volume_jump():
    lines = [mk_line(0, 0, 2), mk_line(1, 3, 5)]
    series = [(t / 10, -30.0 if t < 25 else -20.0) for t in range(60)]
    c = volume_jumps(lines, series)
    assert len(c) == 1 and c[0].line == 1 and c[0].time == pytest.approx(3.0) and c[0].verify_on == "clip"


def test_rate_needs_four_words():
    assert speech_rate_outliers([mk_line(0, 0, 0.5, n_words=3)]) == []


def test_rate_outlier_flagged():
    lines = [mk_line(0, 0, 4, n_words=8), mk_line(1, 5, 9, n_words=8), mk_line(2, 10, 12, n_words=10)]
    assert [c.line for c in speech_rate_outliers(lines)] == [2]


def test_unclear_words():
    assert unclear_words([mk_line(0, 0, 2, prob=0.3)])[0].source == "unclear_words"


def test_silence_on_tone_file(synthetic_video, tmp_path):
    assert silences(extract_audio(synthetic_video, tmp_path / "a.wav"), [Shot(index=0, start=0, end=6)]) == []


def test_abrupt_cut_mid_shot_only():
    series = [(t / 10, -20.0 if t < 30 else -45.0) for t in range(100)]
    assert [round(c.time, 1) for c in abrupt_cuts(series, [Shot(index=0, start=0, end=10)])] == [3.0]
    assert abrupt_cuts(series, [Shot(index=0, start=0, end=3.0), Shot(index=1, start=3.0, end=10)]) == []


def test_caption_without_speech():
    shots, sheets = mk(["close", "close"], captions=["I told you to stay away", ""])
    c = caption_without_speech(shots, sheets, [mk_line(0, 5.0, 6.0)])
    assert [(x.shot, x.source, x.lane) for x in c] == [(0, "missing_voice", "audio")]
