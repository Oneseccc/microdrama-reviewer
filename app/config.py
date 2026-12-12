"""Model ids, prices, mode presets and everything an experiment arm can vary."""
import os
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
FABLE = "anthropic/claude-fable-5.2"
OPUS = "anthropic/claude-opus-5.5"
SONNET = "anthropic/claude-sonnet-5.5"
HAIKU = "anthropic/claude-haiku-5.5"

MODES: dict[str, ModeConfig] = {
    "best": ModeConfig(
        map_model=CARBON, sheet_model=HYDROGEN, critic_model=CARBON, critic_runs=1,
        viewer_model=HYDROGEN, propose_model=HYDROGEN, verify_model=OPUS,
        av_verify_model=NEON, filter_model=HAIKU, first_viewer=True,
    ),
    "economy": ModeConfig(
        map_model=HYDROGEN, sheet_model=HYDROGEN, critic_model=HYDROGEN, critic_runs=1,
        viewer_model=HYDROGEN, propose_model=HYDROGEN, verify_model=SONNET,
        av_verify_model=NEON, filter_model=HAIKU, first_viewer=True,
    ),
}
MODES["hydrogen"] = MODES["best"].model_copy(update=dict(map_model=HYDROGEN, critic_model=HYDROGEN))
DEFAULT_MODE = "best"

# Reasoning level per model step. These are the levels every reported result was measured with.
EFFORT_LEVELS = ("low", "medium", "high")
TESTED_EFFORTS: dict[str, str] = {
    "episode_map": "medium", "factsheets": "low", "scene_critic": "medium", "first_viewer": "low",
    "consistency": "medium", "defects": "low", "lipsync": "low", "verify_frames": "medium",
    "verify_clip": "medium", "filter": "low", "wording": "low",
}


def resolve_efforts(requested: dict[str, str] | None) -> dict[str, str]:
    """The tested level for every step, raised where `requested` asks. A step can go up, never down."""
    out = dict(TESTED_EFFORTS)
    for step, level in (requested or {}).items():
        if step not in TESTED_EFFORTS:
            raise ValueError(f"Unknown step: {step}")
        if level not in EFFORT_LEVELS:
            raise ValueError(f"Unknown reasoning level for {step}: {level}")
        if EFFORT_LEVELS.index(level) < EFFORT_LEVELS.index(TESTED_EFFORTS[step]):
            raise ValueError(f"{step} cannot run below the tested level ({TESTED_EFFORTS[step]})")
        out[step] = level
    return out

# Used by the Google client only (OpenRouter reports cost itself): $ per 1M input, output tokens.
PRICES: dict[str, tuple[float, float]] = {
    "gemini-4-carbon": (4.0, 20.0),
    "gemini-4-hydrogen": (1.5, 7.5),
    "gemini-4-neon": (3.0, 15.0),
}

MAX_UPLOAD_BYTES = 150 * 1024 * 1024
MAX_DURATION_S = 300.0  # ceiling for local scoring runs
MAX_UPLOAD_DURATION_S = 300.0  # ceiling for videos uploaded through the site
CLIP_HEIGHT = 960
BRIEF_FINDINGS_CAP: int | None = None
WHOLE_EPISODE_AS_FRAMES = False
BUDGET_USD = 60.0


def settings_valid(s: Settings) -> bool:
    """Native strategies need server-side frame-rate control, which only the Google backend has."""
    if s.backend != "google" and "native" in (s.defect_strategy, s.lipsync_strategy):
        return False
    return True

# Calls each provider gets at one time. Stages run side by side, so this is what bounds the load on a key.
GOOGLE_CONCURRENCY = 12
OPENROUTER_CONCURRENCY = 8
# Reviews the worker runs side by side; further ones wait for a free slot. Each review has its own call limits
# above, so two reviews on one visitor's keys put twice that load on them. Two fits the worker's two processors.
PARALLEL_REVIEWS = 2
RATE_LIMIT_WAITS = (4.0, 8.0, 16.0, 32.0)  # seconds to hold every call to a provider after it says "too many"

REVIEWER_FILTER = True
# The description of the reviewer that the scene critic and the note filter are given.
# "principles": 14 points; every result up to 12 December 2026 was measured with it (git tag method-1).
# "strategist": how the strategists watch, judge and word a note, written from all their notes, with more kinds
#               of scene-critic note and a fix for each. Measured on two episodes with no gain, so it is not the default.
REVIEWER_PROFILES = ("principles", "strategist")
REVIEWER_PROFILE = os.environ.get("REVIEWER_PROFILE", "principles")
EDITORIAL_CAP_DIVISOR = 2.0
RULES_OUTSIDE_CAP = True  # the cap bounds judgement notes; rule notes are bounded per rule instead
FOLD_REPEATS = True  # the same remark at several places is one note that lists every place
MAX_ALSO_AT = 8  # extra timecodes one note may carry
DROP_RESTATED = True  # one fault on one shot described by two checks in the same words is one note
SAME_NOTE_SHARED_WORDS = 5
SAME_NOTE_OVERLAP = 0.5
# A kind of note with more notes than its limit, and the judgement notes when they exceed the cap, lose notes.
# Off: the earliest in the episode are kept (every result up to 12 December 2026). On: the kept ones are taken
# from the whole length of the episode, one from each equal stretch of it.
SPREAD_NOTES = os.environ.get("SPREAD_NOTES", "0") == "1"
MAX_NOTES_PER_RULE = 2
MAX_NOTES_PER_KIND = 4  # editorial notes of one kind (framing, logic, ...) per episode
MAX_REPEATS_PER_CHECK = 3  # repeats of one measured check (garbled text, volume jump, ...) per episode
