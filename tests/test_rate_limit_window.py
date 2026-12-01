"""A 429 is either a per-minute limit (wait about a minute) or a daily one (wait for the provider's reset).
Mistaking the first for the second drops a free tier for the rest of the day and pushes work to paid models."""

from datetime import datetime, timedelta

import litellm
import pytest

from casa_studio import db
from casa_studio.gateway import Gateway, is_daily_limit

PER_MINUTE = [
    "Rate limit reached for model `openai/gpt-oss-120b` in organization `org_x` service tier `on_demand` "
    "on tokens per minute (TPM): Limit 8000, Used 7500, Requested 900. Please try again in 3s.",
    "429 Too Many Requests: 15 requests per minute allowed for pdf inputs",
    "You exceeded your current quota. * Quota exceeded for metric: generate_content_free_tier_requests, "
    "limit: 15. quotaId: GenerateRequestsPerMinutePerProjectPerModel-FreeTier. Please retry in 34s.",
    "Quota exceeded. Please retry later.",
    "Rate limit exceeded",
]
PER_DAY = [
    "Quota exceeded: requests per day",
    "quotaId: GenerateRequestsPerDayPerProjectPerModel-FreeTier, limit: 20",
    "Rate limit reached on requests per day (RPD): Limit 1000, Used 1000.",
    "Rate limit reached on tokens per day (TPD): Limit 200000.",
    "Daily limit reached for this model",
    "limit exceeded: requests_per_day",
]


@pytest.mark.parametrize("message", PER_MINUTE)
def test_message_without_a_daily_marker_is_a_short_limit(message):
    assert is_daily_limit(message) is False


@pytest.mark.parametrize("message", PER_DAY)
def test_message_naming_a_daily_quota_waits_for_the_reset(message):
    assert is_daily_limit(message) is True


def test_per_minute_429_cools_the_free_model_for_about_a_minute(settings, con, monkeypatch):
    settings.mock = False
    for key in ("GEMINI_API_KEY", "GROQ_API_KEY"):
        monkeypatch.setenv(key, "test-key")
    original = litellm.completion

    def per_minute_limit_on_gemini(**kw):
        if kw["model"].startswith("gemini/"):
            raise litellm.RateLimitError(PER_MINUTE[2], llm_provider="gemini", model=kw["model"])
        return original(**kw, mock_response="ok")

    monkeypatch.setattr(litellm, "completion", per_minute_limit_on_gemini)

    assert Gateway(settings, con).complete("garimpo", "s", "u") == "ok"

    cooled = db.rows(con, "SELECT candidate, until_ts FROM cooldowns")
    assert {row["candidate"] for row in cooled} == {"gemini-3.5-flash-lite", "gemini-flash-lite-latest",
                                                         "gemini-3.1-flash-lite", "gemini-2.5-flash-lite"}
    for row in cooled:
        assert datetime.fromisoformat(row["until_ts"]) - db.now() <= timedelta(minutes=2)
