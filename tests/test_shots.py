import pytest

from app.shots import detect_shots
from tests.conftest import make_solid


def test_three_shots(synthetic_video):
    s = detect_shots(synthetic_video, 6.0)
    assert [round(x.start) for x in s] == [0, 2, 4]
    assert s[-1].end == pytest.approx(6.0, abs=0.05)
    assert all(a.end == b.start for a, b in zip(s, s[1:]))
    assert [x.index for x in s] == [0, 1, 2]


def test_single_shot(tmp_path):
    s = detect_shots(make_solid(tmp_path / "one.mp4", seconds=3), 3.0)
    assert len(s) == 1
    assert (s[0].start, s[0].index, s[0].end) == (0.0, 0, 3.0)
