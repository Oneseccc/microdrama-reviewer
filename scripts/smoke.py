"""Smoke test both backends on one video and record what each kind of input really costs.

Usage: uv run python scripts/smoke.py <video>
"""
import asyncio
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from app.context import CostLedger  # noqa: E402
from app.llm.base import LLMError, VideoRef  # noqa: E402
from app.llm.cache import DiskCache  # noqa: E402
from app.llm.google import GoogleLLM  # noqa: E402
from app.llm.openrouter import OpenRouterLLM  # noqa: E402
from app.media import extract_audio, frame_at, make_clip, make_proxy, probe  # noqa: E402


class Line(BaseModel):
    description: str


PROMPT = "Describe what happens in one sentence."


async def main(video: Path) -> None:
    load_dotenv()
    work = Path("eval/out/smoke")
    work.mkdir(parents=True, exist_ok=True)
    proxy = work / "proxy.mp4"
    if not proxy.exists():
        make_proxy(video, proxy)
    info = probe(proxy)
    frame_full = frame_at(proxy, 10.0, work / "frame_full.jpg")
    frame_small = frame_at(proxy, 10.0, work / "frame_540.jpg", width=540)
    wav = extract_audio(make_clip(proxy, 0, 30, work / "first30.mp4"), work / "first30.wav")

    ledger = CostLedger()
    cache = DiskCache(work / "cache")
    o = OpenRouterLLM(ledger, cache, os.environ["OPENROUTER_API_KEY"], work)
    g = GoogleLLM(ledger, cache, os.environ["GEMINI_API_KEY"]) if os.environ.get("GEMINI_API_KEY") else None
    H, C, N, OPUS = ("google/gemini-4-hydrogen", "google/gemini-4-carbon", "google/gemini-4-neon",
                     "anthropic/claude-opus-5.5")
    probes = [
        ("or  hydrogen 10s clip", o, H, dict(video=VideoRef(path=proxy, start=0, end=10))),
        ("or  hydrogen 20s clip", o, H, dict(video=VideoRef(path=proxy, start=0, end=20))),
        ("or  hydrogen whole episode", o, H, dict(video=VideoRef(path=proxy))),
        ("or  hydrogen frame 1080", o, H, dict(images=[("frame", frame_full)])),
        ("or  hydrogen frame 540", o, H, dict(images=[("frame", frame_small)])),
        ("or  hydrogen 30s wav", o, H, dict(audio=wav)),
        ("or  opus frame 1080", o, OPUS, dict(images=[("frame", frame_full)], effort="medium")),
        ("or  neon 10s clip", o, N, dict(video=VideoRef(path=proxy, start=0, end=10))),
    ]
    if g is not None:
        probes += [
            ("goo hydrogen 0-10s fps2", g, H, dict(video=VideoRef(path=proxy, start=0, end=10, fps=2))),
            ("goo hydrogen 0-10s fps4", g, H, dict(video=VideoRef(path=proxy, start=0, end=10, fps=4))),
            ("goo hydrogen 0-10s fps8", g, H, dict(video=VideoRef(path=proxy, start=0, end=10, fps=8))),
            ("goo hydrogen frame 1080", g, H, dict(images=[("frame", frame_full)])),
            ("goo carbon whole fps2", g, C, dict(video=VideoRef(path=proxy, fps=2))),
        ]
    rows = [f"video: {info.duration:.1f}s {info.width}x{info.height} {info.fps:.0f}fps", "",
            "| probe | in tokens | out tokens | cost $ | seconds | result |", "|---|---|---|---|---|---|"]
    for name, llm, model, kw in probes:
        before = len(ledger.entries)
        t0 = time.monotonic()
        try:
            r = await llm.ask(model=model, prompt=PROMPT, schema=Line, stage=name, **kw)
            result = r.description[:70]
        except LLMError as exc:
            result = f"ERROR: {exc}"[:110]
        new = ledger.entries[before:]
        rows.append(f"| {name} | {sum(e['input_tokens'] for e in new)} | {sum(e['output_tokens'] for e in new)} "
                    f"| {sum(e['cost_usd'] for e in new):.4f} | {time.monotonic() - t0:.1f} | {result} |")
        print(rows[-1], flush=True)
    rows += ["", f"total: ${ledger.total_usd():.4f}"]
    (Path("eval/out") / "SMOKE.md").write_text("\n".join(rows), encoding="utf-8")
    print(rows[-1])


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1])))
