# Episode Reviewer

An AI reviewer for short vertical drama episodes. Upload one episode; it returns a list of issues, each with a
timecode, a category, a one-sentence description and a severity (critical or minor). The issues sit next to the
video, and clicking one seeks the player to that moment.

**Live:** https://review.theboringit.com (three reviews need no keys: videos up to 100 seconds and 100 MB; with your
own keys, any number of videos up to 5 minutes and 150 MB)

The live site has a sign-in page (one user name and password), and a review runs on one of two sets of model keys.

- **The site's own keys** (the Worker secrets `OPENROUTER_API_KEY` and `GEMINI_API_KEY`) pay for `MAX_REVIEWS` (3)
  reviews, of videos up to `FREE_MAX_SECONDS` (100) long and `FREE_MAX_MB` (100) large. A visitor needs no keys for
  these. For a longer video the page asks whether to cap it to its first 100 seconds; if the visitor agrees, only
  that part is reviewed, and the finished review says so.
- **The visitor's own keys** (OpenRouter required, Gemini recommended) are for everything beyond that: a longer video
  reviewed whole, a video over 100 MB, and the fourth review onwards. The page says which of these applies and opens
  the key section. Such reviews are not counted, and their limits are 5 minutes and 150 MB. Once an OpenRouter key
  is entered, every review runs on the visitor's accounts.

A visitor's keys are checked with each provider, passed to the review in memory and never stored. With no Gemini key,
everything runs through OpenRouter, which finds fewer issues. Without the two secrets the site has no keys of its own
and every review needs the visitor's. The limits are enforced on the server: the Worker checks the size and the
count, and the container measures the length and cuts or refuses the video.

When Google or OpenRouter refuses a call, the page shows what the provider answered, against the step it happened in: while
the review runs, on the finished review (marked incomplete), and as the reason when no model call went through at all. Of the three
reviews on the site's keys, a finished one keeps its place, one that is waiting or running holds its place until it
ends, and a failed one gives it back; deleting `limits/reviews.json` in the R2 bucket resets the count. Up to three videos can be uploaded together, each with its own progress bar, and the worker reviews
`PARALLEL_REVIEWS` (2) of them side by side.

Two more things on the site:

- **Current setup.** The page lists every model step with its model and the reasoning level it was tested with. These
  are fixed: the page offers no way to change them. The levels a review ran with are stored with its result.
- **Tested episodes.** The reference episodes can be opened with the reviewer's notes next to the strategists'
  notes, the matches between them (strict or lenient) and a timeline of both. They are shown in three sections: a
  review run on the live site with the current method, two runs of the newer method that was tried, and the full
  runs of the earlier method. The videos and notes are internal
  material: they live only in the private R2 bucket behind the sign-in, never in this repository.

The one-page write-up of the approach and results is in [WRITEUP.md](WRITEUP.md).

## Where it stands

The method the site reviews with is the best of everything measured on the three reference episodes. It is tagged
`method-1` in git. The same summary is on the site, under "How it works".

| Episode | Strategist notes found, strict to lenient | Notes written |
|---|---|---|
| A, 87 s | 12–18 of 38 (32–47%) | 35 |
| B, 166 s | 1–4 of 14 (7–29%) | 37 |
| C, 156 s | 3–6 of 16 (19–38%) | 31 |
| **All three** | **16–28 of 68 (24–41%)** | **103** |

One run per episode, matched by an automatic judge. Strict: the same problem. Lenient: the same moment and the same
concern. A new run of episode A through the site found 10–12 with 33 notes, took 6 min 30 s and cost about $4.50.
One prompt to a vision model, the standard approach, found 0 on episode A and 0–2 on episode B.

<details>
<summary><b>What made it better than the first version</b></summary>

- **Calling Gemini directly, with the video at a chosen frame rate and resolution.** 12 to 15 notes found on episode A, against 10 when every call went through one gateway that gives no control over how the video is sampled.
- **One scene-critic pass instead of two.** The notes of the second pass took places from first-pass notes that matched more often. With one pass episode A went from 9–14 to 10–15, B and C kept their matches, and the review lost 12 to 15% of its cost.
- **Rule notes no longer compete with judgement notes for a place.** Notes from measured rules (two wide shots in a row, a shot too short to register) rank last, so on a dense episode the cap removed all of them, and they were the ones that matched. Limited per rule instead, episode A went from 9–14 to 12–18.
- **The same remark at several places is one note.** One check wrote the same sentence up to 12 times in an episode. It is now one note that lists every place, which leaves room for other notes.
- **The Standard price tier and steps running side by side.** The earlier full run of episode A took about 700 seconds and cost about $8.20 as billed, at a price 1.8 times the standard one. The live run with the Standard tier asked for by name, and with independent steps running together, took 390 seconds and cost about $4.50.

</details>

<details>
<summary><b>What was tried after it and did not beat it</b></summary>

