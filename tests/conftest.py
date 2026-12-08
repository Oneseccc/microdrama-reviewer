"""Synthetic media fixtures. No test reads the example dataset or calls a paid API."""
import subprocess
from pathlib import Path

import pytest

CACHE = Path(__file__).parent / ".cache"


def _ff(args: list[str], out: Path) -> Path:
    if not out.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["ffmpeg", "-v", "error", "-y", *args, str(out)], check=True, capture_output=True)
    return out


def _three_colours(with_audio: bool) -> list[str]:
    args: list[str] = []
    for colour in ("black", "white", "red"):
        args += ["-f", "lavfi", "-i", f"color=c={colour}:s=360x640:r=30:d=2"]
    if with_audio:
        args += ["-f", "lavfi", "-i", "sine=frequency=440:duration=6"]
    args += ["-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0[v]", "-map", "[v]"]
    if with_audio:
        args += ["-map", "3:a", "-c:a", "aac"]
    return args


def make_solid(path: Path, seconds: float) -> Path:
    return _ff(["-f", "lavfi", "-i", f"color=c=gray:s=360x640:r=30:d={seconds}",
                "-c:v", "libx264", "-pix_fmt", "yuv420p"], path)


@pytest.fixture(scope="session")
def synthetic_video() -> Path:
    return _ff(_three_colours(True) + ["-c:v", "libx264", "-pix_fmt", "yuv420p"], CACHE / "synthetic.mp4")


@pytest.fixture(scope="session")
def silent_video() -> Path:
    return _ff(_three_colours(False) + ["-c:v", "libx264", "-pix_fmt", "yuv420p"], CACHE / "silent.mp4")


@pytest.fixture(scope="session")
def hevc_mov() -> Path:
    return _ff(_three_colours(True) + ["-c:v", "libx265", "-pix_fmt", "yuv420p", "-r", "25"], CACHE / "hevc.mov")


@pytest.fixture(scope="session")
def long_video() -> Path:
    return _ff(["-f", "lavfi", "-i", "color=c=black:s=64x64:r=1:d=301",
                "-c:v", "libx264", "-pix_fmt", "yuv420p"], CACHE / "long.mp4")
