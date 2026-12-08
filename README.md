# Episode Reviewer

An AI reviewer for short vertical drama episodes. Upload one episode; it returns a list of issues, each with a
timecode, a category, a one-sentence description and a severity (critical or minor). The issues sit next to the
video, and clicking one seeks the player to that moment.

**Live:** https://review.theboringit.com (videos up to 100 seconds and 150 MB)

The one-page write-up of the approach and results is in [WRITEUP.md](WRITEUP.md).

## What it checks

| Category | Examples |
|---|---|
| Character consistency | hair, glasses or clothes that change between shots |
| Continuity | lighting, time of day, location or prop position that jumps |
| Visual defects | distorted hands and faces, glitches, garbled on-screen text, lip-sync |
| Audio | volume jumps, unclear words, robotic or flat delivery |
| Story and editing | a line that mentions something never shown, unclear who or where, shots too short to read |

## How it works

The review is a pipeline of small stages over one shared context. No stage checks its own work: one model (or plain
code) proposes an issue and a different model confirms it on the evidence.

1. **Prepare** – ffmpeg makes a proxy, detects shots and extracts frames; faster-whisper transcribes the dialogue;
   code measures loudness, silences and speech rate.
2. **Describe** – Gemini 4 Carbon watches the whole episode (cast, scenes); Gemini 4 Hydrogen writes a fact sheet
   for every shot (who is in it, what they wear, on-screen text).
3. **Propose** – a scene critic (Carbon, two passes), a first-time-viewer pass, a character and set comparison across
   shots, a frame-level defect pass and a lip-sync pass (all Hydrogen), plus rule checks in code.
4. **Verify** – Claude Opus 5.5 looks at the frames for each visual claim; Gemini 4 Neon watches the clip for each
   audio or delivery claim. Anything not confirmed is dropped.
5. **Finish** – Claude Haiku 5.5 votes three times on whether an editor would write each editorial note, duplicates
   are merged, each kind of note is limited so one kind cannot fill the list, and every note is rewritten as one
   sentence.

Timecodes are computed from the shot, line or frame the evidence came from. They are never taken from model text.

## Layout

```
app/        pipeline, stages, model clients, job runner, local API
web/        the single-page front end
worker/     Cloudflare Worker, Durable Object and container config
eval/       scoring harness (matching against reference notes) and the single-prompt baseline
tests/      Python tests;  worker/test/  Worker tests
```

## Run locally

Requires Python 3.12, [uv](https://docs.astral.sh/uv/) and ffmpeg on the PATH.

```bash
cp .env.example .env      # fill in OPENROUTER_API_KEY and GEMINI_API_KEY; leave R2_BUCKET empty for local mode
uv sync
uv run uvicorn app.main:create_app --factory --port 8000
```

Open http://localhost:8000. With `R2_BUCKET` empty, uploads and results are kept under `data/`.

| Setting | Values | Meaning |
|---|---|---|
| `BACKEND` | `google` (recommended), `openrouter` | where Gemini calls go; Claude always goes through OpenRouter |
| `DEFECT_STRATEGY`, `LIPSYNC_STRATEGY` | `native`, `frames` | `native` sends video at 4 fps and needs `BACKEND=google` |

A review of an 87-second episode cost $5.47 and took about 12 minutes in testing.

## Tests

```bash
uv run pytest            # 88 tests, no network or model calls
cd worker && npm test    # Worker helpers
```

## Deploy (Cloudflare)

The Worker serves the page and the API, stores uploads and results in R2, and starts one container per review
through a Durable Object. Uploads go straight from the browser to R2 with a presigned URL.

```bash
cd worker
npm install
npx wrangler r2 bucket create microdrama-reviewer
npx wrangler r2 bucket cors set microdrama-reviewer --file cors.json
npx wrangler secret put OPENROUTER_API_KEY   # also GEMINI_API_KEY, R2_ACCOUNT_ID, R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY
npx wrangler deploy                          # needs Docker running to build the container image
```

Change the `routes` entry in `worker/wrangler.jsonc` to your own domain.

## Scoring a change

`eval/run.py` runs the pipeline on episodes that have reference notes and reports how many notes were found and how
many issues matched one. The reference episodes and notes are not part of this repository.

```bash
uv run python -m eval.run --arm my-change --backend google --defect-strategy native --lipsync-strategy native
uv run python -m eval.run --arm baseline --baseline      # one prompt to a vision model, for comparison
```

Model answers are cached on disk, so re-scoring an unchanged stage costs nothing.

## Known limits

- Tested on two episodes only; results differ a lot between them (see the write-up).
- It writes more notes than a human reviewer does.
- Voice and acting notes are the weakest area.
- Lip-sync and distorted-hand checks are implemented but had no confirmed catch on the test episodes.
