"""ffmpeg binary resolution: captions and the AI label need the drawtext filter, which some builds lack
(Homebrew's default `ffmpeg` formula dropped freetype). Fake binaries stand in for real ffmpeg builds."""

from pathlib import Path

import pytest

from casa_studio import assemble, media

WITH_DRAWTEXT = " T. drawtext          V->V       Draw text on top of video frames."
WITHOUT_DRAWTEXT = " TS overlay           VV->V      Overlay a video source on top of the input."


def fake_ffmpeg(directory: Path, filters_line: str) -> str:
    directory.mkdir(parents=True, exist_ok=True)
    binary = directory / "ffmpeg"
    binary.write_text(f"#!/bin/sh\necho '{filters_line}'\n", encoding="utf-8")
    binary.chmod(0o755)
    return str(binary)


@pytest.fixture(autouse=True)
def clean_resolution(monkeypatch):
    monkeypatch.delenv("STUDIO_FFMPEG", raising=False)
    monkeypatch.setattr(media, "FFMPEG_FALLBACKS", [])
    media.has_drawtext.cache_clear()
    yield
    media.has_drawtext.cache_clear()


def test_uses_path_ffmpeg_when_it_has_drawtext(tmp_path, monkeypatch):
    on_path = fake_ffmpeg(tmp_path / "path", WITH_DRAWTEXT)
    monkeypatch.setattr(media.shutil, "which", lambda name: on_path)

    assert media.ffmpeg_bin() == on_path


def test_falls_back_to_full_build_when_path_ffmpeg_lacks_drawtext(tmp_path, monkeypatch):
    on_path = fake_ffmpeg(tmp_path / "path", WITHOUT_DRAWTEXT)
    full_build = fake_ffmpeg(tmp_path / "full", WITH_DRAWTEXT)
    monkeypatch.setattr(media.shutil, "which", lambda name: on_path)
    monkeypatch.setattr(media, "FFMPEG_FALLBACKS", [str(tmp_path / "missing" / "ffmpeg"), full_build])

    assert media.ffmpeg_bin() == full_build


def test_studio_ffmpeg_env_overrides_path(tmp_path, monkeypatch):
    on_path = fake_ffmpeg(tmp_path / "path", WITH_DRAWTEXT)
    chosen = fake_ffmpeg(tmp_path / "chosen", WITH_DRAWTEXT)
    monkeypatch.setattr(media.shutil, "which", lambda name: on_path)
    monkeypatch.setenv("STUDIO_FFMPEG", chosen)

    assert media.ffmpeg_bin() == chosen


def test_studio_ffmpeg_env_pointing_to_missing_file_fails_loudly(tmp_path, monkeypatch):
    monkeypatch.setenv("STUDIO_FFMPEG", str(tmp_path / "nope" / "ffmpeg"))

    with pytest.raises(RuntimeError, match="STUDIO_FFMPEG"):
        media.ffmpeg_bin()


def test_no_build_with_drawtext_explains_how_to_fix(tmp_path, monkeypatch):
    on_path = fake_ffmpeg(tmp_path / "path", WITHOUT_DRAWTEXT)
    monkeypatch.setattr(media.shutil, "which", lambda name: on_path)

    with pytest.raises(RuntimeError, match="drawtext.*ffmpeg-full"):
        media.ffmpeg_bin()


def test_missing_ffmpeg_reports_not_found(monkeypatch):
    monkeypatch.setattr(media.shutil, "which", lambda name: None)

    with pytest.raises(RuntimeError, match="nao encontrado"):
        media.ffmpeg_bin()


def test_ffprobe_comes_from_the_same_build_as_the_chosen_ffmpeg(tmp_path, monkeypatch):
    on_path = fake_ffmpeg(tmp_path / "path", WITHOUT_DRAWTEXT)
    full_build = fake_ffmpeg(tmp_path / "full", WITH_DRAWTEXT)
    sibling_probe = tmp_path / "full" / "ffprobe"
    sibling_probe.write_text("#!/bin/sh\n", encoding="utf-8")
    path_probe = str(tmp_path / "path" / "ffprobe")
    monkeypatch.setattr(media.shutil, "which", lambda name: on_path if name == "ffmpeg" else path_probe)
    monkeypatch.setattr(media, "FFMPEG_FALLBACKS", [full_build])

    assert media.ffprobe_bin() == str(sibling_probe)


def test_ffprobe_falls_back_to_path_when_the_build_ships_none(tmp_path, monkeypatch):
    on_path = fake_ffmpeg(tmp_path / "path", WITH_DRAWTEXT)
    path_probe = str(tmp_path / "elsewhere" / "ffprobe")
    monkeypatch.setattr(media.shutil, "which", lambda name: on_path if name == "ffmpeg" else path_probe)

    assert media.ffprobe_bin() == path_probe


def test_duration_fails_loudly_when_ffprobe_cannot_run(tmp_path, monkeypatch):
    broken_probe = tmp_path / "ffprobe"
    broken_probe.write_text("#!/bin/sh\necho 'dyld: Library not loaded' >&2\nexit 134\n", encoding="utf-8")
    broken_probe.chmod(0o755)
    monkeypatch.setattr(assemble, "ffprobe_bin", lambda: str(broken_probe))

    with pytest.raises(RuntimeError, match=r"(?s)ffprobe falhou.*Library not loaded"):
        assemble.duration(tmp_path / "voice.wav")
