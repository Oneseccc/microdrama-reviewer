"""Packages scored test runs for the site's "Tested episodes" view: the video, the notes the reviewer wrote,
the reference notes, and which of them the judge matched.

The reference episodes and notes are internal material. This script only copies them from the local scoring
output into storage (a local folder, or the private R2 bucket behind the site's sign-in); nothing it reads or
writes belongs in the repository.

    uv run python scripts/build_examples.py eval/local/examples.json            # into data/examples/
    uv run python scripts/build_examples.py eval/local/examples.json --bucket microdrama-reviewer

The manifest is a JSON list, one entry per episode:

    {"id": "a", "label": "Episode A", "run": "eval/out/<arm>/r0/<cut>", "cost_usd": 8.2, "seconds": 701,
     "result": "result.current.json", "run_note": "optional sentence shown with the results",
     "group": "earlier", "cost_note": "optional words under the cost, in place of 'as billed for the full run'"}

`run` is a folder written by eval/run.py (result.json, proxy.mp4, evidence/). `result` names the result file
in it: result.json as the run wrote it (the default), or result.current.json, the same run's findings selected
again by the current rules (eval/reselect.py). Cost and time are given by hand because a re-scored run answers
from the cache and reports neither.

To show the episodes in sections, the manifest is an object instead: {"groups": [{"id": "current", "title": "...",
"text": "..."}, ...], "examples": [the entries, each with the "group" it belongs to]}. The sections appear in
the order of "groups"; an entry with no group, or one that names no listed group, is shown after them.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from dotenv import load_dotenv

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config  # noqa: E402
from app.media import probe  # noqa: E402
from app.storage import LocalStorage, R2Storage  # noqa: E402


def web_video(src: Path, dst: Path) -> None:
    """A smaller copy for streaming: same duration and timing, moov atom first so seeking works at once."""
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vf", "scale=-2:'min(1280,ih)'",
                    "-c:v", "libx264", "-preset", "medium", "-crf", "26", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(dst)], check=True)


def counts(score: dict) -> dict:
    return dict(matched=score["matched"], n_human=score["n_human"], n_issues=score["n_issues"])


def build(entry: dict, storage, tmp: Path) -> dict:
    run = Path(entry["run"])
    result = json.loads((run / entry.get("result", "result.json")).read_text(encoding="utf-8"))
    id = entry["id"]
    video = tmp / f"{id}.mp4"
    web_video(run / "proxy.mp4", video)
    duration = probe(video).duration
    storage.put_file(f"examples/{id}/video.mp4", video, "video/mp4")
    issues = [dict({k: i[k] for k in ("timecode", "category", "description", "severity", "shot", "evidence")},
                   also_at=i.get("also_at", [])) for i in result["issues"]]
    for name in sorted({name for i in issues for name in i["evidence"]}):
        storage.put_file(f"examples/{id}/evidence/{name}", run / "evidence" / name, "image/jpeg")
    strict, lenient = counts(result["score"]), counts(result["score_lenient"])
    parts = result["cut"].split(" - ")  # "<series> - <episode> - v<n>", as eval/dataset.py names a cut
    title = f"{parts[0]}, {parts[1]} (cut {parts[2]})" if len(parts) == 3 else result["cut"]
    head = dict(id=id, label=entry["label"], title=title, duration=duration,
                n_issues=len(issues), n_notes=len(result["notes"]), strict=strict["matched"],
                lenient=lenient["matched"], cost_usd=entry.get("cost_usd"), seconds=entry.get("seconds"),
                group=entry.get("group", ""), cost_note=entry.get("cost_note", ""))
    storage.put_json(f"examples/{id}/review.json", dict(
        head, issues=issues, notes=[dict(time=n["time"], text=n["text"]) for n in result["notes"]],
        pairs=dict(strict=result["pairs"], lenient=result["lenient_pairs"]),
        run_note=entry.get("run_note", ""), efforts=dict(config.TESTED_EFFORTS),
        critic_runs=config.MODES[config.DEFAULT_MODE].critic_runs, backend="google"))
    print(f"{id}: {result['cut']}: {len(issues)} issues, {len(result['notes'])} notes, "
          f"{strict['matched']}-{lenient['matched']} matched, video {video.stat().st_size / 1e6:.1f} MB")
    return head


def main() -> None:
    load_dotenv()
    ap = argparse.ArgumentParser()
    ap.add_argument("manifest", type=Path)
    ap.add_argument("--bucket", help="R2 bucket to write to; without it, the local data folder")
    args = ap.parse_args()
    if args.bucket:
        storage = R2Storage(os.environ["R2_ACCOUNT_ID"], args.bucket, os.environ["R2_ACCESS_KEY_ID"],
                            os.environ["R2_SECRET_ACCESS_KEY"])
    else:
        storage = LocalStorage(Path(os.environ.get("DATA_DIR", "data")))
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    entries, groups = (manifest, []) if isinstance(manifest, list) else (manifest["examples"], manifest.get("groups", []))
    with tempfile.TemporaryDirectory() as tmp:
        heads = [build(e, storage, Path(tmp)) for e in entries]
    storage.put_json("examples/index.json", dict(examples=heads, groups=groups))
    print(f"wrote {len(heads)} example(s) to {'r2://' + args.bucket if args.bucket else 'the local data folder'}")


if __name__ == "__main__":
    main()
