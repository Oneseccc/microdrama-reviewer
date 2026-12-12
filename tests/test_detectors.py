import pytest

from app.config import Settings
from app.llm.fakes import FakeLLM
from app.schemas import CastMember, Scene
from app.stages.consistency import (CharacterDiff, LookChange, SceneDiff, appearances, consistency_stage)
from app.stages.defects import (FrameDefects, FrameFinding, NativeDefects, NativeFinding, defect_stage, to_box)
from app.stages.first_viewer import ViewerCard, first_viewer_stage
from app.stages.keyframes import keyframes_stage
from app.stages.lipsync import SyncAnswer, lipsync_mismatch, lipsync_stage
from app.stages.scene_critic import CriticNote, CriticOut, scene_critic_stage
from app.schemas import Shot
from tests.helpers import look, make_ctx, mk, mk_line


@pytest.fixture
async def two_scenes(synthetic_video, tmp_path):
    shots = [Shot(index=i, start=i * 1.5, end=(i + 1) * 1.5, scene=i // 2) for i in range(4)]
    ctx = make_ctx(synthetic_video, tmp_path, shots=shots)
    ctx.scenes = [Scene(index=0, first_shot=0, last_shot=1, location="hall", time_of_day="day"),
                  Scene(index=1, first_shot=2, last_shot=3, location="hall", time_of_day="day")]
    ctx.lines = [mk_line(0, 0.2, 1.0, shot=0)]
    _, ctx.factsheets = mk(["close"] * 4)
    await keyframes_stage(ctx, FakeLLM({}))
    return ctx


async def test_critic_drops_out_of_scene_and_bad_line(two_scenes):
    out0 = CriticOut(notes=[CriticNote(shot=1, line=None, kind="framing", claim="a"),
                            CriticNote(shot=3, line=None, kind="clarity", claim="b"),
                            CriticNote(shot=0, line=42, kind="voice", claim="c")])
    await scene_critic_stage(two_scenes, FakeLLM({"scene_critic": [out0, CriticOut(notes=[])]}))
    assert [(c.shot, c.category, c.verify_on, c.source) for c in two_scenes.candidates] == [
        (1, "Editing", "none", "critic:framing")]


async def test_critic_watches_each_scene_once_in_best_mode(two_scenes):
    two_scenes.mode = "best"
    llm = FakeLLM({"scene_critic": [CriticOut(notes=[])] * 2})
    await scene_critic_stage(two_scenes, llm)
    assert len(llm.calls) == 2
    assert len({c["prompt"] for c in llm.calls}) == 2


async def test_a_mode_with_two_critic_passes_asks_twice_per_scene(two_scenes, monkeypatch):
    from app import config
    monkeypatch.setitem(config.MODES, "twice", config.MODES["best"].model_copy(update=dict(critic_runs=2)))
    two_scenes.mode = "twice"
    llm = FakeLLM({"scene_critic": [CriticOut(notes=[])] * 4})
    await scene_critic_stage(two_scenes, llm)
    assert len({c["prompt"] for c in llm.calls}) == 4


async def test_first_viewer_skips_flashback_and_uses_prefix(two_scenes):
    two_scenes.scenes[0].is_flashback = True
    llm = FakeLLM({"first_viewer": [ViewerCard(unknown_who=[2, 0], unknown_where=[], mentioned_not_shown=[],
                                               viewer_questions=[])]})
    await first_viewer_stage(two_scenes, llm)
    assert len(llm.calls) == 1 and llm.calls[0]["video"].start == 0 and llm.calls[0]["video"].end == 6.0
    assert [(c.shot, c.source) for c in two_scenes.candidates] == [(2, "viewer:unknown_who")]


@pytest.fixture
async def ctx_cast(synthetic_video, tmp_path):
    shots = [Shot(index=i, start=i, end=i + 1, scene=0 if i == 0 else 1) for i in range(6)]
    ctx = make_ctx(synthetic_video, tmp_path, shots=shots)
    ctx.scenes = [Scene(index=0, first_shot=0, last_shot=0, location="x", time_of_day="day", is_flashback=True),
                  Scene(index=1, first_shot=1, last_shot=5, location="y", time_of_day="day")]
    ctx.cast = [CastMember(label="Elias", description="tall")]
    _, ctx.factsheets = mk(["close"] * 6)
    for i, sheet in ctx.factsheets.items():
        sheet.characters = [look("Elias")] if i in (0, 3, 5) else [look("Other")]
    await keyframes_stage(ctx, FakeLLM({}))
    return ctx


def test_appearances_exclude_flashback(ctx_cast):
    assert appearances(ctx_cast, "Elias") == [3, 5]


async def test_changes_become_candidates(ctx_cast):
    d = CharacterDiff(changes=[LookChange(attribute="hair", shot_a=3, shot_b=5, what_changed="dark to red"),
                               LookChange(attribute="top", shot_a=3, shot_b=99, what_changed="x")])
    log = CharacterDiff(changes=[LookChange(attribute="outerwear", shot_a=3, shot_b=5, what_changed="vest to coat"),
                                 LookChange(attribute="hair", shot_a=3, shot_b=5, what_changed="dark to red")])
    llm = FakeLLM({"consistency_character": [d], "consistency_log": [log],
                   "consistency_scene": [SceneDiff(changes=[])] * 4})
    await consistency_stage(ctx_cast, llm)
    c = [x for x in ctx_cast.candidates if x.category == "Character consistency"]
    assert sorted((x.shot, x.other_shot, x.severity_hint, x.source) for x in c) == [
        (5, 3, "critical", "look:hair:Elias"), (5, 3, "critical", "look:outerwear:Elias")]
    assert not [call for call in llm.calls if call["stage"] == "consistency_log"][0]["images"]


def test_to_box():
    assert to_box([100, 200, 300, 400]) == (0.2, 0.1, 0.4, 0.3)
    assert to_box([1, 2]) is None and to_box(None) is None


async def test_frames_strategy_time_from_label(synthetic_video, tmp_path):
    ctx = make_ctx(synthetic_video, tmp_path)
    _, ctx.factsheets = mk(["close"] * 3)
    out = FrameDefects(findings=[
        FrameFinding(kind="hand", frame="S0-F03", box_2d=None, symptom="left hand has six fingers"),
        FrameFinding(kind="glitch", frame="S0-F99", box_2d=None, symptom="cup merges into table"),
        FrameFinding(kind="face", frame="S0-F01", box_2d=None, symptom="odd")])
    llm = FakeLLM({"defects": [out, FrameDefects(findings=[]), FrameDefects(findings=[])]})
    await defect_stage(ctx, llm)
    assert [(c.time, c.source, c.verify_on) for c in ctx.candidates] == [(pytest.approx(0.75), "defect:hand", "frames")]
    assert llm.calls[0]["video"] is None and len(llm.calls[0]["images"]) == 8


async def test_native_strategy_uses_video_and_burst(synthetic_video, tmp_path):
    ctx = make_ctx(synthetic_video, tmp_path, settings=Settings(backend="google", defect_strategy="native"))
    out = NativeDefects(findings=[NativeFinding(kind="hand", offset_s=9.0, box_2d=None,
                                                symptom="left hand has six fingers")])
    llm = FakeLLM({"defects": [out, NativeDefects(findings=[]), NativeDefects(findings=[])]})
    await defect_stage(ctx, llm)
    assert llm.calls[0]["video"].fps >= 8 and not llm.calls[0]["images"]
    assert [(c.time, c.verify_on) for c in ctx.candidates] == [(pytest.approx(1.95), "burst")]


def test_lipsync_rule():
    assert lipsync_mismatch(["closed"] * 7 + ["open"], [])
    assert not lipsync_mismatch(["closed"] * 3 + ["not_visible"] * 5, [])
    assert lipsync_mismatch(["open"] * 8, ["open"] * 4)
    assert not lipsync_mismatch(["open", "closed"] * 4, ["closed"] * 4)


async def test_lipsync_native_candidate(synthetic_video, tmp_path):
    ctx = make_ctx(synthetic_video, tmp_path, settings=Settings(backend="google", lipsync_strategy="native"))
    _, ctx.factsheets = mk(["close"] * 3)
    ctx.lines = [mk_line(0, 0.2, 1.8, shot=0)]
    llm = FakeLLM({"lipsync": [SyncAnswer(mismatch=True, reason="")]})
    await lipsync_stage(ctx, llm)
    assert llm.calls[0]["video"].fps == 12
    assert [(c.source, c.verify_on, c.line) for c in ctx.candidates] == [("defect:lip_sync", "clip", 0)]


async def test_the_strategist_profile_asks_its_own_question_and_keeps_the_fix(two_scenes, monkeypatch):
    from app import config
    from app.stages.scene_critic import PRINCIPLES, STRATEGIST, StrategistNote, StrategistOut
    monkeypatch.setattr(config, "REVIEWER_PROFILE", "strategist")
    out0 = StrategistOut(notes=[
        StrategistNote(shot=0, line=None, kind="purpose", claim="this shot does no job", fix="Remove the shot. "),
        StrategistNote(shot=1, line=None, kind="staging", claim="she never looks at the door", fix=None),
        StrategistNote(shot=1, line=None, kind="pace", claim="the reaction is cut off", fix="")])
    llm = FakeLLM({"scene_critic": [out0, StrategistOut(notes=[])]})
    await scene_critic_stage(two_scenes, llm)
    assert [(c.category, c.verify_on, c.source, c.fix) for c in two_scenes.candidates] == [
        ("Editing", "none", "critic:purpose", "Remove the shot."), ("Story", "none", "critic:staging", None),
        ("Editing", "none", "critic:pace", None)]
    assert all(c["schema"] is StrategistOut and STRATEGIST in c["prompt"] and PRINCIPLES not in c["prompt"]
               for c in llm.calls)


async def test_the_measured_method_is_the_default_and_its_question_is_unchanged(two_scenes):
    from app import config
    from app.stages.scene_critic import PRINCIPLES, STRATEGIST
    assert config.REVIEWER_PROFILE == "principles"
    llm = FakeLLM({"scene_critic": [CriticOut(notes=[])] * 2})
    await scene_critic_stage(two_scenes, llm)
    assert all(c["schema"] is CriticOut and PRINCIPLES in c["prompt"] and STRATEGIST not in c["prompt"]
               and c["prompt"].startswith("You are a content strategist reviewing one scene") for c in llm.calls)


async def test_an_unknown_reviewer_profile_is_refused(two_scenes, monkeypatch):
    from app import config
    monkeypatch.setattr(config, "REVIEWER_PROFILE", "someone")
    with pytest.raises(ValueError):
        await scene_critic_stage(two_scenes, FakeLLM({}))


async def test_the_strategist_method_shows_the_first_viewer_no_example_from_a_reference_episode(two_scenes, monkeypatch):
    from app import config
    card = ViewerCard(unknown_who=[], unknown_where=[], mentioned_not_shown=[], viewer_questions=[])
    asked = {}
    for profile in config.REVIEWER_PROFILES:
        monkeypatch.setattr(config, "REVIEWER_PROFILE", profile)
        llm = FakeLLM({"first_viewer": [card, card]})
        await first_viewer_stage(two_scenes, llm)
        asked[profile] = " ".join(c["prompt"] for c in llm.calls)
    assert '"the box"' in asked["principles"] and '"the key"' not in asked["principles"]
    assert '"the key"' in asked["strategist"] and '"the box"' not in asked["strategist"] and "{" not in asked["strategist"]
