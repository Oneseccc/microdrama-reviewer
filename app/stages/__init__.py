"""Stage registry: the one place that fixes the order of the pipeline and what each stage waits for."""


def install() -> None:
    from app import pipeline
    from app.audio_checks import audio_stage
    from app.speech import speech_stage
    from app.stages.consistency import consistency_stage
    from app.stages.defects import defect_stage
    from app.stages.editing_rules import editing_rules_stage
    from app.stages.episode_map import episode_map_stage
    from app.stages.factsheets import factsheet_stage
    from app.stages.finalize import finalize_stage
    from app.stages.first_viewer import first_viewer_stage
    from app.stages.keyframes import keyframes_stage
    from app.stages.lipsync import lipsync_stage
    from app.stages.scene_critic import scene_critic_stage
    from app.stages.verify import verify_stage

    pipeline.STAGES[:] = [
        ("speech", speech_stage), ("audio", audio_stage), ("keyframes", keyframes_stage),
        ("episode_map", episode_map_stage), ("factsheets", factsheet_stage),
        ("editing_rules", editing_rules_stage), ("scene_critic", scene_critic_stage),
        ("first_viewer", first_viewer_stage), ("consistency", consistency_stage),
        ("defects", defect_stage), ("lipsync", lipsync_stage), ("verify", verify_stage),
        ("finalize", finalize_stage),
    ]
    # What each stage reads from the shared context decides what it waits for. Stages with the same needs run
    # side by side; their notes are put back in the order above, so the result is the same as running in a row.
    pipeline.AFTER.clear()
    pipeline.AFTER.update(
        speech=(), keyframes=(), defects=(),
        audio=("speech",),
        episode_map=("speech", "keyframes"),
        factsheets=("episode_map",), first_viewer=("episode_map",),
        editing_rules=("factsheets",), scene_critic=("factsheets",), consistency=("factsheets",),
        lipsync=("factsheets",),
    )
