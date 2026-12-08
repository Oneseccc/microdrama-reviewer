from collections import Counter

import pytest

from app.llm.base import LLMError
from app.llm.fakes import FakeLLM
from app.schemas import Shot
from app.stages.finalize import Keep, Sentence, dedupe, editorial_cap, finalize_stage, severity_for, timecode_for
from app.stages.keyframes import keyframes_stage
from app.stages.verify import VerifyOut, evidence_images, verify_stage
from tests.helpers import cand, make_ctx, verdict


@pytest.fixture
async def ctx3(synthetic_video, tmp_path):
    ctx = make_ctx(synthetic_video, tmp_path, mode="best")
    await keyframes_stage(ctx, FakeLLM({}))
    return ctx


async def test_routing(ctx3):
    ctx3.candidates = [cand("r", verify_on="none"), cand("m", verify_on="clip"),
                       cand("v", verify_on="frames", time=0.5), cand("e", verify_on="frames")]
    llm = FakeLLM({"verify_clip": [VerifyOut(verdict="rejected", reason="", best_image=None)],
                   "verify_frames": [VerifyOut(verdict="confirmed", reason="", best_image=1), LLMError("refused")]})
    await verify_stage(ctx3, llm)
    assert {k: v.verdict for k, v in ctx3.verdicts.items()} == {
        "r": "confirmed", "m": "rejected", "v": "confirmed", "e": "cannot_tell"}
    assert len(llm.calls) == 3 and ctx3.verdicts["v"].frame_time is not None
    by_stage = {c["stage"]: c["model"] for c in llm.calls}
    assert by_stage["verify_frames"].startswith("anthropic/") and by_stage["verify_clip"] == "google/gemini-4-neon"
    assert list((ctx3.job_dir / "evidence").glob("v_*.jpg"))


def test_cross_shot_evidence_labels(ctx3):
    assert [l for l, _, _ in evidence_images(ctx3, cand("x", shot=2, other_shot=0))] == ["earlier (S0)", "later (S2)"]


def test_burst_has_eight_frames(ctx3):
    assert len(evidence_images(ctx3, cand("b", shot=0, time=1.0, verify_on="burst"))) == 8


def test_timecode_rules():
    shots = [Shot(index=0, start=0, end=10), Shot(index=1, start=10, end=11)]
    assert timecode_for(cand("a", shot=0), verdict(), shots, []) == 2.0
    assert timecode_for(cand("b", shot=1), verdict(), shots, []) == 10.5
    assert timecode_for(cand("c", shot=1, time=99.0), verdict(), shots, []) == pytest.approx(10.95)
    assert timecode_for(cand("d", shot=0), verdict(frame_time=4.2), shots, []) == 4.2


def test_cap_bounds():
    assert (editorial_cap(1), editorial_cap(44), editorial_cap(300), editorial_cap(45, divisor=3)) == (8, 22, 40, 15)


def test_severity():
    assert severity_for(cand("a", source="viewer:unknown_who")) == "critical"
    assert severity_for(cand("b", source="rule:too_short")) == "minor"
    assert severity_for(cand("c", lane="consistency", category="Character consistency")) == "critical"
    assert severity_for(cand("d", severity_hint="minor", category="Character consistency")) == "minor"


def test_dedupe_same_shot_category():
    assert len(dedupe([cand("a", shot=3), cand("b", shot=3), cand("c", shot=3, category="Story")])) == 2


def test_dedupe_keeps_distinct_defects_and_merges_same_look():
    d = [cand("a", lane="defect", shot=3, category="Visual defects", source="defect:hand"),
         cand("b", lane="defect", shot=3, category="Visual defects", source="defect:face")]
    assert len(dedupe(d)) == 2
    looks = [cand("x", lane="consistency", shot=5, category="Character consistency", source="look:hair:Elias"),
             cand("y", lane="consistency", shot=9, category="Character consistency", source="look:hair:Elias")]
    assert [c.shot for c in dedupe(looks)] == [5]


class KeepAll(FakeLLM):
    async def ask(self, *, schema, **kw):
        self.calls.append(kw)
        if schema is Keep:
            return Keep(keep=True)
        return Sentence(text="A plain sentence.")


async def test_brief_findings_uncapped_editorial_capped(ctx3):
    cats = ["Editing", "Story", "Performance", "Continuity", "Audio"]
    for i in range(30):
        ctx3.candidates.append(cand(f"e{i}", shot=i % 3, category=cats[i % 5], source=f"rule:x{i}", verify_on="none"))
    kinds = ["hand", "face", "body", "glitch"]
    for i in range(12):
        ctx3.candidates.append(cand(f"d{i}", lane="defect", shot=i % 3, category="Visual defects",
                                    source=f"defect:{kinds[i // 3]}", time=(i % 3) * 2 + 0.5))
    for c in ctx3.candidates:
        ctx3.verdicts[c.id] = verdict(c.id)
    await finalize_stage(ctx3, KeepAll({}))
    counts = Counter(i.category for i in ctx3.issues)
    assert counts["Visual defects"] == 12
    assert sum(v for k, v in counts.items() if k != "Visual defects") == 8
    assert ctx3.issues == sorted(ctx3.issues, key=lambda i: i.timecode)
    assert all(i.description == "A plain sentence." for i in ctx3.issues)


