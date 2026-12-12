from collections import Counter

import pytest

from app.llm.base import LLMError
from app.llm.fakes import FakeLLM
from app.schemas import Shot
from app.stages.finalize import (Keep, Sentence, dedupe, drop_restated, editorial_cap, finalize_stage, fold_repeats,
                                 remark_key, severity_for, timecode_for)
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
        ctx3.candidates.append(cand(f"e{i}", shot=i % 3, category=cats[i % 5], source=f"critic:k{i}", verify_on="none"))
    kinds = ["hand", "face", "body", "glitch"]
    for i in range(12):
        ctx3.candidates.append(cand(f"d{i}", lane="defect", shot=i % 3, category="Visual defects",
                                    source=f"defect:{kinds[i // 3]}", time=(i % 3) * 2 + 0.5,
                                    claim=f"distortion {'abcdefghijkl'[i]}"))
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


def test_the_fallback_sentence_does_not_stop_at_an_abbreviation():
    from app.stages.finalize import _first_sentence
    assert _first_sentence('the line mentions "a doctor at St. Agnes" but we have not seen one. More.') == (
        'the line mentions "a doctor at St. Agnes" but we have not seen one.')
    assert _first_sentence("Dr. Vale enters. He sits.") == "Dr. Vale enters."
    assert _first_sentence("No full stop") == "No full stop"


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
    # the same remark on many shots is one note; the other shots are extra timecodes on it
    rules = [i for i in emitted if i.startswith("r")]
    assert len(rules) == 1 and set(ctx3.extra["folded"].values()) == set(rules)
    note = next(i for i in ctx3.issues if i.also_at)
    assert len(note.also_at) == 2 and note.timecode < note.also_at[0] < note.also_at[1]
    assert all(not i.also_at for i in ctx3.issues if i is not note)


async def test_rule_notes_do_not_lose_their_place_to_the_cap(ctx3, monkeypatch):
    # 3 shots -> cap 8. Fifteen judgement notes fill it; the two rule notes are still shown.
    from app import config
    cats = ["Editing", "Story", "Performance", "Continuity", "Audio"]
    for i in range(15):
        ctx3.candidates.append(cand(f"j{i}", shot=i % 3, category=cats[i % 5], source=f"critic:k{i}"))
    ctx3.candidates.append(cand("r0", shot=0, category="Character consistency", source="rule:too_short"))
    ctx3.candidates.append(cand("r1", shot=1, category="Character consistency", source="rule:wide_runs"))
    for c in ctx3.candidates:
        ctx3.verdicts[c.id] = verdict(c.id)
    await finalize_stage(ctx3, KeepAll({}))
    assert len(ctx3.extra["emitted"]) == 10 and {"r0", "r1"} <= ctx3.extra["emitted"]
    monkeypatch.setattr(config, "RULES_OUTSIDE_CAP", False)
    await finalize_stage(ctx3, KeepAll({}))
    assert len(ctx3.extra["emitted"]) == 8 and not {"r0", "r1"} & ctx3.extra["emitted"]


async def test_a_rule_keeps_two_notes_when_they_say_different_things(ctx3):
    for i, name in enumerate(["ANN", "BOB", "CAT"]):
        ctx3.candidates.append(cand(f"t{i}", shot=i, source="rule:title_without_face",
                                    claim=f'the title "{name}" appears but the person is not clearly shown'))
    for c in ctx3.candidates:
        ctx3.verdicts[c.id] = verdict(c.id)
    await finalize_stage(ctx3, KeepAll({}))
    assert ctx3.extra["emitted"] == {"t0", "t1"} and ctx3.extra["folded"] == {}


async def test_one_kind_of_note_cannot_fill_the_list_but_defects_are_never_limited(ctx3):
    cats = ["Editing", "Story", "Continuity", "Audio", "Performance", "Character consistency", "Visual defects"]
    for i in range(7):  # same kind of editorial note on different shots/categories so they are not merged
        ctx3.candidates.append(cand(f"f{i}", shot=i % 3, category=cats[i], source="critic:framing",
                                    claim=f"wide {'abcdefg'[i]}"))
    for i in range(6):
        ctx3.candidates.append(cand(f"d{i}", shot=i % 3, category=cats[i], source="defect:hand", lane="defect",
                                    claim=f"hand {'abcdef'[i]}"))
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
    assert [c.id for c in out] == ["t0", "t1", "l0", "l9"]
    assert out[2].claim == "king's look changes: bare chest to shirt; coat to jacket"
    first, later = fold_repeats(out)  # the same garbled text on a later shot is the same note, at one more place
    assert [c.id for c in first] == ["t0", "l0", "l9"] and [c.id for c in later["t0"]] == ["t1"]


def test_the_same_remark_is_the_same_sentence_from_the_same_check_whatever_its_numbers():
    a = cand("a", source="rule:too_short", claim="this shot lasts only 0.6s; too fast to register")
    b = cand("b", source="rule:too_short", claim="This shot lasts only 0.3s; too fast to register ")
    c = cand("c", source="critic:framing", claim="this shot lasts only 0.6s; too fast to register")
    d = cand("d", source="rule:too_short", claim="this shot lasts long enough")
    assert remark_key(a) == remark_key(b) and remark_key(a) != remark_key(c) and remark_key(a) != remark_key(d)
    first, later = fold_repeats([a, b, c, d])
    assert [x.id for x in first] == ["a", "c", "d"] and {k: [x.id for x in v] for k, v in later.items()} == {"a": ["b"]}


