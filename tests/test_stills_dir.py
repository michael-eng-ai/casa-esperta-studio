"""Product photos are the free image source, so the studio must find them from any working directory.
A relative STUDIO_STILLS is anchored at the project root, like the database and the output folder."""

import base64

from casa_studio import config, db, media
from casa_studio.gateway import Gateway
from casa_studio.pricing import estimate_video

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")


def project_with_photos(tmp_path, monkeypatch, pillar: str = "limpeza"):
    """A fake project root holding assets/stills/<pillar>/, with the process running somewhere else."""
    root = tmp_path / "project"
    photos = root / "assets" / "stills" / pillar
    photos.mkdir(parents=True)
    (photos / "foto1.png").write_bytes(PNG)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.setattr(config, "ROOT", root)
    monkeypatch.delenv("STUDIO_STILLS", raising=False)
    monkeypatch.chdir(elsewhere)
    return root


def test_default_stills_dir_is_anchored_at_the_project_root(settings, tmp_path, monkeypatch):
    root = project_with_photos(tmp_path, monkeypatch)

    assert settings.stills_dir == root / "assets" / "stills"


def test_absolute_studio_stills_is_used_as_given(settings, tmp_path, monkeypatch):
    project_with_photos(tmp_path, monkeypatch)
    monkeypatch.setenv("STUDIO_STILLS", str(tmp_path / "fotos"))

    assert settings.stills_dir == tmp_path / "fotos"


def test_photos_are_used_when_the_command_runs_from_another_directory(settings, con, tmp_path, monkeypatch):
    project_with_photos(tmp_path, monkeypatch)
    settings.mock = False
    gw = Gateway(settings, con, responder=lambda *a: "")

    media.generate_image(gw, "maos_macro", "image", "p", tmp_path / "frame.png", "v1", pillar="limpeza")

    row = db.rows(con, "SELECT candidate, billing, cost_usd FROM ledger")[0]
    assert row == {"candidate": "local-stills", "billing": "local", "cost_usd": 0}


def test_preflight_counts_the_photos_from_another_directory(settings, con, tmp_path, monkeypatch):
    project_with_photos(tmp_path, monkeypatch)
    gw = Gateway(settings, con)

    estimate = estimate_video(settings, "maos_macro", gw)

    assert estimate["providers"]["images"] == "local-stills"
