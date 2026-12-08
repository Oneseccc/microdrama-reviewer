"""Loads the example cuts and their strategist notes (never committed, never used at review time)."""
import json
from pathlib import Path

from pydantic import BaseModel


class HumanNote(BaseModel):
    time: float
    text: str


class Cut(BaseModel):
    series: str
    episode: str
    version: int
    video: Path
    notes: list[HumanNote]

    @property
    def name(self) -> str:
        return f"{self.series} - {self.episode} - v{self.version}"


def load_cuts(root: Path) -> list[Cut]:
    """Only versions that carry at least one note."""
    cuts: list[Cut] = []
    for notes_file in sorted(Path(root).glob("*/*/notes.json")):
        data = json.loads(notes_file.read_text(encoding="utf-8"))
        for v in data["versions"]:
            if not v["notes"]:
                continue
            cuts.append(Cut(series=data["series"], episode=data["episode"], version=v["version"],
                            video=notes_file.parent / v["video"],
                            notes=[HumanNote(time=n["time"], text=n["text"]) for n in v["notes"]]))
    return cuts
