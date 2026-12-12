"""State shared by all stages of one review, and the cost ledger."""
from collections import defaultdict
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from app.config import TESTED_EFFORTS, Settings
from app.schemas import CastMember, Candidate, FactSheet, Issue, Line, Scene, Shot, Verdict


class CostLedger:
    def __init__(self) -> None:
        self.entries: list[dict] = []

    def add(self, stage: str, model: str, backend: str, cost_usd: float,
            input_tokens: int, output_tokens: int, seconds: float, tier: str | None = None) -> None:
        """tier is the price tier the provider says it served the call on, when it reports one."""
        self.entries.append(dict(stage=stage, model=model, backend=backend, cost_usd=cost_usd,
                                 input_tokens=input_tokens, output_tokens=output_tokens, seconds=seconds, tier=tier))

    def total_usd(self) -> float:
        return sum(e["cost_usd"] for e in self.entries)

    def _by(self, key: str) -> dict[str, float]:
        out: dict[str, float] = defaultdict(float)
        for e in self.entries:
            out[e[key]] += e["cost_usd"]
        return dict(out)

    def by_stage(self) -> dict[str, float]:
        return self._by("stage")

    def by_backend(self) -> dict[str, float]:
        return self._by("backend")

    def tiers(self) -> dict[str, int]:
        """How many calls each reported price tier served. Calls whose provider reports no tier are left out."""
        out: dict[str, int] = defaultdict(int)
        for e in self.entries:
            if e["tier"]:
                out[e["tier"]] += 1
        return dict(out)


# The stage whose code is running. Stages that do not depend on each other run side by side, so this is set
# per task by the pipeline and read wherever the result must not depend on which of them finished first.
STAGE: ContextVar[str] = ContextVar("stage", default="")


class Candidates(list):
    """The proposed notes of a review. Remembers which stage proposed each, so the list can be put back in
    registry order after stages ran side by side."""

    def __init__(self, items=()) -> None:
        super().__init__()
        self.origin: dict[str, str] = {}
        self.extend(items)

    def append(self, c: Candidate) -> None:
        self.origin.setdefault(c.id, STAGE.get())
        super().append(c)

    def extend(self, items) -> None:
        for c in items:
            self.append(c)

    def __iadd__(self, items):
        self.extend(items)
        return self

    def in_order(self, stages: list[str]) -> None:
        """Sorts by proposing stage, in the given order; each stage's own notes keep the order it wrote them in."""
        place = {name: n for n, name in enumerate(stages)}
        self.sort(key=lambda c: place.get(self.origin.get(c.id, ""), len(place)))


def _noop(stage: str, frac: float) -> None:
    return None


@dataclass
class ReviewContext:
    job_dir: Path
    mode: str
    settings: Settings
    efforts: dict[str, str] = field(default_factory=lambda: dict(TESTED_EFFORTS))
    video: Path | None = None
    audio: Path | None = None
    duration: float = 0.0
    width: int = 0
    height: int = 0
    fps: float = 0.0
    shots: list[Shot] = field(default_factory=list)
    lines: list[Line] = field(default_factory=list)
    cast: list[CastMember] = field(default_factory=list)
    scenes: list[Scene] = field(default_factory=list)
    factsheets: dict[int, FactSheet] = field(default_factory=dict)
    candidates: Candidates = field(default_factory=Candidates)
    verdicts: dict[str, Verdict] = field(default_factory=dict)
    issues: list[Issue] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    ledger: CostLedger = field(default_factory=CostLedger)
    progress: Callable[[str, float], None] = _noop
    extra: dict = field(default_factory=dict)  # per-stage scratch (e.g. frame-label times)

    def __setattr__(self, name: str, value) -> None:
        if name == "candidates" and not isinstance(value, Candidates):
            value = Candidates(value)  # a stage or a test may assign a plain list
        super().__setattr__(name, value)
