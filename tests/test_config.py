import pytest

from casa_studio.config import ConfigError, provider_of, validate


def test_loads_four_channels(settings):
    assert set(settings.active_channels) == {"apresentadora", "maos_macro", "curiosidade", "lista_3_achados"}
    assert len(settings.topics_seed) == 20
    for ch in settings.channels.values():
        assert ch["ai_label"] and ch["budget"]["daily_usd"] > 0


def test_provider_family():
    assert provider_of("openrouter/anthropic/claude-x") == "anthropic"
    assert provider_of("gemini/gemini-flash-latest") == "google"
    assert provider_of("openai/gpt-6.2-sol") == "openai"


def test_review_route_of_same_family_only_is_rejected(settings):
    settings.providers["routes"]["text_review"] = ["gemini-3.5-flash-lite"]
    with pytest.raises(ConfigError, match="revisao cruzada"):
        validate(settings)


def test_unknown_candidate_is_rejected(settings):
    settings.providers["routes"]["video_free"] = ["nao-existe"]
    with pytest.raises(ConfigError, match="video_free"):
        validate(settings)


def test_unknown_channel_route_is_rejected(settings):
    settings.channels["maos_macro"]["routes"]["image"] = "rota-x"
    with pytest.raises(ConfigError, match="rota-x"):
        validate(settings)


def test_no_reseller_in_catalog(settings):
    text = str(settings.prices).lower() + str(settings.providers).lower()
    assert "fal-ai" not in text and "openrouter" not in text
