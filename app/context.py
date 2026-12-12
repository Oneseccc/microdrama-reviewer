"""State shared by all stages of one review, and the cost ledger."""
from collections import defaultdict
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
    candidates: list[Candidate] = field(default_factory=list)
    verdicts: dict[str, Verdict] = field(default_factory=dict)
    issues: list[Issue] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    ledger: CostLedger = field(default_factory=CostLedger)
    progress: Callable[[str, float], None] = _noop
    extra: dict = field(default_factory=dict)  # per-stage scratch (e.g. frame-label times)
