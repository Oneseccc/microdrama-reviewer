"""Every type shared between pipeline stages."""
from typing import Literal

from pydantic import BaseModel

Category = Literal[
    "Character consistency", "Continuity", "Visual defects", "Audio", "Story", "Editing", "Performance"
]
Lane = Literal["editorial", "consistency", "defect", "audio"]
Severity = Literal["critical", "minor"]


class Shot(BaseModel):
    index: int
    start: float
    end: float
    scene: int = 0


class Word(BaseModel):
    text: str
    start: float
    end: float
    prob: float


class Line(BaseModel):
    id: int
    start: float
    end: float
    text: str
    words: list[Word]
    shot: int


class CastMember(BaseModel):
    label: str
    description: str


class Scene(BaseModel):
    index: int
    first_shot: int
    last_shot: int
    location: str
    time_of_day: str
    is_flashback: bool = False


class CharacterLook(BaseModel):
    label: str
    face_visible: bool
    hair: str
    eyewear: str
    top: str
    outerwear: str
    bottoms: str
    accessories: str
    held: str
    state: str


class OnscreenText(BaseModel):
    kind: Literal["caption", "title", "in_world"]
    text_as_read: str
    legible: bool
    garbled: bool


class FactSheet(BaseModel):
    shot: int
    scale: Literal["wide", "medium", "close"]
    location: str
    time_of_day: str
    action: str
    characters: list[CharacterLook]
    onscreen_text: list[OnscreenText]
    new_info: str
    emotion: str


class Candidate(BaseModel):
    id: str
    lane: Lane
    category: Category
    shot: int
    claim: str
    line: int | None = None
    time: float | None = None
    other_shot: int | None = None
    box: tuple[float, float, float, float] | None = None
    verify_on: Literal["frames", "burst", "clip", "none"] = "frames"
    source: str = ""
    severity_hint: Severity | None = None
    fix: str | None = None  # the one change that solves it, when the check that wrote the note named one


class Verdict(BaseModel):
    candidate_id: str
    verdict: Literal["confirmed", "rejected", "cannot_tell", "intentional"]
    reason: str
    frame_time: float | None = None


class Issue(BaseModel):
    timecode: float
    category: Category
    description: str
    severity: Severity
    shot: int
    evidence: list[str] = []
    also_at: list[float] = []  # other timecodes where the same remark applies


class Review(BaseModel):
    issues: list[Issue]
    warnings: list[str]
    cost_usd: float
    seconds: float
    mode: str
    backend: str
    cost_by_stage: dict[str, float] = {}
    seconds_by_stage: dict[str, float] = {}
    efforts: dict[str, str] = {}
    price_tiers: dict[str, int] = {}  # calls per price tier, as the provider reported it
    reviewer: str = "principles"  # which description of the reviewer the notes were written and filtered with
    first_seconds: float | None = None  # set when only the start of a longer video was reviewed: how much of it
