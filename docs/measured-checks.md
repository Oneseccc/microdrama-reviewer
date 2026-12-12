# Measured checks: face, mouth and voice (tried, not adopted)

Tested on 12 December 2026. **Result: none of the three checks added a note to a review, so none is in the live
tool.** The code is kept, with a switch for each check, so the test can be repeated on new episodes.

- Code: a separate branch, `lab/measuring-tools` (working folder `Hackhaton-Fox-lab`, next to this one), which is
  not pushed to this repository at the time of writing. It starts from commit `a8229f3`, so it is behind the live
  branch and has to be brought up to date before it is used again.
- Live site: unchanged. With all three switches off, the pipeline of that branch is the same as before.

## The idea

Most checks of the reviewer ask a model. A measuring tool is a small program that runs on the processor, costs
nothing per call, and gives a number instead of an opinion. The plan was to let three of them propose notes, with
the existing verifier still deciding which notes are shown.

| Check | What it measures | Model | Licence | Size |
|---|---|---|---|---|
| Face | Whether a named character's face in one shot is the same person as in the other shots | OpenCV YuNet (finds faces) and SFace (compares them) | MIT, Apache 2.0 | 39 MB |
| Mouth | How much the mouth moves while a line is heard, and while nothing is heard | YuNet again, plus plain picture arithmetic | MIT | none extra |
| Voice | The energy and the pleasantness of the voice in each spoken line | audEERING wav2vec2 emotion model | CC BY-NC-SA 4.0: non-commercial use only | 660 MB |

None of them needs PyTorch or a graphics card. They run with `opencv-python-headless` and with `onnxruntime`,
which the speech step already installs.

Two other tools were named and not built: SyncNet (a lip-sync model, too slow without a graphics card) and DINOv2
(similarity of clothes and props; strategists rarely note what it measures). emotion2vec+ was the first choice for
the voice check, but it needs PyTorch and has no official ONNX file.

## How each check decides

All three follow the same pattern as the other stages: measure, propose a `Candidate`, and let the verifier confirm
or reject it. Each waits only for the stages it reads from, so it runs beside the model stages and adds no waiting
time to a review.

**Face** (`app/face_check.py`, switch `FACE_CHECK=1`)

1. Take the shots whose fact sheet names exactly one character with a visible face.
2. Read the face on the three keyframes of the shot. Skip the shot if a frame shows two faces or the faces disagree.
3. For each character with four or more such shots, find the "usual" face: the one closest to all the others.
4. Propose a note for a shot whose face scores below 0.20 against the usual face. The same person normally scores
   above 0.36, and a different person about 0.1.
5. Skip a face that matches another character's usual face. That is a naming mistake of the fact sheet, not a
   changed face.

**Mouth** (`app/mouth_check.py`, switch `MOUTH_CHECK=1`)

1. Take close and medium shots that show one person with a visible face, and read 10 frames per second.
2. Cut a small picture of the mouth from each frame, turned and scaled by the corners of the mouth. "Movement" is
   how much that picture changes from one frame to the next.
3. Learn from the episode itself what a resting mouth and a speaking mouth measure.
4. Propose a note when the mouth stays as still as a resting mouth through a line of 1.2 seconds or more, or moves
   like a speaking mouth through 1.5 seconds with no line.

**Voice** (`app/voice_check.py`, switch `VOICE_CHECK=1`)

1. Score every line of one second or more for energy ("arousal") and pleasantness ("valence"), each about 0 to 1.
2. Read the emotion the fact sheet gives for the shot of that line.
3. Propose "too light" when pleasantness is 0.55 or more and the fact sheet names a dark emotion (grief, fear,
   distress and similar words).
4. Propose "flat" when energy is 0.20 or less, at least 0.10 under the episode's usual energy, and the fact sheet
   names an intense emotion.
5. At most two notes per episode.

## How it was tested

The test used the three episodes that already have saved runs, so no review had to be paid for again.

1. **Free step.** Each check ran on the saved frames, sound and fact sheets of a run, exactly as it would inside a
   review. This shows what it measures, what it would propose and how long it takes.
2. **Paid step.** Only the proposed notes were sent to the review's own listening verifier (Gemini 4 Neon with the
   clip). A note counts only when the verdict is "confirmed".
3. **Against the strategists' notes.** The measures were compared by hand with the notes about faces and voices in
   the examples.

The whole paid step cost $0.26 (four verifier calls at the Standard price).

## Results

| Episode | Face | Mouth | Voice | Notes proposed | Notes confirmed |
|---|---|---|---|---|---|
| A (87 s) | 1.1 s | 1.6 s | 4.9 s | 0 | 0 |
| B (166 s) | 4.0 s | 14.3 s | 6.5 s | 2 | 0 |
| C (156 s) | 2.4 s | 4.7 s | 2.9 s | 2 | 0 |

Times are on a desktop PC, with the models already loaded. With the checks on, a review shows the same notes as
with them off, and pays 4 to 8 cents more for each proposed note.

The four proposed notes and what the verifier said:

| Proposed note | Verdict | Reason |
|---|---|---|
| B at 1:33, mouth still during a line | rejected | The line is a voice-over and her hand covers her mouth |
| B at 1:33, voice too light for "strong grief and distress" | rejected | The delivery is quiet and sombre and fits the scene |
| C at 2:02, mouth moving with no line | rejected | He is drinking from a glass |
| C at 0:27, flat voice in "strong fear and shock" | intentional | The restrained delivery suits the male character; the fear is the woman's |

