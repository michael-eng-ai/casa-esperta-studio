import os

import pytest

from casa_studio import db
from casa_studio.config import load_settings
from casa_studio.gateway import Gateway
from casa_studio.pipeline import Studio


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("STUDIO_MOCK", "1")
    monkeypatch.setenv("STUDIO_MOCK_DB", str(tmp_path / "t.db"))
    monkeypatch.setenv("STUDIO_DB", str(tmp_path / "real.db"))
    monkeypatch.setenv("STUDIO_OUTPUT", str(tmp_path / "out"))
    monkeypatch.setenv("STUDIO_NO_LITELLM_CALLBACK", "1")
    for k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "GROQ_API_KEY", "ZAI_API_KEY", "DEEPSEEK_API_KEY",
              "CLOUDFLARE_ACCOUNT_ID", "CLOUDFLARE_API_TOKEN", "GEMINI_TIER", "STUDIO_FREE_ONLY", "STUDIO_NO_PAID_MEDIA"):
        monkeypatch.delenv(k, raising=False)
    yield tmp_path
    os.environ.pop("STUDIO_MOCK", None)


@pytest.fixture
def settings():
    return load_settings(mock=True)


@pytest.fixture
def con(settings):
    return db.connect(settings.db_path)


@pytest.fixture
def studio(settings, con):
    return Studio(settings, con, Gateway(settings, con))