async def test_unconfirmed_dropped_and_wording_fallback(ctx3):
    ctx3.candidates = [cand("a", claim="First sentence. Second one.", source="rule:x"), cand("b", shot=1, source="rule:x")]
    ctx3.verdicts = {"a": verdict("a"), "b": verdict("b", verdict="rejected")}
    await finalize_stage(ctx3, FakeLLM({"wording": [LLMError("x")]}))
    assert [i.description for i in ctx3.issues] == ["First sentence."]


async def test_judgement_notes_outrank_rules_and_rules_are_limited(ctx3):
    # 3 shots -> editorial cap 8. Ten "too short" rule notes must not crowd out the critic's notes.
    for i in range(10):
        ctx3.candidates.append(cand(f"r{i}", shot=i % 3, category=["Editing", "Story", "Continuity", "Audio"][i % 4],
                                    source="rule:too_short", verify_on="none"))
    ctx3.candidates.append(cand("v1", shot=0, category="Audio", source="critic:voice", claim="voice is robotic"))
    ctx3.candidates.append(cand("e1", shot=1, category="Performance", source="critic:emotion", claim="too casual"))
    ctx3.candidates.append(cand("f1", shot=2, category="Performance", source="critic:framing", claim="too wide"))
    for c in ctx3.candidates:
        ctx3.verdicts[c.id] = verdict(c.id)
    await finalize_stage(ctx3, KeepAll({}))
    emitted = ctx3.extra["emitted"]
    assert {"v1", "e1", "f1"} <= emitted
    assert len([i for i in emitted if i.startswith("r")]) == 2


async def test_one_kind_of_note_cannot_fill_the_list_but_defects_are_never_limited(ctx3):
    cats = ["Editing", "Story", "Continuity", "Audio", "Performance", "Character consistency", "Visual defects"]
    for i in range(7):  # same kind of editorial note on different shots/categories so they are not merged
        ctx3.candidates.append(cand(f"f{i}", shot=i % 3, category=cats[i], source="critic:framing", claim=f"wide {i}"))
    for i in range(6):
        ctx3.candidates.append(cand(f"d{i}", shot=i % 3, category=cats[i], source="defect:hand", lane="defect",
                                    claim=f"hand {i}"))
    for c in ctx3.candidates:
        ctx3.verdicts[c.id] = verdict(c.id)
    await finalize_stage(ctx3, KeepAll({}))
    emitted = ctx3.extra["emitted"]
    assert len([i for i in emitted if i.startswith("f")]) == 4
    assert len([i for i in emitted if i.startswith("d")]) == 6


def test_one_outfit_change_and_one_repeated_text_become_one_note_each():
    from app.stages.finalize import dedupe
    looks = [cand(f"l{i}", lane="consistency", category="Character consistency", shot=5, other_shot=2,
                  source=f"look:{attr}:king", claim=f"king's {attr} changes: {what}")
             for i, (attr, what) in enumerate([("top", "bare chest to shirt"), ("outerwear", "coat to jacket")])]
    other = cand("l9", lane="consistency", category="Character consistency", shot=7, other_shot=2,
                 source="look:hair:king", claim="king's hair changes: short to long")
    texts = [cand(f"t{i}", lane="defect", category="Visual defects", shot=3 + i, source="text:in_world",
                  claim='on-screen text "PORTRIT" is not real words') for i in range(2)]
    out = dedupe(looks + [other] + texts)
    assert [c.id for c in out] == ["t0", "l0", "l9"]
    assert out[1].claim == "king's look changes: bare chest to shirt; coat to jacket"


def test_verifier_is_told_whether_a_look_change_crosses_scenes(ctx3):
    from app.schemas import Scene
    from app.stages.verify import look_context
    ctx3.shots[0].scene, ctx3.shots[1].scene, ctx3.shots[2].scene = 0, 0, 1
    ctx3.scenes = [Scene(index=0, first_shot=0, last_shot=1, location="dorm room", time_of_day="night"),
                   Scene(index=1, first_shot=2, last_shot=2, location="gala hall", time_of_day="night")]
    same = look_context(ctx3, cand("a", shot=1, other_shot=0, source="look:top:x"))
    other = look_context(ctx3, cand("b", shot=2, other_shot=0, source="look:top:x"))
    assert "same scene" in same and "intentional" not in same
    assert "dorm room" in other and "gala hall" in other and "intentional" in other
