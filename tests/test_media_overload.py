"""An image, video or voice provider that is up but cannot serve right now (HTTP 5xx, timeout, dropped
connection) must cost one failed attempt, not the whole round: the route moves on to its next candidate,
the same way text routes already do."""

import base64
from datetime import datetime, timedelta

import httpx
import pytest

from casa_studio import db, media
from casa_studio.gateway import Gateway, RateLimited

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
HIGH_DEMAND = "This model is currently experiencing high demand. Please try again later."
IMAGE_REPLY = {"candidates": [{"content": {"parts": [
    {"inlineData": {"mimeType": "image/png", "data": base64.b64encode(PNG).decode()}}]}}]}
TRANSPORT_ERRORS = [httpx.ConnectTimeout, httpx.ReadTimeout, httpx.ConnectError, httpx.RemoteProtocolError]


@pytest.fixture
def real(settings, monkeypatch):
    settings.mock = False
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    settings.providers["routes"]["image"] = ["gemini-3.1-flash-lite-image", "gemini-2.5-flash-image"]
    return settings


def serve(monkeypatch, handler) -> None:
    """Route every httpx.post of the media adapters to handler(request) instead of the network."""
    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(media.httpx, "post", lambda url, **kwargs: client.post(url, **kwargs))


def first_image_model_answers(status_code: int):
    def handler(request: httpx.Request) -> httpx.Response:
        if "gemini-3.1-flash-lite-image" in request.url.path:
            return httpx.Response(status_code, text=HIGH_DEMAND)
        return httpx.Response(200, json=IMAGE_REPLY)

    return handler


@pytest.mark.parametrize("status_code", [500, 502, 503, 504])
def test_http_5xx_from_a_media_provider_is_a_temporary_overload(status_code):
    response = httpx.Response(status_code, text=HIGH_DEMAND, request=httpx.Request("POST", "http://x"))

    with pytest.raises(RateLimited, match="high demand") as raised:
        media._raise_for(response, "gemini-image")

    assert raised.value.overloaded is True
    assert raised.value.per_day is False


@pytest.mark.parametrize("status_code", [500, 502, 503, 504])
def test_image_generation_moves_on_when_the_first_generator_answers_5xx(real, con, monkeypatch, tmp_path, status_code):
    serve(monkeypatch, first_image_model_answers(status_code))
    gateway = Gateway(real, con)

    image = media.generate_image(gateway, "maos_macro", "image", "p", tmp_path / "a.png", "v1")

    rows = db.rows(con, "SELECT candidate, status, cost_usd FROM ledger ORDER BY id")
    assert image.read_bytes() == PNG
    assert [(r["candidate"], r["status"]) for r in rows] == [
        ("gemini-3.1-flash-lite-image", "rate_limited"), ("gemini-2.5-flash-image", "ok")]
    assert rows[0]["cost_usd"] == 0


@pytest.mark.parametrize("error_type", TRANSPORT_ERRORS, ids=lambda e: e.__name__)
def test_image_generation_moves_on_when_the_connection_fails(real, con, monkeypatch, tmp_path, error_type):
    def handler(request: httpx.Request) -> httpx.Response:
        if "gemini-3.1-flash-lite-image" in request.url.path:
            raise error_type("network down", request=request)
        return httpx.Response(200, json=IMAGE_REPLY)

    serve(monkeypatch, handler)
    gateway = Gateway(real, con)

    image = media.generate_image(gateway, "maos_macro", "image", "p", tmp_path / "a.png", "v1")

    rows = db.rows(con, "SELECT candidate, status, note FROM ledger ORDER BY id")
    assert image.read_bytes() == PNG
    assert [(r["candidate"], r["status"]) for r in rows] == [
        ("gemini-3.1-flash-lite-image", "rate_limited"), ("gemini-2.5-flash-image", "ok")]
    assert error_type.__name__ in rows[0]["note"]


def test_overloaded_media_provider_rests_for_the_503_cooldown_not_until_the_daily_reset(real, con, monkeypatch,
                                                                                         tmp_path):
    serve(monkeypatch, first_image_model_answers(503))
    gateway = Gateway(real, con)

    media.generate_image(gateway, "maos_macro", "image", "p", tmp_path / "a.png", "v1")

    until = db.one(con, "SELECT until_ts FROM cooldowns WHERE candidate='gemini-3.1-flash-lite-image'")
    rest = datetime.fromisoformat(until) - db.now()
    assert timedelta(minutes=4) < rest <= timedelta(minutes=5)


def test_voice_falls_back_when_the_tts_provider_is_overloaded(real, con, monkeypatch, tmp_path):
    serve(monkeypatch, lambda request: httpx.Response(503, text=HIGH_DEMAND))
    real.providers["routes"]["tts_free"] = ["gemini-3.8-flash-lite-tts", "silence"]
    gateway = Gateway(real, con)

    voice = media.generate_tts(gateway, "maos_macro", "tts_free", "ola", tmp_path / "a.wav", "v1")

    rows = db.rows(con, "SELECT candidate, status FROM ledger ORDER BY id")
    assert voice.exists()
    assert [(r["candidate"], r["status"]) for r in rows] == [
        ("gemini-3.8-flash-lite-tts", "rate_limited"), ("silence", "ok")]


def test_paid_video_falls_back_to_ken_burns_when_the_provider_is_overloaded(real, con, monkeypatch, tmp_path):
    serve(monkeypatch, lambda request: httpx.Response(503, text=HIGH_DEMAND))
    still = tmp_path / "still.png"
    still.write_bytes(PNG)
    monkeypatch.setattr(media, "ken_burns", lambda image, seconds, out, variant=0: out.write_bytes(b"clip"))
    gateway = Gateway(real, con)

    clip, native_audio = media.generate_video(gateway, "apresentadora", "video_presenter", still, "p", 3.0,
                                              tmp_path / "a.mp4", "v1")

    rows = db.rows(con, "SELECT candidate, status, cost_usd FROM ledger ORDER BY id")
    assert clip.read_bytes() == b"clip"
    assert native_audio is False
    assert [(r["candidate"], r["status"]) for r in rows] == [("gemini-omni-720p", "rate_limited"), ("ken-burns", "ok")]
    assert rows[0]["cost_usd"] == 0


def test_a_request_the_media_provider_rejects_as_invalid_still_fails_loudly(real, con, monkeypatch, tmp_path):
    serve(monkeypatch, lambda request: httpx.Response(400, text="invalid aspect ratio"))
    gateway = Gateway(real, con)

    with pytest.raises(httpx.HTTPStatusError):
        media.generate_image(gateway, "maos_macro", "image", "p", tmp_path / "a.png", "v1")
