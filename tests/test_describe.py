import pytest

from app.config import Settings
from app.llm.base import LLMError
from app.llm.fakes import FakeLLM
from app.schemas import CastMember, FactSheet, OnscreenText, Scene
from app.stages.editing_rules import (editing_rules_stage, faceless_runs, nothing_new, title_without_face,
                                      too_long, too_short, wide_runs)
from app.stages.episode_map import EpisodeMap, StoryNote, episode_map_stage, shot_table
from app.stages.factsheets import factsheet_stage
from app.stages.keyframes import keyframe_path, keyframes_stage
from tests.helpers import make_ctx, mk, mk_line


@pytest.fixture
async def ctx3(synthetic_video, tmp_path):
    ctx = make_ctx(synthetic_video, tmp_path)
    await keyframes_stage(ctx, FakeLLM({}))
    return ctx


async def test_keyframes_exist(ctx3):
    assert keyframe_path(ctx3, 0, "mid").exists()
    assert keyframe_path(ctx3, 2, "last", small=True).exists()


async def test_scenes_repaired_and_bad_shot_dropped(ctx3):
    m = EpisodeMap(cast=[CastMember(label="Ann", description="tall")], beats=[],
                   scenes=[Scene(index=0, first_shot=0, last_shot=0, location="hall", time_of_day="day")],
                   story_notes=[StoryNote(shot=2, kind="ending", claim="ends flat"),
                                StoryNote(shot=9, kind="hook", claim="x")])
    llm = FakeLLM({"episode_map": [m]})
    await episode_map_stage(ctx3, llm)
    assert [s.scene for s in ctx3.shots] == [0, 0, 0]
    assert [(s.first_shot, s.last_shot) for s in ctx3.scenes] == [(0, 2)]
    assert [(c.shot, c.source, c.verify_on) for c in ctx3.candidates] == [(2, "story:ending", "none")]
    assert llm.calls[0]["video"].start is None and llm.calls[0]["video"].fps == 2
    assert ctx3.cast[0].label == "Ann"


def test_shot_table_rows(ctx3):
    ctx3.lines = [mk_line(0, 2.1, 3.0, shot=1)]
    rows = shot_table(ctx3.shots, ctx3.lines).splitlines()
    assert len(rows) == 3 and rows[1].startswith("S1 0:02.0-0:04.0") and "L0" in rows[1]


async def test_partial_failure_and_text_candidate(ctx3):
    fs = FactSheet(shot=7, scale="close", location="hall", time_of_day="day", action="a", characters=[],
                   new_info="", emotion="",
                   onscreen_text=[OnscreenText(kind="in_world", text_as_read="FRENT BSOM", legible=True, garbled=True)])
    llm = FakeLLM({"factsheets": [fs, LLMError("x"), fs.model_copy()]})
    await factsheet_stage(ctx3, llm)
    assert len(ctx3.factsheets) == 2 and all(k == v.shot for k, v in ctx3.factsheets.items())
    assert ctx3.warnings == ["factsheets: 1 shots failed"]
    assert [c.source for c in ctx3.candidates] == ["text:in_world", "text:in_world"]
    assert all(len(c["images"]) >= 1 and c["video"].fps == Settings().sheet_fps for c in llm.calls)


def test_wide_run_flags_second():
    shots, sheets = mk(["wide", "wide", "close"])
    assert [c.shot for c in wide_runs(shots, sheets)] == [1]


def test_too_long_single_shot_no_crash():
    shots, sheets = mk(["wide"], lens=[20.0])
    assert too_long(shots, sheets) == []


def test_too_long_flags_outlier_with_nothing_new():
    shots, sheets = mk(["close"] * 4, lens=[2.0, 2.0, 2.0, 9.0])
    sheets[3].new_info = ""
    assert [c.shot for c in too_long(shots, sheets)] == [3]


def test_too_short():
    shots, _ = mk(["close", "close"], lens=[0.57, 3.0])
    assert [c.shot for c in too_short(shots)] == [0]


def test_faceless_run_breaks_on_missing_sheet():
    shots, sheets = mk(["medium"] * 4, faces=[False] * 4)
    assert [c.shot for c in faceless_runs(shots, sheets)] == [2]
    del sheets[2]
    assert faceless_runs(shots, sheets) == []


def test_title_without_face():
    shots, sheets = mk(["wide"], titles=["ELIAS VALE - HOST"], faces=[False])
    assert title_without_face(shots, sheets)[0].source == "rule:title_without_face"


def test_nothing_new_skips_first_and_dialogue():
    shots, sheets = mk(["close"] * 3)
    for s in sheets.values():
        s.new_info = ""
    assert [c.shot for c in nothing_new(shots, sheets, [mk_line(0, 3.5, 4.0, shot=1)])] == [2]


async def test_stage_includes_missing_voice(ctx3):
    _, sheets = mk(["close"] * 3, captions=["I told you to stay away", "", ""])
    ctx3.factsheets = sheets
    await editing_rules_stage(ctx3, FakeLLM({}))
    assert "missing_voice" in [c.source for c in ctx3.candidates]
