"""An interrupted make_video must resume: clips and voice-overs that were already generated (and paid
for) are reused on the next run instead of being requested again."""

import os
from pathlib import Path

import pytest

from casa_studio import db, pipeline
from casa_studio.pipeline import AWAIT_FINAL, FRAMES_OK

VIDEO_CALLS = "SELECT COUNT(*) FROM ledger WHERE kind='video' AND status='ok'"
VIDEO_SPEND = "SELECT ROUND(SUM(cost_usd), 4) FROM ledger WHERE kind='video' AND status='ok'"
TTS_CALLS = "SELECT COUNT(*) FROM ledger WHERE kind='tts' AND status='ok'"


def video_with_approved_frames(settings, studio, con, channel: str) -> str:
    for name, config in settings.channels.items():
        config["enabled"] = name == channel
        for shot in config["shots"]:
            shot["seconds"] = 1
    studio.plan(1)
    studio.produce()
    video_id = db.one(con, "SELECT id FROM videos")
    studio.approve(video_id, "frames")
    return video_id


@pytest.fixture
def fail_once_on(monkeypatch):
    """Make the assembly of one segment fail on its first attempt, like an ffmpeg crash mid-video."""
    real_build = pipeline.build_segment
    pending = set()

    def arm(segment_name: str) -> None:
        pending.add(segment_name)

    def flaky(shot, beat, clip, voice, out, tmp, native_audio):
        if out.name in pending:
            pending.discard(out.name)
            raise RuntimeError("ffmpeg falhou (simulado)")
        return real_build(shot, beat, clip, voice, out, tmp, native_audio=native_audio)

    monkeypatch.setattr(pipeline, "build_segment", flaky)
    return arm


def test_rerun_after_a_failure_does_not_pay_for_finished_clips_again(settings, studio, con, fail_once_on):
    video_id = video_with_approved_frames(settings, studio, con, "apresentadora")
    generated_shots = 3  # presenter + 2 product b-roll; the CTA card costs nothing
    fail_once_on("seg01.mp4")
    with pytest.raises(RuntimeError):
        studio.produce()
    assert db.one(con, "SELECT status FROM videos") == FRAMES_OK
    spend_before_rerun = db.one(con, VIDEO_SPEND)
    assert spend_before_rerun > 0  # the paid presenter clip was already generated

    studio.produce()

    assert db.one(con, "SELECT status FROM videos") == AWAIT_FINAL
    assert db.one(con, VIDEO_CALLS) == generated_shots
    assert db.one(con, VIDEO_SPEND) == spend_before_rerun
    assert Path(db.jload(db.one(con, "SELECT files_json FROM videos WHERE id=?", (video_id,)))["final"]).exists()


def test_rerun_reuses_voice_overs_instead_of_spending_free_quota_again(settings, studio, con, fail_once_on):
    video_with_approved_frames(settings, studio, con, "curiosidade")
    fail_once_on("seg02.mp4")
    with pytest.raises(RuntimeError):
        studio.produce()
    voices_before_rerun = db.one(con, TTS_CALLS)
    assert voices_before_rerun == 3  # shots 0, 1 and 2 were voiced before the failure

    studio.produce()

    assert db.one(con, "SELECT status FROM videos") == AWAIT_FINAL
    script = db.jload(db.one(con, "SELECT script_json FROM videos"))
    lines = sum(1 for beat in script["beats"][: len(settings.channels["curiosidade"]["shots"])] if beat.get("line"))
    assert db.one(con, TTS_CALLS) == lines


def test_clip_is_generated_again_when_its_frame_changed(settings, studio, con, fail_once_on):
    video_id = video_with_approved_frames(settings, studio, con, "maos_macro")
    fail_once_on("seg01.mp4")
    with pytest.raises(RuntimeError):
        studio.produce()
    calls_before_rerun = db.one(con, VIDEO_CALLS)
    frames = db.jload(db.one(con, "SELECT frames_json FROM videos WHERE id=?", (video_id,)))
    first_frame = Path(frames[0]["file"])
    stat = first_frame.stat()
    os.utime(first_frame, ns=(stat.st_atime_ns, stat.st_mtime_ns + 5_000_000_000))  # frame replaced later

    studio.produce()

    remaining = 3 - calls_before_rerun  # hands_macro has 3 generated shots
    assert db.one(con, VIDEO_CALLS) == calls_before_rerun + remaining + 1  # +1: shot 0 redone for the new frame
