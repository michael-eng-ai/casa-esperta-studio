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


def test_same_provider_review_is_rejected(settings):
    settings.agents["lina"]["reviewer"] = "openrouter/anthropic/claude-opus"
    with pytest.raises(ConfigError, match="mesmo provedor"):
        validate(settings)


def test_unknown_video_model_is_rejected(settings):
    settings.channels["maos_macro"]["models"]["video"] = "nao-existe"
    with pytest.raises(ConfigError, match="prices.yaml"):
        validate(settings)
