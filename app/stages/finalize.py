"""Turns confirmed candidates into the final issue list: filter, merge, severity, timecode, wording."""
import asyncio
import re
from typing import Literal

from pydantic import BaseModel

from app import config
from app.llm.base import LLMError
from app.schemas import Candidate, Issue, Line, Shot, Verdict
from app.stages.common import effort, mode
from app.stages.scene_critic import reviewer_profile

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
        if c.source.startswith("text:") and not config.FOLD_REPEATS:
            if c.claim.strip().lower() in seen_text:  # without folding, the same garbled text is still one issue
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


def spread_pick(items: list, n: int, time, end: float) -> list:
    """n of the items, taken from the whole length of the episode instead of from its start.

    The episode (0 to `end` seconds) is cut into n equal stretches and the first item of each stretch is taken. A
    stretch with no item gives its place to the items not taken yet, again spaced evenly. Returned in time order."""
    items = sorted(items, key=time)
    if n <= 0:
        return []
    if len(items) <= n:
        return items
    width = max(end, max(time(c) for c in items) + 1e-6) / n
    chosen, rest, seen = [], [], set()
    for c in items:
        stretch = min(n - 1, int(time(c) / width))
        if stretch in seen:
            rest.append(c)
        else:
            seen.add(stretch)
            chosen.append(c)
    need = n - len(chosen)
    chosen += [rest[int((i + 0.5) * len(rest) / need)] for i in range(need)]
    return sorted(chosen, key=time)


def editorial_cap(n_shots: int, divisor: float = 2.0) -> int:
    return max(8, min(40, round(n_shots / divisor)))


_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_WORD = re.compile(r"[a-z]+")
_COMMON = frozenset(
    "the and that this with from into have has had was were are been being but not its his her she him they them "
    "their who what which while when then than there here also only just very much more most can could should would "
    "does did will shot shots scene line frame".split())
_ENDINGS = ("ing", "ed", "es", "s")


def remark_key(c: Candidate) -> tuple[str, str]:
    """Two notes are the same remark when the same check wrote the same sentence, apart from the numbers in it."""
    return c.source, _NUMBER.sub("#", c.claim.strip().lower())


def fold_repeats(cands: list[Candidate]) -> tuple[list[Candidate], dict[str, list[Candidate]]]:
    """One note per remark. Returns the first note of each remark and, by its id, the later places it also holds."""
    first: dict[tuple[str, str], Candidate] = {}
    later: dict[str, list[Candidate]] = {}
    for c in cands:
        key = remark_key(c)
        if key in first:
            later.setdefault(first[key].id, []).append(c)
        else:
            first[key] = c
    return list(first.values()), later


def content_words(text: str) -> set[str]:
    out = set()
    for w in _WORD.findall(text.lower()):
        if len(w) < 3 or w in _COMMON:
            continue
        for ending in _ENDINGS:
            if w.endswith(ending) and len(w) - len(ending) >= 3:
                w = w[:-len(ending)]
                break
        out.add(w)
    return out


def same_words(a: Candidate, b: Candidate) -> bool:
    """Whether two notes describe one thing in mostly the same words."""
    wa, wb = content_words(a.claim), content_words(b.claim)
    shared = len(wa & wb)
    return shared >= config.SAME_NOTE_SHARED_WORDS and shared >= config.SAME_NOTE_OVERLAP * min(len(wa), len(wb))


def drop_restated(cands: list[Candidate]) -> list[Candidate]:
    """Two checks sometimes describe one fault on one shot. The note from the check built for it stays."""
    def weight(c: Candidate) -> int:
        if c.lane != "editorial":
            return 0  # a measured or frame-checked note
        return 2 if c.source.startswith("rule:") else 1

    out: list[Candidate] = []
    for c in sorted(cands, key=lambda c: (c.shot, weight(c))):  # stable: equal notes keep their order
        if any(k.shot == c.shot and k.source != c.source and same_words(k, c) for k in out):
            continue
        out.append(c)
    return out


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
# With a fix named by the check that wrote the note, the sentence carries it: the editor reads what to do.
WORDING_WITH_FIX_PROMPT = """Rewrite this review note as ONE plain sentence of at most 30 words for a video editor.
Name the problem concretely, then the fix. No preamble, no hedging, no timecodes.

Category: {category}
Note: {claim}
Fix: {fix}"""


_ABBREVIATIONS = frozenset("mr mrs ms dr st jr sr vs no etc".split())


