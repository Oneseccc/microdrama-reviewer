import subprocess

import pytest

from app.media import (MediaError, extract_audio, frame_at, frames_between, keyframe_times,
                       make_clip, make_proxy, probe)
from app.schemas import Shot


def test_probe(synthetic_video):
    i = probe(synthetic_video)
    assert (i.width, i.height, i.has_audio) == (360, 640, True)
    assert i.duration == pytest.approx(6.0, abs=0.1)


def test_proxy_normalises_hevc(hevc_mov, tmp_path):
    i = make_proxy(hevc_mov, tmp_path / "p.mp4")
    assert i.duration == pytest.approx(6.0, abs=0.1)
    codec = subprocess.check_output(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=codec_name",
         "-of", "csv=p=0", str(tmp_path / "p.mp4")]).decode().strip()
    assert codec == "h264"


def test_audio_none_when_silent(silent_video, tmp_path):
    assert extract_audio(silent_video, tmp_path / "a.wav") is None


def test_frame_clamps(synthetic_video, tmp_path):
    assert frame_at(synthetic_video, 99.0, tmp_path / "f.jpg").stat().st_size > 0


def test_frames_between(synthetic_video, tmp_path):
    f = frames_between(synthetic_video, 2.0, 4.0, 4, tmp_path)
    assert [round(t, 2) for t, _ in f] == [2.0, 2.25, 2.5, 2.75, 3.0, 3.25, 3.5, 3.75]
    assert all(p.exists() for _, p in f)
    assert frames_between(synthetic_video, 1.0, 1.05, 4, tmp_path / "s")[0][0] == 1.0


def test_clip_bounds_and_silent(synthetic_video, silent_video, tmp_path):
    assert probe(make_clip(synthetic_video, 1.0, 3.0, tmp_path / "c.mp4")).duration == pytest.approx(2.0, abs=0.15)
    assert not probe(make_clip(silent_video, 0.0, 2.0, tmp_path / "s.mp4")).has_audio


def test_probe_rejects_non_video(tmp_path):
    p = tmp_path / "x.mp4"
    p.write_text("nope")
    with pytest.raises(MediaError):
        probe(p)


def test_keyframes_short_shot():
    assert keyframe_times(Shot(index=0, start=1.0, end=1.4)) == [pytest.approx(1.2)]
    assert keyframe_times(Shot(index=0, start=0.0, end=4.0)) == [pytest.approx(0.2), pytest.approx(2.0), pytest.approx(3.8)]


def test_proxy_can_hold_only_the_start(synthetic_video, tmp_path):
    whole = probe(synthetic_video).duration
    part = make_proxy(synthetic_video, tmp_path / "start.mp4", seconds=2.0)
    assert whole > 3 and part.duration == pytest.approx(2.0, abs=0.2) and part.has_audio