### Face: it finds no changed face, and the bar cannot be moved to fit the strategist

- It proposed nothing on any episode. Every named character kept a face that scored 0.42 or more against the usual
  face.
- The one strategist note about identity (the character reads as someone else, C at 1:35) is not found.
  Her face in those shots scores 0.48 to 0.55, and her median over the whole episode is 0.56, so to the face model
  these are ordinary shots of her. The note is probably about her whole look, not the shape of her face.
- It also cannot remove false notes. The three final lists hold 18 character-look notes and none matched a
  strategist note. In the 10 of them where both shots show a face, the tool also sees the same person (lowest
  score 0.31).

What each bar would flag, over about 310 faces of the main characters in the three episodes:

| Bar | Faces flagged | Finds the strategist's case |
|---|---|---|
| 0.20 (used) | 0 | no |
| 0.36 | 8 | no |
| 0.45 | 32 | no |
| 0.55 | 92 | 3 of its 4 faces |

A bar high enough to find the one real case flags almost a third of all faces.

### Mouth: the measure is weak

- Movement in spoken moments against silent moments separates at 0.65, where 0.5 is no better than chance and 1.0
  is perfect (0.70 on B, 0.58 on A, 0.51 on C, where much of the speech is voice-over).
- A hand, a glass or anything else in front of the mouth looks like movement. A voice-over looks like a still mouth.
- No strategist note in the examples is about lip-sync, so there was nothing to find.

### Voice: the measure does not follow the strategists' notes

- A note that the voice is too cheerful for the moment (B at 1:16): the line measures as average. The next line of the same voice-over has
  the highest pleasantness of the episode and was proposed, but the verifier rejected it.
- A note that the voice sounds like a machine (B at 2:10): average energy and pleasantness.
- A note questioning the intonation of a line (A at 0:52): average.
- A note that a moment shows no emotion (A at 1:14): the transcript has no line there, so nothing was measured.
- A flat voice can be the character. The series bible of C describes its male lead as someone who says alarming
  things in a flat tone.

## Run it again

In the `Hackhaton-Fox-lab` folder, on a run folder written by `eval/run.py`:

```
uv run python -m eval.measured_checks ../Hackhaton-Fox/eval/out/trimmed/r2/everyone-but-her-episode-12-v3
uv run python -m eval.measured_checks <run folder> --verify
```

The first line is free. `--verify` asks the verifier about the proposed notes only (about 6 cents each) and needs
the Gemini key in `.env`. Both write `measured_checks.json` into the run folder. The verdicts of this test are
kept in `eval/out/measured-checks/verdicts.json`.

The models are expected in `models/` (not committed):

| File | From | SHA-256 |
|---|---|---|
| `models/faces/face_detection_yunet_2023mar.onnx` | `github.com/opencv/opencv_zoo`, `models/face_detection_yunet/` | `8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4` |
| `models/faces/face_recognition_sface_2021dec.onnx` | `github.com/opencv/opencv_zoo`, `models/face_recognition_sface/` | `0ba9fbfa01b5270c96627c4ef784da859931e02f04419c829e83484087c34e79` |
| `models/voice/model.onnx` | Zenodo record 6221127, `w2v2-L-robust-12.6bc4a7fd-1.1.0.zip` | zip: `01813761eff4a74f9b809ca966224d26b3bd6064878bf4f6ade4918177b5e777` |

The voice model is downloaded and checked by the code when it is missing. The Dockerfile of the branch adds the
two face models to the image.

## Switch it on in a review

- **Locally or in the container:** set `FACE_CHECK=1`, `MOUTH_CHECK=1` or `VOICE_CHECK=1` in the environment. Each
  adds its stage before the verifier.
- **On Cloudflare, without touching the live site:** `worker/wrangler.jsonc` of the branch has a `lab` environment.
  `npx wrangler deploy --env lab` makes a second Worker, `microdrama-reviewer-lab`, in the same account and under
  the same plan, with its own container, sign-in guard and `workers.dev` address. It uses the same bucket but
  counts its reviews in its own record (`limits/lab-reviews.json`), so it never takes a review place of the real
  site. It needs its own secrets, each set with `--env lab`: `AUTH_USER`, `AUTH_PASSWORD`, `SESSION_SECRET`,
  `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`. This was checked with a dry run only; the lab Worker
  has never been deployed.

Tests of the branch: 153 Python tests and 30 Worker tests pass.

## If this is picked up again

- **More episodes first.** Three episodes hold one note about identity, two or three about the sound of a voice
  and none about lip-sync. That is too little to set a bar on.
- **A character who reads as someone else:** ask the model that compares frames whether the character still reads as
  the same person, whole look included. A face score does not measure that.
- **A voice that sounds like a machine:** measure how much the pitch and the loudness move inside a line, and compare each line with
  the other lines of the same speaker. The emotion model does not measure this.
- **A flat voice that is the character:** the check needs the series bible, or the speaker's other lines, before
  it can call a flat line a fault.
- **Mouth:** a model that gives the shape of the lips (for example a face-mesh model) would be needed, and a way
  to know who is speaking, before this is worth a verifier call.