- **A reviewer described from the strategists' own notes.** All 143 example notes were read and turned into a description of how the strategists watch: eight questions they put to every shot, their taste, what they write most and what they never write. With it the scene critic also writes three more kinds of note and names a fix in each note. *Result:* No gain. Episode A: 12–14 of 38 found, against 12–18. Episode C: 1–3 of 16, against 3–6. It stays in the code behind a setting (REVIEWER_PROFILE); the site does not use it. Both runs are under "Tested episodes".
- **Taking the limited notes from the whole episode instead of from its start.** A kind of note is limited to four per episode, and the four kept are the earliest. On episode C that drops confirmed notes from the second half, where 11 of the 16 strategist notes are. The kept notes were taken from four equal stretches of the episode instead, and five saved runs were replayed. *Result:* Episode C gained one or two matches, episode A lost three, episode B lost one lenient match: 26 strict matches in all against 29. It stays off (SPREAD_NOTES).
- **Lifting every limit on the number of notes.** The same five saved runs were replayed with no limit per kind and no cap, so every confirmed note was shown. *Result:* At most one more strategist note found per episode (13–19, 1–4 and 4–7 with the site's method), for 8 to 16 more notes written. So the limits are not where the misses come from: a missed note was either never proposed by any check, or removed by the verifier or the filter.
- **Measuring tools in place of asking a model.** A face comparison, a mouth-movement measure and a voice-emotion
  model proposed four notes on the three episodes and the verifier confirmed none
  ([docs/measured-checks.md](docs/measured-checks.md)).
- **A cheaper model, or the highest reasoning level, for the scene critic.** The cheaper model found 4 to 5 fewer
  notes per episode; with high reasoning most calls returned nothing and the step cost seven times more.

</details>

The rows behind these numbers are under [Experiments](#experiments), the second description of the reviewer under
[Two descriptions of the reviewer](#two-descriptions-of-the-reviewer), and what the tool cannot do under
[Known limits](#known-limits).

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
3. **Propose** – a scene critic (Carbon), a first-time-viewer pass, a character and set comparison across
   shots, a frame-level defect pass and a lip-sync pass (all Hydrogen), plus rule checks in code.
4. **Verify** – Claude Opus 5.5 looks at the frames for each visual claim; Gemini 4 Neon watches the clip for each
   audio or delivery claim. Anything not confirmed is dropped.
5. **Finish** – Claude Haiku 5.5 votes three times on whether an editor would write each editorial note, duplicates
   are merged, the same remark at several places becomes one note that lists every place, each kind of note is
   limited so one kind cannot fill the list, and every note is rewritten as one sentence.

Stages that do not read from each other run side by side (the defect scan next to everything else, the fact sheets
next to the first-time viewer, then scene critic, comparison, lip-sync and edit rules together). Their notes are
put back in a fixed order, so the result is the same as running them one after another.

Timecodes are computed from the shot, line or frame the evidence came from. They are never taken from model text.

## Architecture

The same three diagrams are on the site under "How it works". Their sources are in `docs/diagrams/`;
`scripts/render_diagrams.sh` renders them for the site.

### 1. Pipeline data flow

Every stage reads and writes one shared `ReviewContext`. A stage starts as soon as the stages it reads from are done,
so stages that do not need each other run side by side; their candidates are put back in the order shown, so the
result does not depend on which finished first. A proposing stage only adds
candidates; nothing becomes an issue before it has passed the verifier and, for editorial notes, the filter. Stage
names are the function names in `app/stages/`; model and reasoning level are the tested ones.

```mermaid
flowchart TB
  SRC(["Uploaded video<br/>at most 150 MB and 300 s"])

  subgraph INGEST["ingest: ffmpeg, no model"]
    direction LR
    PROXY["make_proxy<br/>H.264, CRF 20, constant frame rate"]
    SHOTS["detect_shots<br/>scene score above 0.2, shots of 0.25 s or more"]
    WAV["extract_audio<br/>audio.wav"]
    PROXY --> SHOTS
    PROXY --> WAV
  end

  subgraph LOCAL["measured locally, no model: speech and keyframes start together"]
    direction LR
    SPEECH["speech<br/>faster-whisper small, int8<br/>words with time and confidence,<br/>grouped into lines"]
    AUDIO["audio<br/>loudness every 0.1 s in LUFS:<br/>volume jump of 6 LU or more, silence of 0.8 s or more,<br/>speech rate, unclear words, abrupt cut"]
    KEYS["keyframes<br/>first, middle and last frame of every shot,<br/>full size and 540 px wide"]
    SPEECH --> AUDIO
  end

  subgraph DESCRIBE["describe"]
    direction LR
    MAP["episode_map<br/>Gemini 4 Carbon, medium<br/>whole video at 2 fps and the shot table<br/>returns cast, scenes, beats, up to 4 story notes"]
    SHEETS["factsheets<br/>Gemini 4 Hydrogen, low<br/>one call per shot: clip at 4 fps and keyframes<br/>returns scale, place, action,<br/>each character's look, on-screen text"]
    MAP --> SHEETS
  end

  subgraph PROPOSE["propose: every result is a candidate, not yet an issue. A stage starts as soon as the stages it reads from are done, so these run side by side"]
    direction LR
    CRITIC["scene_critic<br/>Gemini 4 Carbon, medium, one pass<br/>per scene: clip at 4 fps, lines, fact sheets<br/>kinds: clarity, line_vs_picture, logic,<br/>emotion, voice, transition, framing<br/>starts after: factsheets"]
    VIEWER["first_viewer<br/>Gemini 4 Hydrogen, low<br/>per scene: the episode from 0:00<br/>to the end of that scene at 1 fps<br/>starts after: episode_map, alongside factsheets"]
    CONS["consistency<br/>Gemini 4 Hydrogen, medium<br/>per character: middle frames of up to<br/>16 appearances and the fact-sheet log;<br/>per scene: up to 8 frames<br/>starts after: factsheets"]
    DEFECTS["defects<br/>Gemini 4 Hydrogen, low<br/>per shot: clip at 8 fps<br/>up to 2 findings with a box<br/>starts after: ingest, alongside everything else"]
    LIPSYNC["lipsync<br/>Gemini 4 Hydrogen, low<br/>lines of 1.2 s or more with a visible face<br/>in a close or medium shot: clip at 12 fps<br/>starts after: factsheets"]
    RULES["editing_rules, code<br/>wide_runs, too_short under 0.7 s, too_long,<br/>faceless_runs, title_without_face, nothing_new<br/>starts after: factsheets"]
  end

  CAND[("ctx.candidates<br/>id, lane, category, shot, claim,<br/>time or line or box, verify_on, source<br/>kept in registry order, whichever stage finished first")]
  ROUTE{"verify_on"}

  subgraph VERIFY["verify: a different model looks at the evidence"]
    direction LR
    VF["verify_frames<br/>Claude Opus 5.5, medium<br/>3 frames within 0.25 s and a crop of the box,<br/>8-frame burst for glitches,<br/>6 frames across a spoken line, or the<br/>middle frames of the two shots compared"]
    VC["verify_clip<br/>Gemini 4 Neon, medium<br/>the shot, or the line with 1 s either side,<br/>at 12 fps with sound"]
  end

  VERDICT{"verdict is<br/>confirmed?"}
  JUDGE{"source is critic,<br/>viewer or story?"}
  VOTE{"editor filter<br/>Claude Haiku 5.5, low<br/>3 votes: at least 2 keep?"}
  DROP(["dropped"])

  subgraph FINISH["finalize"]
    direction TB
    DEDUPE["dedupe<br/>one editorial note per shot and category, judgement beats rule;<br/>one note per outfit change; one fault told by two checks<br/>on one shot in the same words is one note"]
    FOLD["fold repeats<br/>the same check writing the same sentence, apart from its numbers,<br/>is one note; its later places become also_at, up to 8"]
    LIMIT["rank and limit<br/>judgement before rules, critical first, then shot order;<br/>4 per kind, 2 per rule; judgement notes capped at<br/>max(8, min(40, shots / 2)), rule notes outside the cap;<br/>defect and look notes unlimited, other checks 3 each"]
    WORD["wording<br/>Claude Haiku 5.5, low<br/>one sentence of at most 25 words"]
    TIME["timecode_for and severity_for, code<br/>verifier's best frame, else the candidate's time,<br/>else line start + 1 s, else shot start + up to 2 s;<br/>always inside the shot"]
    DEDUPE --> FOLD --> LIMIT --> WORD --> TIME
  end

  OUT(["Issue<br/>timecode, also_at, category, description,<br/>severity, shot, evidence frames"])

  SRC --> INGEST
  INGEST -- "proxy.mp4, shots, audio.wav" --> LOCAL
  LOCAL -- "lines, frames" --> DESCRIBE
  DESCRIBE -- "cast, scenes, fact sheets" --> PROPOSE
  AUDIO -- "audio candidates" --> CAND
  MAP -- "story notes" --> CAND
  SHEETS -- "garbled on-screen text" --> CAND
  PROPOSE --> CAND
  CAND --> ROUTE
  ROUTE -- "frames, burst" --> VF
  ROUTE -- "clip" --> VC
  ROUTE -- "none: measured or structural" --> JUDGE
  VF --> VERDICT
  VC --> VERDICT
  VERDICT -- "no: rejected, cannot_tell, intentional" --> DROP
  VERDICT -- "yes" --> JUDGE
  JUDGE -- "yes" --> VOTE
  JUDGE -- "no" --> DEDUPE
  VOTE -- "yes" --> DEDUPE
  VOTE -- "no" --> DROP
  TIME --> OUT
```

### 2. One model call

All stages reach a model through the same interface, `llm.ask` (`app/llm/`). It handles the answer cache, the choice
of provider, retries, the fall-back and the cost ledger, so no stage contains provider code.

```mermaid
flowchart TB
  ASK["llm.ask(model, prompt, schema, stage, effort, images, video, audio)<br/>the one interface every stage uses"]
  KEY["cache key = SHA-256 of backend, model, prompt, schema name,<br/>effort and the digests of every image, clip and audio file"]
  HIT{"answer on disk?"}
  ROUTER{"Gemini model and<br/>a Gemini key given?"}
  GOOGLE["GoogleLLM<br/>video uploaded once per review (Files API);<br/>a clip is a start and end offset plus fps, cut on the server;<br/>high media resolution; response_schema;<br/>thinking_level = effort; Standard price tier asked for by name;<br/>12 calls at a time"]
  OPENR["OpenRouterLLM<br/>clip cut with ffmpeg and sent as base64;<br/>strict json_schema; reasoning.effort = effort;<br/>data_collection = deny; 8 calls at a time"]
  GERR{"HTTP result"}
  FALL{"retryable?"}
  PARSE{"output matches<br/>the schema?"}
  LEDGER["ledger.add(stage, model, tokens, cost, seconds, price tier reported)<br/>cache.put(key, answer)"]
  HOLD["hold every call to that provider<br/>4, 8, 16, then 32 s, and ask again"]
  NOTIER["ask again without the tier,<br/>for the rest of the review"]
  DONE(["typed result returned to the stage"])
  FAIL(["LLMError: the stage skips that one call<br/>and the review continues"])

  ASK --> KEY --> HIT
  HIT -- "yes" --> DONE
  HIT -- "no" --> ROUTER
  ROUTER -- "yes" --> GOOGLE
  ROUTER -- "no: Claude, or no Gemini key" --> OPENR
  GOOGLE --> GERR
  OPENR --> GERR
  GERR -- "200" --> PARSE
  GERR -- "429: too many requests, up to 4 times per call" --> HOLD
  HOLD --> GERR
  GERR -- "400 that names the price tier, Google only" --> NOTIER
  NOTIER --> GERR
  GERR -- "408, 5xx, or a fifth 429: up to 3 tries with backoff" --> FALL
  GERR -- "402, 403 on Google: billing or quota" --> FALL
  GERR -- "other 4xx" --> FAIL
  FALL -- "yes, from Google: once through OpenRouter" --> OPENR
  FALL -- "no" --> FAIL
  PARSE -- "yes" --> LEDGER --> DONE
  PARSE -- "no: ask once more, then give up" --> FAIL
```

### 3. Request sequence on Cloudflare

A Worker in front of one container (`worker/src/index.ts`, `worker/src/runner.ts`, `app/jobs.py`). The video goes
straight from the browser to R2; the keys travel in memory from the Worker through the Durable Object to the
container and are never written to storage or logs.

```mermaid
sequenceDiagram
  autonumber
  participant B as Browser
  participant W as Cloudflare Worker
  participant S as R2 bucket
  participant D as Durable Object
  participant C as Container (Python pipeline)
  participant M as Gemini API and OpenRouter

  B->>W: POST /api/login (user name, password)
  W-->>B: Set-Cookie er_session (HMAC-SHA256, 7 days, HttpOnly)
  B->>W: POST /api/uploads
  W-->>B: id and a presigned PUT address (valid 1 hour)
  B->>S: PUT uploads/{id}/source (the video, straight to storage)
  B->>W: POST /api/reviews (id, the visitor's keys if any, cap agreed or not)
  W->>M: are these keys valid? (free calls)
  Note over W: on the site's keys, at most 100 MB and one of the<br/>3 places in limits/reviews.json, refused when all are held
  W->>S: write jobs/{id}/job.json (queued)
  W->>D: POST /jobs (id and keys, in memory only,<br/>and on the site's keys at most 100 s, cut or refuse)
  D->>C: start the container, wait for GET /health
  D->>C: POST /jobs
  C->>S: read uploads/{id}/source
  loop every stage of the pipeline
    C->>M: model calls with the visitor's keys, or the site's
    C->>S: job.json (stage, progress, heartbeat every 15 s)
    B->>W: GET /api/reviews/{id} (every 2 s)
    W->>S: read job.json
    W-->>B: status, or failed if the heartbeat is older than 180 s
  end
  Note over D,C: the Durable Object checks /health every 60 s<br/>so the container is not stopped while a review runs
  C->>S: proxy.mp4, evidence/*.jpg, job.json (done, with the review)
  B->>W: GET /api/reviews/{id}/video (Range) and /evidence/*.jpg
  W->>S: read the objects
  W-->>B: video, frames and the list of issues
```

### Design rules

- **No step checks its own work.** The model that proposes an issue never confirms it. Visual claims found by Gemini
  are checked by Claude, a different model family.
- **Timecodes are computed.** `timecode_for` takes the time from the frame, line or shot the evidence came from,
  never from model text.
- **Unconfirmed means dropped.** Only the verdict `confirmed` passes; `rejected`, `cannot_tell` and `intentional` are
  dropped, and so is a note with fewer than 2 of 3 filter votes.
- **One failed step never fails the review.** Each stage runs in its own `try`; a failure becomes a warning and the
  result is marked as a partial review.

## Models: who does what

Every model has one job. A model that proposes an issue never confirms it.

| Stage | Model | Reasoning | What it gets | What it focuses on |
|---|---|---|---|---|
| Episode map | Gemini 4 Carbon | medium | the whole video | who the characters are, where scenes start and end |
| Fact sheets | Gemini 4 Hydrogen | low | each shot at 4 fps | a plain description per shot: who, hair, clothes, props, on-screen text |
| Scene critic | Gemini 4 Carbon | medium | each scene's video, its lines and fact sheets | story logic, clarity, framing, line versus picture, voice, acting, transitions |
| First-time viewer | Gemini 4 Hydrogen | low | the episode so far, 1 fps | what a new viewer cannot follow: who is this, where are we, what was mentioned but never shown |
| Character and set comparison | Gemini 4 Hydrogen | medium | one frame per appearance plus the fact-sheet log | hair, glasses, clothes, lighting, location or props that change between shots |
| Visual defects | Gemini 4 Hydrogen | low | each shot at 8 fps | distorted hands and faces, glitches, morphing objects, garbled text |
| Lip-sync | Gemini 4 Hydrogen | low | each spoken line's clip | mouth movement that does not fit the words |
| Frame verifier | Claude Opus 5.5 | medium | the claim and its frames | is the visual claim really visible? confirm, reject or cannot tell |
| Clip verifier | Gemini 4 Neon | medium | the claim and its clip with sound | is the audio or delivery claim really audible? |
| Editor filter (3 votes) | Claude Haiku 5.5 | low | the note as text | would a short-form editor write this note? |
| Wording | Claude Haiku 5.5 | low | the note as text | one plain sentence of at most 25 words |
| Speech, loudness, cuts | faster-whisper, ffmpeg, code | – | audio and video | transcript, volume jumps, silences, speech rate, shot boundaries |

Why these choices:

- **Carbon for the two judgement stages.** The episode map and the scene critic need the strongest video model;
  swapping in Hydrogen lost notes (see the experiments below).
- **Hydrogen for the high-volume stages.** Fact sheets and defect checks run once per shot, so cost matters most
  there and the task is description, not judgement.
- **Claude as frame verifier.** A different model family from the proposer, so it does not share the proposer's
  blind spots.
- **Low reasoning for seeing, medium for comparing and judging.** High reasoning was tested and rejected, so these
  levels are the defaults, and the site runs every review with them. Because high reasoning ran out of output
  allowance in the test, a call at high now gets a larger allowance (32,768 tokens on Gemini instead of 16,000);
  that change has not been run against a model.

## Experiments

Three reference episodes, one run per row. "Found" is how many of the strategists' notes the system matched: strict
(same problem) to lenient (same moment and same concern). A single run is an indication, not a stable rate.

**Cost note.** Costs are what was billed, not list price. The Google project used for these runs was charged about
1.8 times the standard Gemini price, which matches Google's "Priority" tier (for example $7.20 / $36 per million
tokens for Carbon against $4 / $20 standard). Episode C was checked against the bill; the Google share of the other
rows is scaled by the same factor. At the standard tier the set-up of the last full runs would cost about $5.40 (A), $7.75 (B) and
$7.40 (C); at the Flex tier, about half of that again for the Gemini share. The code now asks for the Standard tier
by name on every Gemini call, records the tier Google reports for each call and shows it with the review. One review
has been run since that change (episode A, through the live site): Google reported Standard for all 140 Gemini
calls, the logged cost at Standard prices was $4.46, and the bill showed about $4.85, where 1.8 times the Google
share would have given about $7.20.

**Episode A (87 s, 38 reference notes)**

| Set-up | Found (strict–lenient) | Issues written | Cost | Time |
|---|---|---|---|---|
| Single prompt to a vision model (baseline) | 0–0 | – | $0.06 | – |
| Models above, Gemini called directly, first ranking | 12–15 | – | about $8.20 | 701 s |
| Same models, everything through OpenRouter | 10–10 | – | $6.35 | 1,258 s |
| Hydrogen replaces Carbon for episode map and scene critic | 7–9 | – | about $6.50 | 504 s |
| Models above, ranking that puts judgement notes before rule notes | 9–14 | 32 | as row 2 | as row 2 |
| Scene critic and comparison on high reasoning, Claude Fable 5.2 as frame verifier | 9–14 | 33 | about $26.80 | 1,542 s |
| Scene critic back on medium, comparison on high, Fable 5.2 as frame verifier | 9–15 | 36 | about $10.70 (estimated) | not measured |
| Models above, plus a limit per kind of note | 9–14 | 32 | about $8.20 | about 700 s |
| Last full run: verifier told about scenes and costume changes; repeated notes merged | 9–14 | 31 | about $8.20 | about 700 s |
| **Current: one scene-critic pass, rule notes outside the cap, repeated remarks folded (re-selected, see below)** | **12–18** | **35** | **not run** | **not run** |
| **The same set-up, run for real through the live site (12 December)** | **10–12** | **33** | **$4.46 logged at Standard prices, about $4.85 billed** | **390 s** |

The live run is a new run, so its models proposed a different set of notes than the saved run the row above is
selected from; one run each, the difference between 10–12 and 12–18 is inside what a single run varies by. A folded
note is scored at its first timecode only. Counting the other timecodes it lists, the live run finds 13–16 and the
re-selected one 13–19.

**Episode B (166 s, 14 reference notes)**

| Set-up | Found (strict–lenient) | Issues written | Cost | Time |
|---|---|---|---|---|
| Single prompt to a vision model (baseline) | 0–2 | – | $0.09 | – |
| Models above, Gemini called directly, first ranking | 0–1 | 53 | about $13.10 | 952 s |
| Hydrogen replaces Carbon for episode map and scene critic | 0–0 | 54 | about $6.70 | 682 s |
| Models above, ranking that puts judgement notes before rule notes | 1–4 | 52 | as row 2 | as row 2 |
| Last full run: models above, plus a limit per kind of note (not re-run with the scene change) | 1–4 | 45 | about $13.10 | about 950 s |
| **Current: one scene-critic pass, rule notes outside the cap, repeated remarks folded (re-selected, see below)** | **1–4** | **37** | **not run** | **not run** |

**Episode C (156 s, 16 reference notes, a series the system had not seen before)**

| Set-up | Found (strict–lenient) | Issues written | Cost | Time |
|---|---|---|---|---|
| Models above, plus a limit per kind of note | 2–5 | 44 | about $12.30 | 789 s |
| Last full run: verifier told about scenes and costume changes; repeated notes merged | 2–5 | 36 | about $12.30 | 789 s |
| **Current: one scene-critic pass, rule notes outside the cap, repeated remarks folded (re-selected, see below)** | **3–6** | **31** | **not run** | **not run** |

**How the "Current" rows were measured.** No review was run for them. `eval/reselect.py` takes the saved
candidates and verdicts of the last full run, keeps the scene-critic notes of the first pass only, and decides
again which notes are shown with the current rules, answering every model question from that run's saved answers.
A question that was never asked is not asked, with one exception: six notes (two on B, four on C) that the last
full runs did not show had no one-sentence wording, so the wording model was asked for those six afterwards
(`--word`; six text-only calls, $0.00035 in total by the logged price). A pair the judge never saw counted as
not matched at first (42 judge answers, all for four of those six notes: 12 on B and 30 on C). Those pairs were
judged afterwards (`--judge`, $0.002 by the logged price): B stays at 1–4 and C goes from 2–5 to 3–6. Replaying the whole pipeline the same way through the new scheduler, with the old rules
switched on, reproduces the last full runs of A and C note for note.

| All three episodes | Notes written | Found, strict | Found, lenient |
|---|---|---|---|
| Last full runs | 112 | 12 | 23 |
| One scene-critic pass, rule notes outside the cap | 110 | 16 | 28 |
| The same, with repeated remarks folded (current) | 103 | 16 | 28 |

Folding puts 29 further timecodes on those 103 notes. It costs one match, a second "shot too short" note on
episode A: its place is still there, as a timecode on the first such note, but only a note's first timecode is
scored. The current row has every pair judged, which added one match on episode C; the row above it was computed
before that.

What the experiments showed:

- **Calling Gemini directly finds more.** Through OpenRouter there is no control over video frame rate or
  resolution, so the same models found fewer notes and took almost twice as long. It was cheaper as billed ($6.35
  against about $8.20), but only because of the Google tier described in the cost note.
- **The scene critic needs the stronger model.** Hydrogen in place of Carbon saved about 20–50% of the cost and lost
  4–5 notes per episode.
- **High reasoning on the scene critic failed.** The model used its whole output allowance thinking; 16 of 22 calls
  returned nothing and the stage cost about $23 instead of about $3.
- **A stronger frame verifier and high reasoning on the comparison changed little.** One more lenient match on
  episode A, four more issues written, and a higher cost; not enough to keep.
- **Costume changes were the largest source of false flags.** On episode C, 15 character and defect notes were
  checked by hand against the frames: 4 were real, 6 were deliberate costume changes (characters dressing for a
  gala), 4 could not be confirmed and 1 was partly right. Telling the verifier which scene each shot belongs to, and
  that a whole new outfit in a new place is intentional, removed all 6 and kept the same matches.
- **Ranking matters as much as models.** Putting judgement notes ahead of rule notes raised episode B from 0–1 to
  1–4 found, but lowered the strict count on episode A from 12 to 9. Two episodes are too few to settle this.
- **The second scene-critic pass paid for nothing.** Its notes took places from first-pass notes that matched
  more often: with one pass, A goes from 9–14 to 10–15 and B and C keep their matches, with 8 fewer notes in all.
  From the saved call logs, the second pass and the checks it caused were 12–15% of a review's cost.
- **The cap was cutting the rule notes that matched.** Rule notes rank last, so on a dense episode the cap removed
  them all. They are already limited to two per rule, so the cap now bounds the judgement notes only: A goes from
  9–14 to 12–18 (13–19 together with the single pass).
- **Repeated remarks are one note.** The same check writing the same sentence about several shots ("this shot adds
  nothing new", up to 12 times in one episode, of which two were shown) is now one note with a timecode for each
  place. The site lists it at every one of those timecodes, marked as a repeated note and naming the other
  places.
- **Measuring tools added nothing.** Three checks that measure instead of asking a model were built behind
  switches on a separate branch: a face comparison (is this the same person as in the other shots), a
  mouth-movement measure (lip-sync) and a voice-emotion model (delivery). On the saved runs of the three episodes
  they proposed four notes in all, and the listening verifier confirmed none ($0.26 for the four checks). The face
  comparison found no changed face, and it scored the one shot a strategist called "a different character" as an
  ordinary shot of her. The method, the numbers and how to run it again are in
  [docs/measured-checks.md](docs/measured-checks.md).
- **Which notes a limit keeps is not where the misses come from.** A kind of note is limited to four, and the four
  kept are the earliest in the episode. On episode C that drops confirmed notes from the second half, where 11 of
  the 16 reference notes are. Taking the kept notes from the whole length of the episode instead (`SPREAD_NOTES`)
  was replayed on five saved runs, three with `principles` and two with `strategist`: C gains one and two strict
  matches, A loses three in both runs, B loses one lenient match; 26 strict matches in all against 29. It stays
  off. With every limit lifted the three `principles` runs show 43, 53 and 45 notes and find 13–19, 1–4 and 4–7:
  one more match per episode at most, for 8 to 16 more notes. The reference notes that are missed were either
  never proposed by any check or rejected by the verifier or the filter (which of the two has not been measured),
  so the limits are not the place to gain them.
- **Speed, measured once.** Running stages side by side and allowing 12 Gemini and 8 OpenRouter calls at a time
  (6 and 4 before) changes no answer, which the replay confirms. The one live run since then took 390 seconds for
  episode A against about 700 before; that run also made one scene-critic pass instead of two, so the share of
  each change is not known.
  A provider that answers "too many requests" holds all calls to it for 4 to 32 seconds instead of failing.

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
| `GOOGLE_CONCURRENCY`, `OPENROUTER_CONCURRENCY` | a number; default 12 and 8 | model calls each provider gets at one time. Lower them for a key with a small rate limit; as Worker variables they reach the container too |

With the current set-up, one review of the 87-second episode took 6 min 30 s and cost $4.46 at Standard prices
(about $4.85 on the bill). The earlier full runs cost about $8.20 and 12 minutes for that episode and about $12.30
and 13 minutes for a 156-second one, at a higher price tier (see the cost note under Experiments).

## Tests

```bash
uv run pytest            # 143 tests, no network or model calls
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
npx wrangler secret put R2_ACCOUNT_ID        # also R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY
npx wrangler secret put OPENROUTER_API_KEY   # optional, with GEMINI_API_KEY: the site's own keys, for the free reviews
npx wrangler secret put AUTH_USER            # sign-in for the site; also AUTH_PASSWORD
openssl rand -hex 32 | npx wrangler secret put SESSION_SECRET   # signs the sessions. Without all three, nobody gets in
npx wrangler deploy                          # needs Docker running to build the container image
```

**Sign-in.** The form at `/login` is the only place a password is checked; no route accepts a password any other
way. Signing in sets a cookie that lasts 7 days. It is signed with `SESSION_SECRET` joined with the user name and
password, so a guessed password cannot be tried out by forging a cookie, and changing the password signs everybody
out. "Sign out" clears the cookie and returns to `/login`; pages are sent with `no-store`, so "Back" does not bring
the signed-in page up again.

**Three wrong sign-ins block the address.** Every try is counted for the network address it comes from (an IPv6
address counts as its /64 range), whatever user name it names. The third wrong try in a row blocks the address for
`LOGIN_BLOCK_HOURS` (24; `"0"` means until lifted by hand), and while it is blocked even the right password is
refused. A right sign-in before that forgets the wrong tries. The count is kept in a Durable Object per address
(`worker/src/guard.ts`), which handles its calls one at a time, so tries sent together cannot get past the limit,
and nothing in the browser can reset it. To lift every block, change `LOGIN_BLOCKS_VERSION` in
`worker/wrangler.jsonc` and deploy. Somebody with many addresses (a botnet, a VPN with a large pool) still gets
three tries from each; against that the protection is the length of the password, not the block.

The "Tested episodes" view reads `examples/` in the bucket. It is filled from local scoring output with
`uv run python scripts/build_examples.py <manifest.json> --bucket microdrama-reviewer`; with nothing there, the view
does not appear. The manifest can put the episodes in titled sections (the script's header says how).

Change the `routes` entry in `worker/wrangler.jsonc` to your own domain.

## Scoring a change

`eval/run.py` runs the pipeline on episodes that have reference notes and reports how many notes were found and how
many issues matched one. The reference episodes and notes are not part of this repository.

```bash
uv run python -m eval.run --arm my-change --backend google --defect-strategy native --lipsync-strategy native
uv run python -m eval.run --arm baseline --baseline      # one prompt to a vision model, for comparison
```

Model answers are cached on disk, so re-scoring an unchanged stage costs nothing.

### Two descriptions of the reviewer

The scene critic and the note filter are given a description of the reviewer. There are two, chosen by the
`REVIEWER_PROFILE` setting:

- `principles` (the default): 14 points, in `app/prompts/principles.md`. Every result in this README was measured
  with it. The git tag `method-1` is the whole method as it was measured.
- `strategist`: `app/prompts/strategist.md`, written from all the notes the strategists left on the example
  episodes. It describes how they watch (as a first-time viewer who stops at every question), the eight questions
  they put to a shot and in which order, their taste, what they write most, what they never write, and where the
  reviewer should go further than they do. With it the scene critic also writes three more kinds of note (a shot
  with no purpose, pace, and what a person does on screen) and names a fix for a note when one change solves it;
  the fix goes into the note's sentence. It holds no sentence from a strategist and no detail of an episode.

`strategist` has been measured on two episodes, one run each. Episode A: 12–14 of 38 found with 35 notes, against
12–18 (re-selected from the saved run) and 10–12 (the live run) for `principles`. Episode C: 1–3 of 16 with 33
notes, against 3–6 with 31. No gain on either, so `principles` stays the default. Episode B has not been run with
it. It was written with all five example episodes in view, so a score on those episodes will flatter it;
an episode it has never seen is the fair test. For that reason its prompts hold no object, name or line from an
example episode, also not as an example.

```bash
REVIEWER_PROFILE=strategist uv run python -m eval.run --arm strategist --backend google --defect-strategy native --lipsync-strategy native
```

Only the first-time viewer, the scene critic and the steps after them ask new questions; the others answer from
the cache (episode A: $1.71 and episode C: $1.97 instead of a full review). To use
it on the site, set `REVIEWER_PROFILE` in `worker/wrangler.jsonc` and deploy. To go back, set it to `principles`.

`eval/reselect.py` goes one step further for changes to the last stage only: it decides again which notes of a saved
run are shown, from that run's saved answers and without calling a model. With `--word` it asks the wording model
for the shown notes that have no saved one-sentence wording, and for nothing else.

```bash
uv run python -m eval.reselect eval/out/<arm>/r0/<cut>          # writes result.current.json next to result.json
uv run python -m eval.reselect eval/out/<arm>/r0/<cut> --word   # also words the notes that were never worded
uv run python -m eval.reselect eval/out/<arm>/r0/<cut> --word --judge --out result.trial.json   # a trial of a rule
```

`--judge` asks the judge about the pairs it never saw (a newly shown note against the reference notes near it), so
a changed rule is scored instead of counted as not matched; `--out` keeps the trial out of `result.current.json`.
A run made with `REVIEWER_PROFILE=strategist` has to be replayed with the same setting.

## Known limits

The tool reviews one uploaded video on its own, and nothing else is given with it. These are the things a
strategist notes that it does not do, or does poorly. Open a point for the reason and for how it could be added.
The same list is on the site, under "How it works".

<details>
<summary><b>It does not know the earlier episodes of a series</b></summary>

**Why:** Only one video is uploaded, so shots are compared within that episode. A strategist also remembers how a character looked, spoke and behaved before and what the story has set up, and notes when an episode breaks that. By hand count, about 6 of the 143 example notes are of this kind.

**How it could be added:** A series memory. After each review, keep a sheet for every character (face, hair, outfit, voice, manner) and the story beats, stored per series. A new episode is then compared with those sheets. The upload would have to say which series and episode it is, or faces would be matched to the stored sheets. Two of the example episodes belong to one series, so this can be tested.

</details>

<details>
<summary><b>It does not use a series bible or reference pictures of the cast</b></summary>

**Why:** Nothing is provided with the upload. The tool names characters from captions and dialogue. It can flag a look that changes inside the episode, but not a look that differs from the intended design.

**How it could be added:** An optional upload of the bible and the cast pictures. Each face on screen is compared with its reference, and the tone and the rules of the world are given to the story checks.

</details>

<details>
<summary><b>It does not compare a cut with the previous cut</b></summary>

**Why:** Each upload is reviewed on its own. The tool cannot say which earlier notes are fixed, which are still open and what is new.

**How it could be added:** Keep the reviews of an episode, match the shots of two cuts by picture and dialogue, and carry every note forward as fixed, still there or moved. Only the changed shots would need a new review, which also makes a second cut cheaper and faster.

</details>

<details>
<summary><b>It does not rewrite the script</b></summary>

**Why:** It says when a line is unclear, refers to something that was not shown, or is spoken wrongly. It does not propose new dialogue, an added line or the removal of a voice-over. By hand count, about 12 of the 143 example notes do.

**How it could be added:** A writer step that is given the scene, the story beats and the tone of the series and proposes a replacement line, shown as a suggestion and kept apart from the issues.

</details>

<details>
<summary><b>Voice and acting are its weakest area</b></summary>

**Why:** Notes such as too flat, wrong word stressed, sounds like a machine or not loud enough are seldom found. Episode B's notes are mostly of this kind, and 1 to 4 of its 14 were found.

**How it could be added:** Measure the pitch, loudness, speed and pauses of every line in code and give them to the model with the sound. Compare each line with the other lines of the same speaker. Keep a voice print per character to catch a wrong voice.

</details>

<details>
<summary><b>It misses judgements of taste</b></summary>

**Why:** How an effect looks, a frame that is simply not good, acting and pace judged by feel. On episode A, 20 of the 38 notes were found by none of three runs, and most of them are of this kind.

**How it could be added:** A description of how the strategists watch and judge, written from their notes, is in the code as a second method (README, "Two descriptions of the reviewer"). Beyond that it needs more episodes with notes.

</details>

<details>
<summary><b>Not every note it writes is worth acting on</b></summary>

**Why:** It writes more notes than a strategist does. On the live run of episode A, 21 to 23 of its 33 notes matched no strategist note. They have not been checked by hand, so how many are real problems is not known.

**How it could be added:** Label the unmatched notes by hand as real or not, then tighten the filter for the kinds that are mostly not. It also needs an answer to how a real problem that the strategist did not note is scored.

</details>

<details>
<summary><b>It is measured on little data</b></summary>

**Why:** Three episodes, one run each, matched by an automatic judge. Two runs of the same episode differ: episode A gave 10 to 12 on one run and 12 to 18 on another. The lip-sync, glitch and distorted-hand checks are unmeasured, because no reference note covers them.

**How it could be added:** More episodes with notes, several runs of each, two strategists on the same cut to learn how far two people agree, and a small hand-labelled set for the unmeasured checks.

</details>

<details>
<summary><b>A review takes minutes and costs dollars</b></summary>

**Why:** The live run of an 87-second episode took 6 min 30 s and cost about $4.50. The site's own keys therefore pay for three reviews of videos up to 100 seconds and 100 MB; with a visitor's own keys an upload can be up to 150 MB and 5 minutes long.

**How it could be added:** Google's Flex tier (half the Standard price, slower), fewer fact-sheet calls, the cheaper mode that is already in the code, and reviewing only the shots that changed since the last cut.

</details>
