"""Re-does the last step of a saved scoring run with the current rules, without calling a model.

A run folder written by eval/run.py holds every proposed note with its verdict (candidates.json) and what the
pipeline knew about the episode (context.json). This script decides again which of those notes are shown,
exactly as app/stages/finalize.py does today, and scores the result against the reference notes.

Every model answer comes from the run's own cache. A question that was never asked is not asked now: a note
that was never worded keeps its raw sentence, and a pair the judge never saw counts as not matched. So the
numbers can only understate the current rules, never flatter them.

    uv run python -m eval.reselect eval/out/<arm>/r0/<cut>          # writes result.current.json next to result.json
    uv run python -m eval.reselect eval/out/<arm>/r0/<cut> --word   # also asks for the wordings that were never asked

--word is the one exception to "no model call": a shown note with no saved wording is sent to the wording model
once (text only, the cheapest model of the review) and the answer is saved in the run's cache, so a later run
without --word finds it. --judge is the second: the judge is asked about the pairs it never saw (three votes
each, by the strict and by the lenient rule), so a newly shown note is scored instead of counted as not matched.
--out names the file to write, so a trial does not replace result.current.json.
"""
import argparse
import asyncio
import json
import os
from collections import Counter
from pathlib import Path

from dotenv import load_dotenv

from app import config
from app.config import Settings
from app.context import CostLedger, ReviewContext
from app.llm.base import LLMError
from app.llm.cache import DiskCache
from app.llm.google import GoogleLLM
from app.llm.openrouter import OpenRouterLLM
from app.llm.router import Router
from app.schemas import Candidate, CastMember, FactSheet, Line, Scene, Shot, Verdict
from app.stages.finalize import finalize_stage
from app.stages.scene_critic import scene_critic_stage
from eval.dataset import load_cuts
from eval.match import assign, candidate_pairs, judge_pairs, score

NO_KEY = "offline-no-key"


class SavedAnswers(DiskCache):
    """A cache that only reads. A miss is an error, so the client above it never reaches a provider."""

    def get(self, key):
        hit = super().get(key)
        if hit is None:
            raise LLMError("no saved answer", retryable=False)
        return hit

    def put(self, key, value):
        raise RuntimeError("the saved answers must not be written")


class Counting:
    """Counts the questions with no saved answer. Given `live`, a missing answer of a stage in `stages` (and of no
    other stage) is asked there."""

    def __init__(self, inner, live=None, stages=("wording",)) -> None:
        self.inner, self.live, self.missing, self.asked = inner, live, Counter(), Counter()
        self.stages = set(stages)

    async def ask(self, **kw):
        stage = kw.get("stage")
        try:
            return await self.inner.ask(**kw)
        except LLMError:
            if self.live is None or stage not in self.stages:
                self.missing[stage] += 1
                raise
        try:
            answer = await self.live.ask(**kw)
        except LLMError:
            self.missing[stage] += 1
            raise
        self.asked[stage] += 1
        return answer


def load_context(run: Path) -> ReviewContext:
    saved = json.loads((run / "context.json").read_text(encoding="utf-8"))
    ctx = ReviewContext(job_dir=run, mode=config.DEFAULT_MODE, settings=Settings(backend="google"))
    ctx.video = run / "proxy.mp4"
    ctx.shots = [Shot(**s) for s in saved["shots"]]
    ctx.lines = [Line(words=[], **l) for l in saved["lines"]]
    ctx.cast = [CastMember(**c) for c in saved["cast"]]
    ctx.scenes = [Scene(**s) for s in saved["scenes"]]
    ctx.factsheets = {int(k): FactSheet(**v) for k, v in saved["factsheets"].items()}
    rows = json.loads((run / "candidates.json").read_text(encoding="utf-8"))
    ctx.candidates = [Candidate(**{k: v for k, v in row.items() if k not in ("verdict", "emitted")}) for row in rows]
    ctx.verdicts = {row["id"]: Verdict(**row["verdict"]) for row in rows if row["verdict"]}
    return ctx


async def first_pass_notes(run: Path, llm) -> set[tuple[int, str]] | None:
    """The scene critic's notes the current number of passes would have produced, read from the saved answers."""
    ctx = load_context(run)
    ctx.candidates = []
    await scene_critic_stage(ctx, llm)
    if ctx.extra.get("critic_failed"):
        return None  # some scene has no saved answer: leave the critic's notes as the run had them
    return {(c.shot, c.claim) for c in ctx.candidates}


