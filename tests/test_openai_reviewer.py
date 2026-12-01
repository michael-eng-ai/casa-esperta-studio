"""OpenAI as a paid reviewer of last resort: with only a Google key the cross-vendor rule leaves the review
route empty, so a script is drafted and then cannot be checked. A direct OpenAI model closes that gap for
people who already have an OpenAI key, without ever being chosen ahead of a free reviewer."""

import litellm
import pytest

from casa_studio import db
from casa_studio.config import available_keys
from casa_studio.gateway import Gateway

OPENAI_REVIEWER = "gpt-6.2-sol"


@pytest.fixture
def google_and_openai_only(settings, monkeypatch):
    settings.mock = False
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    return settings


def usable(gateway: Gateway, route: str, **filters) -> list[str]:
    return [cand["key"] for cand, skip in gateway.candidates(route, **filters) if not skip]


def test_catalog_describes_the_openai_reviewer_as_a_paid_direct_model(settings):
    candidate = settings.candidate(OPENAI_REVIEWER)

    assert candidate["model"] == "openai/gpt-6.2-sol"
    assert candidate["family"] == "openai" and candidate["billing"] == "paid"
    assert candidate["env"] == ["OPENAI_API_KEY"]
    assert candidate["paid"] == {"in": 2.00, "out": 10.00}


def test_reviews_a_gemini_draft_when_openai_is_the_only_other_vendor(google_and_openai_only, con):
    gateway = Gateway(google_and_openai_only, con)

    assert usable(gateway, "text_review", exclude_families={"google"}) == [OPENAI_REVIEWER]


def test_free_reviewers_are_still_tried_before_the_paid_openai_one(google_and_openai_only, con, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    gateway = Gateway(google_and_openai_only, con)

    order = usable(gateway, "text_review", exclude_families={"google"})

    assert order[0] == "groq-gpt-oss-120b" and order[-1] == OPENAI_REVIEWER


def test_free_only_mode_never_uses_the_openai_reviewer(google_and_openai_only, con, monkeypatch):
    monkeypatch.setenv("STUDIO_FREE_ONLY", "1")
    gateway = Gateway(google_and_openai_only, con)

    assert usable(gateway, "text_review", exclude_families={"google"}) == []


def test_does_not_review_a_draft_written_by_an_openai_family_model(google_and_openai_only, con):
    gateway = Gateway(google_and_openai_only, con)

    assert OPENAI_REVIEWER not in usable(gateway, "text_review", exclude_families={"openai"})


def test_writing_routes_stay_on_gemini_and_never_reach_openai(settings):
    for route in ("text_draft", "text_final"):
        candidates = settings.route(route)

        assert candidates[0]["family"] == "google"
        assert OPENAI_REVIEWER not in [cand["key"] for cand in candidates]


def test_openai_review_is_charged_at_the_catalog_price(google_and_openai_only, con, monkeypatch):
    real_completion = litellm.completion
    seen = {}

    def fake_completion(**kwargs):
        seen.update(kwargs)
        return real_completion(**kwargs, mock_response='{"verdict":"approve","issues":[]}')

    monkeypatch.setattr(litellm, "completion", fake_completion)
    gateway = Gateway(google_and_openai_only, con)

    reply = gateway.complete("revisor", "sys", "roteiro", tier="review", exclude_families={"google"})

    row = db.rows(con, "SELECT * FROM ledger")[0]
    expected = (row["tokens_in"] * 2.00 + row["tokens_out"] * 10.00) / 1_000_000
    assert "approve" in reply and seen["model"] == "openai/gpt-6.2-sol"
    assert row["candidate"] == OPENAI_REVIEWER and row["billing"] == "paid"
    assert row["cost_usd"] == pytest.approx(expected) and row["cost_usd"] > 0


def test_key_report_lists_the_openai_key(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    assert available_keys()["OPENAI_API_KEY"] is True
