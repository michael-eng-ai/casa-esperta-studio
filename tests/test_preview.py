"""Test-only preview: renders the mp4 before YOUR frame approval without approving anything."""

import json

from casa_studio import db
from casa_studio.gateway import Gateway
from casa_studio.pipeline import AWAIT_FRAMES, FRAMES_OK


def _one(settings, keep):
    for name, ch in settings.channels.items():
        ch["enabled"] = name == keep
        for shot in ch["shots"]:
            shot["seconds"] = 1


def test_preview_renders_without_approving(settings, studio, con):
    _one(settings, "curiosidade")
    (vid,) = studio.plan(1)
    studio.produce()
    r = studio.preview(vid)
    v = studio.video(vid)
    assert v["status"] == AWAIT_FRAMES                                  # still waiting for the human
    assert db.one(con, "SELECT COUNT(*) FROM approvals") == 0           # nothing recorded as approved
    assert r["file"].endswith("preview_NAO_APROVADO.mp4")
    assert json.loads(v["review_json"])["preview_validation"]["stage"] == "final"
    assert db.one(con, "SELECT tier FROM ledger WHERE kind='decision' ORDER BY id DESC LIMIT 1") == "final"
    # after the real approval, the clips and voice-overs from the preview are reused (no new media calls)
    n_media = db.one(con, "SELECT COUNT(*) FROM ledger WHERE kind IN ('video','tts')")
    studio.approve(vid, "frames")
    assert studio.video(vid)["status"] == FRAMES_OK
    studio.produce()
    assert db.one(con, "SELECT COUNT(*) FROM ledger WHERE kind IN ('video','tts')") == n_media


def test_preview_refuses_other_states(settings, studio):
    _one(settings, "maos_macro")
    (vid,) = studio.plan(1)
    try:
        studio.preview(vid)
        raise AssertionError("should refuse")
    except ValueError as e:
        assert "preview" in str(e)


def test_no_paid_media_switch_keeps_paid_text(settings, con, monkeypatch):
    monkeypatch.setenv("STUDIO_NO_PAID_MEDIA", "1")
    gw = Gateway(settings, con)
    usable = lambda r: [c["key"] for c, why in gw.candidates(r) if not why]  # noqa: E731
    assert usable("video_presenter") == ["ken-burns"]
    assert "gemini-3.1-flash-lite-image" not in usable("image")
    assert usable("text_review")[0] == "claude-haiku-5-5"
