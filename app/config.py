"""Model ids, prices, mode presets and everything an experiment arm can vary."""
from typing import Literal

from pydantic import BaseModel

Backend = Literal["openrouter", "google"]
Strategy = Literal["frames", "native"]


class Settings(BaseModel):
    backend: Backend = "openrouter"
    defect_strategy: Strategy = "frames"
    lipsync_strategy: Strategy = "frames"
    sheet_fps: float = 4.0  # honoured by the google backend only
    defect_fps: float = 4.0


class ModeConfig(BaseModel):
    map_model: str
    sheet_model: str
    critic_model: str
    critic_runs: int
    viewer_model: str
    propose_model: str
    verify_model: str
    av_verify_model: str
    filter_model: str
    first_viewer: bool


CARBON = "google/gemini-4-carbon"
HYDROGEN = "google/gemini-4-hydrogen"
NEON = "google/gemini-4-neon"
OPUS = "anthropic/claude-opus-5.5"
SONNET = "anthropic/claude-sonnet-5.5"
HAIKU = "anthropic/claude-haiku-5.5"

MODES: dict[str, ModeConfig] = {
    "best": ModeConfig(
        map_model=CARBON, sheet_model=HYDROGEN, critic_model=CARBON, critic_runs=2,
        viewer_model=HYDROGEN, propose_model=HYDROGEN, verify_model=OPUS,
        av_verify_model=NEON, filter_model=HAIKU, first_viewer=True,
    ),
    "economy": ModeConfig(
        map_model=HYDROGEN, sheet_model=HYDROGEN, critic_model=HYDROGEN, critic_runs=1,
        viewer_model=HYDROGEN, propose_model=HYDROGEN, verify_model=SONNET,
        av_verify_model=NEON, filter_model=HAIKU, first_viewer=True,
    ),
}
DEFAULT_MODE = "best"

# Used by the Google client only (OpenRouter reports cost itself): $ per 1M input, output tokens.
PRICES: dict[str, tuple[float, float]] = {
    "gemini-4-carbon": (4.0, 20.0),
    "gemini-4-hydrogen": (1.5, 7.5),
    "gemini-4-neon": (3.0, 15.0),
}

MAX_UPLOAD_BYTES = 500 * 1024 * 1024
MAX_DURATION_S = 300.0
CLIP_HEIGHT = 960
BRIEF_FINDINGS_CAP: int | None = None
WHOLE_EPISODE_AS_FRAMES = False
BUDGET_USD = 45.0


def settings_valid(s: Settings) -> bool:
    """Native strategies need server-side frame-rate control, which only the Google backend has."""
    if s.backend != "google" and "native" in (s.defect_strategy, s.lipsync_strategy):
        return False
    return True

REVIEWER_FILTER = True
EDITORIAL_CAP_DIVISOR = 2.0
