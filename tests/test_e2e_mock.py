"""End-to-end in --mock mode: real ffmpeg, fake LLM, placeholder generation."""

import json
import subprocess
from pathlib import Path

from casa_studio import db, media
from casa_studio.finops import report
from casa_studio.pipeline import AWAIT_FINAL, AWAIT_FRAMES, READY


def test_full_flow_two_gates_and_ready_folder(settings, studio, con):
    for name in ("curiosidade", "lista_3_achados"):
        settings.channels[name]["enabled"] = False
    for ch in settings.channels.values():           # keep the test fast
        for shot in ch["shots"]:
            shot["seconds"] = 1
    vids = studio.plan(1)
    assert len(vids) == 2 and all(v.startswith("v001-") for v in vids)

    studio.produce()
    assert {r["status"] for r in db.rows(con, "SELECT status FROM videos")} == {AWAIT_FRAMES}
    assert db.one(con, "SELECT COUNT(*) FROM ledger WHERE kind='video'") == 0  # no video spend before gate 1

    for v in vids:
        studio.approve(v, "frames")
    studio.produce()
    assert {r["status"] for r in db.rows(con, "SELECT status FROM videos")} == {AWAIT_FINAL}
    for v in vids:
        assert studio.approve(v, "final") == READY

    for v in vids:
        ch = v.split("-", 1)[1]
        ready = settings.output_dir / "ready" / ch / v
        mp4 = ready / "video.mp4"
        assert mp4.exists() and mp4.stat().st_size > 10_000
        probe = json.loads(subprocess.run(
            [media.ffprobe_bin(), "-v", "error", "-select_streams", "v", "-show_entries", "stream=width,height",
             "-of", "json", str(mp4)], capture_output=True, text=True).stdout)
        assert probe["streams"][0]["width"] == 1080 and probe["streams"][0]["height"] == 1920
        assert "gerad" in (ready / "caption.txt").read_text()
        assert "Conteudo gerado por IA" in (ready / "checklist.md").read_text()

    r = report(settings, con)
    assert r["mock"] and r["cost_per_video_usd"] > 0 and len(r["per_video"]) == 2
    assert {x["k"] for x in r["by_agent"]} >= {"lina", "revisor", "visual", "produtor"}


def test_rejected_frames_go_back_and_regenerate(settings, studio, con):
    for name in ("maos_macro", "curiosidade", "lista_3_achados"):
        settings.channels[name]["enabled"] = False
    for shot in settings.channels["apresentadora"]["shots"]:
        shot["seconds"] = 1
    (vid,) = studio.plan(1)
    studio.produce()
    n_img = db.one(con, "SELECT COUNT(*) FROM ledger WHERE kind='image'")
    studio.approve(vid, "frames", approve=False, note="rosto estranho")
    studio.produce()
    assert db.one(con, "SELECT COUNT(*) FROM ledger WHERE kind='image'") == 2 * n_img
    assert studio.video(vid)["status"] == AWAIT_FRAMES
    assert Path(json.loads(studio.video(vid)["frames_json"])[0]["file"]).exists()


def test_channel_cap_stops_only_that_channel(settings, studio, con):
    for name in ("curiosidade", "lista_3_achados"):
        settings.channels[name]["enabled"] = False
    for ch in settings.channels.values():
        for shot in ch["shots"]:
            shot["seconds"] = 1
    settings.providers["routes"]["paid_image"] = ["gemini-2.5-flash-image"]
    settings.channels["apresentadora"]["routes"]["image"] = "paid_image"
    settings.channels["apresentadora"]["budget"]["daily_usd"] = 0.01  # cannot even buy one frame
    studio.plan(1)
    studio.produce()
    assert studio.video("v001-apresentadora")["status"] in ("planned", "scripted")  # blocked at its first paid call
    assert studio.video("v001-maos_macro")["status"] == AWAIT_FRAMES          # other channel unaffected
    assert db.one(con, "SELECT COUNT(*) FROM ledger WHERE status='blocked' AND channel='apresentadora'") >= 1


def test_cheap_channels_run_at_zero_dollars(settings, studio, con, monkeypatch):
    """STUDIO_FREE_ONLY=1: whole pipeline (plan -> frames -> video) with no paid call at all."""
    monkeypatch.setenv("STUDIO_FREE_ONLY", "1")
    settings.channels["apresentadora"]["enabled"] = False
    for ch in settings.channels.values():
        for shot in ch["shots"]:
            shot["seconds"] = 1
    studio.plan(1)
    studio.produce()
    for v in db.rows(con, "SELECT id FROM videos"):
        studio.approve(v["id"], "frames")
    studio.produce()
    assert db.one(con, "SELECT COALESCE(SUM(cost_usd),0) FROM ledger") == 0
    assert db.one(con, "SELECT COUNT(*) FROM ledger WHERE billing='paid'") == 0
    assert db.one(con, "SELECT COUNT(*) FROM ledger WHERE kind='video' AND candidate='ken-burns'") > 0
    assert all(r["status"] == AWAIT_FINAL for r in db.rows(con, "SELECT status FROM videos"))