async def reselect(run: Path, cache: Path, dataset: Path, word_key: str | None = None,
                   judge_key: str | None = None) -> dict:
    # The proxy is only hashed for the cache key; nothing is uploaded, because every answer is a cache hit.
    answers = SavedAnswers(cache)
    openrouter = OpenRouterLLM(CostLedger(), answers, NO_KEY, run)
    spent = CostLedger()
    live = OpenRouterLLM(spent, DiskCache(cache), word_key, run) if word_key else None
    llm = Counting(Router("google", openrouter, GoogleLLM(CostLedger(), answers, NO_KEY)), live)
    result = json.loads((run / "result.json").read_text(encoding="utf-8"))
    cut = next(c for c in load_cuts(dataset) if c.name == result["cut"])

    ctx = load_context(run)
    kept = await first_pass_notes(run, llm)
    before = len(ctx.candidates)
    if kept is not None:
        ctx.candidates = [c for c in ctx.candidates if not c.source.startswith("critic:") or (c.shot, c.claim) in kept]
    await finalize_stage(ctx, llm)
    never_worded = llm.missing.get("wording", 0)
    for issue in ctx.issues:  # evidence is listed by finalize from the run folder
        issue.evidence = [name for name in issue.evidence if (run / "evidence" / name).exists()]

    judged = CostLedger()
    judge = Counting(openrouter, OpenRouterLLM(judged, DiskCache(cache), judge_key, run) if judge_key else None,
                     stages=("judge",))
    pairs = candidate_pairs(ctx.issues, cut.notes, ctx.shots)
    strict = assign(await judge_pairs(pairs, ctx.issues, cut.notes, judge))
    lenient = assign(await judge_pairs(pairs, ctx.issues, cut.notes, judge, lenient=True))
    s, l = score(ctx.issues, cut.notes, strict), score(ctx.issues, cut.notes, lenient)
    matched = {i for i, _ in strict}
    return dict(
        cut=cut.name, arm=result.get("arm"), score=s.model_dump(), score_lenient=l.model_dump(),
        pairs=[[i, j] for i, j in strict], lenient_pairs=[[i, j] for i, j in lenient],
        issues=[dict(i.model_dump(), matched=n in matched) for n, i in enumerate(ctx.issues)],
        notes=[dict(time=n.time, text=n.text, matched=j in {j for _, j in strict}) for j, n in enumerate(cut.notes)],
        reselected=dict(source="result.json", critic_passes=config.MODES[config.DEFAULT_MODE].critic_runs,
                        candidates_before=before, candidates_kept=len(ctx.candidates),
                        never_worded=never_worded, worded_now=llm.asked.get("wording", 0),
                        worded_now_usd=round(spent.total_usd(), 5),
                        filter_votes_missing=llm.missing.get("filter", 0),
                        judge_answers_missing=judge.missing.get("judge", 0),
                        judged_now=judge.asked.get("judge", 0), judged_now_usd=round(judged.total_usd(), 5),
                        reviewer=config.REVIEWER_PROFILE, spread_notes=config.SPREAD_NOTES,
                        extra_timecodes=sum(len(i.also_at) for i in ctx.issues)))


def main() -> None:
    load_dotenv()
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("run", type=Path, help="a run folder written by eval/run.py")
    ap.add_argument("--cache", type=Path, help="the run's cache folder (default: eval/out/cache/<r-folder of the run>)")
    ap.add_argument("--word", action="store_true",
                    help="ask the wording model for the shown notes that have no saved wording (needs OPENROUTER_API_KEY)")
    ap.add_argument("--judge", action="store_true",
                    help="ask the judge about the pairs it never saw, so they are not counted as not matched "
                         "(needs OPENROUTER_API_KEY)")
    ap.add_argument("--out", default="result.current.json", help="name of the file written into the run folder")
    args = ap.parse_args()
    cache = args.cache or Path("eval/out/cache") / args.run.parent.name
    key = os.environ["OPENROUTER_API_KEY"] if args.word else None
    judge_key = os.environ["OPENROUTER_API_KEY"] if args.judge else None
    out = asyncio.run(reselect(args.run, cache, Path(os.environ["DATASET_DIR"]), key, judge_key))
    (args.run / args.out).write_text(json.dumps(out, indent=1), encoding="utf-8")
    r = out["reselected"]
    print(f"{out['cut']}: {out['score']['n_issues']} notes, {out['score']['matched']} strict, "
          f"{out['score_lenient']['matched']} lenient of {out['score']['n_human']}; "
          f"{r['extra_timecodes']} extra timecodes; never worded {r['never_worded']}, "
          f"worded now {r['worded_now']} (${r['worded_now_usd']}), "
          f"judge answers missing {r['judge_answers_missing']}, judged now {r['judged_now']} "
          f"(${r['judged_now_usd']}), filter votes missing {r['filter_votes_missing']}")


if __name__ == "__main__":
    main()
