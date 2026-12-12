"""Run the pipeline (or the single-prompt baseline) over example cuts and score it against strategist notes.

uv run python -m eval.run --arm pilot --backend google --defect-strategy native --lipsync-strategy native --cuts "Haunted Crew"
"""
import argparse
import asyncio
import json
import os
import re
from collections import Counter
from pathlib import Path

from dotenv import load_dotenv

from app import config, stages
from app.config import Settings, settings_valid
from app.context import CostLedger
from app.llm.cache import DiskCache
from app.llm.openrouter import OpenRouterLLM
from app.media import make_proxy, probe
from app.pipeline import make_llm, run_review
from app.shots import detect_shots
from eval.baseline import run_baseline
from eval.dataset import load_cuts
from eval.match import assign, candidate_pairs, judge_pairs, score, weighted

OUT = Path("eval/out")


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def spend() -> float:
    p = OUT / "spend.json"
    return json.loads(p.read_text())["total"] if p.exists() else 0.0


def add_spend(amount: float, what: str) -> None:
    p = OUT / "spend.json"
    data = json.loads(p.read_text()) if p.exists() else {"total": 0.0, "runs": []}
    data["total"] += amount
    data["runs"].append({"what": what, "usd": round(amount, 4)})
    p.write_text(json.dumps(data, indent=1))


def prefix(source: str) -> str:
    parts = source.split(":")
    return ":".join(parts[:2]) if parts[0] in ("rule", "critic", "viewer", "story", "defect", "scene", "text") else parts[0]


