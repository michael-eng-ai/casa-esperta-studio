"""A provider that is up but cannot serve right now (HTTP 5xx, timeout, dropped connection) must cost one
failed attempt, not the whole round: the router moves on to the next candidate, exactly as it does on 429."""

import base64

import httpx
import litellm
import pytest

from casa_studio import db, media
from casa_studio.gateway import Gateway, NoProvider, Overloaded

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
HIGH_DEMAND = "This model is currently experiencing high demand. Please try again later."
TRANSIENT_ERRORS = [litellm.ServiceUnavailableError, litellm.InternalServerError, litellm.BadGatewayError,
                    litellm.APIConnectionError, litellm.Timeout]


@pytest.fixture
def real(settings, monkeypatch):
    settings.mock = False
    for name in ("GEMINI_API_KEY", "GROQ_API_KEY"):
        monkeypatch.setenv(name, "test-key")
    return settings


def gemini_fails_with(monkeypatch, error_type) -> list[str]:
    """Every Gemini model raises error_type; other vendors answer 'ok'. Returns the list of models tried."""
    real_completion = litellm.completion
    tried: list[str] = []

    def fake_completion(**kwargs):
        tried.append(kwargs["model"])
        if kwargs["model"].startswith("gemini/"):
            raise error_type(message=HIGH_DEMAND, llm_provider="gemini", model=kwargs["model"])
        return real_completion(**kwargs, mock_response="ok")

    monkeypatch.setattr(litellm, "completion", fake_completion)
    return tried


@pytest.mark.parametrize("error_type", TRANSIENT_ERRORS, ids=lambda e: e.__name__)
def test_transient_provider_failure_falls_back_to_the_next_candidate(real, con, monkeypatch, error_type):
    tried = gemini_fails_with(monkeypatch, error_type)
    gateway = Gateway(real, con)

    reply = gateway.complete("garimpo", "s", "u")

    assert reply == "ok"
    assert tried == ["gemini/gemini-3.5-flash-lite", "gemini/gemini-3.1-flash-lite", "groq/openai/gpt-oss-120b"]


def test_failed_attempts_are_recorded_at_zero_cost(real, con, monkeypatch):
    gemini_fails_with(monkeypatch, litellm.ServiceUnavailableError)
    gateway = Gateway(real, con)

    gateway.complete("garimpo", "s", "u")

    rows = db.rows(con, "SELECT candidate, status, cost_usd, note FROM ledger ORDER BY id")
    assert [(r["candidate"], r["status"]) for r in rows] == [
        ("gemini-3.5-flash-lite", "error"), ("gemini-3.1-flash-lite", "error"), ("groq-gpt-oss-120b", "ok")]
    assert rows[0]["cost_usd"] == 0 and "high demand" in rows[0]["note"]


def test_overloaded_candidate_rests_for_about_a_minute_not_until_the_daily_reset(real, con, monkeypatch):
    gemini_fails_with(monkeypatch, litellm.ServiceUnavailableError)
    gateway = Gateway(real, con)

    gateway.complete("garimpo", "s", "u")

    until = db.one(con, "SELECT until_ts FROM cooldowns WHERE candidate='gemini-3.5-flash-lite'")
    seconds = (db.now().fromisoformat(until) - db.now()).total_seconds()
    assert 0 < seconds <= 70


def test_user_is_told_why_the_provider_was_skipped(real, con, monkeypatch):
    gemini_fails_with(monkeypatch, litellm.ServiceUnavailableError)
    gateway = Gateway(real, con)

    gateway.complete("garimpo", "s", "u")

    assert any("gemini-3.5-flash-lite" in m and "indisponivel" in m for m in gateway.messages)


def test_every_candidate_overloaded_names_the_cause(real, con, monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY")
    gemini_fails_with(monkeypatch, litellm.ServiceUnavailableError)
    gateway = Gateway(real, con)

    with pytest.raises(NoProvider, match="high demand"):
        gateway.complete("garimpo", "s", "u")


def test_a_request_the_provider_rejects_as_invalid_still_fails_loudly(real, con, monkeypatch):
    gemini_fails_with(monkeypatch, litellm.BadRequestError)
    gateway = Gateway(real, con)

    with pytest.raises(litellm.BadRequestError):
        gateway.complete("garimpo", "s", "u")


@pytest.mark.parametrize("status_code", [500, 502, 503, 504])
def test_http_5xx_from_a_media_provider_counts_as_overloaded(status_code):
    response = httpx.Response(status_code, text=HIGH_DEMAND, request=httpx.Request("POST", "http://x"))

    with pytest.raises(Overloaded, match="high demand"):
        media._raise_for(response, "gemini-image")


def test_image_generation_moves_on_when_the_first_generator_is_overloaded(real, con, monkeypatch, tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        if "gemini-3.1-flash-lite-image" in request.url.path:
            return httpx.Response(503, text=HIGH_DEMAND)
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [
            {"inlineData": {"mimeType": "image/png", "data": base64.b64encode(PNG).decode()}}]}}]})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(media.httpx, "post", lambda url, **kwargs: client.post(url, **kwargs))
    real.providers["routes"]["image"] = ["gemini-3.1-flash-lite-image", "gemini-2.5-flash-image"]
    gateway = Gateway(real, con)

    image = media.generate_image(gateway, "maos_macro", "image", "p", tmp_path / "a.png", "v1")

    rows = db.rows(con, "SELECT candidate, status FROM ledger ORDER BY id")
    assert image.read_bytes() == PNG
    assert [(r["candidate"], r["status"]) for r in rows] == [
        ("gemini-3.1-flash-lite-image", "error"), ("gemini-2.5-flash-image", "ok")]
