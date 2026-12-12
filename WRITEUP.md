# Episode Reviewer: approach and results

Live: https://review.theboringit.com · Code and set-up: [README.md](README.md)

## Approach

A single prompt to a vision model misses most issues because it has to watch, remember, compare and judge in one
pass, and it invents timecodes. I split the job into stages that each do one of those things.

- **Describe before judging.** The episode is cut into shots. One model maps the whole episode (cast, scenes) and
  another writes a fact sheet per shot. Later stages compare fact sheets and frames, not memories of a video.
- **Several narrow proposers.** A scene critic, a first-time-viewer pass, a cross-shot comparison of each
  character and set, a frame-level defect pass, a lip-sync pass, and plain code for audio levels and edit rules.
  Each looks for one family of issue.
- **The proposer never verifies itself.** Every visual claim goes to a different model (Claude Opus 5.5) with the
  frames; every audio or delivery claim goes to another (Gemini 4 Neon) with the clip. Unconfirmed claims are dropped.
  This is the main guard against false positives.
- **Timecodes come from evidence.** Each issue's time is computed from the shot, dialogue line or frame it was
  confirmed on, never from model text.
- **One note per remark.** The same sentence from the same check on several shots is one note that lists every
  timecode, so a list is not the same remark five times.
- **A measured harness.** Issues are matched to the strategists' notes by a judge model voting three times, then
  assigned one-to-one. I report a strict match (same problem) and a lenient one (same moment and same concern).

## Results

Three episodes, one run each, so these are indications and not stable rates.

| Episode | Reference notes | Single prompt (baseline) | This system, strict–lenient | Issues written | Median timecode error |
|---|---|---|---|---|---|
| A, 87 s | 38 | 0 found | 12–18 found (32–47%) | 35 | 1.3 s |
| B, 166 s | 14 | 0–2 found | 1–4 found (7–29%) | 37 | 1.6 s |
| C, 156 s | 16 | not run | 3–6 found (19–38%) | 31 | 0.9 s |

These are the notes the current rules select from the last full runs, computed from the saved model answers without
new model calls (README, "Experiments"). The last full runs themselves, with two scene-critic passes and the older
selection, found 9–14, 1–4 and 2–5 with 31, 45 and 36 issues. One new run of the current set-up on episode A, through
the live site, found 10–12 with 33 issues (13–16 when the extra timecodes of folded notes are counted).

Share of the system's issues that matched a reference note: 34–51% on A, 3–11% on B, 10–19% on C. Some unmatched issues are real
(for example garbled on-screen text and a coat that changes between shots) but were not in the reference notes, so
this understates precision by an amount I could not measure.

Cost and speed, as billed: about $8.90 and 12 minutes for the 87-second episode; about $12.30 and 13 minutes for the
156-second one. Close to 90% of that is Gemini video input. The Google project was charged about 1.8 times the
standard price, which matches Google's Priority tier; at the standard tier the same runs cost $5.47 and $7.36.
Since those runs the code asks for the Standard tier by name and shows the tier Google reports, the scene critic
watches each scene once instead of twice (12–15% of the cost in the saved call logs), and stages that do not need
each other run side by side. One review of episode A through the live site since then took 390 seconds instead of
about 700 and cost $4.46 at Standard prices (about $4.85 on the bill), with every Gemini call reported as Standard.

## What worked and what did not

- **Worked:** story and clarity notes ("a line mentions something never shown", "unclear who this is"), garbled
  text, clothing changes, timecodes.
- **Weak:** episode B's notes are mostly about voice and acting (too flat, too robotic, not loud enough). The system
  found few of these. It also writes more than twice as many notes as the strategist did on B.
- **Unmeasured:** lip-sync and glitch checks each produced one verified flag on episode C, but no reference note
  covers them. The distorted-hand check had no catch on the test episodes.
- **Out of reach with one uploaded video:** notes that compare with earlier episodes, the series bible or the
  previous cut, and notes that rewrite the script. Each is listed with how it could be added in the README
  ("Known limits") and on the site ("How it works").
- **Tried and rejected:**
  - Everything through one gateway (OpenRouter): 10 found on A against 12–15 with Gemini called directly, because the
    gateway gives no control over video frame rate or resolution.
  - A cheaper model for the scene critic: 4–5 fewer notes found per episode.
  - High reasoning on the scene critic: the model spent its whole output allowance thinking, most calls returned
    nothing, and the stage cost seven times more.
  - Measuring tools in place of asking a model: a face comparison, a mouth-movement measure and a voice-emotion
    model, each proposing notes for the verifier. On the three episodes they proposed four notes and the verifier
    confirmed none, so they are not in the live tool. Method and numbers: [docs/measured-checks.md](docs/measured-checks.md).

  - A reviewer described from all the strategists' notes (eight questions for every shot, a fix in each note):
    12–14 on A and 1–3 on C, no gain. Taking the limited notes from the whole episode, or lifting the limits: no
    gain either, so the misses happen before the notes are selected (README, "Where it stands").

## What I would do next

1. Test on more episodes; three is too few to tune on.
2. Improve voice and delivery review, which is where most missed notes on B are.
3. Run one paid review to confirm the price tier and time the side-by-side stages; then try the Flex tier (half
   the Standard price, slower), fewer fact-sheet calls, and a cheaper mode already present in the code.
4. Ask how a real issue that the strategist did not note is scored, and set the note limits accordingly.
