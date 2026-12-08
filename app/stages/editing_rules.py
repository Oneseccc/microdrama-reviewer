"""Editing faults that can be measured from shot lengths and fact sheets, without asking a model."""
import statistics

from app.audio_checks import caption_without_speech
from app.schemas import Candidate, FactSheet, Line, Shot


def _c(rule: str, shot: Shot, claim: str) -> Candidate:
    return Candidate(id=f"rule-{rule}-{shot.index}", lane="editorial", category="Editing", shot=shot.index,
                     claim=claim, verify_on="none", source=f"rule:{rule}")


def _runs(shots: list[Shot], ok) -> list[list[Shot]]:
    runs, cur = [], []
    for s in shots:
        if ok(s):
            cur.append(s)
        else:
            if cur:
                runs.append(cur)
            cur = []
    if cur:
        runs.append(cur)
    return runs


def wide_runs(shots, sheets: dict[int, FactSheet], min_run: int = 2) -> list[Candidate]:
    runs = _runs(shots, lambda s: s.index in sheets and sheets[s.index].scale == "wide")
    return [_c("wide_runs", r[min_run - 1], f"{len(r)} wide shots in a row; hard to follow and not engaging")
            for r in runs if len(r) >= min_run]


def too_short(shots, min_len: float = 0.7) -> list[Candidate]:
    return [_c("too_short", s, f"this shot lasts only {s.end - s.start:.1f}s; too fast to register")
            for s in shots if s.end - s.start < min_len]


def too_long(shots, sheets, abs_len: float = 6.0, ratio: float = 2.5) -> list[Candidate]:
    if len(shots) < 2:
        return []
    median = statistics.median(s.end - s.start for s in shots)
    out = []
    for s in shots:
        length = s.end - s.start
        sheet = sheets.get(s.index)
        if sheet is not None and length > abs_len and length > ratio * median and not sheet.new_info.strip():
            out.append(_c("too_long", s, f"this shot runs {length:.1f}s with nothing new happening; it drags"))
    return out


def faceless_runs(shots, sheets, min_run: int = 3) -> list[Candidate]:
    def no_face(s):
        sheet = sheets.get(s.index)
        return sheet is not None and bool(sheet.characters) and not any(c.face_visible for c in sheet.characters)
    return [_c("faceless_runs", r[min_run - 1], f"{len(r)} shots in a row show people without their faces")
            for r in _runs(shots, no_face) if len(r) >= min_run]


def title_without_face(shots, sheets) -> list[Candidate]:
    out = []
    for s in shots:
        sheet = sheets.get(s.index)
        if sheet is None:
            continue
        title = next((t for t in sheet.onscreen_text if t.kind == "title"), None)
        if title and (sheet.scale == "wide" or not any(c.face_visible for c in sheet.characters)):
            out.append(_c("title_without_face", s,
                          f'the title "{title.text_as_read[:50]}" appears but the person is not clearly shown'))
    return out


def nothing_new(shots, sheets, lines: list[Line]) -> list[Candidate]:
    out = []
    for s in shots[1:]:
        sheet = sheets.get(s.index)
        if sheet is None or sheet.new_info.strip():
            continue
        if any(l.shot == s.index for l in lines):
            continue
        out.append(_c("nothing_new", s, "this shot adds nothing new; it could be removed"))
    return out


async def editing_rules_stage(ctx, llm) -> None:
    s, f = ctx.shots, ctx.factsheets
    ctx.candidates += wide_runs(s, f) + too_short(s) + too_long(s, f) + faceless_runs(s, f)
    ctx.candidates += title_without_face(s, f) + nothing_new(s, f, ctx.lines)
    ctx.candidates += caption_without_speech(s, f, ctx.lines)
