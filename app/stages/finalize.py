"""Turns confirmed candidates into the final issue list: filter, merge, severity, timecode, wording."""
import asyncio
from typing import Literal

from pydantic import BaseModel

from app import config
from app.llm.base import LLMError
from app.schemas import Candidate, Issue, Line, Shot, Verdict
from app.stages.common import effort, mode
from app.stages.scene_critic import PRINCIPLES

CRITICAL_SOURCES = {"viewer:unknown_who", "viewer:unknown_where", "viewer:mentioned_not_shown", "unclear_words"}
FILTERED_PREFIXES = ("critic:", "viewer:", "story:")


class Keep(BaseModel):
    keep: bool


class Sentence(BaseModel):
    text: str


def timecode_for(c: Candidate, v: Verdict, shots: list[Shot], lines: list[Line]) -> float:
    shot = shots[c.shot]
    if v.frame_time is not None:
        t = v.frame_time
    elif c.time is not None:
        t = c.time
    else:
        line = next((l for l in lines if l.id == c.line), None) if c.line is not None else None
        if line is not None:
            t = min(max(line.start + 1.0, line.start), max(line.start, line.end - 0.05))
        else:
            t = shot.start + min(2.0, (shot.end - shot.start) / 2)
    return min(max(t, shot.start), max(shot.start, shot.end - 0.05))


def severity_for(c: Candidate) -> Literal["critical", "minor"]:
    if c.severity_hint is not None:
        return c.severity_hint
    if c.source in CRITICAL_SOURCES or c.category == "Character consistency":
        return "critical"
    return "minor"


def dedupe(cands: list[Candidate]) -> list[Candidate]:
    groups: dict[tuple, list[Candidate]] = {}
    for c in cands:
        key = (c.shot, c.category) if c.lane == "editorial" else (c.shot, c.category, c.source)
        groups.setdefault(key, []).append(c)
    def pick(group: list[Candidate]) -> Candidate:
        hinted = next((c for c in group if c.severity_hint is not None), None)
        if hinted is not None:
            return hinted
        # a judgement note beats a mechanical rule note about the same shot
        return next((c for c in group if not c.source.startswith("rule:")), group[0])

    kept = [pick(g) for g in groups.values()]
    seen_looks: dict[str, Candidate] = {}
    seen_text: set[str] = set()
    pairs: dict[tuple, int] = {}  # (character, earlier shot, later shot) -> position in out
    out: list[Candidate] = []
    for c in sorted(kept, key=lambda c: c.shot):
        if c.source.startswith("text:"):
            if c.claim.strip().lower() in seen_text:  # the same garbled text held across a cut is one issue
                continue
            seen_text.add(c.claim.strip().lower())
        if c.source.startswith("look:"):
            if c.source in seen_looks:
                continue
            seen_looks[c.source] = c
            # several items changing on one character between the same two shots is one outfit change, one note
            label = c.source.split(":", 2)[-1]
            key = (label, c.other_shot, c.shot)
            if key in pairs:
                first = out[pairs[key]]
                extra = c.claim.split(": ", 1)[-1]
                head, _, body = first.claim.partition(": ")
                head = head if head.endswith("look changes") else f"{label}'s look changes"
                out[pairs[key]] = first.model_copy(update=dict(
                    claim=f"{head}: {body}; {extra}",
                    severity_hint=first.severity_hint or c.severity_hint))
                continue
            pairs[key] = len(out)
        out.append(c)
    return out


def editorial_cap(n_shots: int, divisor: float = 2.0) -> int:
    return max(8, min(40, round(n_shots / divisor)))


FILTER_PROMPT = """{principles}

A tool proposed this note about one moment of a short drama cut:
"{claim}"

Would a short-form editor who follows the principles above write this note about this moment? Answer keep=false
if it is vague, nit-picking, about something a phone viewer would never notice, or not something an editor could
act on. #{n}"""