def _first_sentence(text: str) -> str:
    text = text.strip()
    for i, ch in enumerate(text):
        if ch in ".!?" and (i + 1 == len(text) or text[i + 1] == " "):
            before = text[:i].rsplit(" ", 1)[-1].strip("\"'(").lower()
            if ch == "." and (before in _ABBREVIATIONS or len(before) == 1):
                continue  # "St. Agnes", "Dr. Vale", "J. Smith": not the end of the sentence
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
                                  prompt=FILTER_PROMPT.format(principles=reviewer_profile(), claim=c.claim, n=n))
                votes += int(r.keep)
            except LLMError:
                votes += 1  # a failed filter call must not silently drop a note
        return votes >= 2

    flags = await asyncio.gather(*(keep(c) for c in confirmed))
    survivors = dedupe([c for c, ok in zip(confirmed, flags) if ok])
    if config.DROP_RESTATED:
        survivors = drop_restated(survivors)
    later: dict[str, list[Candidate]] = {}
    if config.FOLD_REPEATS:
        survivors, later = fold_repeats(survivors)

    def rank(c: Candidate) -> tuple:
        # Judgement notes (viewer, critic, story) come before mechanical rule notes: a strategist writes the former.
        mechanical = c.source.startswith("rule:")
        return (1 if mechanical else 0, 0 if severity_for(c) == "critical" else 1, c.shot)

    end = ctx.shots[-1].end if ctx.shots else 0.0

    def starts(c: Candidate) -> float:
        return ctx.shots[c.shot].start

    def across(cands: list[Candidate], n: int) -> list[Candidate]:
        """n of the notes: every critical one first, then minor ones from the whole length of the episode."""
        critical = [c for c in cands if severity_for(c) == "critical"]
        if len(critical) >= n:
            return spread_pick(critical, n, starts, end)
        return critical + spread_pick([c for c in cands if severity_for(c) != "critical"], n - len(critical), starts, end)

    def limited(cands: list[Candidate], limit_for) -> list[Candidate]:
        """Keeps the best-ranked notes of each kind, so one kind of note cannot fill the list."""
        if config.SPREAD_NOTES:
            kinds: dict[str, list[Candidate]] = {}
            for c in cands:
                kinds.setdefault(c.source, []).append(c)
            kept = set()
            for group in kinds.values():
                limit = limit_for(group[0])
                kept |= {c.id for c in (group if limit is None else across(group, limit))}
            return [c for c in sorted(cands, key=rank) if c.id in kept]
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
    cap = editorial_cap(len(ctx.shots), config.EDITORIAL_CAP_DIVISOR)
    if config.RULES_OUTSIDE_CAP:
        # The cap bounds the judgement notes. Rule notes are already bounded per rule, so they no longer
        # lose their place to the cap when an episode has many judgement notes.
        judgement = [c for c in editorial if not c.source.startswith("rule:")]
        editorial = ((across(judgement, cap) if config.SPREAD_NOTES else judgement[:cap])
                     + [c for c in editorial if c.source.startswith("rule:")])
    else:
        editorial = across(editorial, cap) if config.SPREAD_NOTES else editorial[:cap]
    # Distorted faces, hands and objects and character changes are never limited: the brief asks for every one.
    brief = limited(
        [c for c in survivors if c.lane != "editorial"],
        lambda c: None if c.source.startswith(("defect:", "look:")) else config.MAX_REPEATS_PER_CHECK)
    if config.BRIEF_FINDINGS_CAP is not None:
        brief = brief[:config.BRIEF_FINDINGS_CAP]

    def plain(c: Candidate) -> str:
        """The note as the check wrote it, for when the wording model gives nothing."""
        return _first_sentence(c.claim) + (f" {c.fix.rstrip('.')}." if c.fix else "")

    async def word(c: Candidate) -> str:
        try:
            prompt = (WORDING_WITH_FIX_PROMPT.format(category=c.category, claim=c.claim, fix=c.fix) if c.fix
                      else WORDING_PROMPT.format(category=c.category, claim=c.claim))
            r = await llm.ask(model=m.filter_model, schema=Sentence, stage="wording", effort=effort(ctx, "wording"),
                              prompt=prompt)
            return r.text.strip() or plain(c)
        except LLMError:
            return plain(c)

    chosen = editorial + brief
    texts = await asyncio.gather(*(word(c) for c in chosen))
    evidence_dir = ctx.job_dir / "evidence"
    issues = []
    def at(c: Candidate) -> float:
        return round(timecode_for(c, ctx.verdicts[c.id], ctx.shots, ctx.lines), 2)

    for c, text in zip(chosen, texts):
        files = sorted(p.name for p in evidence_dir.glob(f"{c.id}_*.jpg")) if evidence_dir.exists() else []
        timecode = at(c)
        also = sorted({at(o) for o in later.get(c.id, [])} - {timecode})
        issues.append(Issue(timecode=timecode, category=c.category, description=text, severity=severity_for(c),
                            shot=c.shot, evidence=files, also_at=also[:config.MAX_ALSO_AT]))
    ctx.issues = sorted(issues, key=lambda i: i.timecode)
    ctx.extra["emitted"] = {c.id for c in chosen}
    ctx.extra["folded"] = {o.id: c.id for c in chosen for o in later.get(c.id, [])}