def test_one_fault_told_twice_on_one_shot_keeps_the_note_of_the_check_built_for_it():
    critic = cand("c", shot=5, category="Story", source="critic:logic",
                  claim="Ann suddenly has dry hair and dirt smudges across her face, breaking continuity with "
                        "her wet hair and clean face moments earlier.")
    look = cand("l", shot=5, lane="consistency", category="Character consistency", source="look:state:Ann",
                claim="Ann's state changes: Hair changed from wet to dry, and face changed from clean to having "
                      "heavy dirt smudges.")
    other = cand("o", shot=5, category="Story", source="critic:clarity", claim="It is not clear where Ann is going.")
    elsewhere = critic.model_copy(update=dict(id="e", shot=9))
    assert [c.id for c in drop_restated([critic, look, other, elsewhere])] == ["l", "o", "e"]


async def test_folding_and_restating_can_be_switched_off(ctx3, monkeypatch):
    from app import config
    monkeypatch.setattr(config, "FOLD_REPEATS", False)
    monkeypatch.setattr(config, "DROP_RESTATED", False)
    for i in range(3):
        ctx3.candidates.append(cand(f"r{i}", shot=i, source="rule:nothing_new", claim="this shot adds nothing new"))
    for c in ctx3.candidates:
        ctx3.verdicts[c.id] = verdict(c.id)
    await finalize_stage(ctx3, KeepAll({}))
    assert ctx3.extra["emitted"] == {"r0", "r1"} and all(not i.also_at for i in ctx3.issues)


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


async def test_a_note_with_a_fix_is_worded_with_it_and_keeps_it_when_the_wording_fails(ctx3):
    ctx3.candidates = [cand("a", claim="Not clear whose hands these are. More.", source="rule:x", fix="Insert her face first"),
                       cand("b", shot=1, claim="This shot drags.", source="rule:y")]
    ctx3.verdicts = {"a": verdict("a"), "b": verdict("b")}
    llm = FakeLLM({"wording": [LLMError("x"), LLMError("x")]})
    await finalize_stage(ctx3, llm)
    assert sorted(i.description for i in ctx3.issues) == ["Not clear whose hands these are. Insert her face first.",
                                                          "This shot drags."]
    asked = sorted(c["prompt"] for c in llm.calls)
    assert sum("Fix: Insert her face first" in p for p in asked) == 1 and sum("at most 25 words" in p for p in asked) == 1


async def test_the_filter_is_given_the_chosen_reviewer_profile(ctx3, monkeypatch):
    from app import config
    from app.stages.scene_critic import PRINCIPLES, STRATEGIST
    for profile, text in (("principles", PRINCIPLES), ("strategist", STRATEGIST)):
        monkeypatch.setattr(config, "REVIEWER_PROFILE", profile)
        ctx3.candidates = [cand("a", source="critic:clarity", verify_on="none")]
        ctx3.verdicts = {"a": verdict("a")}
        llm = KeepAll({})
        await finalize_stage(ctx3, llm)
        asked = [c["prompt"] for c in llm.calls if "A tool proposed this note" in c["prompt"]]
        assert len(asked) == 3 and all(p.startswith(text) for p in asked)


def test_spread_pick_takes_one_note_from_each_stretch_of_the_episode():
    from app.stages.finalize import spread_pick
    t = lambda x: x
    assert spread_pick([1, 2, 3, 4, 90, 95], 4, t, 100.0) == [1, 3, 90, 95]     # two stretches are empty: filled evenly
    assert spread_pick([5, 10, 30, 55, 60, 80, 99], 4, t, 100.0) == [5, 30, 55, 80]
    assert spread_pick([3, 1, 2], 5, t, 100.0) == [1, 2, 3]                       # fewer than asked: all of them
    assert spread_pick([10, 20, 120], 2, t, 100.0) == [10, 120]                   # a time past the end still counts
    assert spread_pick([1, 2], 0, t, 100.0) == []


async def test_spreading_keeps_notes_from_the_end_of_the_episode_and_is_off_by_default(ctx3, monkeypatch):
    from app import config
    ctx3.shots = [Shot(index=i, start=i * 10.0, end=i * 10.0 + 10.0) for i in range(10)]

    async def shown() -> list[int]:
        ctx3.candidates = [cand(f"k{i}", shot=i, claim=f"remark number {'abcdefghij'[i]}", source="critic:clarity",
                                verify_on="none") for i in range(10)]
        ctx3.verdicts = {c.id: verdict(c.id) for c in ctx3.candidates}
        await finalize_stage(ctx3, KeepAll({}))
        return [i.shot for i in ctx3.issues]

    assert not config.SPREAD_NOTES
    assert await shown() == [0, 1, 2, 3]
    monkeypatch.setattr(config, "SPREAD_NOTES", True)
    assert await shown() == [0, 3, 5, 8]