async def run_cut(cut, args, settings: Settings) -> dict:
    job_dir = OUT / args.arm / f"r{args.repeat_index}" / slug(cut.name)
    job_dir.mkdir(parents=True, exist_ok=True)
    cache_dir = OUT / "cache" / f"r{args.repeat_index}"
    ledger = CostLedger()
    llm = make_llm(ledger, settings, job_dir, cache_dir)
    judge_llm = OpenRouterLLM(ledger, DiskCache(cache_dir), os.environ["OPENROUTER_API_KEY"], job_dir)
    funnel: dict = {}
    stage_seconds: dict = {}
    if args.baseline:
        proxy = job_dir / "proxy.mp4"
        if not proxy.exists():
            make_proxy(cut.video, proxy)
        info = probe(proxy)
        shots = detect_shots(proxy, info.duration)
        base_llm = OpenRouterLLM(ledger, DiskCache(cache_dir), os.environ["OPENROUTER_API_KEY"], job_dir)
        issues = await run_baseline(base_llm, proxy, shots, info.duration)
        seconds, warnings = 0.0, []
    else:
        sink: list = []
        review = await run_review(cut.video, job_dir, args.mode, settings, llm, ledger=ledger, ctx_sink=sink,
                                  progress=lambda stage, frac: print(f"  [{frac:4.0%}] {stage}", flush=True))
        ctx = sink[0]
        issues, shots, seconds, warnings = review.issues, ctx.shots, review.seconds, review.warnings
        stage_seconds = review.seconds_by_stage
        emitted = ctx.extra.get("emitted", set())
        proposed = Counter(prefix(c.source) for c in ctx.candidates)
        confirmed = Counter(prefix(c.source) for c in ctx.candidates
                            if ctx.verdicts.get(c.id) and ctx.verdicts[c.id].verdict == "confirmed")
        out_ = Counter(prefix(c.source) for c in ctx.candidates if c.id in emitted)
        funnel = {k: [proposed[k], confirmed[k], out_[k]] for k in sorted(proposed)}
        (job_dir / "context.json").write_text(json.dumps(dict(
            cast=[c.model_dump() for c in ctx.cast], scenes=[s.model_dump() for s in ctx.scenes],
            shots=[s.model_dump() for s in ctx.shots], lines=[dict(id=l.id, start=l.start, end=l.end, text=l.text, shot=l.shot) for l in ctx.lines],
            factsheets={k: v.model_dump() for k, v in ctx.factsheets.items()}), indent=1), encoding="utf-8")
        (job_dir / "candidates.json").write_text(json.dumps(
            [dict(c.model_dump(), verdict=ctx.verdicts[c.id].model_dump() if c.id in ctx.verdicts else None,
                  emitted=c.id in emitted) for c in ctx.candidates], indent=1), encoding="utf-8")
    review_cost = ledger.total_usd()
    pairs = candidate_pairs(issues, cut.notes, shots)
    assigned = assign(await judge_pairs(pairs, issues, cut.notes, judge_llm))
    s = score(issues, cut.notes, assigned)
    lenient_assigned = assign(await judge_pairs(pairs, issues, cut.notes, judge_llm, lenient=True))
    lenient = score(issues, cut.notes, lenient_assigned)
    matched_issues = {i for i, _ in assigned}
    matched_notes = {j for _, j in assigned}
    result = dict(
        cut=cut.name, arm=args.arm, score=s.model_dump(), score_lenient=lenient.model_dump(),
        lenient_pairs=[[i, j] for i, j in lenient_assigned], weighted=weighted(s), review_cost=review_cost,
        judge_cost=ledger.total_usd() - review_cost, cost_by_stage=ledger.by_stage(),
        cost_by_backend=ledger.by_backend(), seconds=seconds, seconds_by_stage=stage_seconds, warnings=warnings, funnel=funnel,
        calls=[dict(stage=e["stage"], model=e["model"], backend=e["backend"], usd=e["cost_usd"], tin=e["input_tokens"], tout=e["output_tokens"], s=round(e["seconds"], 2), tier=e.get("tier")) for e in ledger.entries],
        tokens_by_stage={st: [sum(e["input_tokens"] for e in ledger.entries if e["stage"] == st),
                              sum(e["output_tokens"] for e in ledger.entries if e["stage"] == st),
                              sum(1 for e in ledger.entries if e["stage"] == st)]
                         for st in sorted({e["stage"] for e in ledger.entries})},
        issues=[dict(i.model_dump(), matched=n in matched_issues) for n, i in enumerate(issues)],
        notes=[dict(time=n.time, text=n.text, matched=j in matched_notes) for j, n in enumerate(cut.notes)],
        pairs=[[i, j] for i, j in assigned])
    (job_dir / "result.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
    add_spend(ledger.total_usd(), f"{args.arm} {cut.name}")
    return result


async def main() -> None:
    load_dotenv()
    ap = argparse.ArgumentParser()
    ap.add_argument("--arm", required=True)
    ap.add_argument("--backend", default="openrouter")
    ap.add_argument("--defect-strategy", default="frames")
    ap.add_argument("--lipsync-strategy", default="frames")
    ap.add_argument("--mode", default=config.DEFAULT_MODE)
    ap.add_argument("--cuts", default="all")
    ap.add_argument("--repeat-index", type=int, default=0)
    ap.add_argument("--baseline", action="store_true")
    args = ap.parse_args()
    settings = Settings(backend=args.backend, defect_strategy=args.defect_strategy,
                        lipsync_strategy=args.lipsync_strategy)
    if not settings_valid(settings):
        raise SystemExit("native strategies need --backend google")
    stages.install()
    OUT.mkdir(parents=True, exist_ok=True)
    cuts = load_cuts(Path(os.environ["DATASET_DIR"]))
    if args.cuts != "all":
        cuts = [c for c in cuts if args.cuts.lower() in c.name.lower()]
    print(f"{len(cuts)} cut(s); spent so far ${spend():.2f} of ${config.BUDGET_USD:.0f}")
    rows = []
    for cut in cuts:
        if spend() >= config.BUDGET_USD:
            print("Budget reached; not starting another run.")
            break
        print(f"== {cut.name} ({len(cut.notes)} notes)")
        r = await run_cut(cut, args, settings)
        s = r["score"]
        rows.append(r)
        print(f"   recall {s['recall']:.2f} ({s['matched']}/{s['n_human']})  precision {s['precision']:.2f} "
              f"({s['matched']}/{s['n_issues']})  tc-error {s['median_tc_error']}  "
              f"cost ${r['review_cost']:.2f} (+${r['judge_cost']:.2f} judge)  {r['seconds']:.0f}s  "
              f"warnings {len(r['warnings'])}  | lenient recall {r['score_lenient']['recall']:.2f} "
              f"precision {r['score_lenient']['precision']:.2f}")
    if rows:
        n = len(rows)
        print(f"MEAN recall {sum(r['score']['recall'] for r in rows) / n:.3f}  "
              f"precision {sum(r['score']['precision'] for r in rows) / n:.3f}  "
              f"cost ${sum(r['review_cost'] for r in rows) / n:.2f}  total spent ${spend():.2f}")


if __name__ == "__main__":
    asyncio.run(main())