WORDING_PROMPT = """Rewrite this review note as ONE plain sentence of at most 25 words for a video editor. Name the
problem concretely and, only where it is obvious, the fix. No preamble, no hedging, no timecodes.

Category: {category}
Note: {claim}"""


def _first_sentence(text: str) -> str:
    text = text.strip()
    for i, ch in enumerate(text):
        if ch in ".!?" and (i + 1 == len(text) or text[i + 1] == " "):
            return text[:i + 1]
    return text


async def finalize_stage(ctx, llm) -> None:
    m = mode(ctx)
    confirmed = [c for c in ctx.candidates
                 if c.id in ctx.verdicts and ctx.verdicts[c.id].verdict == "confirmed"]

    async def keep(c: Candidate) -> bool:
        if c.lane != "editorial" or not c.source.startswith(FILTERED_PREFIXES) or not config.REVIEWER_FILTER:
            return True
        votes = 0
        for n in (1, 2, 3):
            try:
                r = await llm.ask(model=m.filter_model, schema=Keep, stage="filter", effort=effort(ctx, "filter"),
                                  prompt=FILTER_PROMPT.format(principles=PRINCIPLES, claim=c.claim, n=n))
                votes += int(r.keep)
            except LLMError:
                votes += 1  # a failed filter call must not silently drop a note
        return votes >= 2

    flags = await asyncio.gather(*(keep(c) for c in confirmed))
    survivors = dedupe([c for c, ok in zip(confirmed, flags) if ok])

    def rank(c: Candidate) -> tuple:
        # Judgement notes (viewer, critic, story) come before mechanical rule notes: a strategist writes the former.
        mechanical = c.source.startswith("rule:")
        return (1 if mechanical else 0, 0 if severity_for(c) == "critical" else 1, c.shot)

    def limited(cands: list[Candidate], limit_for) -> list[Candidate]:
        """Keeps the best-ranked notes of each kind, so one kind of note cannot fill the list."""
        counts: dict[str, int] = {}
        out = []
        for c in sorted(cands, key=rank):
            limit = limit_for(c)
            counts[c.source] = counts.get(c.source, 0) + 1
            if limit is None or counts[c.source] <= limit:
                out.append(c)
        return out

    editorial = limited(
        [c for c in survivors if c.lane == "editorial"],
        lambda c: config.MAX_NOTES_PER_RULE if c.source.startswith("rule:") else config.MAX_NOTES_PER_KIND)
    editorial = editorial[:editorial_cap(len(ctx.shots), config.EDITORIAL_CAP_DIVISOR)]
    # Distorted faces, hands and objects and character changes are never limited: the brief asks for every one.
    brief = limited(
        [c for c in survivors if c.lane != "editorial"],
        lambda c: None if c.source.startswith(("defect:", "look:")) else config.MAX_REPEATS_PER_CHECK)
    if config.BRIEF_FINDINGS_CAP is not None:
        brief = brief[:config.BRIEF_FINDINGS_CAP]

    async def word(c: Candidate) -> str:
        try:
            r = await llm.ask(model=m.filter_model, schema=Sentence, stage="wording", effort=effort(ctx, "wording"),
                              prompt=WORDING_PROMPT.format(category=c.category, claim=c.claim))
            return r.text.strip() or _first_sentence(c.claim)
        except LLMError:
            return _first_sentence(c.claim)

    chosen = editorial + brief
    texts = await asyncio.gather(*(word(c) for c in chosen))
    evidence_dir = ctx.job_dir / "evidence"
    issues = []
    for c, text in zip(chosen, texts):
        files = sorted(p.name for p in evidence_dir.glob(f"{c.id}_*.jpg")) if evidence_dir.exists() else []
        issues.append(Issue(timecode=round(timecode_for(c, ctx.verdicts[c.id], ctx.shots, ctx.lines), 2),
                            category=c.category, description=text, severity=severity_for(c), shot=c.shot,
                            evidence=files))
    ctx.issues = sorted(issues, key=lambda i: i.timecode)
    ctx.extra["emitted"] = {c.id for c in chosen}
